"""Daily Quran recitation series: one full surah per video, recited by Mishary Rashid Alafasy,
Arabic verse on screen with the Saheeh International translation underneath (no English voice).

Flow per day:  prepare (pick next 10 surahs, verify every ayah)  ->  approve (one human approval
for the batch)  ->  produce (compose over pre-rendered background loops, QC, export).

Accuracy rules (same as the rest of the studio):
  * Arabic of every ayah must match between Tanzil Uthmani (alquran.cloud) and Quran.com.
    Only optional tajweed annotation marks may differ. Any other difference blocks the surah.
  * Translation wording is compared between the two published editions of Saheeh International;
    differences are shown to the reviewer as warnings and must be acknowledged by approving.
  * The recitation is the unaltered Quran.com (QDC) recording of Alafasy; verse/word timestamps
    come from the same source and must cover every ayah in order.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from .core import ROOT, StudioError, download, ffprobe_duration, ffprobe_streams, http_json, log, run, settings
from .sources import BISMILLAH_PREFIX, TAJWEED_ANNOTATIONS, norm_ar, norm_en, similarity
from . import typography as ty

SERIES_FILE = ROOT / "config" / "quran_series.json"
STATE_FILE = ROOT / "research" / "verification" / "quran_series_state.json"
BATCH_DIR = ROOT / "research" / "verification" / "quran_batches"
OUT_DIR = ROOT / "renders" / "quran"
RECITER = {"name": "Mishary Rashid Alafasy", "quran_com_id": 7}
PAUSE_ONLY = re.compile(r"^[\u06d6-\u06ed\u0615-\u061a\s]+$")
AR_DIGITS = "٠١٢٣٤٥٦٧٨٩"


def ar_num(n: int) -> str:
    return "".join(AR_DIGITS[int(c)] for c in str(n))


# ------------------------------------------------------------------ series bookkeeping

def series_order() -> list[int]:
    return json.loads(SERIES_FILE.read_text())["order"]


def state() -> dict:
    return json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {"done": [], "batches": {}}


def save_state(st: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(st, indent=1))


def next_surahs(n: int = 10) -> list[int]:
    st = state()
    # surahs waiting in a prepared batch are taken; once a batch has been produced, any that did not pass
    # (not in "done") go back into the pool and come up again the next day
    planned = {s for b in st["batches"].values() if b.get("status") == "prepared" for s in b["surahs"]}
    held = {int(k) for k in st.get("needs_review", {})}
    return [s for s in series_order() if s not in st["done"] and s not in planned and s not in held][:n]


def _starts_with_basmala(text: str) -> bool:
    """Tanzil prefixes ayah 1 with the basmala, sometimes with an idgham shadda on its first letter (e.g. 97:1).
    Shadda is ignored only to *recognise* those four words; the ayah itself is still compared in full."""
    head = " ".join(text.split()[:4])
    return norm_ar(head).replace("\u0651", "") == norm_ar(BISMILLAH_PREFIX).replace("\u0651", "")


# ------------------------------------------------------------------ fetching + verification

_MARK = re.compile("[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed]+")


def _sorted_marks(t: str) -> str:
    """Same marks on the same letter, in any stored order, compare equal."""
    return _MARK.sub(lambda m: "".join(sorted(m.group())), t)


def _same_quran_text(ar1: str, ar2: str, strip) -> tuple[bool, bool]:
    """(same, show_quran_com_text). Only encoding/ordering/word-joining differences are accepted;
    any difference in letters or marks is not."""
    a, b = norm_ar(ar1), norm_ar(ar2)
    if a == b:
        return True, False
    a, b = norm_ar(ar1.translate(strip)), norm_ar(ar2.translate(strip))   # tajweed annotation marks
    if a == b or _sorted_marks(a) == _sorted_marks(b):
        return True, False
    if _sorted_marks(a).replace(" ", "") == _sorted_marks(b).replace(" ", ""):
        return True, True
    return False, False


def fetch_surah(s: int) -> dict:
    """Verified text, translation, recitation audio and timings for one surah."""
    a = http_json(f"https://api.alquran.cloud/v1/surah/{s}/editions/quran-uthmani,en.sahih")["data"]
    ar_ed = next(e for e in a if e["edition"]["identifier"] == "quran-uthmani")
    en_ed = next(e for e in a if e["edition"]["identifier"] == "en.sahih")
    q_ar = http_json(f"https://api.quran.com/api/v4/quran/verses/uthmani?chapter_number={s}")["verses"]
    q_en = http_json(f"https://api.quran.com/api/v4/quran/translations/20?chapter_number={s}")["translations"]
    rec = http_json(f"https://api.quran.com/api/v4/chapter_recitations/{RECITER['quran_com_id']}/{s}?segments=true")["audio_file"]
    words = []
    page = 1
    while True:
        d = http_json(f"https://api.quran.com/api/v4/verses/by_chapter/{s}?words=true&word_fields=text_uthmani"
                      f"&per_page=50&page={page}")
        words += [[w["text_uthmani"] for w in v["words"] if w["char_type_name"] == "word"] for v in d["verses"]]
        if not d["pagination"].get("next_page"):
            break
        page += 1
    n = ar_ed["numberOfAyahs"]
    strip = str.maketrans("", "", TAJWEED_ANNOTATIONS)
    ayahs, errors, warnings = [], [], []
    if not (len(q_ar) == len(q_en) == len(en_ed["ayahs"]) == n == len(words)):
        errors.append(f"ayah counts differ between sources ({n}, {len(q_ar)}, {len(q_en)}, {len(words)})")
    ts = {t["verse_key"]: t for t in rec["timestamps"]}
    for i in range(min(n, len(q_ar), len(q_en), len(words))):
        num = i + 1
        ar1 = ar_ed["ayahs"][i]["text"].replace("\ufeff", "")
        if num == 1 and s not in (1, 9) and _starts_with_basmala(ar1):
            ar1 = " ".join(ar1.split()[4:])       # the basmala is shown on its own card, not as part of ayah 1
        ar2 = q_ar[i]["text_uthmani"].strip()
        same, use_qcom = _same_quran_text(ar1, ar2, strip)
        if not same:
            errors.append(f"{s}:{num} Arabic differs between Tanzil and Quran.com")
        elif use_qcom:
            # identical letters and marks; only the joining of two words differs (e.g. بَعْدَمَا / بَعْدَ مَا).
            # Quran.com's spacing matches its word-by-word recitation timings, so it is shown.
            warnings.append({"ayah": num, "similarity": 1.0, "displayed": ar2, "other_edition": ar1,
                             "note": "word joining differs between the Arabic sources; Quran.com spacing shown"})
            ar1 = ar2
        en1 = en_ed["ayahs"][i]["text"].strip()
        en2 = re.sub(r"<sup[^>]*>.*?</sup>", "", q_en[i]["text"]).strip()
        sim = similarity(re.sub(r"[^\w\s]", "", norm_en(en1)), re.sub(r"[^\w\s]", "", norm_en(en2)))
        if sim < 0.95:
            warnings.append({"ayah": num, "similarity": round(sim, 3), "displayed": en1, "other_edition": en2})
        t = ts.get(f"{s}:{num}")
        if not t:
            errors.append(f"{s}:{num} has no recitation timestamp")
        ayahs.append({"n": num, "arabic": ar1.strip(), "english": en1, "words": words[i],
                      "from": t["timestamp_from"] / 1000 if t else None, "to": t["timestamp_to"] / 1000 if t else None,
                      "segments": (t or {}).get("segments") or []})
    froms = [x["from"] for x in ayahs if x["from"] is not None]
    if froms != sorted(froms):
        errors.append("recitation timestamps are not in ayah order")
    audio = download(rec["audio_url"], ROOT / "audio" / "recitation" / "qdc_afasy" / f"{s:03d}.mp3")
    dur = ffprobe_duration(audio)
    if ayahs and ayahs[-1]["to"] and ayahs[-1]["to"] > dur + 1.0:
        # Quran.com sometimes pads the last ayah's end past the file. That is harmless when every
        # recited word still ends inside the audio, so clamp it; otherwise the recitation is cut off.
        segs = ayahs[-1]["segments"]
        last_word = max((sg[2] for sg in segs if len(sg) >= 3), default=None)
        if last_word is not None and last_word / 1000 <= dur:
            warnings.append({"ayah": ayahs[-1]["n"], "note": f"end time clamped from {ayahs[-1]['to']:.1f}s "
                             f"to the audio end {dur:.1f}s (last word ends at {last_word / 1000:.1f}s)"})
            ayahs[-1]["to"] = dur
        else:
            errors.append(f"timestamps run past the audio ({ayahs[-1]['to']:.1f}s > {dur:.1f}s)")
    basmala_en = http_json("https://api.alquran.cloud/v1/ayah/1:1/en.sahih")["data"]["text"].strip()
    return {"surah": s, "basmala_en": basmala_en, "name_en": ar_ed["englishName"], "name_ar": ar_ed["name"],
            "meaning_en": ar_ed.get("englishNameTranslation", ""), "ayah_count": n,
            "revelation": ar_ed.get("revelationType", ""), "audio": str(audio.relative_to(ROOT)),
            "audio_url": rec["audio_url"], "audio_duration": dur, "ayahs": ayahs,
            "errors": errors, "warnings": warnings, "passed": not errors,
            "provenance": [f"https://api.alquran.cloud/v1/surah/{s}/editions/quran-uthmani,en.sahih",
                           f"https://api.quran.com/api/v4/quran/verses/uthmani?chapter_number={s}",
                           f"https://api.quran.com/api/v4/quran/translations/20?chapter_number={s}",
                           rec["audio_url"]]}


def surah_hash(d: dict) -> str:
    return hashlib.sha256(json.dumps([(a["arabic"], a["english"]) for a in d["ayahs"]], ensure_ascii=False)
                          .encode()).hexdigest()[:16]


def prepare_batch(n: int = 10, day: str | None = None, surahs: list[int] | None = None) -> dict:
    day = day or time.strftime("%Y-%m-%d")
    auto = not surahs
    candidates = surahs or next_surahs(len(series_order()))
    if not candidates:
        raise StudioError("The series list is finished - add surahs to config/quran_series.json")
    items, surahs = [], []
    st = state()
    for s in candidates:
        if auto and len(surahs) >= n:
            break
        d = fetch_surah(s)
        if auto and not d["passed"]:
            # never produced; set aside for a person to review, and take the next surah instead
            st.setdefault("needs_review", {})[str(s)] = {"day": day, "errors": d["errors"]}
            save_state(st)
            log.warning("Surah %d held for review: %s", s, d["errors"][:3])
            continue
        surahs.append(s)
        p = BATCH_DIR / day / f"{s:03d}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(d, ensure_ascii=False, indent=1))
        items.append({"surah": s, "name_en": d["name_en"], "name_ar": d["name_ar"], "ayahs": d["ayah_count"],
                      "minutes": round(d["audio_duration"] / 60, 1), "passed": d["passed"], "errors": d["errors"],
                      "warnings": len(d["warnings"]), "hash": surah_hash(d)})
        log.info("Verified surah %d %s: %s, %d translation notes", s, d["name_en"],
                 "PASS" if d["passed"] else "FAIL", len(d["warnings"]))
    batch = {"day": day, "surahs": surahs, "items": items, "approved": False, "approved_by": None,
             "approved_at": None, "prepared_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    (BATCH_DIR / day).mkdir(parents=True, exist_ok=True)
    (BATCH_DIR / day / "batch.json").write_text(json.dumps(batch, ensure_ascii=False, indent=1))
    st = state()
    st["batches"][day] = {"surahs": surahs, "status": "prepared"}
    save_state(st)
    return batch


def load_batch(day: str) -> dict:
    p = BATCH_DIR / day / "batch.json"
    if not p.exists():
        raise StudioError(f"No batch prepared for {day}")
    return json.loads(p.read_text())


def load_surah(day: str, s: int) -> dict:
    return json.loads((BATCH_DIR / day / f"{s:03d}.json").read_text())


def approve_batch(day: str, by: str) -> dict:
    b = load_batch(day)
    if not by.strip():
        raise StudioError("Approval needs the reviewer's name")
    failed = [i for i in b["items"] if not i["passed"]]
    if failed:
        raise StudioError("Cannot approve: " + "; ".join(f"{i['name_en']}: {i['errors'][:2]}" for i in failed)
                          + " - remove these surahs or re-prepare the batch.")
    for i in b["items"]:      # text must still be what was verified
        if surah_hash(load_surah(day, i["surah"])) != i["hash"]:
            raise StudioError(f"Surah {i['surah']} changed since verification; prepare the batch again")
    b.update(approved=True, approved_by=by.strip(), approved_at=time.strftime("%Y-%m-%d %H:%M:%S"))
    (BATCH_DIR / day / "batch.json").write_text(json.dumps(b, ensure_ascii=False, indent=1))
    st = state()
    st["batches"][day]["status"] = "approved"
    save_state(st)
    return b


# ------------------------------------------------------------------ cards

def _split_points(words: list[str], k: int) -> list[int]:
    """Split word list into k chunks, preferring breaks right after waqf (pause) marks."""
    n = len(words)
    cuts = []
    for j in range(1, k):
        ideal = round(n * j / k)
        best, best_score = ideal, 1e9
        for c in range(max(1, ideal - 4), min(n - 1, ideal + 4) + 1):
            pause = bool(re.search(r"[\u06d6-\u06dc]", words[c - 1]))
            score = abs(c - ideal) - (3 if pause else 0)
            if score < best_score and (not cuts or c > cuts[-1]):
                best, best_score = c, score
        while best < n and PAUSE_ONLY.match(words[best]):
            best += 1                      # never separate a word from the pause mark after it
        cuts.append(best)
    return cuts


def _split_english(text: str, k: int) -> list[str]:
    if k == 1:
        return [text]
    parts = re.split(r"(?<=[,;:.!?\-–—])\s+", text)
    total = len(text)
    out, cur = [], ""
    for p in parts:
        if cur and len(out) < k - 1 and len(cur) + len(p) / 2 > total * (len(out) + 1) / k - sum(map(len, out)):
            out.append(cur.strip())
            cur = p
        else:
            cur = f"{cur} {p}".strip()
    out.append(cur.strip())
    while len(out) < k:                # not enough punctuation: split by words
        longest = max(range(len(out)), key=lambda i: len(out[i]))
        w = out[longest].split()
        out[longest:longest + 1] = [" ".join(w[:len(w) // 2]), " ".join(w[len(w) // 2:])]
    return [("… " if i else "") + p + (" …" if i < len(out) - 1 else "") for i, p in enumerate(out)]


def _verse_layout(fmt: str, arabic: str, english: str):
    """Largest font sizes at which the verse block fits the safe area; None if it cannot fit."""
    sx0, sy0, sx1, sy1 = ty.safe_rect(fmt)
    k = ty.scale_for(fmt)
    max_w = sx1 - sx0
    avail = (sy1 - sy0) - int(160 * k) - int(110 * k)      # room for the sky (moon) and the footer
    probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    for step in range(0, 11):
        ar_size = int((84 - step * 4) * k)
        en_size = int(max(28, 40 - step * 1.3) * k)
        far = ty.font("arabic_quran", ar_size)
        fen = ty.font("english", en_size)
        ar_lines = ty._balanced_wrap(probe, arabic, far, max_w, True)
        en_lines = ty._balanced_wrap(probe, english, fen, max_w, False)
        gap = int(32 * k)
        h = ty._block_height(probe, ar_lines, far, True, 1.1) + gap * 2 + \
            ty._block_height(probe, en_lines, fen, False, 1.3) + gap + int(30 * k)
        cx = (sx0 + sx1) // 2
        inside = all(sx0 <= b[0] and b[2] <= sx1 for b in
                     [probe.textbbox((cx, 0), l, font=far, anchor="ma", direction="rtl", language="ar") for l in ar_lines] +
                     [probe.textbbox((cx, 0), l, font=fen, anchor="ma", language="en") for l in en_lines])
        # glyph ink (marks, the ayah-end ornament) can reach past the advance width that wrapping measures
        if h <= avail and len(ar_lines) <= 6 and len(en_lines) <= 7 and inside:
            return {"far": far, "fen": fen, "ar_lines": ar_lines, "en_lines": en_lines, "height": h, "gap": gap}
    return None


def _soft_plate(shadow: Image.Image, boxes, k: float, alpha: int = 165):
    """Feathered dark patch behind small text lines (drawn into the card's shadow layer)."""
    x0 = min(b[0] for b in boxes) - int(60 * k); x1 = max(b[2] for b in boxes) + int(60 * k)
    y0 = min(b[1] for b in boxes) - int(26 * k); y1 = max(b[3] for b in boxes) + int(26 * k)
    r = int(28 * k)
    patch = Image.new("L", shadow.size, 0)
    ImageDraw.Draw(patch).rounded_rectangle((x0, y0, x1, y1), radius=r * 2, fill=alpha)
    patch = patch.filter(ImageFilter.GaussianBlur(r))
    plate = Image.new("RGBA", shadow.size, ty._rgb(settings()["palette"]["midnight"])[:3] + (0,))
    plate.putalpha(patch)
    shadow.alpha_composite(plate)


def verse_card(fmt: str, surah: dict, arabic: str, english: str, ayah_no: int, part: str = "",
               end_marker: bool = True) -> ty.Card:
    pal = settings()["palette"]
    sx0, sy0, sx1, sy1 = ty.safe_rect(fmt)
    k = ty.scale_for(fmt)
    # the ornate end-of-ayah marker is shown only where the ayah actually ends
    lay = _verse_layout(fmt, f"{arabic} \ufd3f{ar_num(ayah_no)}\ufd3e" if end_marker else arabic, english)
    if lay is None:
        raise StudioError(f"Ayah {surah['surah']}:{ayah_no}{part} does not fit on screen; it must be split")

    def build(d, shadow, W, H):
        cx = (sx0 + sx1) // 2
        max_w = sx1 - sx0
        far, fen, ar_lines, en_lines, gap = lay["far"], lay["fen"], lay["ar_lines"], lay["en_lines"], lay["gap"]
        fref = ty.font("english_sans", int(26 * k))
        total = lay["height"]
        header_h = int(110 * k)
        y = sy0 + int((sy1 - sy0) * 0.52) - (total + header_h) // 2
        y = max(sy0 + int(160 * k), min(y, sy1 - total - header_h))
        top, boxes = y, []
        y, b = ty._draw_lines(d, ar_lines, far, cx, y, ty._rgb(pal["soft_white"]), True, 1.1, shadow)
        boxes += b
        y += gap // 2
        ty._ornament(d, cx, y + gap // 2, int(max_w * 0.28), ty._rgb(pal["gold"], 230))
        y += gap + gap // 2
        y, b = ty._draw_lines(d, en_lines, fen, cx, y, ty._rgb(pal["beige"]), False, 1.3, shadow)
        boxes += b
        y += gap // 2
        ref = f"Surah {surah['name_en']} {surah['surah']}:{ayah_no}{part} \u00b7 Saheeh International"
        d.text((cx, y), ref, font=fref, fill=ty._rgb(pal["gold"], 245), anchor="ma")
        boxes.append(d.textbbox((cx, y), ref, font=fref, anchor="ma"))
        # small footer: surah name + reciter (kept low so it never meets the sky's moon)
        fh_ar = ty.font("arabic_bold", int(36 * k))
        fh = ty.font("english_sans", int(22 * k))
        hy = y + int(50 * k)
        name_ar = re.sub(r"^سُورَةُ\s*", "", surah["name_ar"])
        d.text((cx, hy), f"سورة {name_ar}", font=fh_ar, fill=ty._rgb(pal["gold"]), anchor="ma",
               direction="rtl", language="ar")
        boxes.append(d.textbbox((cx, hy), f"سورة {name_ar}", font=fh_ar, anchor="ma", direction="rtl", language="ar"))
        hy += int(50 * k)
        hdr = f"{surah['name_en']} \u00b7 recited by {RECITER['name']}"
        d.text((cx, hy), hdr, font=fh, fill=ty._rgb(pal["beige"], 220), anchor="ma")
        boxes.append(d.textbbox((cx, hy), hdr, font=fh, anchor="ma"))
        _soft_plate(shadow, boxes[-3:], k)   # keeps the small lines legible over bright scenery (lit windows)
        return (top, hy + int(36 * k)), boxes

    return ty._compose(fmt, build)


def plan_cards(fmt: str, surah: dict) -> list[dict]:
    """Every ayah becomes one card (or several for long ayahs), timed from the recitation."""
    cards = []
    ayahs = surah["ayahs"]
    # basmala before the first ayah (it is not numbered, except in Al-Fatiha where it is ayah 1)
    first = ayahs[0]
    seg0 = first["segments"][0][1] / 1000 if first["segments"] else first["from"]
    if surah["surah"] not in (1, 9) and seg0 - first["from"] > 2.0:
        cards.append({"kind": "basmala", "start": first["from"], "end": seg0})
    for i, a in enumerate(ayahs):
        start = seg0 if i == 0 and cards else a["from"]
        end = ayahs[i + 1]["from"] if i + 1 < len(ayahs) else a["to"]
        k_parts = 1
        fits = _verse_layout(fmt, f"{a['arabic']} \ufd3f{ar_num(a['n'])}\ufd3e", a["english"]) is not None
        while not fits and k_parts < 8:
            k_parts += 1
            toks = a["arabic"].split()
            cuts = _split_points(toks, k_parts)
            chunks = [toks[x:y] for x, y in zip([0] + cuts, cuts + [len(toks)])]
            en_parts = _split_english(a["english"], k_parts)
            fits = all(_verse_layout(fmt, " ".join(c) + f" \ufd3f{ar_num(a['n'])}\ufd3e", e)
                       for c, e in zip(chunks, en_parts))
        if k_parts == 1:
            cards.append({"kind": "ayah", "ayah": a["n"], "arabic": a["arabic"], "english": a["english"],
                          "start": start, "end": end, "part": ""})
            continue
        # long ayah: split at word boundaries (preferring pause marks), timed by the reciter's words
        toks = a["arabic"].split()
        cuts = _split_points(toks, k_parts)
        chunks = [toks[x:y] for x, y in zip([0] + cuts, cuts + [len(toks)])]
        en_parts = _split_english(a["english"], k_parts)
        seg: dict[int, float] = {}
        for sg in a["segments"]:
            if len(sg) >= 3:
                seg.setdefault(int(sg[0]), sg[1] / 1000)     # first time the word is recited
        first_new = len(cards)
        word_index = 0
        for j, ch in enumerate(chunks):
            t0 = start if j == 0 else seg.get(word_index + 1, start + (end - start) * j / k_parts)
            word_index += len([w for w in ch if not PAUSE_ONLY.match(w)])
            cards.append({"kind": "ayah", "ayah": a["n"], "arabic": " ".join(ch), "english": en_parts[j],
                          "start": t0, "end": None, "part": f" ({j + 1}/{k_parts})", "last": j + 1 == k_parts})
        for j in range(first_new, len(cards) - 1):
            cards[j]["end"] = cards[j + 1]["start"]
        cards[-1]["end"] = end
    return cards


# ------------------------------------------------------------------ compose

class LoopBackground:
    """Endless background: cycles through the loop library with soft crossfades."""

    def __init__(self, fmt: str, seed: int, switch_every: float = 48.0, xfade: float = 2.0, paths=None):
        from .loops import LOOP_LIBRARY, loop_path
        self.f = settings()["formats"][fmt]
        self.paths = list(paths) if paths else [loop_path(env, fmt) for env, _ in LOOP_LIBRARY
                                                if loop_path(env, fmt).exists()]
        if not self.paths:
            raise StudioError("No background loops rendered yet - run `python main.py loops` first")
        rot = seed % len(self.paths)
        self.paths = self.paths[rot:] + self.paths[:rot]
        self.switch, self.xfade = switch_every, xfade
        self.frames = {p: self._load_small(p) for p in self.paths}

    def _load_small(self, p: Path):
        # keep loops in memory at full res as uint8 (24 s x 30 fps x 6 MB ~ 4.5 GB is too much),
        # so decode on demand from a reader that rewinds when it reaches the end
        return {"path": p, "proc": None, "idx": 0, "last": None, "n": None}

    def _next_frame(self, st):
        W, H = self.f["width"], self.f["height"]
        size = W * H * 3
        for _ in range(2):
            if st["proc"] is None:
                st["proc"] = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-i", str(st["path"]), "-f", "rawvideo",
                                               "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE)
            buf = st["proc"].stdout.read(size)
            if len(buf) == size:
                st["last"] = np.frombuffer(buf, np.uint8).reshape(H, W, 3)
                return st["last"]
            st["proc"].stdout.close()
            st["proc"].wait()
            st["proc"] = None          # loop: start the file again
        raise StudioError(f"Could not read background loop {st['path'].name}")

    def frame(self, t: float) -> np.ndarray:
        i = int(t // self.switch)
        cur = self.frames[self.paths[i % len(self.paths)]]
        a = self._next_frame(cur)
        into = t - i * self.switch
        if i > 0 and into < self.xfade:
            prev = self.frames[self.paths[(i - 1) % len(self.paths)]]
            b = self._next_frame(prev).astype(np.float32)
            w = 0.5 - 0.5 * math.cos(math.pi * into / self.xfade)
            return (b * (1 - w) + a.astype(np.float32) * w + 0.5).astype(np.uint8)
        return a.copy()          # uint8; only text regions are blended in float

    def close(self):
        for st in self.frames.values():
            if st["proc"]:
                st["proc"].kill()


def _card_arrays(card: ty.Card):
    """Card cropped to its visible rows, as (y0, (premul_0_255, premul), (alpha, 1 - alpha))."""
    a = np.asarray(card.image, dtype=np.float32)
    alpha = a[..., 3:4] / 255.0
    rows = np.where(alpha[..., 0].max(axis=1) > 0.002)[0]
    y0, y1 = (int(rows[0]), int(rows[-1]) + 1) if len(rows) else (0, 1)
    premul = (a[y0:y1, :, :3] * alpha[y0:y1]).astype(np.float32)
    al = alpha[y0:y1].astype(np.float32)
    return y0, (premul, premul), (al, (1 - al))


def produce_surah(day: str, s: int, fmt: str = "shorts", progress=None, preview_seconds: float | None = None,
                  loop_override: list[Path] | None = None) -> Path:
    """preview_seconds: render only the first N seconds, watermarked, for review before approval.
    Previews are never exported."""
    b = load_batch(day)
    surah = load_surah(day, s)
    item = next(i for i in b["items"] if i["surah"] == s)
    if not surah["passed"] or surah_hash(surah) != item["hash"]:
        raise StudioError(f"Surah {s} does not match its verification")
    if preview_seconds is None and not b["approved"]:
        raise StudioError("This batch has not been approved yet")
    f = settings()["formats"][fmt]
    W, H, fps = f["width"], f["height"], f["fps"]
    lead, tail = 3.0, 4.0
    audio_dur = surah["audio_duration"]
    total = lead + audio_dur + tail
    cards = plan_cards(fmt, surah)
    for c in cards:
        c["start"] += lead
        c["end"] += lead
    ch = settings()["channel"]
    name_ar = re.sub(r"^سُورَةُ\s*", "", surah["name_ar"])
    intro = ty.title_card(fmt, f"سورة {name_ar}", f"Surah {surah['name_en']}",
                          f"{surah['meaning_en']} \u00b7 recited by {RECITER['name']}")
    outro = ty.end_card(fmt, f"سورة {name_ar}", f"Surah {surah['name_en']} \u00b7 {surah['ayah_count']} ayahs",
                        ch["name_en"], ch["name_ar"])
    timed = [{"kind": "intro", "start": 0.4, "end": lead + (cards[0]["start"] - lead if cards else 0) - 0.1}]
    timed += cards
    timed.append({"kind": "outro", "start": lead + audio_dur + 0.3, "end": total - 0.4})
    # keep captions sorted, non-overlapping
    timed.sort(key=lambda c: c["start"])
    for i in range(len(timed) - 1):
        timed[i]["end"] = min(timed[i]["end"], timed[i + 1]["start"] - 0.02)
    out_dir = OUT_DIR / ("preview" if preview_seconds else fmt) / f"{s:03d}"
    out_dir.mkdir(parents=True, exist_ok=True)
    video = out_dir / "video_noaudio.mp4"
    enc = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                            "-s", f"{W}x{H}", "-r", str(fps), "-i", "-", "-c:v", "libx264",
                            "-crf", "19", "-pix_fmt", "yuv420p", "-preset", "veryfast", str(video)], stdin=subprocess.PIPE)
    bg = LoopBackground(fmt, seed=s, paths=loop_override)
    watermark = None
    if preview_seconds:
        total = min(total, preview_seconds)
        wm = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(wm).text((W // 2, int(H * 0.035)), "PREVIEW – NOT APPROVED – NOT FOR PUBLISHING",
                                font=ty.font("english_sans", int(30 * ty.scale_for(fmt))), fill=(255, 90, 70, 235),
                                anchor="ma")
        watermark = _card_arrays(ty.Card(wm, (0, 0, 1, 1), (0, 0, 1, 1)))
    cache: dict[int, tuple] = {}
    layout = []
    fade = 0.3
    nframes = int(round(total * fps))
    try:
        ci = 0
        for fr in range(nframes):
            t = fr / fps
            frame = bg.frame(t)                      # uint8 H x W x 3
            while ci < len(timed) and timed[ci]["end"] < t - 1:
                cache.pop(ci, None)
                ci += 1
            for j in range(ci, min(ci + 3, len(timed))):
                c = timed[j]
                if not (c["start"] - 0.01 <= t <= c["end"] + 0.01):
                    continue
                if j not in cache:
                    if c["kind"] == "intro":
                        card = intro
                    elif c["kind"] == "outro":
                        card = outro
                    elif c["kind"] == "basmala":
                        card = _basmala_card(fmt, surah)
                    else:
                        card = verse_card(fmt, surah, c["arabic"], c["english"], c["ayah"], c["part"],
                                          end_marker=c.get("last", True))
                    cache[j] = _card_arrays(card)
                    layout.append({"kind": c["kind"], "ayah": c.get("ayah"), "start": round(c["start"], 3),
                                   "end": round(c["end"], 3), "bbox": card.bbox, "safe": card.safe})
                y0, prem, alpha = cache[j]
                kf = min(1.0, (t - c["start"]) / fade, (c["end"] - t) / fade)
                kf = 0.5 - 0.5 * math.cos(math.pi * max(0.0, min(1.0, kf)))
                y1 = y0 + prem[0].shape[0]
                if kf >= 0.999:
                    frame[y0:y1] = (frame[y0:y1] * alpha[1] + prem[1] + 0.5).astype(np.uint8)
                else:
                    frame[y0:y1] = (frame[y0:y1] * (1 - alpha[0] * kf) + prem[0] * kf + 0.5).astype(np.uint8)
            if watermark:
                y0, prem, alpha = watermark
                y1 = y0 + prem[0].shape[0]
                frame[y0:y1] = (frame[y0:y1] * alpha[1] + prem[1] + 0.5).astype(np.uint8)
            if t < 1.0 or t > total - 1.2:
                k_black = t if t < 1.0 else max(0.0, (total - t) / 1.2)
                frame = (frame * k_black).astype(np.uint8)
            enc.stdin.write(frame.tobytes())
            if progress and fr % 150 == 0:
                progress(fr, nframes, f"{surah['name_en']}")
    finally:
        bg.close()
        enc.stdin.close()
        enc.wait()
    if enc.returncode != 0:
        raise StudioError("Encoder failed")
    # audio: the recitation unaltered in content and timing; only a fixed gain is applied
    rec = ROOT / surah["audio"]
    meas = run(["ffmpeg", "-hide_banner", "-nostats", "-i", rec, "-af", "ebur128=peak=true", "-f", "null", "-"]).stderr
    integ = float(re.findall(r"I:\s+(-?[\d.]+) LUFS", meas)[-1])
    peak = float(re.findall(r"Peak:\s+(-?[\d.]+) dBFS", meas)[-1])
    gain = min(-16.0 - integ, -1.5 - peak)
    final = out_dir / f"{s:03d}_{_slug(surah['name_en'])}_{fmt}.mp4"
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", video, "-i", rec, "-filter_complex",
         f"[1:a]aresample=48000,volume={gain:.2f}dB,adelay={int(lead * 1000)}|{int(lead * 1000)},"
         f"apad=whole_dur={total:.3f}[a]", "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac",
         "-b:a", "256k", "-t", f"{total:.3f}", "-movflags", "+faststart",
         "-metadata", f"title=Surah {surah['name_en']} - {RECITER['name']}", final])
    (out_dir / "layout.json").write_text(json.dumps({"cards": layout, "timed": [
        {k: v for k, v in c.items() if k in ("kind", "ayah", "part", "start", "end")} for c in timed],
        "total": total, "lead": lead, "gain_db": gain}, ensure_ascii=False, indent=1))
    write_subtitles(surah, timed, out_dir, fmt)
    return final


