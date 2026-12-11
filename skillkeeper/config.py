"""Configuration for the skillkeeper plugin: defaults, loading, validation.

Everything is plain dicts (no dataclasses) so tests and the hook paths stay cheap.
"""
from __future__ import annotations

import copy
import logging
import tomllib
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger(__name__)

DEFAULTS: dict[str, Any] = {
    # diff   : the raw diff — complete, ugly
    # digest : file list + headings — readable, incomplete
    "content": {
        "mode": "diff",
        # unified : a changed line appears twice, once with - and once with +
        # word    : a replaced pair is one line with [-old-]{+new+}; long rewrites fall back
        "diff": {"style": "unified", "max_lines_per_file": 40, "max_lines_total": 120},
    },
    # One switch for "let the model reorganise the body into prose"; the body itself is
    # still shown underneath, so a failed call costs nothing but the note.
    "summary": {"enabled": True, "reasoning": "off", "llm_timeout_seconds": 35.0},
    "notify": {
        "review": True,
        "curator": True,
        "force_chat": "",
        "include_content": True,
        "language": "auto",  # auto | en | zh-CN | zh-TW | zh-HK
    },
    "git": {"mode": "auto"},
    # Turn on to log every hook the plugin sees (which hook, whether Hermes thinks it is
    # inside a background review, the thread name). Costs one INFO line per tool call.
    "debug": {"hooks": False},  # auto | on | off — auto skips committing when skills is not a repo
    # auto | thread | idle
    "completion": {
        "mode": "auto",
        "idle_seconds": 20.0,
        # Ledger sweep: a safety net for reviews whose hooks never reached the plugin
        # (bounded hooks run on a throwaway worker thread). 0 disables the sweep.
        "sweep_seconds": 30.0,
        "sweep_grace_seconds": 90.0,
        # Only look this far back: a fresh state sees the whole ledger as unsettled and
        # sweeping years of history would stall the thread.
        "sweep_max_age_seconds": 3600.0,
    },
}

_CONTENT_MODES = {"diff", "digest"}
_DIFF_STYLES = {"unified", "word"}
_LANGUAGES = {"auto", "en", "zh-CN", "zh-TW", "zh-HK"}
_COMPLETION_MODES = {"auto", "thread", "idle"}
# off     : no thinking at all — the fastest and the only stable setting on a busy gateway
# default : whatever the provider does when asked nothing (varies per model, can be slow)
# minimal..high : ask for that effort; on some gateways "medium" thinks longer than "default"
_REASONING_LEVELS = {"off", "default", "minimal", "low", "medium", "high"}


def _merge(base: dict[str, Any], override: Any) -> dict[str, Any]:
    out = copy.deepcopy(base)
    if not isinstance(override, dict):
        return out
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def _one_of(value: Any, allowed: set[str], fallback: str) -> str:
    text = str(value or "").strip()
    return text if text in allowed else fallback


