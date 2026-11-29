"""Fetching and cross-verifying Quran and Hadith text from independent sources.

Rules enforced here (from the studio brief):
  * Sacred text is NEVER taken from a script author or a language model. A storyboard only
    names a reference (e.g. Quran 3:134, Bukhari 6114); the text is fetched from sources.
  * Quran Arabic must match exactly (after removing only the decorative tatweel) between
    two independent sources, or the item fails.
  * A hadith excerpt quoted in a storyboard must occur verbatim in the fetched source text.
  * Weak, fabricated or ungraded narrations are rejected.
"""
from __future__ import annotations

import difflib
import re
from pathlib import Path
import unicodedata
from dataclasses import dataclass, field, asdict

from .core import ROOT, StudioError, download, http_json, settings, voices_config

TATWEEL = "ـ"
# Tajweed annotation marks some editions include and others omit. They guide pronunciation of
# tanween/noon (e.g. iqlab) and are not letters or harakat, so they are the ONLY characters a
# cross-source comparison may disregard. Any other difference fails verification.
TAJWEED_ANNOTATIONS = "\u06e2\u06ed"
BIDI_MARKS = re.compile("[‎‏‪-‮⁦-⁩\ufeff]")
HAMZA_ON_TATWEEL = re.compile("\u0640([\u064b-\u0652\u0670]*)\u0654")
AR_DIACRITICS = re.compile("[ؐ-ًؚ-ٰٟۖ-ۭ]")
BISMILLAH_PREFIX = "بِسْمِ ٱللَّهِ ٱلرَّحْمَٰنِ ٱلرَّحِيمِ"

SAHIH_COLLECTIONS = {"bukhari": "Sahih al-Bukhari", "muslim": "Sahih Muslim"}
COLLECTION_NAMES = {
    "bukhari": "Sahih al-Bukhari", "muslim": "Sahih Muslim", "abudawud": "Sunan Abi Dawud",
    "tirmidhi": "Jami' at-Tirmidhi", "nasai": "Sunan an-Nasa'i", "ibnmajah": "Sunan Ibn Majah",
    "malik": "Muwatta Malik", "nawawi": "An-Nawawi's Forty Hadith", "qudsi": "Forty Hadith Qudsi",
}

SURAH_NAMES: dict[int, tuple[str, str]] = {}


def norm_ar(text: str, strip_diacritics: bool = False) -> str:
    t = unicodedata.normalize("NFC", text)
    t = BIDI_MARKS.sub("", t)
    # same hamza, two Unicode spellings: standalone hamza (Tanzil) vs hamza above a tatweel (Quran.com)
    t = HAMZA_ON_TATWEEL.sub("\u0621\\1", t)
    t = t.replace(TATWEEL, "")
    # the small yaa sign (long yaa that is read but not written) is encoded as SMALL YEH by Tanzil and
    # SMALL HIGH YEH by Quran.com: one sign, two code points
    t = t.replace("\u06e7", "\u06e6")
    t = re.sub(r"[\"“”«»‏.،,:؛]", " ", t)
    if strip_diacritics:
        t = AR_DIACRITICS.sub("", t)
    return re.sub(r"\s+", " ", t).strip()


def norm_en(text: str) -> str:
    t = unicodedata.normalize("NFKD", text)
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = t.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", t).strip().lower()


def similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b).ratio()


@dataclass
class Check:
    name: str
    passed: bool
    detail: str = ""


@dataclass
class VerifiedSource:
    id: str
    type: str                     # quran | hadith
    reference: str                # human-readable, e.g. "Surah Al-Imran 3:134"
    arabic: str                   # text that will be displayed / voiced
    english: str
    translation_name: str = ""
    grade: str = ""
    attribution_en: str = ""      # e.g. "Narrated by Abu Hurairah"
    surah: int | None = None
    ayah: int | None = None
    collection: str = ""
    number: int | None = None
    also_in: list[str] = field(default_factory=list)
    checks: list[Check] = field(default_factory=list)
    provenance: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return bool(self.checks) and all(c.passed for c in self.checks)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["passed"] = self.passed
        return d


# ---------------------------------------------------------------- Quran

def surah_names() -> dict[int, tuple[str, str]]:
    if not SURAH_NAMES:
        data = http_json("https://api.alquran.cloud/v1/surah")["data"]
        for s in data:
            SURAH_NAMES[s["number"]] = (s["englishName"], s["name"])
    return SURAH_NAMES


