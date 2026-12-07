"""Read the skill audit ledger and turn entries into a set of paths to commit.

The ledger is append-only JSONL; every entry carries ``actor`` and ``before`` /
``after`` lists of ``{"path": <absolute>, "sha256": <content digest>}``.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Iterable

LOGGER = logging.getLogger(__name__)


def read_entries(path: Path | str) -> list[dict[str, Any]]:
    """All well-formed entries, oldest first. Never raises."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    except OSError as exc:
        LOGGER.warning("skillkeeper: cannot read ledger %s: %s", path, exc)
        return []
    entries: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("id"):
            entries.append(entry)
    return entries


def entries_after(entries: list[dict[str, Any]], last_id: str | None) -> list[dict[str, Any]]:
    """Entries newer than ``last_id``. A trimmed/unknown id means "everything"."""
    if not last_id:
        return list(entries)
    for index, entry in enumerate(entries):
        if entry.get("id") == last_id:
            return entries[index + 1 :]
    return list(entries)


def by_actor(entries: Iterable[dict[str, Any]], actor: str) -> list[dict[str, Any]]:
    return [entry for entry in entries if entry.get("actor") == actor]


def with_sessions(entries: Iterable[dict[str, Any]], sessions: set[str]) -> list[dict[str, Any]]:
    """Keep entries whose evidence carries one of *sessions* (empty set = keep all)."""
    if not sessions:
        return list(entries)
    kept = []
    for entry in entries:
        evidence = entry.get("evidence") or {}
        if str(evidence.get("session_id") or "") in sessions:
            kept.append(entry)
    return kept


def excluding_actions(entries: Iterable[dict[str, Any]], actions: set[str]) -> list[dict[str, Any]]:
    return [entry for entry in entries if entry.get("action") not in actions]


def _rel(path_value: Any, repo_root: Path) -> str | None:
    if not path_value:
        return None
    absolute = os.path.realpath(str(path_value))
    root = os.path.realpath(str(repo_root))
    if absolute == root:
        return None
    prefix = root + os.sep
    if not absolute.startswith(prefix):
        return None
    return os.path.relpath(absolute, root)


def change_set(entries: Iterable[dict[str, Any]], repo_root: Path) -> dict[str, str | None]:
    """``relative path -> expected sha256`` (``None`` = the path must be removed).

    Later entries win, so a delete followed by a re-create ends up present, and a
    patch followed by a delete ends up removed.
    """
    changes: dict[str, str | None] = {}
    for entry in entries:
        for item in entry.get("before") or []:
            if not isinstance(item, dict):
                continue
            rel = _rel(item.get("path"), repo_root)
            if rel:
                changes[rel] = None
        for item in entry.get("after") or []:
            if not isinstance(item, dict):
                continue
            rel = _rel(item.get("path"), repo_root)
            sha = str(item.get("sha256") or "")
            if rel and sha:
                changes[rel] = sha
    return changes


def last_id(entries: list[dict[str, Any]]) -> str | None:
    return entries[-1].get("id") if entries else None
