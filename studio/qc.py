"""Automated quality control. A video is exported only when every check passes."""
from __future__ import annotations

import json
import re
import time

from .core import ROOT, ffprobe_streams, log, run, settings
from .verify import load_report, sources_hash

ARABIC_OK = re.compile(r"^[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF\s\d.,:;!?()«»\"'\u060C\u061B\u061F\u066A-\u066D\u200c-\u200f-]*$")


def _qc_path(video_id, fmt):
    return ROOT / "renders" / video_id / fmt / "qc.json"


def load_qc(video_id: str, fmt: str) -> dict | None:
    p = _qc_path(video_id, fmt)
    return json.loads(p.read_text()) if p.exists() else None


def step_qc(sb: dict, fmt: str) -> dict:
    d = ROOT / "renders" / sb["id"] / fmt
    checks = []

    def add(name, ok, detail=""):
        checks.append({"name": name, "passed": bool(ok), "detail": detail})

    # 1. Islamic content verification + approval
    rep = load_report(sb["id"])
    add("sources_verified", rep and rep["auto_passed"], "all sources passed cross-source verification" if rep else "no report")
    add("sources_approved", rep and rep["approved"] and rep["sources_hash"] == sources_hash(sb),
        f"approved by {rep.get('approved_by')} at {rep.get('approved_at')}" if rep and rep.get("approved") else "not approved")

    tl = json.loads((d / "timeline.json").read_text(encoding="utf-8"))
    srcmap = {s["id"]: s for s in (rep or {}).get("sources", [])}
    # 2. Sacred text on screen is byte-identical to the verified text
    bad = [k for k, v in tl["sources"].items() if k not in srcmap or v["arabic"] != srcmap[k]["arabic"]
           or v["english"] != srcmap[k]["english"]]
    add("sacred_text_matches_verified", not bad, "identical" if not bad else f"mismatch: {bad}")
    # 3. Arabic spelling / script sanity on narration captions
    ar_bad = [c["ar"] for c in tl["captions"] if c["type"] == "line" and c.get("ar") and not ARABIC_OK.match(c["ar"])]
    add("arabic_captions_script", not ar_bad, "Arabic captions contain only Arabic script" if not ar_bad else f"{ar_bad[:2]}")
    missing_ar = [c["en"][:30] for c in tl["captions"] if c["type"] == "line" and not c.get("ar")]
    add("arabic_present_for_every_caption", not missing_ar, "" if not missing_ar else f"missing: {missing_ar}")

    # 4. Caption timing
    caps = tl["captions"]
    overlap = [i for i in range(len(caps) - 1) if caps[i]["end"] > caps[i + 1]["start"]]
    short = [c for c in caps if c["end"] - c["start"] < settings()["timing"]["min_caption_s"] - 0.01]
    add("captions_no_overlap", not overlap, f"{len(caps)} captions")
    add("captions_min_duration", not short, "" if not short else f"{len(short)} captions too short")
    # audio-caption sync: every voiced clip is fully covered by its caption window
    unsynced = []
    for a in tl["audio"]:
        seg = next(s for s in tl["segments"] for c in s["clips"] if c["id"] == a["id"])
        clip = next(c for c in seg["clips"] if c["id"] == a["id"])
        a_end = a["start"] + clip["duration"]
        cover = [c for c in caps if c["start"] <= a["start"] + 0.05 and c["end"] >= a_end - 0.3]
        if not cover:
            unsynced.append(a["id"])
    add("subtitle_audio_sync", not unsynced, "every narration clip has an on-screen caption" if not unsynced else f"{unsynced}")

    # 5. Text inside safe area
    layout = json.loads((d / "caption_layout.json").read_text())
    outside = [f"{c['type']}@{c['start']:.1f}" for c in layout
               if c["bbox"][0] < c["safe"][0] - 2 or c["bbox"][1] < c["safe"][1] - 2
               or c["bbox"][2] > c["safe"][2] + 2 or c["bbox"][3] > c["safe"][3] + 2]
    add("text_inside_safe_area", not outside, "all text within platform-safe margins" if not outside else f"{outside}")

    # 6. Video technical checks
    final = d / f"{sb['id']}_{fmt}.mp4"
    if not final.exists():
        add("final_video_exists", False, str(final))
    else:
        info = ffprobe_streams(final)
        v = next(s for s in info["streams"] if s["codec_type"] == "video")
        a = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
        f = settings()["formats"][fmt]
        add("resolution", v["width"] == f["width"] and v["height"] == f["height"], f"{v['width']}x{v['height']}")
        num, den = map(int, v["r_frame_rate"].split("/"))
        add("frame_rate", abs(num / den - f["fps"]) < 0.01, f"{num / den:.2f} fps")
        dur = float(info["format"]["duration"])
        add("duration_matches_timeline", abs(dur - tl["duration"]) < 0.25, f"{dur:.2f}s vs {tl['duration']:.2f}s")
        nb = run(["ffprobe", "-v", "error", "-count_packets", "-select_streams", "v:0", "-show_entries",
                  "stream=nb_read_packets", "-of", "csv=p=0", final]).stdout.strip()
        expected = int(round(tl["duration"] * f["fps"]))
        add("no_missing_frames", abs(int(nb) - expected) <= 2, f"{nb} frames (expected {expected})")
        add("audio_stream", a is not None and a.get("sample_rate") == "48000", f"{a['codec_name']} {a['sample_rate']}Hz" if a else "none")
        # loudness
        out = run(["ffmpeg", "-hide_banner", "-nostats", "-i", final, "-af", "ebur128=peak=true", "-f", "null", "-"]).stderr
        m = re.findall(r"I:\s+(-?[\d.]+) LUFS", out)
        pk = re.findall(r"Peak:\s+(-?[\d.]+) dBFS", out)
        integ = float(m[-1]) if m else -99
        peak = float(pk[-1]) if pk else 0
        add("loudness", -19 <= integ <= -13, f"integrated {integ} LUFS")
        add("true_peak", peak <= -0.5, f"true peak {peak} dBFS")
        # long black / frozen sections (excluding intended fades)
        bd = run(["ffmpeg", "-hide_banner", "-i", final, "-vf", "blackdetect=d=1.5:pix_th=0.05", "-an", "-f", "null", "-"]).stderr
        blacks = re.findall(r"black_start:([\d.]+) black_end:([\d.]+)", bd)
        add("no_unexpected_black", not blacks, "none" if not blacks else f"{blacks}")
        fz = run(["ffmpeg", "-hide_banner", "-i", final, "-vf", "freezedetect=n=0.0005:d=4", "-an", "-f", "null", "-"]).stderr
        frozen = re.findall(r"freeze_start: ([\d.]+)", fz)
        add("no_frozen_video", not frozen, "camera keeps moving" if not frozen else f"freeze at {frozen}")
    # 7. Render logs
    errs = []
    for lg in (d / "shots").glob("*/blender.log"):
        txt = lg.read_text(errors="ignore")
        if "Traceback" in txt or "Error:" in txt:
            errs.append(lg.parent.name)
    add("render_logs_clean", not errs, "no Blender errors" if not errs else f"{errs}")

    report = {"video_id": sb["id"], "format": fmt, "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
              "passed": all(c["passed"] for c in checks), "checks": checks}
    _qc_path(sb["id"], fmt).write_text(json.dumps(report, indent=2, ensure_ascii=False))
    log.info("QC %s/%s: %s", sb["id"], fmt, "PASSED" if report["passed"] else "FAILED")
    return report