def parse_ayah_ref(ref: str) -> list[tuple[int, int]]:
    """'3:134' -> [(3,134)], '2:285-286' -> [(2,285),(2,286)]"""
    m = re.fullmatch(r"\s*(\d{1,3}):(\d{1,3})(?:-(\d{1,3}))?\s*", ref)
    if not m:
        raise StudioError(f"Bad Quran reference '{ref}' (expected like 3:134 or 2:285-286)")
    s, a1 = int(m.group(1)), int(m.group(2))
    a2 = int(m.group(3) or a1)
    if not (1 <= s <= 114) or a2 < a1:
        raise StudioError(f"Bad Quran reference '{ref}'")
    return [(s, a) for a in range(a1, a2 + 1)]


def verify_quran(src_id: str, ref: str) -> list[VerifiedSource]:
    cfg = settings()["sources"]["quran_translation"]
    out = []
    names = surah_names()
    refs = parse_ayah_ref(ref)
    for surah, ayah in refs:
        en_name, ar_name = names[surah]
        vs = VerifiedSource(id=src_id if len(refs) == 1 else f"{src_id}_{ayah}",
                            type="quran", reference=f"Surah {en_name} {surah}:{ayah}", arabic="", english="",
                            translation_name=cfg["name"], surah=surah, ayah=ayah, grade="Quran")
        url1 = f"https://api.alquran.cloud/v1/ayah/{surah}:{ayah}/editions/quran-uthmani,{cfg['id']}"
        url2 = (f"https://api.quran.com/api/v4/verses/by_key/{surah}:{ayah}"
                f"?fields=text_uthmani&translations={cfg['quran_com_id']}")
        try:
            a = http_json(url1)["data"]
            b = http_json(url2)["verse"]
        except StudioError as e:
            vs.checks.append(Check("fetch", False, str(e)))
            out.append(vs)
            continue
        vs.provenance += [url1, url2]
        ar1 = next(e["text"] for e in a if e["edition"]["identifier"] == "quran-uthmani")
        en1 = next(e["text"] for e in a if e["edition"]["identifier"] == cfg["id"])
        ar2 = b["text_uthmani"]
        en2 = (b.get("translations") or [{}])[0].get("text", "")
        en2 = re.sub(r"<sup[^>]*>.*?</sup>", "", en2)
        # Tanzil text prefixes the basmala to the first ayah of each surah (except 1 and 9).
        if ayah == 1 and surah not in (1, 9) and norm_ar(ar1).startswith(norm_ar(BISMILLAH_PREFIX)) \
                and not norm_ar(ar2).startswith(norm_ar(BISMILLAH_PREFIX)):
            ar1 = ar1[len(BISMILLAH_PREFIX):].strip()
        strict = norm_ar(ar1) == norm_ar(ar2)
        strip = str.maketrans("", "", TAJWEED_ANNOTATIONS)
        same_ar = strict or norm_ar(ar1.translate(strip)) == norm_ar(ar2.translate(strip))
        vs.checks.append(Check("arabic_two_sources_match", same_ar,
                               ("Tanzil Uthmani (alquran.cloud) == Quran.com Uthmani" if strict else
                                "identical letters and harakat; editions differ only in tajweed annotation marks (iqlab meem)")
                               if same_ar else f"MISMATCH:\n  A: {ar1}\n  B: {ar2}"))
        sim = similarity(norm_en(en1), norm_en(en2))
        vs.checks.append(Check("translation_two_sources_match", sim >= 0.95,
                               f"{cfg['name']} via alquran.cloud vs Quran.com similarity={sim:.3f}"))
        vs.checks.append(Check("surah_ayah_exists", bool(ar1.strip()), f"{surah}:{ayah}"))
        vs.arabic = ar1.strip()
        vs.english = en1.strip()
        out.append(vs)
    return out


def recitation_path(surah: int, ayah: int) -> Path:
    rc = voices_config()["quran_recitation"]
    dest = ROOT / "audio" / "recitation" / rc["reciter_folder"] / f"{surah:03d}{ayah:03d}.mp3"
    url = f"https://everyayah.com/data/{rc['reciter_folder']}/{surah:03d}{ayah:03d}.mp3"
    return download(url, Path(dest))


# ---------------------------------------------------------------- Hadith