def _basmala_card(fmt, surah):
    pal = settings()["palette"]
    sx0, sy0, sx1, sy1 = ty.safe_rect(fmt)
    k = ty.scale_for(fmt)

    def build(d, shadow, W, H):
        cx = (sx0 + sx1) // 2
        f = ty.font("arabic_quran", int(78 * k))
        fe = ty.font("english", int(36 * k))
        y = sy0 + int((sy1 - sy0) * 0.45)
        d.text((cx, y), BISMILLAH_PREFIX, font=f, fill=ty._rgb(pal["soft_white"]), anchor="ma", direction="rtl", language="ar")
        ImageDraw.Draw(shadow).text((cx, y), BISMILLAH_PREFIX, font=f, fill=(0, 0, 0, 200), anchor="ma", direction="rtl", language="ar")
        boxes = [d.textbbox((cx, y), BISMILLAH_PREFIX, font=f, anchor="ma", direction="rtl", language="ar")]
        y = boxes[0][3] + int(40 * k)
        en = surah["basmala_en"]
        probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
        lines = ty._balanced_wrap(probe, en, fe, sx1 - sx0, False)
        y2, b = ty._draw_lines(d, lines, fe, cx, y, ty._rgb(pal["beige"]), False, 1.3, shadow)
        return (boxes[0][1], y2), boxes + b

    return ty._compose(fmt, build)


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def _ts(t):
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def write_subtitles(surah, timed, out_dir, fmt):
    rows = []
    for c in timed:
        if c["kind"] == "ayah":
            a = next(x for x in surah["ayahs"] if x["n"] == c["ayah"])
            rows.append((c["start"], c["end"], c.get("arabic", a["arabic"]), c.get("english", a["english"])))
        elif c["kind"] == "basmala":
            rows.append((c["start"], c["end"], BISMILLAH_PREFIX, surah["basmala_en"]))
    base = out_dir / f"{surah['surah']:03d}_{fmt}"
    with open(f"{base}.en.srt", "w", encoding="utf-8") as fe, open(f"{base}.ar.srt", "w", encoding="utf-8") as fa:
        for i, (a, b, ar, en) in enumerate(rows, 1):
            fe.write(f"{i}\n{_ts(a)} --> {_ts(b)}\n{en}\n\n")
            fa.write(f"{i}\n{_ts(a)} --> {_ts(b)}\n\u202b{ar}\u202c\n\n")


