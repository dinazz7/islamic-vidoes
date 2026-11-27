# Islamic Video Studio

An automated production pipeline for respectful, accurate Islamic educational videos:
verified Quran & Hadith → bilingual script → ElevenLabs narration + human Quran recitation →
procedural Blender 3D scenes → Arabic/English captions → audio mix → quality control → export
for YouTube, Shorts/TikTok/Reels and square posts.

## Principles enforced in code

| Rule | Where |
|---|---|
| Quran text is never typed or generated. A storyboard names a reference (`3:134`); Arabic + translation are fetched and must match across **two independent sources** (Tanzil Uthmani via alquran.cloud and Quran.com). The only tolerated difference is optional tajweed annotation marks. | `studio/sources.py` |
| Hadith excerpts must appear **verbatim** in the source (hadith-api, cross-checked with UmmahAPI). Weak / fabricated / ungraded narrations are rejected. | `studio/sources.py` |
| Nothing is voiced, rendered or exported until sources pass **and a person approves them**. Editing a source invalidates the approval. | `studio/verify.py` |
| Quranic verses are **never synthesised**: the verified human recitation (Mishary Alafasy, everyayah.com) is copied bit-for-bit. | `studio/pipeline.py` `step_voice` |
| Prophets, angels and Allah are never depicted; scene descriptions mentioning them are rejected. Environments are architecture, nature, light and geometry only; mosques are generic. | `studio/verify.py`, `blender/scripts/build_shot.py` |
| Export only after every QC check passes (sacred text identical to verified text, caption sync/overlap/safe-area, resolution, fps, frame count, loudness, black/frozen frames, render logs). | `studio/qc.py` |
| No music by default; optional soft ambience ducked under narration. | `studio/pipeline.py` `step_mix` |

## Requirements

* Blender 4.2+ (tested with **4.5.17 LTS**), FFmpeg 6+, Python 3.10+
* Pillow built with **libraqm** (correct Arabic shaping) — `python main.py doctor` checks
* Fonts: Amiri / Amiri Quran (`fonts-hosny-amiri`) and Noto Serif / Noto Sans (`fonts-noto-core`)
* `pip install -r requirements.txt`
* ElevenLabs API key in the environment: `export ELEVENLABS_API_KEY=...` (never in a file)

## Quick start

```bash
python main.py doctor                      # check everything
python main.py ideas "patience"            # suggest ideas (references pre-verified)
python main.py new yusuf-beautiful-patience --format shorts
#   -> edit scripts/storyboards/yusuf-beautiful-patience.json (or use the dashboard):
#      write narration lines (English + Arabic), pick environments/camera moves
python main.py verify yusuf-beautiful-patience
python main.py approve yusuf-beautiful-patience --by "Your Name"
python main.py voices --auto               # or choose voices in the dashboard
python main.py produce yusuf-beautiful-patience --format shorts --preset standard
python main.py dashboard                   # http://127.0.0.1:8765
```

## Pipeline

1. **Ideas** — `research/ideas_catalog.json` (24 topics across all 12 categories). `verify_catalog` checks every reference; ideas that fail show "needs review".
2. **Storyboard** — `scripts/storyboards/<id>.json`: sources (references only) + segments (`title`, `narration`, `hadith`, `quran`, `closing`), each with an environment, camera move and lines `{en, ar}`.
3. **Verification + approval** — `research/verification/<id>.json`.
4. **Voice** — one clip per caption unit; ElevenLabs `/with-timestamps` with `previous_text/next_text` for natural flow; cached by text+voice+settings (never re-billed); usage logged to `logs/elevenlabs_usage.jsonl`. Your own recordings can replace any clip (`pipeline.import_narration`).
5. **Timeline** — exact clip placement, caption windows (no overlap, minimum on-screen time), SRT/VTT (English, Arabic, bilingual).
6. **Render** — one Blender shot per segment (`blender/scripts/build_shot.py`), saved as `.blend` for editing.
7. **Compose** — numpy compositor: crossfades, caption cards (HarfBuzz-shaped Arabic on top, English below), gentle fade/rise, fade from/to black.
8. **Mix** — narration at −16 LUFS, recitation unaltered in timing, ambience ducked, limiter.
9. **Thumbnail**, **QC**, **Export** → `exports/<platform>/` + a package folder with scripts, references, verification + QC reports, subtitles, audio, thumbnail and Blender files.

## Environments (procedural)

`geometric_abstract`, `courtyard`, `arches_corridor`, `desert_dusk`, `desert_night`, `mosque_skyline_night`,
`mountains_dawn`, `ocean_dusk` — camera moves: `push_in`, `pull_out`, `pan_left`, `pan_right`, `orbit`, `crane_up`, `drift`, `still`.

## Render presets

| preset | resolution | render fps | samples | use |
|---|---|---|---|---|
| preview | 25% | 6 | 6 | check timing/layout fast |
| standard | 50% | 10 | 16 | CPU-only machines: motion-compensated interpolation to 30 fps, Lanczos upscale |
| high | 100% | 30 | 64 | GPU machines (set `render.device` to `GPU` in `config/settings.json`) |

## Folder layout

```
config/            settings.json (palette, fonts, formats, safe areas, presets), voices.json
research/          ideas catalog, cached source responses, verification reports
scripts/           storyboards/, english/, arabic/ (plain scripts written on export)
blender/           scripts/build_shot.py, assets/patterns (generated), scenes/<id>/*.blend
audio/             english/, arabic/ (narration clips), recitation/ (cache), ambience/ (drop your own .wav/.mp3 here)
subtitles/  thumbnails/  renders/  exports/{youtube,shorts,reels}
studio/            pipeline modules        dashboard/   Flask UI        main.py   CLI
```
