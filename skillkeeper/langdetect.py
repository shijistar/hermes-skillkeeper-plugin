"""Script-level language detection for the ``auto`` language mode.

Only two questions are answered here: "is this Chinese at all?" and "which
Chinese variant does the script suggest?". Vocabulary and grammar are out of
scope — a short ambiguous message returns ``None`` so the caller keeps whatever
it remembered for that session.

The tables are generated once from Unihan's kSimplifiedVariant set (see the
``source`` key in ``data/zh_variants.json``) and shipped with the plugin, so
detection never needs a network call or a Hermes import.
"""
from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path

LOGGER = logging.getLogger(__name__)

DATA = Path(__file__).with_name("data") / "zh_variants.json"
SAMPLE_CHARS = 200


@lru_cache(maxsize=1)
def _tables() -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
    try:
        raw = json.loads(DATA.read_text(encoding="utf-8"))
        return (
            frozenset(raw.get("traditional_only", "")),
            frozenset(raw.get("cantonese_strong", "")),
            frozenset(raw.get("cantonese_weak", "")),
        )
    except (OSError, ValueError):
        LOGGER.error("skillkeeper: cannot load %s; auto detection disabled", DATA)
        return frozenset(), frozenset(), frozenset()


def is_cjk(ch: str) -> bool:
    code = ord(ch)
    return (
        0x3400 <= code <= 0x4DBF
        or 0x4E00 <= code <= 0x9FFF
        or 0xF900 <= code <= 0xFAFF
        or 0x20000 <= code <= 0x2FA1F
    )


def has_cjk(text: str) -> bool:
    return any(is_cjk(ch) for ch in (text or "")[:SAMPLE_CHARS])


def classify(text: str) -> str | None:
    """Return ``en`` / ``zh-HK`` / ``zh-TW``, or ``None`` when the script says nothing."""
    sample = (text or "")[:SAMPLE_CHARS]
    if not any(is_cjk(ch) for ch in sample):
        return "en"
    traditional, strong, weak = _tables()
    if any(ch in strong for ch in sample):
        return "zh-HK"
    if sum(1 for ch in sample if ch in weak) >= 2:
        return "zh-HK"
    if any(ch in traditional for ch in sample):
        return "zh-TW"
    return None
