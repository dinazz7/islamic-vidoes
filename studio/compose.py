"""Frame compositor: shot crossfades + caption cards (fade and gentle rise) -> H.264 video.

Shots are decoded with ffmpeg pipes, blended with numpy, and streamed into an encoder.
Doing this in Python (instead of a giant ffmpeg filter graph) keeps the caption timing exact
and lets every caption share one easing curve.
"""
from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path

import numpy as np

from .core import StudioError, log, settings, update_state
from . import typography as ty


class ShotReader:
    def __init__(self, path: Path, w: int, h: int):
        self.w, self.h = w, h
        self.proc = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-i", str(path), "-f", "rawvideo",
                                      "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE)
        self.last = None
        self.index = -1

    def frame(self, idx: int) -> np.ndarray:
        """Sequential access; if the shot runs out, hold its last frame."""
        n = self.w * self.h * 3
        while self.index < idx:
            buf = self.proc.stdout.read(n)
            if len(buf) < n:
                break
            self.last = np.frombuffer(buf, np.uint8).reshape(self.h, self.w, 3)
            self.index += 1
        if self.last is None:
            raise StudioError("Shot produced no frames")
        return self.last

    def close(self):
        self.proc.stdout.close()
        self.proc.kill()


def ease(x: float) -> float:
    x = max(0.0, min(1.0, x))
    return 0.5 - 0.5 * math.cos(math.pi * x)


def build_cards(sb: dict, tl: dict) -> list[dict]:
    fmt = tl["format"]
    ch = settings()["channel"]
    cards = []
    for c in tl["captions"]:
        if c["type"] == "line":
            card = ty.caption_card(fmt, c["en"], c.get("ar", ""))
        elif c["type"] == "sacred":
            s = tl["sources"][c["source"]]
            ref = s["reference"]
            if s["type"] == "quran":
                ref += f" · {s['translation_name']}"
            elif s.get("also_in"):
                ref += " · also in " + ", ".join(s["also_in"])
            card = ty.sacred_card(fmt, s["arabic"], s["english"], ref, quran=s["type"] == "quran",
                                  attribution=s.get("attribution_en", ""))
        elif c["type"] == "title":
            card = ty.title_card(fmt, sb["title_ar"], sb["title_en"], sb.get("kicker_en", ""))
        else:
            card = ty.end_card(fmt, ch["closing_line_ar"], ch["closing_line_en"], ch["name_en"], ch["name_ar"])
        a = np.asarray(card.image, dtype=np.float32) / 255.0
        alpha = a[..., 3:4]
        rows = np.where(alpha[..., 0].max(axis=1) > 0.002)[0]
        y0, y1 = (int(rows[0]), int(rows[-1]) + 1) if len(rows) else (0, 1)
        cards.append({**c, "y0": y0, "y1": y1, "premul": (a[y0:y1, :, :3] * alpha[y0:y1]).copy(),
                      "alpha": alpha[y0:y1].copy(), "bbox": card.bbox, "safe": card.safe})
    return cards


def compose_video(sb: dict, tl: dict, shots_dir: Path, out: Path) -> None:
    fmt = settings()["formats"][tl["format"]]
    W, H, fps = fmt["width"], fmt["height"], fmt["fps"]
    xf = settings()["timing"]["crossfade_s"]
    cfade = settings()["timing"]["caption_fade_s"]
    total = int(round(tl["duration"] * fps))
    segs = tl["segments"]
    cards = build_cards(sb, tl)
    (out.parent / "caption_layout.json").write_text(json.dumps(
        [{k: c[k] for k in ("type", "start", "end", "bbox", "safe", "segment")} for c in cards], indent=1))
    for s in segs:
        if not (shots_dir / f"{s['id']}.mp4").exists():
            raise StudioError(f"Missing rendered shot for {s['id']}")
    enc = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                            "-s", f"{W}x{H}", "-r", str(fps), "-i", "-", "-c:v", "libx264", "-preset", "slow",
                            "-crf", "17", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)],
                           stdin=subprocess.PIPE)
    readers: dict[int, ShotReader] = {}
    rise = int(14 * min(W, H) / 1080)
    try:
        for f in range(total):
            t = f / fps
            # which shots are visible: current segment, plus the previous one during its crossfade tail
            cur = next(i for i, s in enumerate(segs) if t < s["end"] or i == len(segs) - 1)
            layers = [(cur, 1.0)]
            if cur > 0 and t < segs[cur]["start"] + xf:
                layers = [(cur - 1, 1.0), (cur, ease((t - segs[cur]["start"]) / xf))]
            frame = None
            for idx, wgt in layers:
                if idx not in readers:
                    readers[idx] = ShotReader(shots_dir / f"{segs[idx]['id']}.mp4", W, H)
                local = int(round((t - segs[idx]["start"]) * fps))
                img = readers[idx].frame(local).astype(np.float32)
                frame = img if frame is None else frame * (1 - wgt) + img * wgt
            keep = {i for i, _ in layers}
            for idx in [i for i in readers if i not in keep and i < cur]:
                readers.pop(idx).close()
            frame /= 255.0
            # captions
            for c in cards:
                if c["start"] - 0.01 <= t <= c["end"] + 0.01:
                    k = min(ease((t - c["start"]) / cfade), ease((c["end"] - t) / cfade))
                    if k <= 0:
                        continue
                    dy = int(round((1 - ease((t - c["start"]) / (cfade * 2))) * rise))
                    y0, y1 = c["y0"] + dy, min(H, c["y1"] + dy)
                    h = y1 - y0
                    region = frame[y0:y1]
                    a = c["alpha"][:h] * k
                    region[:] = region * (1 - a) + c["premul"][:h] * k
            # fade from / to black
            if t < 0.8:
                frame *= ease(t / 0.8)
            if t > tl["duration"] - 1.0:
                frame *= ease((tl["duration"] - t) / 1.0)
            enc.stdin.write((np.clip(frame, 0, 1) * 255 + 0.5).astype(np.uint8).tobytes())
            if f % 60 == 0:
                update_state(sb["id"], compose_progress=round(f / total, 3))
    finally:
        for r in readers.values():
            r.close()
        enc.stdin.close()
        enc.wait()
    if enc.returncode != 0:
        raise StudioError("Video encoder failed while compositing")
    update_state(sb["id"], compose_progress=1.0)
    log.info("Composited %d frames -> %s", total, out.name)
