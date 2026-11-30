#!/usr/bin/env python3
"""Build exports/downloads/library/: every exported surah video as a plain, playable .mp4 to send.

  python3 scripts/library.py [--limit-mb 350]

A video at or under the limit is hard-linked (no extra disk space). A larger one is cut, without
re-encoding, into playable pieces (<name>_piece1of3.mp4 ...). The files must stay on disk: the
app fetches a sent file from this workspace when it is opened, so deleting it breaks its card.
Prints one line per surah: NNN <tab> file [file ...]
"""
import argparse
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bundle_day import split_video  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit-mb", type=int, default=350)
    a = ap.parse_args()
    limit = a.limit_mb * 1_000_000
    dest = ROOT / "exports" / "downloads" / "library"
    dest.mkdir(parents=True, exist_ok=True)
    for mp4 in sorted((ROOT / "exports" / "shorts" / "quran").glob("*/*_shorts.mp4"), key=lambda p: p.name):
        have = sorted(dest.glob(f"{mp4.stem}*.mp4"))
        if not have:
            if mp4.stat().st_size <= limit:
                os.link(mp4, dest / mp4.name)
            else:
                with tempfile.TemporaryDirectory(dir=dest) as work:
                    for p in split_video(mp4, limit, Path(work)):
                        p.rename(dest / p.name)
            have = sorted(dest.glob(f"{mp4.stem}*.mp4"))
        print(mp4.name[:3], "\t", " ".join(str(p) for p in have), flush=True)


if __name__ == "__main__":
    main()
