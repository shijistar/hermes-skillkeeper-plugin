"""Minimal message catalogue: one JSON file per language, English as the fallback."""
from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger(__name__)

LOCALES = Path(__file__).with_name("locales")
SUPPORTED = ("en", "zh-CN", "zh-TW", "zh-HK")
_FALLBACK = "en"


@lru_cache(maxsize=8)
def catalog(lang: str) -> dict[str, str]:
    path = LOCALES / f"{lang}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        LOGGER.warning("skillkeeper: cannot load locale %s: %s", path, exc)
        return {}


def chain(lang: str) -> tuple[str, ...]:
    """``zh`` -> ``zh-CN`` -> ``en``; unknown languages fall straight back to English."""
    base = (lang or "").strip()
    if base in SUPPORTED:
        return (base, _FALLBACK) if base != _FALLBACK else (_FALLBACK,)
    if base.lower().startswith("zh"):
        return ("zh-CN", _FALLBACK)
    return (_FALLBACK,)


def t(key: str, lang: str, **kwargs: Any) -> str:
    for candidate in chain(lang):
        template = catalog(candidate).get(key)
        if template:
            try:
                return template.format(**kwargs)
            except (KeyError, IndexError, ValueError):
                return template
    return key
