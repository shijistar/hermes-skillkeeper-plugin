"""The ledger sweep: the safety net for reviews whose hooks never reached us.

Kept apart from ``bootstrap`` so the hook wiring stays readable; everything here is
driven by one daemon thread that ``start`` installs once per loaded plugin.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from . import config as config_mod, ledger, pipelines

LOGGER = logging.getLogger("hermes_plugins.skillkeeper.skillkeeper.sweep")


def start(runtime: Any) -> None:
    """Start the one safety-net thread (idempotent)."""
    interval = float(config_mod.get(runtime.cfg, "completion.sweep_seconds", 30.0) or 0)
    if interval <= 0 or runtime._closed or runtime._sweeper is not None:
        return
    runtime._sweeper = threading.Thread(
        target=_loop, args=(runtime, interval), name="skillkeeper-sweep", daemon=True
    )
    runtime._sweeper.start()


def _loop(runtime: Any, interval: float) -> None:
    while not runtime._stop.wait(interval):
        try:
            sweep(runtime)
        except Exception:  # noqa: BLE001 - the net must never take the process down
            LOGGER.exception("skillkeeper: ledger sweep failed")


def sweep(runtime: Any) -> None:
    """Commit review/curator entries no hook claimed.

    Hooks are the fast path, but ``post_tool_call`` is a *bounded* hook: Hermes runs it on a
    throwaway worker thread with no review thread to watch, and some review writes never
    raise a lifecycle event at all. The ledger is the record of what was written, so this
    re-reads it and finishes any session whose entries are older than the grace period and
    still unsettled.
    """
    if runtime._closed:
        return
    try:
        stat = runtime.ledger_path.stat()
    except OSError:
        return
    # No "unchanged file" shortcut: an entry appended during the last tick is younger than
    # the grace period and only becomes eligible later, with the file untouched.
    runtime._ledger_seen = (stat.st_mtime_ns, stat.st_size)

    data = runtime.state.load()
    settled = {str(item) for item in data.get("settled_ids") or []}
    grace = float(config_mod.get(runtime.cfg, "completion.sweep_grace_seconds", 90.0))
    max_age = float(config_mod.get(runtime.cfg, "completion.sweep_max_age_seconds", 3600.0))
    now = time.time()
    candidates: dict[str, float] = {}
    for entry in ledger.read_entries(runtime.ledger_path):
        if str(entry.get("actor") or "") != "curator":
            continue  # foreground edits (actor=agent) are never swept
        if str(entry.get("id") or "") in settled:
            continue
        if str(entry.get("action") or "") in pipelines._ARCHIVE_ACTIONS:
            continue  # the curator's own window owns archives
        ts = pipelines._parse_ts(entry.get("ts"))
        if ts is None:
            continue
        if now - ts.timestamp() > max_age:
            continue  # older than the sweep window: a hook problem here is moot
        session_id = str((entry.get("evidence") or {}).get("session_id") or "")
        if not session_id or runtime.tracker.has(session_id):
            continue  # no session (curator pass) or a hook is already tracking it
        # The grace period belongs to the session's newest entry: an aged entry must not
        # drag a review that is still writing into the commit.
        candidates[session_id] = max(ts.timestamp(), candidates.get(session_id, ts.timestamp()))
    for session_id in sorted(candidates, key=lambda item: candidates[item]):
        if now - candidates[session_id] < grace:
            continue  # still being written
        if runtime._closed:
            return
        LOGGER.info("skillkeeper: sweep is finishing session %s", session_id)
        runtime.tracker.on_skill(session_id, None)  # idle-mode run, no thread to watch
        runtime._run_started_at.setdefault(session_id, runtime.clock())
        runtime.finish_review(session_id)
