#!/usr/bin/env python3
"""Islamic Video Studio - command line.

  python main.py doctor                         check Blender, FFmpeg, fonts, APIs
  python main.py ideas "patience"               suggest video ideas (verified references)
  python main.py new <idea_id> [--format shorts]
  python main.py verify <video_id>              cross-check every source
  python main.py approve <video_id> --by "Name" record human approval of the sources
  python main.py voices [--auto]                list ElevenLabs voices / auto-pick
  python main.py voice <video_id>               generate narration (ElevenLabs + recitation)
  python main.py preview <video_id> <segment>   quick still of one scene
  python main.py produce <video_id> --format shorts --preset standard
  python main.py qc <video_id> --format shorts
  python main.py quran prepare|status|approve --by NAME|preview --surahs 36|produce   daily recitation series
  python main.py dashboard [--port 8765]        web dashboard
"""
from __future__ import annotations

import argparse
import os
import sys
import time

from studio.core import StudioError, load_storyboard, run, settings, which


def cmd_doctor(_):
    ok = True

    def line(name, good, detail):
        nonlocal ok
        ok &= bool(good) or name.startswith("(optional)")
        print(f"  [{'OK' if good else '!!'}] {name:28} {detail}")

    print("Environment check")
    b = which(settings()["render"]["blender_binary"])
    line("Blender", b, run([b, "--version"]).stdout.splitlines()[0] if b else "not found - install Blender 4.2+")
    f = which("ffmpeg")
    line("FFmpeg", f, run(["ffmpeg", "-version"]).stdout.split("\n")[0][:60] if f else "not found")
    line("ffprobe", which("ffprobe"), "")
    from PIL import features
    line("Pillow RAQM (Arabic shaping)", features.check("raqm"), str(features.version("raqm")))
    for k, p in settings()["fonts"].items():
        line(f"font {k}", os.path.exists(p), p)
    for mod in ("flask", "requests", "numpy"):
        try:
            __import__(mod)
            line(f"python: {mod}", True, "")
        except ImportError:
            line(f"python: {mod}", False, "pip install -r requirements.txt")
    key = os.environ.get("ELEVENLABS_API_KEY")
    line("ELEVENLABS_API_KEY", key, "set" if key else "missing (narration generation disabled)")
    if key:
        try:
            from studio import tts
            sub = tts.subscription()
            line("ElevenLabs API", True, f"tier={sub['tier']} used {sub['character_count']}/{sub['character_limit']} chars")
        except StudioError as e:
            line("ElevenLabs API", False, str(e)[:120])
    from studio.core import voices_config
    vc = voices_config()
    for role in ("english_narration", "arabic_narration"):
        line(f"voice {role}", vc[role].get("voice_id"), vc[role].get("voice_name") or "not chosen")
    import requests
    for name, url in [("alquran.cloud", "https://api.alquran.cloud/v1/ayah/1:1"),
                      ("quran.com", "https://api.quran.com/api/v4/chapters/1"),
                      ("hadith-api", "https://cdn.jsdelivr.net/gh/fawazahmed0/hadith-api@1/info.min.json"),
                      ("ummahapi", "https://ummahapi.com/api/hadith/bukhari/1"),
                      ("everyayah recitation", "https://everyayah.com/data/Alafasy_128kbps/001001.mp3")]:
        try:
            r = requests.get(url, timeout=15)
            line(f"source: {name}", r.ok, str(r.status_code))
        except requests.RequestException as e:
            line(f"source: {name}", False, str(e)[:80])
    print("\nAll good." if ok else "\nSome checks failed (see !! above).")
    return 0 if ok else 1


def cmd_ideas(a):
    from studio.ideas import suggest
    for i in suggest(a.topic or "", a.category or "", a.audience or "", a.limit):
        badge = "verified" if i.get("verified") else ("NEEDS REVIEW" if i.get("verified") is False else "unchecked")
        refs = ", ".join(s.get("ref") or f"{s['collection']} {s['number']}" for s in i["sources"])
        print(f"- {i['id']:24} {i['title_en']}  [{i['category']}] ({i['audience']}, {i['duration']})\n"
              f"    lesson: {i['lesson']}\n    sources: {refs}  [{badge}]")