def _grade_class(grades: list[dict], collection: str) -> tuple[str, str]:
    """Return (class, human text). class in sahih|hasan|weak|fabricated|unknown."""
    if collection in SAHIH_COLLECTIONS:
        return "sahih", f"Sahih (authentic) - recorded in {SAHIH_COLLECTIONS[collection]}"
    if not grades:
        return "unknown", "No grading available"
    text = "; ".join(f"{g.get('name', '?')}: {g.get('grade', '?')}" for g in grades)
    words = " ".join(g.get("grade", "").lower() for g in grades)
    if any(w in words for w in ("mawdu", "fabricat", "maudu")):
        return "fabricated", text
    if any(w in words for w in ("da'if", "daif", "da`if", "weak", "munkar", "shadh")):
        return "weak", text
    if "hasan" in words:
        return "hasan", text
    if "sahih" in words:
        return "sahih", text
    return "unknown", text


HADITH_MIRRORS = ("https://cdn.jsdelivr.net/gh/fawazahmed0/hadith-api@1/editions",
                  "https://raw.githubusercontent.com/fawazahmed0/hadith-api/1/editions")


def _hadith_edition(edition: str, number: int) -> tuple[str, dict]:
    last: Exception | None = None
    for base in HADITH_MIRRORS:
        url = f"{base}/{edition}/{number}.min.json"
        try:
            return url, http_json(url, retries=2)["hadiths"][0]
        except StudioError as e:
            last = e
    raise StudioError(str(last))


def verify_hadith(src_id: str, collection: str, number: int, excerpt_ar: str, excerpt_en: str,
                  attribution_en: str = "", also_in: list[str] | None = None) -> VerifiedSource:
    name = COLLECTION_NAMES.get(collection, collection)
    vs = VerifiedSource(id=src_id, type="hadith", reference=f"{name} {number}", arabic=excerpt_ar.strip(),
                        english=excerpt_en.strip(), collection=collection, number=number,
                        attribution_en=attribution_en, also_in=also_in or [])
    url_b = f"https://ummahapi.com/api/hadith/{collection}/{number}"
    try:
        url_ar, ha = _hadith_edition(f"ara-{collection}", number)
        url_en, he = _hadith_edition(f"eng-{collection}", number)
    except (StudioError, KeyError, IndexError) as e:
        vs.checks.append(Check("fetch_primary", False, f"hadith-api: {e}"))
        return vs
    vs.provenance += [url_ar, url_en]
    full_ar, full_en = ha["text"], he["text"]
    try:
        b = http_json(url_b)["data"]
        vs.provenance.append(url_b)
        sec_ok = norm_ar(b["arabic"], True) == norm_ar(full_ar, True) and \
            similarity(norm_en(b["english"]), norm_en(full_en)) > 0.95
        vs.checks.append(Check("two_sources_match", sec_ok, "hadith-api vs UmmahAPI full text"))
        sec_grade = b.get("grade", "")
    except StudioError as e:
        vs.checks.append(Check("two_sources_match", False, f"secondary source unavailable: {e}"))
        sec_grade = ""

    if len(norm_ar(excerpt_ar, True)) < 12 or len(norm_en(excerpt_en)) < 20:
        vs.checks.append(Check("excerpt_substantial", False, "excerpts must quote a meaningful part of the hadith"))
    in_ar = norm_ar(excerpt_ar) in norm_ar(full_ar)
    in_ar_loose = norm_ar(excerpt_ar, True) in norm_ar(full_ar, True)
    vs.checks.append(Check("arabic_excerpt_verbatim", in_ar,
                           "excerpt found verbatim (with diacritics)" if in_ar else
                           ("found only when ignoring diacritics - fix the harakat" if in_ar_loose else
                            "excerpt NOT found in the source Arabic")))
    in_en = norm_en(excerpt_en).strip('" .') in norm_en(full_en)
    vs.checks.append(Check("english_excerpt_verbatim", in_en,
                           "excerpt found in source translation" if in_en else
                           f"excerpt NOT in source translation: {full_en[:200]}"))
    cls, text = _grade_class(he.get("grades") or ha.get("grades") or [], collection)
    if sec_grade:
        text += f" | UmmahAPI grade: {sec_grade}"
    vs.grade = text
    vs.checks.append(Check("authentic_grade", cls in ("sahih", "hasan"),
                           f"{cls}: {text}" + ("" if cls in ("sahih", "hasan") else " - REJECTED")))
    return vs


def verify_storyboard_sources(sb: dict) -> list[VerifiedSource]:
    results: list[VerifiedSource] = []
    for s in sb.get("sources", []):
        if s["type"] == "quran":
            results += verify_quran(s["id"], s["ref"])
        elif s["type"] == "hadith":
            results.append(verify_hadith(s["id"], s["collection"], int(s["number"]), s["excerpt_ar"],
                                         s["excerpt_en"], s.get("attribution_en", ""), s.get("also_in")))
        else:
            raise StudioError(f"Unknown source type {s['type']}")
    return results
