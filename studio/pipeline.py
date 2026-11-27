"""End-to-end production pipeline.

    verify -> voice -> timeline -> render -> compose -> mix -> qc -> export (+ thumbnail)

Each step reads/writes files under the project folders, so any step can be re-run alone.
Progress is written to renders/<id>/state.json for the dashboard.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from pathlib import Path

from . import tts
from .core import (ROOT, StudioError, ffprobe_duration, log, run, settings, update_state,
                   voices_config)
from .sources import recitation_path
from .verify import require_approved, write_scripts

SHOT_SCRIPT = ROOT / "blender" / "scripts" / "build_shot.py"


def rdir(video_id: str, fmt: str) -> Path:
    p = ROOT / "renders" / video_id / fmt
    p.mkdir(parents=True, exist_ok=True)
    return p


def _source_items(sources: dict, sid: str) -> list[dict]:
    items = [sources[k] for k in sources if k == sid or k.startswith(sid + "_")]
    if not items:
        raise StudioError(f"Source {sid} is not in the verification report")
    return sorted(items, key=lambda s: (s.get("surah") or 0, s.get("ayah") or 0))


# ------------------------------------------------------------------ 1. clip plan + voice

def plan(sb: dict, sources: dict) -> list[dict]:
    """Turn a storyboard into segments of audio clips. Each clip is one caption unit."""
    segs = []
    for seg in sb["segments"]:
        clips = []
        k = seg["kind"]
        if k in ("narration", "closing"):
            for i, ln in enumerate(seg["lines"]):
                clips.append({"id": f"{seg['id']}_l{i + 1}", "role": "english_narration", "text": ln["en"],
                              "caption": {"type": "line", "en": ln["en"], "ar": ln.get("ar", "")}})
        elif k in ("quran", "hadith"):
            items = _source_items(sources, seg["source"])
            if seg.get("intro_en"):
                clips.append({"id": f"{seg['id']}_intro", "role": "english_narration", "text": seg["intro_en"],
                              "caption": {"type": "line", "en": seg["intro_en"], "ar": seg.get("intro_ar", "")}})
            for j, it in enumerate(items):
                if k == "quran":
                    clips.append({"id": f"{seg['id']}_recite{j + 1}", "role": "quran_recitation",
                                  "surah": it["surah"], "ayah": it["ayah"],
                                  "caption": {"type": "sacred", "source": it["id"]}})
                elif seg.get("voice_arabic", True):
                    clips.append({"id": f"{seg['id']}_ar{j + 1}", "role": "arabic_narration", "text": it["arabic"],
                                  "caption": {"type": "sacred", "source": it["id"]}})
                if seg.get("voice_translation", True):
                    clips.append({"id": f"{seg['id']}_en{j + 1}", "role": "english_narration", "text": it["english"],
                                  "caption": {"type": "sacred", "source": it["id"]}})
        segs.append({**{x: seg.get(x) for x in ("id", "kind", "environment", "camera", "hold_s", "source")},
                     "clips": clips})
    return segs


def _clip_file(video_id: str, clip: dict) -> Path:
    sub = {"english_narration": "english", "arabic_narration": "arabic", "quran_recitation": "arabic"}[clip["role"]]
    return ROOT / "audio" / sub / video_id / f"{clip['id']}.mp3"


def _manifest(dest: Path) -> dict:
    m = dest.parent / "manifest.json"
    return json.loads(m.read_text(encoding="utf-8")) if m.exists() else {}


def _record_manifest(dest: Path, clip_id: str, text: str, source: str, voice_id: str | None = None) -> None:
    import hashlib
    m = _manifest(dest)
    m[clip_id] = {"text_sha1": hashlib.sha1(text.encode()).hexdigest(), "source": source, "voice_id": voice_id,
                  "imported": time.strftime("%Y-%m-%dT%H:%M:%S")}
    (dest.parent / "manifest.json").write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")


def _reusable(dest: Path, text: str, voice_id: str | None) -> bool:
    """An existing clip is reused only if it was recorded for exactly this text AND with the
    currently selected voice - so editing a line or changing the voice always re-voices it.
    Your own imported recordings (voice_id None) are kept whatever voice is selected."""
    import hashlib
    entry = _manifest(dest).get(dest.stem)
    if not (dest.exists() and entry and entry["text_sha1"] == hashlib.sha1(text.encode()).hexdigest()):
        return False
    if entry.get("source", "").startswith("imported from"):
        return True
    return entry.get("voice_id") == voice_id


def import_narration(video_id: str, clip_id: str, audio_file: Path, text: str, role: str = "english_narration") -> Path:
    """Use your own recording (or audio made elsewhere) for one clip of the voice plan."""
    sub = "arabic" if role == "arabic_narration" else "english"
    dest = ROOT / "audio" / sub / video_id / f"{clip_id}.mp3"
    dest.parent.mkdir(parents=True, exist_ok=True)
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", audio_file, "-ar", "44100", "-b:a", "192k", dest])
    _record_manifest(dest, clip_id, text, f"imported from {Path(audio_file).name}")
    return dest


def step_voice(sb: dict, progress=None) -> list[dict]:
    sources = require_approved(sb)
    segs = plan(sb, sources)
    clips = [c for s in segs for c in s["clips"]]
    for n, c in enumerate(clips):
        dest = _clip_file(sb["id"], c)
        if c["role"] == "quran_recitation":
            src = recitation_path(c["surah"], c["ayah"])
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)   # bit-exact copy: the recitation is never altered
            c["provenance"] = f"{voices_config()['quran_recitation']['reciter_name']} - everyayah.com"
        elif _reusable(dest, c["text"], voices_config()[c["role"]].get("voice_id")):
            c["provenance"] = _manifest(dest).get(c["id"], {}).get("source", "existing audio")
        else:
            same_role = [x for x in clips if x["role"] == c["role"]]
            i = same_role.index(c)
            prev_t = same_role[i - 1]["text"] if i > 0 else ""
            next_t = same_role[i + 1]["text"] if i + 1 < len(same_role) else ""
            res = tts.synthesize(c["text"], c["role"], dest, previous_text=prev_t, next_text=next_t)
            (dest.with_suffix(".alignment.json")).write_text(json.dumps(res["alignment"], ensure_ascii=False))
            _record_manifest(dest, c["id"], c["text"], "ElevenLabs API (studio.tts)", voices_config()[c["role"]].get("voice_id"))
            c["provenance"] = "ElevenLabs API"
        c["file"] = str(dest.relative_to(ROOT))
        c["duration"] = round(ffprobe_duration(dest), 3)
        if progress:
            progress(n + 1, len(clips), c["id"])
    out = ROOT / "renders" / sb["id"] / "voice_plan.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(segs, ensure_ascii=False, indent=2), encoding="utf-8")
    update_state(sb["id"], voice_done=time.time())
    log.info("Voice: %d clips ready for %s", len(clips), sb["id"])
    return segs


# ------------------------------------------------------------------ 2. timeline

def step_timeline(sb: dict, fmt: str) -> dict:
    sources = require_approved(sb)
    vp = ROOT / "renders" / sb["id"] / "voice_plan.json"
    if not vp.exists():
        raise StudioError("Narration has not been generated yet.")
    segs = json.loads(vp.read_text(encoding="utf-8"))
    tcfg = settings()["timing"]
    pad, min_cap = tcfg["segment_padding_s"], tcfg["min_caption_s"]
    t = 0.0
    captions, audio = [], []
    for si, seg in enumerate(segs):
        seg["start"] = round(t, 3)
        if seg["kind"] == "title":
            hold = seg.get("hold_s") or 3.5
            captions.append({"type": "title", "start": t + 0.5, "end": t + hold - 0.2, "segment": seg["id"]})
            t += hold
        else:
            t += 0.45 if si > 0 else 0.8
            sacred_span = None
            for ci, c in enumerate(seg["clips"]):
                c["start"] = round(t, 3)
                audio.append({"file": c["file"], "start": c["start"], "role": c["role"], "id": c["id"]})
                cap = c["caption"]
                if cap["type"] == "line":
                    captions.append({"type": "line", "en": cap["en"], "ar": cap.get("ar", ""),
                                     "start": t - 0.1, "end": t + c["duration"] + 0.25, "segment": seg["id"]})
                elif cap["type"] == "sacred":
                    if sacred_span and sacred_span["source"] == cap["source"]:
                        sacred_span["end"] = t + c["duration"] + 0.6
                    else:
                        sacred_span = {"type": "sacred", "source": cap["source"], "start": t - 0.3,
                                       "end": t + c["duration"] + 0.6, "segment": seg["id"]}
                        captions.append(sacred_span)
                t += c["duration"]
                nxt = seg["clips"][ci + 1] if ci + 1 < len(seg["clips"]) else None
                if c["role"] == "quran_recitation":
                    t += 0.9
                elif nxt and nxt["caption"].get("type") != cap.get("type"):
                    t += 0.7
                elif nxt:
                    t += 0.35
            if seg["kind"] == "closing":
                hold = seg.get("hold_s") or 3.0
                t += 0.6
                captions.append({"type": "end", "start": t, "end": t + hold - 0.4, "segment": seg["id"]})
                t += hold
            else:
                t += pad
        seg["end"] = round(t, 3)
        seg["duration"] = round(seg["end"] - seg["start"], 3)
    total = round(t, 3)
    # enforce caption rules: sorted, non-overlapping, minimum on-screen time
    captions.sort(key=lambda c: c["start"])
    for i, c in enumerate(captions):
        c["start"] = max(0.0, round(c["start"], 3))
        if c["end"] - c["start"] < min_cap:
            c["end"] = c["start"] + min_cap
        if i + 1 < len(captions):
            c["end"] = min(c["end"], captions[i + 1]["start"] - 0.05)
        c["end"] = round(min(c["end"], total - 0.3), 3)
    tl = {"video_id": sb["id"], "format": fmt, "fps": settings()["formats"][fmt]["fps"], "duration": total,
          "segments": segs, "captions": captions, "audio": audio,
          "sources": {k: {x: v[x] for x in ("arabic", "english", "reference", "translation_name", "attribution_en",
                                            "also_in", "type")} for k, v in sources.items()}}
    (rdir(sb["id"], fmt) / "timeline.json").write_text(json.dumps(tl, ensure_ascii=False, indent=2), encoding="utf-8")
    write_subtitles(sb, tl)
    log.info("Timeline %s/%s: %.1fs, %d captions", sb["id"], fmt, total, len(captions))
    return tl


def _ts(t: float, sep=",") -> str:
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def caption_texts(sb: dict, tl: dict, cap: dict) -> tuple[str, str]:
    ch = settings()["channel"]
    if cap["type"] == "line":
        return cap.get("ar", ""), cap["en"]
    if cap["type"] == "sacred":
        s = tl["sources"][cap["source"]]
        return s["arabic"], f"“{s['english']}” ({s['reference']})"
    if cap["type"] == "title":
        return sb["title_ar"], sb["title_en"]
    return ch["closing_line_ar"], ch["closing_line_en"]


def write_subtitles(sb: dict, tl: dict) -> None:
    out = ROOT / "subtitles"
    base = f"{sb['id']}_{tl['format']}"
    en, ar, both, vtt = [], [], [], ["WEBVTT", ""]
    for i, c in enumerate(tl["captions"], 1):
        a, e = caption_texts(sb, tl, c)
        span = f"{_ts(c['start'])} --> {_ts(c['end'])}"
        en.append(f"{i}\n{span}\n{e}\n")
        ar.append(f"{i}\n{span}\n‫{a}‬\n" if a else f"{i}\n{span}\n\n")
        both.append(f"{i}\n{span}\n" + (f"‫{a}‬\n" if a else "") + f"{e}\n")
        vtt.append(f"{_ts(c['start'], '.')} --> {_ts(c['end'], '.')}\n" + (f"{a}\n" if a else "") + f"{e}\n")
    (out / f"{base}.en.srt").write_text("\n".join(en), encoding="utf-8")
    (out / f"{base}.ar.srt").write_text("\n".join(ar), encoding="utf-8")
    (out / f"{base}.bilingual.srt").write_text("\n".join(both), encoding="utf-8")
    (out / f"{base}.vtt").write_text("\n".join(vtt), encoding="utf-8")


# ------------------------------------------------------------------ 3. render (Blender)

def shot_specs(sb: dict, tl: dict, preset: str) -> list[dict]:
    fmt = settings()["formats"][tl["format"]]
    pr = settings()["render_presets"][preset]
    xf = settings()["timing"]["crossfade_s"]
    specs = []
    segs = tl["segments"]
    for i, seg in enumerate(segs):
        dur = seg["duration"] + (xf if i + 1 < len(segs) else 0)
        w = int(round(fmt["width"] * pr["scale"] / 2) * 2)
        h = int(round(fmt["height"] * pr["scale"] / 2) * 2)
        specs.append({"segment": seg["id"], "environment": seg["environment"], "camera_move": seg["camera"] or "push_in",
                      "duration_s": round(dur, 3), "render_fps": pr["render_fps"], "width": w, "height": h,
                      "samples": pr["samples"], "max_bounces": pr["max_bounces"], "seed": 11 + i,
                      "device": settings()["render"]["device"], "threads": settings()["render"]["threads"],
                      "assets_dir": str(ROOT / "blender" / "assets")})
    return specs


def _blender_job(spec: dict, out_dir: Path, blend: Path | None, on_frame=None) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    spec = {**spec, "out_dir": str(out_dir)}
    if blend:
        spec["blend_path"] = str(blend)
    spec["resume"] = True
    jf = out_dir / "shot.json"
    jf.write_text(json.dumps(spec, indent=1))
    cmd = [settings()["render"]["blender_binary"], "-b", "--factory-startup", "--python", str(SHOT_SCRIPT), "--", str(jf)]
    logf = open(out_dir / "blender.log", "a")
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    for line in proc.stdout:
        logf.write(line)
        m = re.match(r"Saved: '.*frame_(\d+)\.png'", line.strip())
        if m and on_frame:
            on_frame(int(m.group(1)))
    proc.wait()
    logf.close()
    if proc.returncode != 0 or "SHOT_DONE" not in (out_dir / "blender.log").read_text()[-4000:]:
        tail = (out_dir / "blender.log").read_text()[-1500:]
        raise StudioError(f"Blender failed for {spec.get('segment', 'shot')}:\n{tail}")


MAX_STRETCH = 1.25   # a reused shot may be slowed by at most 25% (imperceptible on slow camera moves)


def _adapt_shot(sdir: Path, mp4: Path, old_spec: dict, new_spec: dict, preset: str, fps: int) -> bool:
    """Reuse an already-rendered shot for a new duration: trim it if the segment got shorter,
    or slow it slightly if it got longer. Returns False if the change is too large."""
    base = sdir.with_suffix(".base.mp4")
    if not base.exists():
        shutil.copyfile(mp4, base)          # keep the original render so adaptations never compound
        (sdir / "base.key").write_text(json.dumps({**old_spec, "preset": preset}, sort_keys=True))
    base_dur = json.loads((sdir / "base.key").read_text())["duration_s"]
    new_dur = new_spec["duration_s"]
    ratio = new_dur / base_dur
    if ratio > MAX_STRETCH:
        return False
    vf = f"setpts={ratio:.6f}*PTS,fps={fps}" if ratio > 1 else f"fps={fps}"
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", base, "-vf", vf, "-t", f"{new_dur:.3f}",
         "-c:v", "libx264", "-preset", "medium", "-crf", "14", "-pix_fmt", "yuv420p", mp4])
    (sdir / "spec.key").write_text(json.dumps({**new_spec, "preset": preset}, sort_keys=True))
    log.info("Shot %s reused: %.2fs -> %.2fs (%s)", new_spec["segment"], base_dur, new_dur,
             "slowed %.0f%%" % ((ratio - 1) * 100) if ratio > 1 else "trimmed")
    return True


def step_render(sb: dict, fmt: str, preset: str | None = None, progress=None, only: list[str] | None = None,
                reuse_shots: bool = False) -> list[Path]:
    require_approved(sb)
    preset = preset or settings()["render"]["default_preset"]
    tl = json.loads((rdir(sb["id"], fmt) / "timeline.json").read_text(encoding="utf-8"))
    specs = shot_specs(sb, tl, preset)
    total_frames = sum(max(2, round(s["duration_s"] * s["render_fps"]) + 1) for s in specs)
    done_before = 0
    outs = []
    blend_dir = ROOT / "blender" / "scenes" / sb["id"]
    blend_dir.mkdir(parents=True, exist_ok=True)
    fps_out = settings()["formats"][fmt]["fps"]
    full = settings()["formats"][fmt]
    for spec in specs:
        n_frames = max(2, round(spec["duration_s"] * spec["render_fps"]) + 1)
        sdir = rdir(sb["id"], fmt) / "shots" / spec["segment"]
        mp4 = sdir.with_suffix(".mp4")
        key = json.dumps({**spec, "preset": preset}, sort_keys=True)
        if (only and spec["segment"] not in only) or (mp4.exists() and (sdir / "spec.key").exists()
                                                      and (sdir / "spec.key").read_text() == key):
            done_before += n_frames
            outs.append(mp4)
            continue
        if reuse_shots and mp4.exists() and (sdir / "spec.key").exists():
            ref_key = (sdir / "base.key") if (sdir / "base.key").exists() else (sdir / "spec.key")
            old = json.loads(ref_key.read_text())
            same_look = {k: v for k, v in old.items() if k != "duration_s"} == \
                {k: v for k, v in {**spec, "preset": preset}.items() if k != "duration_s"}
            if same_look and _adapt_shot(sdir, mp4, old, spec, preset, fps_out):
                done_before += n_frames
                outs.append(mp4)
                continue
        # resume an interrupted shot with identical settings; otherwise start clean
        if sdir.exists() and not ((sdir / "spec.pending").exists() and (sdir / "spec.pending").read_text() == key):
            shutil.rmtree(sdir)
        sdir.mkdir(parents=True, exist_ok=True)
        for f in sdir.glob("frame_*.png"):
            if f.stat().st_size == 0:
                f.unlink()   # half-written frame from an interruption
        (sdir / "spec.pending").write_text(key)
        update_state(sb["id"], render_status=f"rendering {spec['segment']} ({spec['environment']})")

        def on_frame(f, base=done_before, seg=spec["segment"]):
            if progress:
                progress(base + f, total_frames, seg)
            update_state(sb["id"], render_progress=round((base + f) / total_frames, 4), render_status=f"rendering {seg}")

        t0 = time.time()
        _blender_job(spec, sdir, blend_dir / f"{spec['segment']}_{spec['environment']}.blend", on_frame)
        frames = sorted(sdir.glob("frame_*.png"))
        if len(frames) != n_frames:
            raise StudioError(f"Shot {spec['segment']}: expected {n_frames} frames, got {len(frames)}")
        # temporal upsampling (motion-compensated) + resize to delivery resolution
        vf = []
        if spec["render_fps"] < fps_out:
            vf.append(f"minterpolate=fps={fps_out}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1")
        vf.append(f"scale={full['width']}:{full['height']}:flags=lanczos")
        run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", spec["render_fps"], "-i", sdir / "frame_%04d.png",
             "-vf", ",".join(vf), "-c:v", "libx264", "-preset", "medium", "-crf", "14", "-pix_fmt", "yuv420p", mp4])
        (sdir / "spec.key").write_text(key)
        log.info("Shot %s rendered: %d frames in %.0fs", spec["segment"], n_frames, time.time() - t0)
        done_before += n_frames
        outs.append(mp4)
    update_state(sb["id"], render_progress=1.0, render_status="render complete", render_preset=preset)
    return outs


def preview_still(sb: dict, fmt: str, segment_id: str) -> Path:
    """Fast low-res still of one segment's environment for the dashboard's scene preview."""
    seg = next(s for s in sb["segments"] if s["id"] == segment_id)
    f = settings()["formats"][fmt]
    w, h = f["width"] // 4 // 2 * 2, f["height"] // 4 // 2 * 2
    spec = {"environment": seg["environment"], "camera_move": seg.get("camera", "push_in"), "duration_s": 4,
            "render_fps": 10, "width": w, "height": h, "samples": 8, "max_bounces": 3, "seed": 3, "still": True,
            "still_name": f"{segment_id}.png", "assets_dir": str(ROOT / "blender" / "assets")}
    out = ROOT / "renders" / sb["id"] / "previews"
    _blender_job(spec, out, None)
    return out / f"{segment_id}.png"


# ------------------------------------------------------------------ 4. compose + mix

def step_compose(sb: dict, fmt: str) -> Path:
    from .compose import compose_video
    require_approved(sb)
    d = rdir(sb["id"], fmt)
    tl = json.loads((d / "timeline.json").read_text(encoding="utf-8"))
    out = d / "video_noaudio.mp4"
    update_state(sb["id"], render_status="compositing captions")
    compose_video(sb, tl, d / "shots", out)
    return out


def ambience_track(name: str, duration: float, out: Path) -> Path:
    """User ambience file (audio/ambience/<name>.*) looped, or a soft procedural wind bed."""
    amb_dir = ROOT / "audio" / "ambience"
    user = next((p for p in amb_dir.glob(f"{name}.*") if p.suffix.lower() in (".wav", ".mp3", ".flac", ".ogg")), None)
    if user:
        run(["ffmpeg", "-y", "-loglevel", "error", "-stream_loop", "-1", "-i", user, "-t", f"{duration:.3f}",
             "-ac", "2", "-ar", "48000", out])
    else:
        flt = ("anoisesrc=color=brown:amplitude=0.5:sample_rate=48000,"
               "lowpass=f=380,highpass=f=60,"
               "aformat=channel_layouts=stereo")
        run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", flt, "-t", f"{duration:.3f}", out])
    return out


VOICE_POLISH = (
    # synthetic voices only (never the Quran recitation): repair clicks, soften sibilance and
    # brittle highs, add a little warmth, and fade each clip in/out so no edge can click.
    "highpass=f=75,"
    "adeclick=w=55:o=75,"
    "deesser=i=0.5:m=0.5:f=0.5:s=o,"
    "equalizer=f=4500:t=q:w=1.4:g=-3,"
    "equalizer=f=8000:t=h:w=0.7:g=-4,"
    "lowpass=f=12500,"
    "equalizer=f=200:t=q:w=1.0:g=1.5,"
    "afade=t=in:d=0.012,areverse,afade=t=in:d=0.03,areverse"
)


def _loudnorm_linear(src: Path, dst: Path, lufs: float, tp: float = -2.0) -> None:
    """Two-pass loudness normalisation with a single fixed gain (no level pumping)."""
    out = run(["ffmpeg", "-hide_banner", "-nostats", "-i", src, "-af",
               f"loudnorm=I={lufs}:TP={tp}:LRA=20:print_format=json", "-f", "null", "-"]).stderr
    m = json.loads(out[out.rindex("{"):out.rindex("}") + 1])
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-af",
         f"loudnorm=I={lufs}:TP={tp}:LRA=20:linear=true:measured_I={m['input_i']}:measured_TP={m['input_tp']}:"
         f"measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}:offset={m['target_offset']}",
         "-ar", "48000", dst])


def step_mix(sb: dict, fmt: str) -> Path:
    d = rdir(sb["id"], fmt)
    tl = json.loads((d / "timeline.json").read_text(encoding="utf-8"))
    acfg = settings()["audio"]
    dur = tl["duration"]
    polish = acfg.get("voice_polish", True)
    # narration bed: every clip placed at its timeline position (no time-stretching)
    inputs, filt = [], []
    for i, a in enumerate(tl["audio"]):
        inputs += ["-i", ROOT / a["file"]]
        ms = int(round(a["start"] * 1000))
        chain = VOICE_POLISH + "," if (polish and a["role"] != "quran_recitation") else ""
        filt.append(f"[{i}:a]aresample=48000,{chain}aformat=sample_rates=48000:channel_layouts=stereo,"
                    f"adelay={ms}|{ms}[a{i}]")
    n = len(tl["audio"])
    # a silent bed of the exact timeline length fixes the output duration (duration=first)
    filt.append(f"anullsrc=r=48000:cl=stereo,atrim=0:{dur:.3f}[bed]")
    filt.append("[bed]" + "".join(f"[a{i}]" for i in range(n)) +
                f"amix=inputs={n + 1}:normalize=0:duration=first:dropout_transition=0[nar]")
    narration = d / "narration.wav"
    run(["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex", ";".join(filt), "-map", "[nar]",
         "-ar", "48000", "-c:a", "pcm_f32le", narration])
    lufs = acfg["narration_lufs"]
    nar_norm = d / "narration_norm.wav"
    _loudnorm_linear(narration, nar_norm, lufs)
    amb_raw = ambience_track(sb.get("ambience") or acfg["default_ambience"], dur, d / "ambience_raw.wav")
    amb = d / "ambience.wav"
    _loudnorm_linear(amb_raw, amb, acfg["ambience_db"], tp=-9)
    # ambience sits well below the narration and dips gently (slow attack/release) under speech
    mix = d / "mix.wav"
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", nar_norm, "-i", amb, "-filter_complex",
         "[0:a]asplit=2[n1][n2];"
         "[1:a][n1]sidechaincompress=threshold=0.03:ratio=3:attack=250:release=1500:knee=6[ambd];"
         f"[n2][ambd]amix=inputs=2:normalize=0,"
         f"afade=t=in:st=0:d=1.2,afade=t=out:st={max(0, dur - 1.5):.3f}:d=1.5,"
         "alimiter=limit=0.79:level=false:attack=5:release=80[out]",
         "-map", "[out]", "-ar", "48000", "-c:a", "pcm_f32le", mix])
    log.info("Audio mix ready (%s)", mix.name)
    return mix


def step_mux(sb: dict, fmt: str) -> Path:
    d = rdir(sb["id"], fmt)
    final = d / f"{sb['id']}_{fmt}.mp4"
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", d / "video_noaudio.mp4", "-i", d / "mix.wav",
         "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "256k", "-ar", "48000",
         "-shortest", "-movflags", "+faststart",
         "-metadata", f"title={sb['title_en']}", final])
    return final


# ------------------------------------------------------------------ 5. thumbnail

def step_thumbnail(sb: dict, fmt: str, preset: str = "standard") -> Path:
    from .typography import title_card
    from PIL import Image
    th = sb.get("thumbnail", {})
    tw, thh = (1280, 720) if fmt != "shorts" else (1080, 1920)
    samples = 64 if preset != "preview" else 12
    spec = {"environment": th.get("environment", sb["segments"][1]["environment"]), "camera_move": "still",
            "duration_s": 1, "render_fps": 10, "width": tw, "height": thh, "samples": samples, "max_bounces": 6,
            "seed": 5, "still": True, "still_name": "thumb_bg.png", "assets_dir": str(ROOT / "blender" / "assets")}
    out_dir = ROOT / "thumbnails" / sb["id"]
    _blender_job(spec, out_dir, None)
    bg = Image.open(out_dir / "thumb_bg.png").convert("RGBA")
    # draw the title with the same typography system, scaled to the thumbnail size
    tmp_fmt = "youtube" if fmt != "shorts" else "shorts"
    card = title_card(tmp_fmt, th.get("title_ar", sb["title_ar"]), th.get("title_en", sb["title_en"]))
    bg.alpha_composite(card.image.resize(bg.size, Image.LANCZOS))
    path = out_dir / f"{sb['id']}_{fmt}_thumbnail.jpg"
    bg.convert("RGB").save(path, quality=92)
    return path


# ------------------------------------------------------------------ 6. export

def step_export(sb: dict, fmt: str) -> Path:
    from .qc import load_qc
    qc = load_qc(sb["id"], fmt)
    if not qc or not qc["passed"]:
        raise StudioError("Quality control has not passed for this video; it cannot be exported.")
    require_approved(sb)
    d = rdir(sb["id"], fmt)
    exp_root = ROOT / settings()["formats"][fmt]["export_dir"]
    pkg = exp_root / f"{sb['id']}_package"
    if pkg.exists():
        shutil.rmtree(pkg)
    (pkg / "audio").mkdir(parents=True)
    final = d / f"{sb['id']}_{fmt}.mp4"
    shutil.copyfile(final, exp_root / final.name)
    shutil.copyfile(final, pkg / final.name)
    write_scripts(sb)
    for src, name in [(ROOT / "scripts" / "english" / f"{sb['id']}.md", "script_english.md"),
                      (ROOT / "scripts" / "arabic" / f"{sb['id']}.md", "script_arabic.md"),
                      (ROOT / "research" / "sources" / f"{sb['id']}_references.md", "source_references.md"),
                      (ROOT / "research" / "verification" / f"{sb['id']}.json", "verification_report.json"),
                      (d / "qc.json", "qc_report.json"), (d / "narration_norm.wav", "audio/narration_full.wav"),
                      (ROOT / "scripts" / "storyboards" / f"{sb['id']}.json", "storyboard.json")]:
        if src.exists():
            shutil.copyfile(src, pkg / name)
    for p in (ROOT / "subtitles").glob(f"{sb['id']}_{fmt}.*"):
        shutil.copyfile(p, pkg / p.name)
    for sub in ("english", "arabic"):
        for p in (ROOT / "audio" / sub / sb["id"]).glob("*.mp3"):
            shutil.copyfile(p, pkg / "audio" / f"{sub}_{p.name}")
    thumbs = list((ROOT / "thumbnails" / sb["id"]).glob(f"*_{fmt}_thumbnail.jpg"))
    for t in thumbs:
        shutil.copyfile(t, pkg / t.name)
    blends = ROOT / "blender" / "scenes" / sb["id"]
    if blends.exists():
        shutil.copytree(blends, pkg / "blender", ignore=shutil.ignore_patterns("*.blend1"))
    update_state(sb["id"], exported=str((exp_root / final.name).relative_to(ROOT)), export_package=str(pkg.relative_to(ROOT)))
    log.info("Exported %s", exp_root / final.name)
    return exp_root / final.name


def produce(sb: dict, fmt: str, preset: str | None = None, progress=None, skip_voice: bool = False,
            reuse_shots: bool = False) -> Path:
    """Run every step after approval. Stops at QC failure; never exports unverified content."""
    from .qc import step_qc
    require_approved(sb)
    write_scripts(sb)
    if not skip_voice:
        step_voice(sb, progress=(lambda i, n, c: progress("voice", i, n, c)) if progress else None)
    step_timeline(sb, fmt)
    step_render(sb, fmt, preset, progress=(lambda i, n, c: progress("render", i, n, c)) if progress else None,
                reuse_shots=reuse_shots)
    step_compose(sb, fmt)
    step_mix(sb, fmt)
    step_mux(sb, fmt)
    step_thumbnail(sb, fmt, preset or "standard")
    qc = step_qc(sb, fmt)
    if not qc["passed"]:
        raise StudioError("Quality control failed: " + "; ".join(c["name"] for c in qc["checks"] if not c["passed"]))
    return step_export(sb, fmt)