def cmd_new(a):
    from studio.ideas import storyboard_from_idea
    sb = storyboard_from_idea(a.idea_id, a.format)
    print(f"Created scripts/storyboards/{sb['id']}.json - write the narration lines and hadith excerpts, then verify.")


def cmd_verify(a):
    from studio.verify import run_verification
    r = run_verification(load_storyboard(a.video_id))
    for s in r["sources"]:
        print(f"{'PASS' if s['passed'] else 'FAIL'}  {s['reference']}  ({s['grade']})")
        for c in s["checks"]:
            print(f"      {'ok ' if c['passed'] else 'XX '} {c['name']}: {c['detail'][:150]}")
    for i in r["content_issues"]:
        print(f"ISSUE {i['segment']}: {i['problem']}")
    print("Automatic verification:", "PASSED" if r["auto_passed"] else "FAILED", "| approved:", r["approved"])
    return 0 if r["auto_passed"] else 1


def cmd_approve(a):
    from studio.verify import approve
    r = approve(load_storyboard(a.video_id), a.by)
    print(f"Approved by {r['approved_by']} at {r['approved_at']}")


def cmd_voices(a):
    from studio import tts
    if a.auto:
        cfg = tts.auto_select_voices()
        for role in ("english_narration", "arabic_narration"):
            print(role, "->", cfg[role]["voice_name"], cfg[role]["voice_id"])
        return
    for v in tts.list_voices():
        print(f"{v['voice_id']}  {v['name']:40} {v['labels']}")


def cmd_voice(a):
    from studio.pipeline import step_voice
    segs = step_voice(load_storyboard(a.video_id), progress=lambda i, n, c: print(f"  {i}/{n} {c}"))
    print(f"{sum(len(s['clips']) for s in segs)} clips ready")


def cmd_preview(a):
    from studio.pipeline import preview_still
    print(preview_still(load_storyboard(a.video_id), a.format, a.segment))


def cmd_produce(a):
    from studio.pipeline import produce
    out = produce(load_storyboard(a.video_id), a.format, a.preset,
                  progress=lambda step, i, n, c: print(f"  {step} {i}/{n} {c}", flush=True),
                  skip_voice=a.skip_voice, reuse_shots=a.reuse_shots)
    print("Exported:", out)


def cmd_qc(a):
    from studio.qc import step_qc
    r = step_qc(load_storyboard(a.video_id), a.format)
    for c in r["checks"]:
        print(f"{'PASS' if c['passed'] else 'FAIL'}  {c['name']:34} {c['detail']}")
    return 0 if r["passed"] else 1


def cmd_quran(a):
    from studio import quran_series as Q
    day = a.day or time.strftime("%Y-%m-%d")
    if a.action == "prepare":
        b = Q.prepare_batch(a.count, day, [int(x) for x in a.surahs.split(",")] if a.surahs else None)
        _print_batch(b)
    elif a.action == "status":
        st = Q.state()
        print(f"done: {len(st['done'])}/114 surahs  next: {Q.next_surahs(10)}")
        for s, info in sorted(st.get("needs_review", {}).items(), key=lambda kv: int(kv[0])):
            print(f"  held for review: surah {s}  {info['errors'][:2]}")
        for d, info in sorted(st["batches"].items()):
            print(f"  {d}: {info['status']}  {info['surahs']}")
        try:
            _print_batch(Q.load_batch(day))
        except StudioError:
            pass
    elif a.action == "approve":
        if not a.by:
            raise StudioError("--by NAME is required")
        b = Q.approve_batch(day, a.by)
        print(f"Batch {day} approved by {b['approved_by']}")
    elif a.action == "preview":
        s = int(a.surahs.split(",")[0])
        print(Q.produce_surah(day, s, a.format, preview_seconds=a.seconds))
    elif a.action == "produce":
        res = Q.produce_batch(day, a.format, progress=lambda st, i, n, d: print(f"  {st} {d} {100 * i // max(1, n)}%", flush=True))
        for r in res:
            print(f"{r['surah']:3}  {'EXPORTED ' + r['file'] if r['passed'] else 'FAILED ' + str(r['failed'])}")
    elif a.action == "loops":
        from studio.loops import render_loops
        for p in render_loops(a.format):
            print(p)


