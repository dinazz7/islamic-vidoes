# Daily Quran series - runbook

Every day: the next 10 surahs of `config/quran_series.json` (skipping those already in
`research/verification/quran_series_state.json` -> `done`) become 10 vertical videos:
Mishary Rashid Alafasy recitation (Quran.com recitation 7), Uthmani Arabic on screen,
Saheeh International English beneath it as subtitles. No English voice.

Background scenery comes from the six pre-rendered loops in `blender/loops/shorts/`
(committed), so Blender is NOT needed for this series.

## Steps (run from the repository root)

1. Check the toolchain: `python3 -c "from PIL import features; assert features.check('raqm')"`,
   `ffmpeg -version`, and the Amiri font at `/usr/share/fonts/opentype/fonts-hosny-amiri/AmiriQuran.ttf`
   (`apt-get install -y fonts-hosny-amiri` if missing). `pip install -r requirements.txt`.
2. Prepare and verify (two-source text check, translation check, recitation timings, audio download):
   `python3 main.py quran prepare --day YYYY-MM-DD`
   A surah whose Arabic differs between Tanzil and Quran.com is never produced: it is set aside under
   `needs_review` in the state file (see `python3 main.py quran status`) and the next surah takes its
   place. Translation-edition notes are warnings only. Report held surahs to the owner.
3. Ask the channel owner to approve the batch. Only a person may approve, in their own words,
   giving their name. Never approve on their behalf. Then:
   `python3 main.py quran approve --day YYYY-MM-DD --by "NAME"`
4. Produce. Production runs at roughly real time (a 2-hour surah such as Al-Baqarah takes about 2 hours),
   and a single surah cannot resume half-way, so start it detached so no tool time limit stops it:
   `mkdir -p logs; setsid nohup ./run_day.sh YYYY-MM-DD > logs/run_day.log 2>&1 &`
   Watch `logs/run_day.log` and `exports/shorts/quran/YYYY-MM-DD/`. If it stops before every surah is
   exported, start it again the same way - finished surahs are skipped.
5. Every exported video has passed QC. Pack the day for download and send the zips to the owner:
   `python3 scripts/bundle_day.py YYYY-MM-DD` writes `exports/downloads/YYYY-MM-DD/*.zip`, each under
   350 MB (a 428 MiB file was refused by the send limit). A video too large on its own is cut, without re-encoding,
   into playable pieces (`..._piece1of3.mp4`); tell the owner when that happens.
   Simpler: `python3 scripts/library.py` puts every exported surah in `exports/downloads/library/` as
   plain .mp4 files (hard links, or lossless pieces for videos over 350 MB) and prints the paths to send.
   **Never delete a file after sending it**: the app fetches a sent file from this workspace when the
   owner opens it, so a deleted file leaves a broken card (on 2026-11-30 only 10 of 112 videos still opened).
   Never upload or publish anywhere.
6. Commit the updated state (`research/verification/`) and push, so the next day continues
   where this one stopped.
