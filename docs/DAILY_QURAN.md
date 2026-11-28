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
   Any surah marked FAILED must not be produced. Translation-edition notes are warnings only.
3. Ask the channel owner to approve the batch. Only a person may approve, in their own words,
   giving their name. Never approve on their behalf. Then:
   `python3 main.py quran approve --day YYYY-MM-DD --by "NAME"`
4. Produce (resumable; re-run if a time limit stops it - finished surahs are skipped):
   `./run_day.sh YYYY-MM-DD` (log in `logs/run_day.log`)
5. Every exported video has passed QC. Send each mp4 from `exports/shorts/quran/YYYY-MM-DD/`
   to the owner. Never upload or publish anywhere.
6. Commit the updated state (`research/verification/`) and push, so the next day continues
   where this one stopped.