def _print_batch(b):
    print(f"Batch {b['day']}  approved: {b['approved']} {b.get('approved_by') or ''}")
    for i in b["items"]:
        print(f"  {i['surah']:3} {i['name_en']:15} {i['ayahs']:3} ayahs {i['minutes']:5.1f} min  "
              f"{'verified' if i['passed'] else 'FAILED ' + str(i['errors'][:2])}"
              + (f"  ({i['warnings']} translation-edition notes)" if i["warnings"] else ""))


def cmd_dashboard(a):
    from dashboard.app import create_app
    create_app().run(host=a.host, port=a.port, debug=False, threaded=True)


def main(argv=None):
    p = argparse.ArgumentParser(description="Islamic Video Studio")
    sp = p.add_subparsers(dest="cmd", required=True)
    sp.add_parser("doctor").set_defaults(fn=cmd_doctor)
    s = sp.add_parser("ideas"); s.add_argument("topic", nargs="?"); s.add_argument("--category"); s.add_argument("--audience")
    s.add_argument("--limit", type=int, default=8); s.set_defaults(fn=cmd_ideas)
    s = sp.add_parser("new"); s.add_argument("idea_id"); s.add_argument("--format", choices=list(settings()["formats"]))
    s.set_defaults(fn=cmd_new)
    s = sp.add_parser("verify"); s.add_argument("video_id"); s.set_defaults(fn=cmd_verify)
    s = sp.add_parser("approve"); s.add_argument("video_id"); s.add_argument("--by", required=True); s.set_defaults(fn=cmd_approve)
    s = sp.add_parser("voices"); s.add_argument("--auto", action="store_true"); s.set_defaults(fn=cmd_voices)
    s = sp.add_parser("voice"); s.add_argument("video_id"); s.set_defaults(fn=cmd_voice)
    s = sp.add_parser("preview"); s.add_argument("video_id"); s.add_argument("segment")
    s.add_argument("--format", default="shorts"); s.set_defaults(fn=cmd_preview)
    s = sp.add_parser("produce"); s.add_argument("video_id"); s.add_argument("--format", default="shorts")
    s.add_argument("--preset", default=None, choices=list(settings()["render_presets"]))
    s.add_argument("--skip-voice", action="store_true", help="reuse the existing voice plan")
    s.add_argument("--reuse-shots", action="store_true",
                   help="reuse rendered scenes (trim / slightly slow them) instead of re-rendering after narration changes")
    s.set_defaults(fn=cmd_produce)
    s = sp.add_parser("qc"); s.add_argument("video_id"); s.add_argument("--format", default="shorts"); s.set_defaults(fn=cmd_qc)
    s = sp.add_parser("quran", help="daily Quran recitation series")
    s.add_argument("action", choices=["prepare", "status", "approve", "preview", "produce", "loops"])
    s.add_argument("--day"); s.add_argument("--by"); s.add_argument("--count", type=int, default=10)
    s.add_argument("--surahs", help="comma list, e.g. 1,36,67 (prepare) or one surah (preview)")
    s.add_argument("--format", default="shorts"); s.add_argument("--seconds", type=float, default=30)
    s.set_defaults(fn=cmd_quran)
    s = sp.add_parser("dashboard"); s.add_argument("--port", type=int, default=8765); s.add_argument("--host", default="127.0.0.1")
    s.set_defaults(fn=cmd_dashboard)
    a = p.parse_args(argv)
    try:
        return a.fn(a) or 0
    except StudioError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