# ------------------------------------------------------------------ QC + export

def qc_surah(day: str, s: int, fmt: str, final: Path) -> dict:
    surah = load_surah(day, s)
    b = load_batch(day)
    out_dir = final.parent
    lay = json.loads((out_dir / "layout.json").read_text())
    f = settings()["formats"][fmt]
    checks = []

    def add(n, ok, d=""):
        checks.append({"name": n, "passed": bool(ok), "detail": d})

    add("batch_approved", b["approved"], f"approved by {b['approved_by']}")
    add("verification_passed", surah["passed"] and surah_hash(surah) == next(i["hash"] for i in b["items"] if i["surah"] == s))
    shown = sorted({c["ayah"] for c in lay["timed"] if c["kind"] == "ayah"})
    add("every_ayah_shown", shown == list(range(1, surah["ayah_count"] + 1)), f"{len(shown)}/{surah['ayah_count']} ayahs")
    timed = lay["timed"]
    overlap = [i for i in range(len(timed) - 1) if timed[i]["end"] > timed[i + 1]["start"] + 1e-6]
    add("captions_no_overlap", not overlap, f"{len(timed)} captions")
    short = [c for c in timed if c["kind"] == "ayah" and c["end"] - c["start"] < 0.8]
    add("ayah_cards_readable_duration", not short, "" if not short else f"{len(short)} cards under 0.8s")
    outside = [c for c in lay["cards"] if c["bbox"][0] < c["safe"][0] - 2 or c["bbox"][2] > c["safe"][2] + 2
               or c["bbox"][1] < c["safe"][1] - 2 or c["bbox"][3] > c["safe"][3] + 2]
    add("text_inside_safe_area", not outside, "" if not outside else f"{len(outside)} cards outside")
    info = ffprobe_streams(final)
    v = next(x for x in info["streams"] if x["codec_type"] == "video")
    a = next((x for x in info["streams"] if x["codec_type"] == "audio"), None)
    add("resolution", (v["width"], v["height"]) == (f["width"], f["height"]), f"{v['width']}x{v['height']}")
    dur = float(info["format"]["duration"])
    add("duration", abs(dur - lay["total"]) < 0.3, f"{dur:.1f}s")
    add("audio_present", a is not None)
    out = run(["ffmpeg", "-hide_banner", "-nostats", "-i", final, "-af", "ebur128=peak=true", "-f", "null", "-"]).stderr
    peak = float(re.findall(r"Peak:\s+(-?[\d.]+) dBFS", out)[-1])
    integ = float(re.findall(r"I:\s+(-?[\d.]+) LUFS", out)[-1])
    add("loudness", -20 <= integ <= -13, f"{integ} LUFS")
    add("true_peak", peak <= -0.5, f"{peak} dBTP")
    rep = {"surah": s, "format": fmt, "passed": all(c["passed"] for c in checks), "checks": checks}
    (out_dir / "qc.json").write_text(json.dumps(rep, indent=1))
    return rep


