"""Per-session language memory.

Hermes does not track the language a user writes in, so the plugin remembers its
own classification per session. ``observe`` runs inside the unbounded
``pre_llm_call`` hook — on the agent thread, where any I/O would delay the turn —
so it only touches an in-process dict and sets a dirty flag. The worker thread
calls :meth:`flush`, which is the only writer.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

LOGGER = logging.getLogger(__name__)

STATE_KEY = "langs"
MAX_ENTRIES = 500
TTL_SECONDS = 30 * 24 * 3600


def _entry_key(session_id: str) -> str:
    return f"lang:session:{session_id}"


class LanguageMemory:
    def __init__(self, store: Any, clock: Callable[[], float] = time.time) -> None:
        self._store = store
        self._clock = clock
        self._lock = threading.RLock()
        self._entries: dict[str, dict[str, Any]] = {}
        self._dirty = False
        self._load()

    # -- public API ---------------------------------------------------------
    def get(self, session_id: str) -> str | None:
        if not session_id:
            return None
        with self._lock:
            entry = self._entries.get(_entry_key(session_id))
            if not entry:
                return None
            if self._clock() - float(entry.get("ts", 0)) > TTL_SECONDS:
                return None
            lang = entry.get("lang")
            return lang if isinstance(lang, str) else None

    def observe(self, session_id: str, lang: str | None) -> None:
        """Record one sample. ``None`` means "no discriminative information"."""
        if not session_id or not lang:
            return
        with self._lock:
            key = _entry_key(session_id)
            now = self._clock()
            entry = self._entries.get(key)
            if entry is not None and now - float(entry.get("ts", 0)) > TTL_SECONDS:
                # An expired entry must not seed the debounce counters of a new sample.
                self._entries.pop(key, None)
                entry = None
            if entry is None:
                self._entries[key] = {"lang": lang, "ts": now, "cand": "", "count": 0}
                self._dirty = True
            elif entry.get("lang") == lang:
                entry["ts"] = now
                entry["cand"] = ""
                entry["count"] = 0
            elif lang == "en":
                # Never let an English sample displace a Chinese memory. Injected
                # system text (notifications, tool output) also reaches
                # pre_llm_call, and one stray English paragraph used to pin the
                # session to English for 30 days.
                entry["ts"] = now
            elif entry.get("lang") == "en":
                entry.update({"lang": lang, "ts": now, "cand": "", "count": 0})
                self._dirty = True
            elif entry.get("cand") == lang:
                entry["count"] = int(entry.get("count", 0)) + 1
                entry["ts"] = now
                if entry["count"] >= 2:  # switch only after two samples agree
                    entry.update({"lang": lang, "cand": "", "count": 0})
                    self._dirty = True
            else:
                entry.update({"cand": lang, "count": 1})

    def flush(self) -> bool:
        """Persist pending changes; returns True when something was written."""
        with self._lock:
            if not self._dirty:
                return False
            now = self._clock()
            fresh = {
                key: value
                for key, value in self._entries.items()
                if now - float(value.get("ts", 0)) <= TTL_SECONDS
            }
            if len(fresh) > MAX_ENTRIES:
                keep = sorted(fresh.items(), key=lambda item: float(item[1].get("ts", 0)), reverse=True)
                fresh = dict(keep[:MAX_ENTRIES])
            self._entries = fresh
            self._dirty = False
        try:
            def merge(data: dict[str, Any]) -> None:
                # Another Hermes process may have learned a language since we loaded;
                # merge per session and keep the newer sample.
                current = dict(data.get(STATE_KEY) or {})
                for key, value in fresh.items():
                    old = current.get(key)
                    if not isinstance(old, dict) or float(value.get("ts", 0)) >= float(old.get("ts", 0)):
                        current[key] = value
                data[STATE_KEY] = current

            self._store.mutate(merge)
            if not self._store.last_write_ok:
                # Not on disk: keep the samples so the next flush retries them.
                with self._lock:
                    self._dirty = True
                return False
            return True
        except Exception:  # noqa: BLE001 - a language hint must never break anything
            LOGGER.warning("skillkeeper: cannot persist language memory", exc_info=True)
            return False

    # -- internals ----------------------------------------------------------
    def _load(self) -> None:
        try:
            raw = self._store.load().get(STATE_KEY) or {}
        except Exception:  # noqa: BLE001
            LOGGER.warning("skillkeeper: cannot read language memory", exc_info=True)
            raw = {}
        with self._lock:
            self._entries = {str(k): v for k, v in raw.items() if isinstance(v, dict)}
