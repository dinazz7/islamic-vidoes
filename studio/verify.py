"""Verification report + human approval gate.

A storyboard can only be voiced, rendered or exported when:
  1. every source passes the automatic cross-source checks, and
  2. a person has approved the sources (approval is tied to a hash of the sources, so
     editing a reference afterwards invalidates the approval).
"""
from __future__ import annotations

import hashlib
import json
import re
import time

from .core import ROOT, StudioError, log, save_storyboard
from .sources import verify_storyboard_sources

VERIF_DIR = ROOT / "research" / "verification"

# Phrases that must never appear in narration because they would claim a depiction.
FORBIDDEN_NARRATION = [
    r"\bpicture of (the )?prophet\b", r"\bimage of allah\b", r"\bwhat (the )?prophet looked like\b",
    r"\bhere is (the )?prophet\b", r"\bthis is (the )?prophet\b",
]
AR_HARAKAT = re.compile("[\u064b-\u0652]")
FORBIDDEN_VISUAL_WORDS = ["prophet", "allah", "angel", "sahabi", "companion figure", "messenger"]


def sources_hash(sb: dict) -> str:
    return hashlib.sha256(json.dumps(sb.get("sources", []), sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def content_checks(sb: dict) -> list[dict]:
    issues = []
    src_ids = {s["id"] for s in sb.get("sources", [])}
    for seg in sb.get("segments", []):
        lines = seg.get("lines", [])
        text = " ".join([seg.get("intro_en", "")] + [ln.get("en", "") + " " + ln.get("ar", "") for ln in lines])
        for pat in FORBIDDEN_NARRATION:
            if re.search(pat, text, re.I):
                issues.append({"segment": seg["id"], "problem": f"narration matches forbidden pattern {pat}"})
        visual = " ".join(str(seg.get(k, "")) for k in ("visual", "environment")).lower()
        for w in FORBIDDEN_VISUAL_WORDS:
            if re.search(rf"\b{w}\b", visual):
                issues.append({"segment": seg["id"], "problem": f"visual description mentions '{w}' - sacred figures are never depicted"})
        if seg["kind"] in ("quran", "hadith") and seg.get("source") not in src_ids:
            issues.append({"segment": seg["id"], "problem": f"refers to unknown source {seg.get('source')}"})
        if seg["kind"] in ("narration", "closing") and not any(ln.get("en", "").strip() for ln in lines):
            issues.append({"segment": seg["id"], "problem": "narration segment has no English lines"})
        for ln in lines:
            if seg["kind"] in ("narration", "closing") and not ln.get("ar", "").strip():
                issues.append({"segment": seg["id"], "problem": f"line has no Arabic translation: {ln.get('en', '')[:40]}"})
            # Quranic / hadith text must never be typed into narration lines by hand: those lines are
            # explanatory translations and are written without full tashkeel.
            if len(AR_HARAKAT.findall(ln.get("ar", ""))) > 6:
                issues.append({"segment": seg["id"],
                               "problem": "fully-vowelled Arabic in a narration line - sacred text must come from a source segment"})
    return issues


def run_verification(sb: dict) -> dict:
    log.info("Verifying sources for %s", sb["id"])
    results = verify_storyboard_sources(sb)
    issues = content_checks(sb)
    report = {
        "video_id": sb["id"],
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "sources_hash": sources_hash(sb),
        "sources": [r.to_dict() for r in results],
        "content_issues": issues,
        "auto_passed": all(r.passed for r in results) and not issues and bool(results),
        "approved": False,
        "approved_by": None,
        "approved_at": None,
    }
    old = load_report(sb["id"])
    if old and old.get("approved") and old.get("sources_hash") == report["sources_hash"] and report["auto_passed"]:
        report.update(approved=True, approved_by=old["approved_by"], approved_at=old["approved_at"])
    save_report(report)
    log.info("Verification %s: auto_passed=%s", sb["id"], report["auto_passed"])
    return report


def load_report(video_id: str) -> dict | None:
    p = VERIF_DIR / f"{video_id}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def save_report(report: dict) -> None:
    VERIF_DIR.mkdir(parents=True, exist_ok=True)
    (VERIF_DIR / f"{report['video_id']}.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


def approve(sb: dict, approver: str) -> dict:
    report = load_report(sb["id"])
    if not report or report["sources_hash"] != sources_hash(sb):
        report = run_verification(sb)
    if not report["auto_passed"]:
        raise StudioError("Cannot approve: automatic verification has failures. Fix the sources first.")
    if not approver.strip():
        raise StudioError("Approval needs the reviewer's name.")
    report.update(approved=True, approved_by=approver.strip(), approved_at=time.strftime("%Y-%m-%d %H:%M:%S"))
    save_report(report)
    return report


def require_approved(sb: dict) -> dict:
    """Return the verified-source map {id: source dict}; raise if not verified + approved."""
    report = load_report(sb["id"])
    if not report:
        raise StudioError("Sources have not been verified yet. Run verification first.")
    if report["sources_hash"] != sources_hash(sb):
        raise StudioError("Sources changed since verification. Verify and approve again.")
    if not report["auto_passed"]:
        raise StudioError("Source verification failed. This video cannot be produced until it passes.")
    if not report["approved"]:
        raise StudioError("Sources passed automatic checks but have not been approved by a reviewer yet.")
    return {s["id"]: s for s in report["sources"]}


def write_scripts(sb: dict) -> None:
    """Save the plain Arabic + English scripts and the source reference list (export deliverables)."""
    report = load_report(sb["id"]) or {}
    srcs = {s["id"]: s for s in report.get("sources", [])}
    en, ar, refs = [f"# {sb['title_en']}", ""], [f"# {sb['title_ar']}", ""], []
    for seg in sb["segments"]:
        if seg["kind"] in ("quran", "hadith"):
            if seg.get("intro_en"):
                en.append(seg["intro_en"])
            ids = [k for k in srcs if k == seg["source"] or k.startswith(seg["source"] + "_")]
            for k in ids:
                s = srcs[k]
                ar.append(f"{s['arabic']}  [{s['reference']}]")
                en.append(f"\"{s['english']}\"  [{s['reference']}; {s.get('translation_name') or 'translation from source'}]")
        else:
            if seg["kind"] == "title":
                en.append(f"[Title] {sb['title_en']}")
                ar.append(f"[العنوان] {sb['title_ar']}")
            for ln in seg.get("lines", []):
                en.append(ln["en"])
                if ln.get("ar"):
                    ar.append(ln["ar"])
        en.append("")
        ar.append("")
    for s in srcs.values():
        refs.append(f"- {s['reference']} | grade: {s['grade']} | translation: {s.get('translation_name') or 'source translation'}"
                    + (f" | also in: {', '.join(s['also_in'])}" if s.get("also_in") else "")
                    + "\n  provenance: " + ", ".join(s["provenance"]))
    (ROOT / "scripts" / "english" / f"{sb['id']}.md").write_text("\n".join(en), encoding="utf-8")
    (ROOT / "scripts" / "arabic" / f"{sb['id']}.md").write_text("\n".join(ar), encoding="utf-8")
    (ROOT / "research" / "sources" / f"{sb['id']}_references.md").write_text(
        f"# Sources for {sb['title_en']}\n\n" + "\n".join(refs) + "\n", encoding="utf-8")
    save_storyboard(sb)