def export_surah(day: str, s: int, fmt: str, final: Path) -> Path:
    surah = load_surah(day, s)
    dest_dir = ROOT / settings()["formats"][fmt]["export_dir"] / "quran" / day
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / final.name
    import shutil
    shutil.copyfile(final, dest)
    for p in final.parent.glob("*.srt"):
        shutil.copyfile(p, dest_dir / p.name)
    mins = round(surah["audio_duration"] / 60, 1)
    meta = {
        "title": f"Surah {surah['name_en']} ({surah['name_ar']}) | Mishary Rashid Alafasy | Arabic & English",
        "description": (f"Surah {surah['name_en']} - \"{surah['meaning_en']}\" - recited by Mishary Rashid Alafasy.\n"
                        f"Arabic text (Uthmani script) with the Saheeh International English translation.\n"
                        f"{surah['ayah_count']} ayahs \u00b7 {mins} minutes \u00b7 {surah['revelation']}\n\n"
                        "Text: Tanzil (Uthmani), verified against Quran.com. Recitation audio: Quran.com.\n"
                        "Background visuals are abstract scenery and do not depict any real place or person."),
        "tags": ["Quran", f"Surah {surah['name_en']}", "Mishary Alafasy", "Quran recitation", "Quran with English translation"],
        "duration_minutes": mins,
        "is_short_eligible": surah["audio_duration"] + 7 <= 180,
    }
    (dest_dir / f"{final.stem}.metadata.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1))
    return dest


def produce_batch(day: str, fmt: str = "shorts", progress=None) -> list[dict]:
    b = load_batch(day)
    if not b["approved"]:
        raise StudioError("Approve the batch first")
    results = []
    st = state()
    for n, s in enumerate(b["surahs"]):
        if s in st["done"]:
            prev = next((r for r in st["batches"][day].get("results", []) if r["surah"] == s), None)
            results.append(prev or {"surah": s, "passed": True, "file": None, "failed": []})
            continue                     # already exported (resumed batch)
        try:
            final = produce_surah(day, s, fmt, progress=(lambda i, tot, d, n=n: progress(
                f"surah {n + 1}/{len(b['surahs'])}", i, tot, d)) if progress else None)
            rep = qc_surah(day, s, fmt, final)
            dest = export_surah(day, s, fmt, final) if rep["passed"] else None
            results.append({"surah": s, "passed": rep["passed"], "file": str(dest.relative_to(ROOT)) if dest else None,
                            "failed": [c["name"] for c in rep["checks"] if not c["passed"]]})
            if rep["passed"]:
                st["done"] = sorted(set(st["done"]) | {s})
                st["batches"][day].setdefault("results", [])
                st["batches"][day]["results"] = [r for r in st["batches"][day]["results"] if r["surah"] != s] + [results[-1]]
                save_state(st)
            log.info("Surah %d: %s", s, "exported" if rep["passed"] else f"QC failed {results[-1]['failed']}")
        except StudioError as e:
            results.append({"surah": s, "passed": False, "file": None, "failed": [str(e)]})
            log.error("Surah %d failed: %s", s, e)
    st["batches"][day]["status"] = "produced"
    st["batches"][day]["results"] = results
    save_state(st)
    return results
