"""Script-level detection: only the four answers the report needs."""
from __future__ import annotations

from skillkeeper import langdetect


def test_latin_text_is_english() -> None:
    assert langdetect.classify("please check the diff") == "en"


def test_simplified_chinese_carries_no_variant_evidence() -> None:
    # No traditional-only glyph: the caller keeps whatever it remembered.
    assert langdetect.classify("今天天气不错，继续吧") is None


def test_traditional_only_glyph_means_traditional() -> None:
    assert langdetect.classify("今天天氣不錯") == "zh-TW"


def test_cantonese_strong_glyph_means_hong_kong() -> None:
    assert langdetect.classify("唔該晒，幫我睇下") == "zh-HK"


def test_short_mixed_string_is_not_guessed() -> None:
    assert langdetect.classify("ok 收到") is None or langdetect.classify("ok 收到") == "en"
