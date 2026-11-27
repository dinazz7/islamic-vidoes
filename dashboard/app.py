"""Web dashboard for the studio (Flask). Every button calls the same pipeline code as the CLI.

Long steps (narration, rendering) run as background jobs; the page polls /api/job/<video_id>.
"""
from __future__ import annotations

import json
import threading
import time
import traceback

from flask import Flask, abort, jsonify, render_template, request, send_file

from studio.core import (ROOT, StudioError, list_storyboards, load_state, load_storyboard, log, save_storyboard,
                         settings, voices_config, save_voices_config)

JOBS: dict[str, dict] = {}
LOCK = threading.Lock()

ENVIRONMENTS = ["geometric_abstract", "courtyard", "arches_corridor", "desert_dusk", "desert_night",
                "mosque_skyline_night", "mountains_dawn", "ocean_dusk"]
CAMERAS = ["push_in", "pull_out", "pan_left", "pan_right", "orbit", "crane_up", "drift", "still"]


def start_job(video_id: str, name: str, fn):
    with LOCK:
        j = JOBS.get(video_id)
        if j and j["running"]:
            raise StudioError(f"'{j['name']}' is already running for this video")
        job = {"name": name, "running": True, "progress": 0.0, "message": "starting", "error": None,
               "started": time.time(), "log": []}
        JOBS[video_id] = job

    def progress(step, i, n, detail=""):
        job["progress"] = round(i / max(1, n), 4)
        job["message"] = f"{step}: {i}/{n} {detail}"

    def runner():
        try:
            result = fn(progress)
            job["message"] = f"done: {result}" if result else "done"
            job["progress"] = 1.0
        except StudioError as e:
            job["error"] = str(e)
        except Exception as e:  # noqa: BLE001 - surfaced to the user, logged with traceback
            log.error("job %s failed: %s", name, traceback.format_exc())
            job["error"] = f"{type(e).__name__}: {e}"
        finally:
            job["running"] = False
            job["finished"] = time.time()

    threading.Thread(target=runner, daemon=True).start()
    return job


