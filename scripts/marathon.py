#!/usr/bin/env python3
"""Make batch after batch until the series is finished (owner pre-approved every batch).

  python3 scripts/marathon.py --by "NAME (note)" [--prefix 2026-11-29]

For each batch: prepare + verify (surahs whose Arabic differs between the two sources are held for
review and never made), record the owner's approval, produce + QC + export, pack downloads, remove
intermediate render files. Progress lines go to stdout ("BATCH_READY <day>" when its zips exist).
"""
import argparse
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from studio import quran_series as Q  # noqa: E402
from studio.core import StudioError  # noqa: E402


def say(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--by", required=True)
    ap.add_argument("--prefix", default=time.strftime("%Y-%m-%d"))
    a = ap.parse_args()
    n = 1
    while True:
        day = f"{a.prefix}-b{n:02d}"
        st = Q.state()
        if day in st["batches"] and st["batches"][day].get("status") == "produced":
            n += 1
            continue
        if day not in st["batches"]:
            if not Q.next_surahs(1):
                say("SERIES_FINISHED")
                return
            b = Q.prepare_batch(10, day)
            if not b["surahs"]:
                say("NOTHING_VERIFIED", day)
                return
        b = Q.load_batch(day)
        say("BATCH_PREPARED", day, b["surahs"])
        if not b["approved"]:
            Q.approve_batch(day, a.by)
        res = Q.produce_batch(day, "shorts")
        for r in res:
            say("SURAH", r["surah"], "EXPORTED" if r["passed"] else f"FAILED {r['failed']}")
            d = ROOT / "renders" / "quran" / "shorts" / f"{r['surah']:03d}"
            if r["passed"] and d.exists():          # exported copy is kept; drop the big intermediates
                for p in d.glob("*.mp4"):
                    p.unlink()
        subprocess.run([sys.executable, str(ROOT / "scripts" / "bundle_day.py"), day], check=True,
                       stdout=subprocess.DEVNULL)
        say("BATCH_READY", day)
        n += 1


if __name__ == "__main__":
    try:
        main()
    except StudioError as e:
        say("ERROR", e)
        sys.exit(2)
