#!/usr/bin/env python3
"""Pack one day's exported videos into downloads under the per-file send limit (a 428 MiB file was refused, 395 MiB went through).

  python3 scripts/bundle_day.py YYYY-MM-DD [--limit-mb 350]

Whole videos (with their .srt subtitles and metadata) are packed into Islam_Videos_<day>_partN.zip.
A video that is larger than the limit by itself is cut, without re-encoding, into playable pieces
(<name>_piece1of3.mp4 ...) that are each sent as their own zip with the subtitles.
Output: exports/downloads/<day>/
"""
import argparse
import json
import math
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def duration(p: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)],
                         capture_output=True, text=True, check=True).stdout
    return float(out.strip())


def split_video(mp4: Path, limit: int, work: Path) -> list[Path]:
    pieces = math.ceil(mp4.stat().st_size / (limit * 0.92))
    seg = duration(mp4) / pieces
    stem = mp4.stem
    pattern = work / f"{stem}_piece%d.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(mp4), "-c", "copy", "-map", "0",
                    "-f", "segment", "-segment_time", f"{seg:.1f}", "-reset_timestamps", "1",
                    "-segment_start_number", "1", str(pattern)], check=True)
    made = sorted(work.glob(f"{stem}_piece*.mp4"), key=lambda p: int(p.stem.rsplit("piece", 1)[1]))
    out = []
    for p in made:
        n = int(p.stem.rsplit("piece", 1)[1])
        q = p.with_name(f"{stem}_piece{n}of{len(made)}.mp4")
        p.rename(q)
        if q.stat().st_size > limit:
            sys.exit(f"piece {q.name} is still over the limit; lower --limit-mb")
        out.append(q)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("day")
    ap.add_argument("--limit-mb", type=int, default=350)
    ap.add_argument("--surah", type=int, help="pack only this surah (sent as soon as it is exported)")
    a = ap.parse_args()
    src = ROOT / "exports" / "shorts" / "quran" / a.day
    dest = ROOT / "exports" / "downloads" / a.day
    if a.surah:
        dest = dest / f"{a.surah:03d}"
    dest.mkdir(parents=True, exist_ok=True)
    for old in dest.glob("*"):
        if old.is_file():
            old.unlink()
    limit = a.limit_mb * 1024 * 1024
    videos = sorted(src.glob(f"{a.surah:03d}_*.mp4" if a.surah else "*.mp4"))
    if not videos:
        sys.exit(f"no videos in {src}")

    def extras(mp4: Path) -> list[Path]:
        num = mp4.name.split("_")[0]
        return sorted(p for p in src.iterdir() if p.name.startswith(num + "_") and p.suffix != ".mp4")

    bundles, current, size = [], [], 0
    for v in sorted(videos, key=lambda p: p.stat().st_size, reverse=True):
        files = [v] + extras(v)
        s = sum(f.stat().st_size for f in files)
        if s > limit:
            for piece in split_video(v, limit, dest):
                bundles.append([piece] + extras(v))
            continue
        placed = False
        for b in bundles:
            if not any("_piece" in f.name for f in b) and sum(f.stat().st_size for f in b) + s <= limit:
                b += files
                placed = True
                break
        if not placed:
            bundles.append(files)
    report = []
    for i, files in enumerate(bundles, 1):
        z = dest / (f"Islam_Videos_{a.surah:03d}_{videos[0].stem.split('_')[1]}_part{i}.zip" if a.surah
                    else f"Islam_Videos_{a.day}_part{i}.zip")
        with zipfile.ZipFile(z, "w", compression=zipfile.ZIP_STORED) as zf:
            for f in files:
                zf.write(f, f.name)
        report.append({"zip": str(z.relative_to(ROOT)), "mb": round(z.stat().st_size / 1048576),
                       "videos": [f.name for f in files if f.suffix == ".mp4"]})
    for p in dest.glob("*_piece*.mp4"):
        p.unlink()
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
