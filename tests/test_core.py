"""Fast tests for the parts that protect content accuracy (network tests are marked)."""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from studio.sources import _grade_class, norm_ar, norm_en, parse_ayah_ref  # noqa: E402
from studio.verify import content_checks  # noqa: E402

NET = pytest.mark.skipif(os.environ.get("STUDIO_OFFLINE") == "1", reason="offline")


def test_parse_refs():
    assert parse_ayah_ref("3:134") == [(3, 134)]
    assert parse_ayah_ref("112:1-4") == [(112, 1), (112, 2), (112, 3), (112, 4)]
    with pytest.raises(Exception):
        parse_ayah_ref("115:1")


def test_norm_ar_only_removes_tatweel_and_marks():
    assert norm_ar("ٱلْكَـٰظِمِينَ") == norm_ar("ٱلْكَٰظِمِينَ")
    assert norm_ar("ٱلْكَٰظِمِينَ") != norm_ar("ٱلْكَاظِمِينَ")  # a different letter must not match


def test_norm_en():
    assert norm_en("Allāh") == "allah"


def test_grades():
    assert _grade_class([], "bukhari")[0] == "sahih"
    assert _grade_class([{"name": "Al-Albani", "grade": "Da'if"}], "tirmidhi")[0] == "weak"
    assert _grade_class([{"name": "Al-Albani", "grade": "Mawdu'"}], "ibnmajah")[0] == "fabricated"
    assert _grade_class([{"name": "Al-Albani", "grade": "Hasan Sahih"}], "tirmidhi")[0] == "hasan"
    assert _grade_class([], "tirmidhi")[0] == "unknown"


def test_content_checks_block_depictions():
    sb = {"sources": [], "segments": [
        {"id": "s1", "kind": "narration", "visual": "the Prophet riding a camel", "lines": [{"en": "x", "ar": "س"}]}]}
    assert any("never depicted" in i["problem"] for i in content_checks(sb))


def test_content_checks_block_typed_sacred_text():
    sb = {"sources": [], "segments": [{"id": "s1", "kind": "narration", "visual": "",
                                       "lines": [{"en": "x", "ar": "قُلْ هُوَ ٱللَّهُ أَحَدٌ"}]}]}
    assert any("fully-vowelled" in i["problem"] for i in content_checks(sb))


@NET
def test_quran_cross_source():
    from studio.sources import verify_quran
    v = verify_quran("q", "3:134")[0]
    assert v.passed and norm_ar(v.arabic).startswith(norm_ar("ٱلَّذِينَ"))


@NET
def test_fake_hadith_excerpt_rejected():
    from studio.sources import verify_hadith
    v = verify_hadith("h", "bukhari", 6114, "لَيْسَ الشَّدِيدُ بِالْقُوَّةِ الْكَبِيرَةِ", "The strong is the one who lifts heavy things easily")
    assert not v.passed


@NET
def test_weak_hadith_rejected():
    from studio.sources import verify_hadith
    v = verify_hadith("h", "ibnmajah", 224, "طَلَبُ الْعِلْمِ فَرِيضَةٌ عَلَى كُلِّ مُسْلِمٍ",
                      "Seeking knowledge is a duty upon every Muslim")
    assert not v.passed
    assert any(c.name == "authentic_grade" and not c.passed for c in v.checks)


def test_hamza_spelling_variant_only():
    assert norm_ar("لِءَابَآئِهِمْ") == norm_ar("لِـَٔابَآئِهِمْ")
    assert norm_ar("لِءَابَآئِهِمْ") != norm_ar("لِأَبَآئِهِمْ")
    assert norm_ar("﻿بِسْمِ") == norm_ar("بِسْمِ")


def test_basmala_recognised_with_idgham_shadda():
    from studio.quran_series import _starts_with_basmala
    assert _starts_with_basmala("بِّسْمِ ٱللَّهِ ٱلرَّحْمَٰنِ ٱلرَّحِيمِ إِنَّآ أَنزَلْنَٰهُ فِى لَيْلَةِ ٱلْقَدْرِ")
    assert _starts_with_basmala("بِسْمِ ٱللَّهِ ٱلرَّحْمَٰنِ ٱلرَّحِيمِ قُلْ هُوَ ٱللَّهُ أَحَدٌ")
    assert not _starts_with_basmala("إِنَّآ أَنزَلْنَٰهُ فِى لَيْلَةِ ٱلْقَدْرِ")


def test_small_yaa_sign_and_hamza_with_dagger_alef():
    assert norm_ar("ٱلنَّبِيِّۦنَ") == norm_ar("ٱلنَّبِيِّۧنَ")          # small yeh vs small high yeh
    assert norm_ar("ٱلنَّبِيِّۦنَ") != norm_ar("ٱلنَّبِيِّنَ")           # dropping the sign still differs
    assert norm_ar("ٱلْـَٰٔنَ") == norm_ar("ٱلْءَٰنَ")                    # hamza above tatweel, dagger alef between
    assert norm_ar("يَٰصَىٰحِبَىِ") != norm_ar("يَٰصَٰحِبَىِ")             # a real extra letter is still a difference


def test_same_quran_text_rules():
    from studio.quran_series import _same_quran_text
    from studio.sources import TAJWEED_ANNOTATIONS
    strip = str.maketrans("", "", TAJWEED_ANNOTATIONS)
    assert _same_quran_text("يُحْۦِىَ", "يُحِْۦىَ", strip) == (True, False)          # marks in another order
    assert _same_quran_text("مِنۢ بَعْدَمَا", "مِنۢ بَعْدَ مَا", strip) == (True, True)  # word joining only
    assert _same_quran_text("يَٰصَىٰحِبَىِ", "يَٰصَٰحِبَىِ", strip)[0] is False       # extra letter
    assert _same_quran_text("يُحْيِى", "يُحْيِي", strip)[0] is False                 # different letter
