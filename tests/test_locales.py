"""Locales: every language file must carry the same keys, and no empty copy."""
from __future__ import annotations

import json
from pathlib import Path

LOCALES = Path(__file__).resolve().parent.parent / "skillkeeper" / "locales"
LANGUAGES = ("en", "zh-CN", "zh-TW", "zh-HK")


def load(language: str) -> dict[str, str]:
    return json.loads((LOCALES / f"{language}.json").read_text(encoding="utf-8"))


def test_every_language_has_the_same_keys() -> None:
    keys = {language: set(load(language)) for language in LANGUAGES}
    reference = keys["en"]
    for language, present in keys.items():
        assert present == reference, f"{language}: {sorted(reference ^ present)}"


def test_no_empty_or_unformatted_key() -> None:
    for language in LANGUAGES:
        for key, value in load(language).items():
            assert key == key.strip() and value.strip(), f"{language}: {key}"


def test_placeholders_match_english() -> None:
    import re

    pattern = re.compile(r"\{(\w+)\}")

    def placeholders(text: str) -> set[str]:
        return set(pattern.findall(text))

    reference = {key: placeholders(value) for key, value in load("en").items()}
    for language in LANGUAGES:
        for key, value in load(language).items():
            assert placeholders(value) == reference[key], f"{language}: {key}"
