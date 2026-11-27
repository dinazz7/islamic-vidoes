"""Seamless background loops for long-form videos (e.g. full-surah recitations).

Rendered once with Blender, then reused by every video, so a recitation video only needs
compositing (minutes) instead of a full 3D render (hours).
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from .core import ROOT, log, run, settings
from .pipeline import _blender_job

LOOP_DIR = ROOT / "blender" / "loops"
# calm, sky-heavy scenes keep large Arabic text readable
LOOP_LIBRARY = [
    ("desert_night", "push_in"), ("mosque_skyline_night", "push_in"), ("ocean_dusk", "drift"),
    ("mountains_dawn", "pan_right"), ("desert_dusk", "drift"), ("geometric_abstract", "push_in"),
]


def loop_path(env: str, fmt: str) -> Path:
    return LOOP_DIR / fmt / f"{env}.mp4"


def render_loops(fmt: str = "shorts", seconds: float = 24.0, preset: str = "standard", only=None) -> list[Path]:
    f = settings()["formats"][fmt]
    pr = settings()["render_presets"][preset]
    out = []
    for i, (env, move) in enumerate(LOOP_LIBRARY):
        if only and env not in only:
            continue
        mp4 = loop_path(env, fmt)
        if mp4.exists():
            out.append(mp4)
            continue
        w = int(round(f["width"] * pr["scale"] / 2) * 2)
        h = int(round(f["height"] * pr["scale"] / 2) * 2)
        spec = {"segment": f"loop_{env}", "environment": env, "camera_move": move, "loop": True,
                "duration_s": seconds, "render_fps": pr["render_fps"], "width": w, "height": h,
                "samples": pr["samples"], "max_bounces": pr["max_bounces"], "seed": 21 + i,
                "device": settings()["render"]["device"], "threads": settings()["render"]["threads"],
                "assets_dir": str(ROOT / "blender" / "assets")}
        work = LOOP_DIR / fmt / f"{env}_frames"
        work.mkdir(parents=True, exist_ok=True)
        log.info("Rendering loop %s (%s)", env, fmt)
        _blender_job(spec, work, None)
        frames = sorted(work.glob("frame_*.png"))
        # drop the last frame (identical to the first) so the loop repeats without a stutter
        frames[-1].unlink()
        vf = (f"minterpolate=fps={f['fps']}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1,"
              f"scale={f['width']}:{f['height']}:flags=lanczos")
        run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", spec["render_fps"], "-i", work / "frame_%04d.png",
             "-vf", vf, "-c:v", "libx264", "-preset", "medium", "-crf", "15", "-pix_fmt", "yuv420p", mp4])
        (mp4.with_suffix(".json")).write_text(json.dumps(spec, indent=1))
        shutil.rmtree(work)
        out.append(mp4)
    return out


if __name__ == "__main__":
    import sys
    for p in render_loops(sys.argv[1] if len(sys.argv) > 1 else "shorts"):
        print(p)
