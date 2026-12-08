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
    "content": {
        "mode": "summary",  # diff | summary
        "diff": {"max_lines_per_file": 40, "max_lines_total": 120},
    },
    "summary": {
        "mode": "auto",  # auto | digest | llm
        "llm_timeout_seconds": 8.0,
        "llm_failure": "digest",  # digest | skip
        "auto": {"max_files": 2, "max_added_lines": 40, "max_block_chars": 1000},
    },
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

_CONTENT_MODES = {"diff", "summary"}
_SUMMARY_MODES = {"auto", "digest", "llm"}
_LLM_FAILURES = {"digest", "skip"}
_LANGUAGES = {"auto", "en", "zh-CN", "zh-TW", "zh-HK"}
_COMPLETION_MODES = {"auto", "thread", "idle"}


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


def validate(cfg: dict[str, Any]) -> dict[str, Any]:
    """Coerce a merged config into the shapes the runtime assumes (never raises)."""
    defaults = DEFAULTS
    content = cfg.setdefault("content", {})
    content["mode"] = _one_of(content.get("mode"), _CONTENT_MODES, defaults["content"]["mode"])
    diff = content.setdefault("diff", {})
    diff["max_lines_per_file"] = int(_number(diff.get("max_lines_per_file"), 40, minimum=1))
    diff["max_lines_total"] = int(_number(diff.get("max_lines_total"), 120, minimum=1))

    summary = cfg.setdefault("summary", {})
    summary["mode"] = _one_of(summary.get("mode"), _SUMMARY_MODES, "auto")
    summary["llm_failure"] = _one_of(summary.get("llm_failure"), _LLM_FAILURES, "digest")
    summary["llm_timeout_seconds"] = _number(summary.get("llm_timeout_seconds"), 8.0, minimum=0.01)
    auto = summary.setdefault("auto", {})
    auto["max_files"] = int(_number(auto.get("max_files"), 2, minimum=0))
    auto["max_added_lines"] = int(_number(auto.get("max_added_lines"), 40, minimum=0))
    auto["max_block_chars"] = int(_number(auto.get("max_block_chars"), 1000, minimum=0))

    notify = cfg.setdefault("notify", {})
    notify["review"] = _flag(notify.get("review"), True)
    notify["curator"] = _flag(notify.get("curator"), True)
    notify["include_content"] = _flag(notify.get("include_content"), True)
    notify["force_chat"] = str(notify.get("force_chat") or "").strip()
    notify["language"] = _one_of(notify.get("language"), _LANGUAGES, "auto")

    git = cfg.setdefault("git", {})
    git["mode"] = _one_of(git.get("mode"), {"auto", "on", "off"}, "auto")

    completion = cfg.setdefault("completion", {})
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
    return validate(_merge(DEFAULTS, data))


def get(cfg: dict[str, Any], dotted: str, default: Any = None) -> Any:
    """Read ``"summary.auto.max_files"`` out of a nested dict."""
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
# diff    : paste the raw diff (bounded by [content.diff])
# summary : render a summary (see [summary])
mode = "summary"

[content.diff]
max_lines_per_file = 40
max_lines_total = 120

[summary]
# digest : structured digest, no model call
# llm    : summarize with the active model
# auto   : decide per change using [summary.auto]
mode = "auto"
# Wall-clock cap, including time spent waiting for an auxiliary concurrency slot.
llm_timeout_seconds = 8.0
# digest | skip — what to do when the llm call times out or fails.
llm_failure = "digest"

[summary.auto]
# All three must hold to use digest; any breach selects llm.
# Line/block counts, not total characters: long paths and code fences inflate those.
max_files = 2
max_added_lines = 40
max_block_chars = 1000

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