def _number(value: Any, fallback: float, *, minimum: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    return number if number >= minimum else fallback


def _flag(value: Any, fallback: bool) -> bool:
    return value if isinstance(value, bool) else fallback


def _table(parent: dict[str, Any], key: str) -> dict[str, Any]:
    """The sub-table at *key*, replacing a scalar a hand edit left there.

    ``content = "diff"`` is valid TOML and would otherwise reach ``content.get(...)`` as a
    string — an ``AttributeError`` at plugin construction, which takes the whole plugin down.
    """
    value = parent.get(key)
    if not isinstance(value, dict):
        value = {}
        parent[key] = value
    return value


def validate(cfg: dict[str, Any]) -> dict[str, Any]:
    """Coerce a merged config into the shapes the runtime assumes (never raises)."""
    defaults = DEFAULTS
    content = _table(cfg, "content")
    content["mode"] = _one_of(content.get("mode"), _CONTENT_MODES, defaults["content"]["mode"])
    diff = _table(content, "diff")
    diff["style"] = _one_of(diff.get("style"), _DIFF_STYLES, "unified")
    diff["max_lines_per_file"] = int(_number(diff.get("max_lines_per_file"), 40, minimum=0))
    diff["max_lines_total"] = int(_number(diff.get("max_lines_total"), 120, minimum=0))

    summary = _table(cfg, "summary")
    summary["enabled"] = _flag(summary.get("enabled"), True)
    summary["reasoning"] = _one_of(summary.get("reasoning"), _REASONING_LEVELS, "off")
    summary["llm_timeout_seconds"] = _number(summary.get("llm_timeout_seconds"), 35.0, minimum=0.01)

    notify = _table(cfg, "notify")
    notify["review"] = _flag(notify.get("review"), True)
    notify["curator"] = _flag(notify.get("curator"), True)
    notify["include_content"] = _flag(notify.get("include_content"), True)
    notify["force_chat"] = str(notify.get("force_chat") or "").strip()
    notify["language"] = _one_of(notify.get("language"), _LANGUAGES, "auto")

    git = _table(cfg, "git")
    git["mode"] = _one_of(git.get("mode"), {"auto", "on", "off"}, "auto")

    completion = _table(cfg, "completion")
    completion["mode"] = _one_of(completion.get("mode"), _COMPLETION_MODES, "auto")
    completion["idle_seconds"] = _number(completion.get("idle_seconds"), 20.0, minimum=1.0)
    return cfg


def load(path: Path | str | None, *, previous: dict[str, Any] | None = None) -> dict[str, Any]:
    """Load ``config.toml`` (missing file -> defaults; broken file -> *previous*).

    ``previous`` is what a running plugin passed in: a syntax error in a hand edit
    must not silently reset every option to its default. Never raises.
    """
    data: Any = {}
    if path:
        try:
            data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {}
        except (OSError, ValueError) as exc:
            LOGGER.warning("skillkeeper: cannot read config %s: %s", path, exc)
            if previous is not None:
                return copy.deepcopy(previous)
            data = {}
    try:
        return validate(_merge(DEFAULTS, data))
    except Exception as exc:  # noqa: BLE001 - a config shape must never block load
        LOGGER.warning("skillkeeper: cannot validate config %s: %s", path, exc)
        if previous is not None:
            return copy.deepcopy(previous)
        return copy.deepcopy(DEFAULTS)


def get(cfg: dict[str, Any], dotted: str, default: Any = None) -> Any:
    """Read ``"content.diff.max_lines_total"`` out of a nested dict."""
    node: Any = cfg
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def render_default_config() -> str:
    """Commented config written once by ``post-install.sh`` (never overwrites)."""
    return """\
# skillkeeper — precise, ledger-driven auto-commit for the skills library.
# Every key can be changed at runtime; `/skillkeeper config` prints the values
# actually in effect (default vs config.toml) plus the last auto decision.

[content]
# diff   : the raw diff — complete, but long and hard to read
# digest : file list + headings — readable, but only the skeleton
mode = "diff"

[content.diff]
# unified : a changed line appears twice, once with "-" and once with "+"
# word    : a replaced pair is shown as one line with [-old-]{+new+}; a full rewrite
#           falls back to the two-line form because the marks stop helping
style = "unified"
# 0 = no limit (both the per-file and the total cap)
max_lines_per_file = 40
max_lines_total = 120

[summary]
# Let the model reorganise the body above into prose, in the session's language.
# The body is still shown underneath, so a failed call only costs the note.
enabled = true
# How much the model is allowed to think before writing the note.
# off     : no thinking — fastest, and the only setting that stayed stable in testing
# default : leave it to the provider (some models then think for 30-90s here)
# minimal | low | medium | high : ask for that effort explicitly (gateway-dependent;
#           "medium" measured slower than "default" on opencode-go)
# Needs the host's auxiliary-task slot; on a host without it this key is ignored.
reasoning = "off"
# Wall-clock cap, including time spent waiting for an auxiliary concurrency slot.
# Below ~25 a cold provider queue reports "timeout" and the note is dropped.
llm_timeout_seconds = 35.0

[notify]
review = true
curator = true
# Empty = the most recently active Feishu conversation.
force_chat = ""
# Whether the message shows skill/memory text (turn off for shared group chats).
include_content = true
# auto | en | zh-CN | zh-TW | zh-HK
# auto samples the user's own messages per session (Latin -> en, traditional-only
# glyphs -> zh-TW, Cantonese glyphs -> zh-HK, plain Chinese -> zh-CN).
language = "auto"

[git]
# auto : commit when the skills directory is a git repository, otherwise report only
# on   : always try to commit (log a warning when the directory is not a repository)
# off  : never commit; reports still go out
mode = "auto"

[completion]
# auto   : review thread when available, quiet gap otherwise
# idle   : always the quiet gap (use when an upgrade renames the review thread)
# thread : review thread only; memory-only runs then wait for the 15-minute cap
mode = "auto"
idle_seconds = 20.0
"""