def create_app() -> Flask:
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.config["JSON_AS_ASCII"] = False

    @app.errorhandler(StudioError)
    def studio_error(e):
        return jsonify({"error": str(e)}), 400

    # ------------------------------------------------------------- pages
    @app.get("/")
    def home():
        from studio.ideas import CATEGORIES
        vids = []
        for sb in list_storyboards():
            from studio.verify import load_report
            rep = load_report(sb["id"]) or {}
            st = load_state(sb["id"])
            vids.append({"id": sb["id"], "title_en": sb["title_en"], "title_ar": sb["title_ar"], "format": sb.get("format"),
                         "verified": rep.get("auto_passed"), "approved": rep.get("approved"),
                         "exported": st.get("exported")})
        return render_template("home.html", videos=vids, categories=CATEGORIES, formats=list(settings()["formats"]),
                               channel=settings()["channel"])

    @app.get("/video/<vid>")
    def video(vid):
        sb = load_storyboard(vid)
        return render_template("video.html", sb=sb, sb_json=json.dumps(sb, ensure_ascii=False, indent=2),
                               environments=ENVIRONMENTS, cameras=CAMERAS, formats=list(settings()["formats"]),
                               presets=settings()["render_presets"], channel=settings()["channel"])

    # ------------------------------------------------------------- ideas / storyboards
    @app.post("/api/ideas")
    def ideas():
        from studio.ideas import suggest
        d = request.json or {}
        return jsonify(suggest(d.get("topic", ""), d.get("category", ""), d.get("audience", ""), 10))

    @app.post("/api/ideas/verify")
    def ideas_verify():
        from studio.ideas import verify_catalog
        return jsonify(verify_catalog())

    @app.post("/api/new")
    def new():
        from studio.ideas import storyboard_from_idea
        d = request.json or {}
        sb = storyboard_from_idea(d["idea_id"], d.get("format") or None)
        return jsonify({"id": sb["id"]})

    @app.get("/api/video/<vid>")
    def get_video(vid):
        from studio.verify import load_report
        sb = load_storyboard(vid)
        st = load_state(vid)
        fmt = request.args.get("format", sb.get("format", "shorts"))
        d = ROOT / "renders" / vid / fmt
        vp = ROOT / "renders" / vid / "voice_plan.json"
        qc = d / "qc.json"
        final = d / f"{vid}_{fmt}.mp4"
        thumbs = sorted((ROOT / "thumbnails" / vid).glob(f"*_{fmt}_thumbnail.jpg"))
        previews = sorted((ROOT / "renders" / vid / "previews").glob("*.png"))
        return jsonify({"storyboard": sb, "report": load_report(vid), "state": st, "job": JOBS.get(vid),
                        "voice_plan": json.loads(vp.read_text()) if vp.exists() else None,
                        "qc": json.loads(qc.read_text()) if qc.exists() else None,
                        "final": f"/files/{final.relative_to(ROOT)}" if final.exists() else None,
                        "thumbnail": f"/files/{thumbs[0].relative_to(ROOT)}" if thumbs else None,
                        "previews": {p.stem: f"/files/{p.relative_to(ROOT)}?t={int(p.stat().st_mtime)}" for p in previews},
                        "exported": st.get("exported"), "package": st.get("export_package")})

    @app.post("/api/video/<vid>/storyboard")
    def save_sb(vid):
        sb = request.json
        if not isinstance(sb, dict) or sb.get("id") != vid:
            raise StudioError("Storyboard id must stay the same")
        for k in ("title_en", "title_ar", "sources", "segments"):
            if k not in sb:
                raise StudioError(f"Storyboard is missing '{k}'")
        save_storyboard(sb)
        return jsonify({"ok": True})

    @app.get("/api/video/<vid>/source_text/<sid>")
    def source_text(vid, sid):
        """Full source text of a hadith so the writer can copy an excerpt verbatim."""
        from studio.sources import _hadith_edition
        sb = load_storyboard(vid)
        s = next(x for x in sb["sources"] if x["id"] == sid)
        if s["type"] != "hadith":
            raise StudioError("Only hadith need manual excerpts")
        _, ar = _hadith_edition(f"ara-{s['collection']}", int(s["number"]))
        _, en = _hadith_edition(f"eng-{s['collection']}", int(s["number"]))
        return jsonify({"arabic": ar["text"], "english": en["text"], "grades": en.get("grades")})

    # ------------------------------------------------------------- verification
    @app.post("/api/video/<vid>/verify")
    def verify(vid):
        from studio.verify import run_verification
        return jsonify(run_verification(load_storyboard(vid)))

    @app.post("/api/video/<vid>/approve")
    def approve(vid):
        from studio.verify import approve as do_approve
        return jsonify(do_approve(load_storyboard(vid), (request.json or {}).get("by", "")))

    # ------------------------------------------------------------- voices
    @app.get("/api/voices")
    def voices():
        from studio import tts
        cfg = voices_config()
        out = {"config": cfg, "usage": tts.usage_summary(), "voices": [], "api_error": None, "subscription": None}
        try:
            out["voices"] = tts.list_voices()
            out["subscription"] = tts.subscription()
        except StudioError as e:
            out["api_error"] = str(e)
        return jsonify(out)

    @app.post("/api/voices")
    def save_voices():
        d = request.json or {}
        cfg = voices_config()
        for role in ("english_narration", "arabic_narration"):
            if role in d:
                for k in ("voice_id", "voice_name", "model_id", "speed", "stability", "similarity_boost", "style"):
                    if k in d[role]:
                        cfg[role][k] = d[role][k]
        save_voices_config(cfg)
        return jsonify(cfg)

    @app.post("/api/voices/preview/<role>")
    def preview_voice(role):
        from studio import tts
        p = tts.preview(role, (request.json or {}).get("text"))
        return jsonify({"url": f"/files/{p.relative_to(ROOT)}?t={int(time.time())}"})

    # ------------------------------------------------------------- jobs
    @app.post("/api/video/<vid>/voice")
    def voice(vid):
        from studio.pipeline import step_voice
        sb = load_storyboard(vid)
        start_job(vid, "narration", lambda prog: step_voice(sb, progress=lambda i, n, c: prog("narration", i, n, c)) and
                  "narration ready")
        return jsonify({"ok": True})

    @app.post("/api/video/<vid>/preview/<seg>")
    def preview(vid, seg):
        from studio.pipeline import preview_still
        sb = load_storyboard(vid)
        fmt = (request.json or {}).get("format", sb.get("format", "shorts"))
        start_job(vid, f"preview {seg}", lambda prog: (prog("preview", 0, 1, seg), preview_still(sb, fmt, seg))[1].name)
        return jsonify({"ok": True})

    @app.post("/api/video/<vid>/produce")
    def produce(vid):
        from studio.pipeline import produce as do_produce
        d = request.json or {}
        sb = load_storyboard(vid)
        fmt, preset = d.get("format", sb.get("format", "shorts")), d.get("preset", "standard")
        start_job(vid, f"produce {fmt}/{preset}",
                  lambda prog: str(do_produce(sb, fmt, preset, progress=prog, skip_voice=True,
                                              reuse_shots=bool(d.get("reuse_shots"))).relative_to(ROOT)))
        return jsonify({"ok": True})

    @app.get("/api/job/<vid>")
    def job(vid):
        j = JOBS.get(vid)
        st = load_state(vid)
        return jsonify({"job": j, "state": st})

    # ------------------------------------------------------------- daily Quran recitation series
    @app.get("/quran")
    def quran_page():
        return render_template("quran.html", channel=settings()["channel"], today=time.strftime("%Y-%m-%d"))

    @app.get("/api/quran/<day>")
    def quran_batch(day):
        from studio import quran_series as Q
        st = Q.state()
        out = {"state": {"done": st["done"], "next": Q.next_surahs(10)}, "batch": None, "notes": {}, "exports": [],
               "job": JOBS.get(f"quran-{day}")}
        try:
            b = Q.load_batch(day)
            out["batch"] = b
            for i in b["items"]:
                out["notes"][i["surah"]] = Q.load_surah(day, i["surah"])["warnings"]
        except StudioError:
            pass
        exp = ROOT / settings()["formats"]["shorts"]["export_dir"] / "quran" / day
        if exp.exists():
            out["exports"] = [{"name": p.name, "url": f"/files/{p.relative_to(ROOT)}"} for p in sorted(exp.glob("*.mp4"))]
        prev = ROOT / "renders" / "quran" / "preview"
        out["previews"] = {int(p.parent.name): f"/files/{p.relative_to(ROOT)}?t={int(p.stat().st_mtime)}"
                           for p in prev.glob("*/*.mp4")} if prev.exists() else {}
        return jsonify(out)

    @app.post("/api/quran/<day>/prepare")
    def quran_prepare(day):
        from studio import quran_series as Q
        n = int((request.json or {}).get("count", 10))
        start_job(f"quran-{day}", "verify batch", lambda prog: (prog("verifying", 0, 1, ""), Q.prepare_batch(n, day))[1]["day"])
        return jsonify({"ok": True})

    @app.post("/api/quran/<day>/approve")
    def quran_approve(day):
        from studio import quran_series as Q
        return jsonify(Q.approve_batch(day, (request.json or {}).get("by", "")))

    @app.post("/api/quran/<day>/preview/<int:s>")
    def quran_preview(day, s):
        from studio import quran_series as Q
        start_job(f"quran-{day}", f"preview surah {s}",
                  lambda prog: Q.produce_surah(day, s, "shorts", progress=lambda i, n, d: prog("preview", i, n, d),
                                               preview_seconds=40).name)
        return jsonify({"ok": True})

    @app.post("/api/quran/<day>/produce")
    def quran_produce(day):
        from studio import quran_series as Q
        start_job(f"quran-{day}", "produce batch",
                  lambda prog: f"{sum(r['passed'] for r in Q.produce_batch(day, 'shorts', progress=prog))} videos exported")
        return jsonify({"ok": True})

    # ------------------------------------------------------------- files (project folder only)
    @app.get("/files/<path:rel>")
    def files(rel):
        p = (ROOT / rel).resolve()
        if ROOT not in p.parents or not p.is_file():
            abort(404)
        return send_file(p, conditional=True)

    @app.get("/api/video/<vid>/package")
    def package(vid):
        st = load_state(vid)
        pkg = st.get("export_package")
        if not pkg:
            raise StudioError("Not exported yet")
        root = ROOT / pkg
        return jsonify([{"name": str(p.relative_to(root)), "url": f"/files/{p.relative_to(ROOT)}",
                         "size": p.stat().st_size} for p in sorted(root.rglob("*")) if p.is_file()])

    return app
