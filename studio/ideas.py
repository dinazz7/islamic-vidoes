"""Video idea generation from a curated catalog of topics with real references.

Every catalog reference is checked against the live sources (exists, authentic grade) before
the dashboard marks it as verified. Ideas never contain sacred text themselves.
"""
from __future__ import annotations

import json
import re

from .core import ROOT, StudioError, save_storyboard, settings
from .sources import _grade_class, _hadith_edition, parse_ayah_ref, verify_quran

CATALOG = ROOT / "research" / "ideas_catalog.json"
CATALOG_STATUS = ROOT / "research" / "verification" / "_catalog_status.json"

CATEGORIES = [
    "Stories of the Prophets", "Stories from the Quran", "Authentic Hadith", "Islamic manners and character",
    "Daily duas", "The meaning of Quranic verses", "Islamic history", "Patience, gratitude and forgiveness",
    "The Five Pillars of Islam", "Islamic knowledge for children", "Reminders about life and the Hereafter",
    "Stories of the Sahabah",
]


def catalog() -> list[dict]:
    ideas = json.loads(CATALOG.read_text(encoding="utf-8"))
    status = json.loads(CATALOG_STATUS.read_text()) if CATALOG_STATUS.exists() else {}
    for i in ideas:
        i["verified"] = status.get(i["id"], {}).get("ok")
        i["verification_notes"] = status.get(i["id"], {}).get("notes", [])
    return ideas


def suggest(topic: str = "", category: str = "", audience: str = "", limit: int = 8) -> list[dict]:
    words = [w for w in re.findall(r"[a-z']+", topic.lower()) if len(w) > 2]
    scored = []
    for idea in catalog():
        if category and idea["category"] != category:
            continue
        if audience and audience.lower().split()[0] not in idea["audience"].lower() and "all ages" not in idea["audience"].lower():
            continue
        hay = " ".join([idea["title_en"], idea["lesson"], idea["category"], " ".join(idea["keywords"])]).lower()
        score = sum(3 if w in idea["keywords"] else 1 for w in words if w in hay) if words else 1
        if score:
            scored.append((score + (1 if idea.get("verified") else 0), idea))
    scored.sort(key=lambda x: -x[0])
    return [i for _, i in scored[:limit]]


def verify_catalog() -> dict:
    """Check every catalog reference exists in the sources and (for hadith) is authentic."""
    status = {}
    for idea in json.loads(CATALOG.read_text(encoding="utf-8")):
        notes, ok = [], True
        for s in idea["sources"]:
            try:
                if s["type"] == "quran":
                    res = verify_quran("x", s["ref"])
                    good = all(r.passed for r in res)
                    notes.append(f"Quran {s['ref']}: {'verified' if good else 'FAILED'}")
                    ok &= good
                else:
                    _, he = _hadith_edition(f"eng-{s['collection']}", int(s["number"]))
                    cls, text = _grade_class(he.get("grades") or [], s["collection"])
                    good = cls in ("sahih", "hasan")
                    notes.append(f"{s['collection']} {s['number']}: {cls} - {he['text'][:110]}...")
                    ok &= good
            except Exception as e:  # noqa: BLE001
                ok = False
                notes.append(f"{s}: {e}")
        status[idea["id"]] = {"ok": ok, "notes": notes}
    CATALOG_STATUS.parent.mkdir(parents=True, exist_ok=True)
    CATALOG_STATUS.write_text(json.dumps(status, ensure_ascii=False, indent=1))
    return status


ENV_ROTATION = ["courtyard", "arches_corridor", "desert_dusk", "desert_night", "mountains_dawn", "ocean_dusk",
                "mosque_skyline_night"]


def storyboard_from_idea(idea_id: str, fmt: str | None = None) -> dict:
    """Create an editable storyboard skeleton. Narration lines are left for the writer; sacred
    text is never written here - quran segments pull it by reference, hadith excerpts must be
    copied verbatim from the source (the editor shows the full source text)."""
    idea = next((i for i in catalog() if i["id"] == idea_id), None)
    if not idea:
        raise StudioError(f"No idea {idea_id}")
    if (ROOT / "scripts" / "storyboards" / f"{idea_id}.json").exists():
        raise StudioError(f"A storyboard named {idea_id} already exists")
    sources, segs = [], [{"id": "s1", "kind": "title", "environment": "geometric_abstract", "camera": "push_in",
                          "hold_s": 3.4, "visual": "Gold star medallion over an emerald geometric wall."}]
    segs.append({"id": "s2", "kind": "narration", "environment": ENV_ROTATION[0], "camera": "push_in",
                 "visual": "", "lines": [{"en": "", "ar": ""}]})
    for n, s in enumerate(idea["sources"], 1):
        sid = f"{'q' if s['type'] == 'quran' else 'h'}{n}"
        if s["type"] == "quran":
            parse_ayah_ref(s["ref"])
            sources.append({"id": sid, "type": "quran", "ref": s["ref"]})
        else:
            sources.append({"id": sid, "type": "hadith", "collection": s["collection"], "number": s["number"],
                            "attribution_en": "", "excerpt_ar": "", "excerpt_en": "", "also_in": []})
        segs.append({"id": f"s{len(segs) + 1}", "kind": s["type"], "source": sid,
                     "environment": ENV_ROTATION[(n * 2) % len(ENV_ROTATION)], "camera": "push_in" if n % 2 else "crane_up",
                     "visual": "", "intro_en": "", "intro_ar": "", "voice_arabic": True, "voice_translation": True})
    segs.append({"id": f"s{len(segs) + 1}", "kind": "closing", "environment": "mosque_skyline_night", "camera": "push_in",
                 "hold_s": 3.0, "visual": "", "lines": [{"en": "", "ar": ""}]})
    sb = {"id": idea_id, "title_en": idea["title_en"], "title_ar": idea["title_ar"], "kicker_en": idea["category"],
          "topic": idea["category"], "audience": idea["audience"], "lesson": idea["lesson"],
          "format": fmt or idea["duration"], "target_duration_s": 75 if (fmt or idea["duration"]) != "youtube" else 240,
          "ambience": settings()["audio"]["default_ambience"],
          "thumbnail": {"environment": ENV_ROTATION[0], "title_en": idea["title_en"], "title_ar": idea["title_ar"]},
          "sources": sources, "segments": segs}
    save_storyboard(sb)
    return sb
