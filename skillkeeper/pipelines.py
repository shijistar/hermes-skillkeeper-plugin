"""The two reporting pipelines: background review and curator.

Both read the same append-only ledger, so they must agree on which entries are
already *settled* — committed and reported, or deliberately deferred. That bookkeeping
lives in ``ledger`` (``settle`` / ``advance_cursor``) and every commit goes through
``runtime.commit_now``, which normalises the injected committer.

A run never advances the watermark past an entry it did not settle: a session that
is still writing, or whose commit failed, keeps the cursor where it is and the
entry is retried by the next run.
"""
from __future__ import annotations

import concurrent.futures
import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import commit, config as config_mod, i18n, ledger, report

LOGGER = logging.getLogger(__name__)

PENDING_LIMIT = 20
CURSOR_SEMANTIC = "v2"
_ARCHIVE_ACTIONS = {"archive"}
_LANG_NAMES = {
    "en": "English",
    "zh-CN": "Simplified Chinese",
    "zh-TW": "Traditional Chinese",
    "zh-HK": "Traditional Chinese (Hong Kong)",
}

# One slot for every summary: a timed-out call keeps running, and a new thread per
# attempt would leak one per run whenever the provider stalls.
_LLM_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="skillkeeper-llm")
_LLM_LOCK = threading.Lock()
_LLM_INFLIGHT = 0
# Extra wall clock the caller waits past the per-attempt timeout: the host may be on its
# second or third fallback candidate and the note is still worth having.
_LLM_DEADLINE_MARGIN = 10.0


# --------------------------------------------------------------------------- #
# shared helpers
# --------------------------------------------------------------------------- #
def domain(entries: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The cursor domain: everything a background review or curator wrote."""
    return ledger.by_actor(list(entries), "curator")


def _review_view(entries: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return ledger.excluding_actions(list(entries), _ARCHIVE_ACTIONS)


def _parse_ts(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _at_or_after(value: Any, started: Any) -> bool:
    """Timestamp comparison that parses first and falls back to the raw strings."""
    left, right = _parse_ts(value), _parse_ts(started)
    if left is not None and right is not None:
        return left >= right
    text = str(value or "")
    if text and str(started or ""):
        LOGGER.warning("skillkeeper: unparsable timestamp %r; comparing as text", value)
    return text >= str(started or "")


def commit_allowed(runtime: Any) -> tuple[bool, bool]:
    """``(may_commit, skipped_because_not_a_repo)`` for ``git.mode``."""
    mode = str(config_mod.get(runtime.cfg, "git.mode", "auto"))
    if mode == "off":
        return False, False
    if mode == "on":
        return True, False
    if commit.is_git_repo(runtime.skills):
        return True, False
    LOGGER.info("skillkeeper: %s is not a git repository; reporting without committing", runtime.skills)
    return False, True


def recent_chat(runtime: Any) -> str | None:
    for session_id in reversed(runtime.recent_sessions()):
        chat = runtime._chat_resolver(str(session_id))
        if chat:
            return chat
    return None


def cursor_state(
    runtime: Any, data: Mapping[str, Any], domain: list[dict[str, Any]]
) -> tuple[str | None, list[str]]:
    """``(watermark, settled ids)``, migrating a 0.2.x cursor on first use.

    A 0.2.x watermark could be behind entries it had already reported, or ahead of
    entries it never handled; nothing in the ledger says which. Treating the history
    that exists at upgrade time as settled is the only choice that cannot replay it.
    The migration is persisted here, so a run that ends up with nothing to do still
    records it.
    """
    if data.get("cursor_semantic") == CURSOR_SEMANTIC:
        return (str(data.get("last_entry_id") or "") or None), list(data.get("settled_ids") or [])

    legacy = "last_entry_id" in data
    cursor: str | None = None
    settled: list[str] = []
    if legacy:
        # History counts as settled, except the sessions a 0.2.x run had deferred:
        # those entries were never committed and must still be carried.
        owed = {str(item) for item in data.get("pending_sessions") or []}
        if owed:
            settled = [
                str(entry.get("id"))
                for entry in domain
                if str((entry.get("evidence") or {}).get("session_id") or "") not in owed
            ]
            cursor = None
        else:
            cursor, settled = ledger.last_id(domain), []
        LOGGER.info("skillkeeper: migrating to cursor v2; existing history counts as settled")
    runtime.state.mutate(
        lambda stored: stored.update(
            last_entry_id=cursor, settled_ids=settled, cursor_semantic=CURSOR_SEMANTIC
        )
    )
    return cursor, settled


def _skill_states(skills: Path) -> dict[str, str]:
    """``{skill name: state}`` from ``.usage.json`` (best effort)."""
    try:
        data = json.loads((skills / ".usage.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, str] = {}
    for name, record in data.items():
        if isinstance(record, dict) and record.get("state"):
            out[str(name)] = str(record["state"])
    return out


def _transitions(previous: Mapping[str, str], current: Mapping[str, str]) -> list[str]:
    changes = []
    for name, state in current.items():
        before = previous.get(name)
        if before and before != state:
            changes.append(f"{name}: {before}→{state}")
    for name in previous:
        if name not in current:
            changes.append(f"{name}: {previous[name]}→gone")
    return changes[:6]


def _slot_note(runtime: Any, lang: str) -> str | None:
    """The report line that explains a summary which did not use its auxiliary slot.

    Printed with the note (or instead of it) so a host that refuses the task key — or reworded
    that refusal past the plugin's matcher — shows up in the report instead of only in a log.
    """
    from .bootstrap import STATUS_REFUSED, STATUS_UNMATCHED  # bootstrap imports this module

    status = getattr(runtime, "llm_status", None) or {}
    refused = status.pop(STATUS_REFUSED, "")
    unmatched = status.pop(STATUS_UNMATCHED, "")
    # The host's message ends with an em dash before its (truncated) explanation: drop it so the
    # report line does not stop on a dangling separator.
    reason = (refused or unmatched)[:120].strip().rstrip("—-").strip()
    if refused:
        return i18n.t("summary.slot_refused", lang, reason=reason)
    if unmatched:
        return i18n.t("summary.slot_unmatched", lang, reason=reason)
    return None


def _summarize(
    runtime: Any, analysis: report.Analysis, run: Any, lang: str
) -> tuple[str | None, str, str | None]:
    global _LLM_INFLIGHT
    if runtime._llm is None:
        return None, "llm disabled", None
    prompt = llm_prompt(analysis, run, lang)
    # The explicit timeout below wins over the one baked into the registered slot; the slot
    # copy still lets `auxiliary.skillkeeper_report.timeout` move the default for other callers.
    timeout = float(config_mod.get(runtime.cfg, "summary.llm_timeout_seconds", 35.0))
    with _LLM_LOCK:
        _LLM_INFLIGHT += 1
    future = _LLM_POOL.submit(runtime._llm, prompt, timeout)
    future.add_done_callback(_llm_done)
    try:
        # The inner timeout is per attempt; the host may still be walking its fallback
        # ladder when it expires. Give that ladder room, or the note is dropped exactly
        # when a slower provider was about to answer.
        text = future.result(timeout=timeout + _LLM_DEADLINE_MARGIN)
    except concurrent.futures.TimeoutError:
        LOGGER.info("skillkeeper: llm summary timed out; %d call(s) still running", _LLM_INFLIGHT)
        return None, "timeout", _slot_note(runtime, lang)
    except Exception as exc:  # noqa: BLE001 - any provider failure degrades to digest
        return None, str(exc)[:80], _slot_note(runtime, lang)
    return (str(text).strip() or None), ("" if text else "empty response"), _slot_note(runtime, lang)


def _llm_done(_future: Any) -> None:
    global _LLM_INFLIGHT
    with _LLM_LOCK:
        _LLM_INFLIGHT -= 1


# The model has to see the hunks to reorganise them: file names and headings alone leave it
# inventing the content. Bounded so one large rewrite cannot blow the call up.
_PROMPT_DIFF_CHARS = 6000


def llm_prompt(analysis: report.Analysis, run: Any, lang: str) -> str:
    language = _LANG_NAMES.get(lang, "English")
    lines = [
        f"Write the note a developer reads before the diff, in {language}.",
        "Reorganise the change for a human reader: keep every file path and every distinct edit,",
        "put related edits together, and do not invent a motive the diff does not show.",
        "Length is yours to judge - no fixed sentence count, no fixed number of points.",
        "",
    ]
    used = 0
    for item in analysis.files:
        lines.append(f"## {item.rel} (+{item.added}/-{item.removed})")
        for heading in item.headings[:6]:
            lines.append(f"- {heading}")
        if used >= _PROMPT_DIFF_CHARS:
            continue
        lines.append("```diff")
        for line in item.diff_lines:
            if used >= _PROMPT_DIFF_CHARS:
                lines.append("(truncated)")
                break
            lines.append(line)
            used += len(line)
        lines.append("```")
    for event in (run.memory if run is not None else ()):
        if not event.staged:
            lines.append(f"- {event.target} memory: {event.text[:200]}")
    return "\n".join(lines)


def rerun_summary(runtime: Any, sha: str, lang: str) -> str:
    """Write the summary for one commit on demand, through the same prompt and slot.

    A report's summary can fail (or be disabled and later wanted); this is the manual route. It
    runs inline because the host runs plugin commands without an answer deadline — the wait is
    the caller's own request, not a turn blocked behind them.
    """
    if runtime._llm is None:
        return i18n.t("summary.unavailable", lang)
    analysis = report.from_git(runtime.skills, sha)
    if not analysis.files:
        return i18n.t("summary.no_files", lang, sha=sha[:12])
    timeout = float(config_mod.get(runtime.cfg, "summary.llm_timeout_seconds", 35.0))
    try:
        text = runtime._llm(llm_prompt(analysis, None, lang), timeout)
    except Exception as exc:  # noqa: BLE001 - the command reports it; reports are untouched
        return i18n.t("summary.failed", lang, reason=str(exc)[:160])
    return (text or "").strip() or i18n.t("summary.empty", lang)


def _notify(runtime: Any, chat_id: str | None, text: str, *, kind: str) -> None:
    enabled = bool(config_mod.get(runtime.cfg, f"notify.{kind}", True))
    if not chat_id:
        LOGGER.info("skillkeeper: no Feishu chat for this %s report; not sent", kind)
        return
    if not enabled:
        LOGGER.info("skillkeeper: notify.%s = false; report not sent", kind)
        return
    runtime._sender(chat_id, text)


# --------------------------------------------------------------------------- #
# review pipeline
# --------------------------------------------------------------------------- #
def run_review(runtime: Any, session_id: str) -> str | None:
    run = runtime.tracker.pop(session_id)
    runtime._run_started_at.pop(session_id, None)
    if run is None:
        return None
    runtime.reload_config()
    data = runtime.state.load()
    pending = [str(item) for item in data.get("pending_sessions") or []]
    pending_dropped = int(_as_number(data.get("pending_dropped")))
    entries = ledger.read_entries(runtime.ledger_path)
    cursor_view = domain(entries)
    cursor, settled = cursor_state(runtime, data, cursor_view)
    window = ledger.unsettled_window(cursor_view, cursor, settled)
    scoped = ledger.with_sessions(
        _review_view(window), {session_id} | set(pending)
    )
    if not scoped and not run.memory:
        return None

    changes = ledger.change_set(scoped, runtime.skills)
    message = _review_message(scoped, changes)
    allowed, no_repo = commit_allowed(runtime)
    result = commit.CommitResult(empty=True)
    if changes and allowed:
        result = runtime.commit_now(changes, message)

    analysis = report.analyse(scoped, runtime.skills, runtime.home)
    lang = runtime.language(session_id)
    llm_summary, fallback, llm_warning = (None, "", None)
    if analysis.files and report.summary_enabled(runtime.cfg):
        llm_summary, fallback, llm_warning = _summarize(runtime, analysis, run, lang)
    carried = sum(
        1
        for item in scoped
        if str((item.get("evidence") or {}).get("session_id") or "") in pending
    )
    text = report.render_review(
        runtime.cfg,
        lang,
        analysis,
        memory_items=[{"target": e.target, "text": e.text, "staged": e.staged} for e in run.memory],
        commit_sha=result.sha,
        pending=carried,
        llm_summary=llm_summary,
        fallback=fallback,
        llm_warning=llm_warning,
        no_repo=no_repo and bool(changes),
        commit_error=result.error,
        pending_dropped=pending_dropped,
    )
    chat_id = runtime._chat_resolver(session_id) or str(
        config_mod.get(runtime.cfg, "notify.force_chat", "") or ""
    )
    _notify(runtime, chat_id or recent_chat(runtime), text, kind="review")

    settled_ok = not changes or not allowed or result.ok
    handled = ledger.ids_of(scoped)
    handled_sessions = {
        str((entry.get("evidence") or {}).get("session_id") or "") for entry in scoped
    }
    base: dict[str, Any] = {
        "last_report": {"kind": "review", "text": text, "commit": result.sha, "session_id": session_id},
        "pending_dropped": 0,  # shown once, in the report above
        "cursor_semantic": CURSOR_SEMANTIC,
    }

    def apply(stored: dict[str, Any]) -> None:
        # Recompute from the state that is on disk *now*: another process may have
        # settled its own entries, or deferred a session, since this run read the file.
        if settled_ok:
            merged = ledger.settle(list(stored.get("settled_ids") or []), handled)
            new_cursor, remaining = ledger.advance_cursor(
                cursor_view, str(stored.get("last_entry_id") or "") or None, merged
            )
            # Clear only the sessions this run actually carried: anything another
            # process deferred in the meantime is still owed.
            pending_now = [str(item) for item in stored.get("pending_sessions") or []]
            kept_pending = [item for item in pending_now if item not in handled_sessions]
            stored.update(
                last_entry_id=new_cursor, settled_ids=remaining, pending_sessions=kept_pending
            )
        else:
            kept = [item for item in stored.get("pending_sessions") or [] if item != session_id]
            kept.append(session_id)
            dropped = max(0, len(kept) - PENDING_LIMIT)
            if dropped:
                LOGGER.warning("skillkeeper: dropping %d pending session(s) over the cap", dropped)
            stored["pending_sessions"] = kept[-PENDING_LIMIT:]
            base["pending_dropped"] = dropped
        stored.update(base)

    runtime.state.mutate(apply)
    return text


def _review_message(entries: list[dict[str, Any]], changes: Mapping[str, str | None]) -> str:
    skills = sorted({str(entry.get("skill") or "") for entry in entries} - {""})
    patched = sum(1 for entry in entries if entry.get("action") in {"patch", "edit", "write_file"})
    created = sum(1 for entry in entries if entry.get("action") == "create")
    removed = sum(1 for entry in entries if entry.get("action") in {"delete", "remove_file"})
    parts = [
        f"{patched} patch" if patched else "",
        f"{created} new" if created else "",
        f"{removed} removed" if removed else "",
    ]
    summary = ", ".join(part for part in parts if part) or "changes"
    names = ", ".join(skills[:4]) + ("…" if len(skills) > 4 else "")
    return (
        f"chore(skills): background review — {summary} ({names})\n\n"
        f"Auto-committed from .curator_ledger.jsonl ({len(entries)} entries; "
        "ledger may include concurrent entries)"
    )


# --------------------------------------------------------------------------- #
# curator pipeline
# --------------------------------------------------------------------------- #
def run_curator(runtime: Any, payload: Mapping[str, Any]) -> str | None:
    runtime.reload_config()
    run_dir = payload.get("run_dir") or ""
    run_json = Path(str(payload.get("run_json_path") or (Path(str(run_dir)) / "run.json")))
    record: dict[str, Any] = {}
    try:
        record = json.loads(run_json.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        LOGGER.warning("skillkeeper: cannot read %s: %s", run_json, exc)
    counts = dict(record.get("auto_transitions") or {})
    started = str(record.get("started_at") or "")

    data = runtime.state.load()
    entries = ledger.read_entries(runtime.ledger_path)
    cursor_view = domain(entries)
    cursor, settled = cursor_state(runtime, data, cursor_view)
    window = ledger.unsettled_window(cursor_view, cursor, settled)
    retry = {str(item) for item in data.get("curator_retry") or []}
    window_unknown = not started
    if window_unknown:
        # Without a window the run would commit the whole history; report only.
        LOGGER.warning("skillkeeper: %s has no started_at; reporting without committing", run_json)
        window = []
    else:
        window = [
            entry
            for entry in window
            if _at_or_after(entry.get("ts"), started) or str(entry.get("id") or "") in retry
        ]

    changes = ledger.change_set(window, runtime.skills)
    state_file = runtime.skills / ".curator_state"
    if window and state_file.exists():
        changes[".curator_state"] = commit.sha256_file(state_file)
    allowed, no_repo = commit_allowed(runtime)
    result = commit.CommitResult(empty=True)
    if changes and allowed:
        result = runtime.commit_now(changes, _curator_message(counts, record))

    # Re-read after the commit: another process may have finished a curator run while
    # this one was committing, and the run number must not go backwards.
    fresh = runtime.state.load()
    previous = dict(fresh.get("curator_states") or {})
    current = _skill_states(runtime.skills)
    transitions = _transitions(previous, current)
    sessions = runtime.recent_sessions()
    lang = runtime.language(sessions[-1] if sessions else "")
    run_number = int(_as_number(fresh.get("curator_run_count"))) + 1
    text = report.render_curator(
        lang,
        run_number=run_number,
        duration=f"{_as_number(record.get('duration_seconds')):.1f}s",
        counts=counts,
        transitions=transitions,
        consolidated=list(record.get("consolidated") or [])[:3],
        llm_summary=(
            record.get("llm_summary")
            if record.get("llm_summary") != "skipped (consolidation off)"
            else None
        ),
        llm_error=record.get("llm_error"),
        commit_sha=result.sha,
        no_repo=no_repo and bool(changes),
        window_unknown=window_unknown,
        commit_error=result.error,
    )
    chat_id = str(config_mod.get(runtime.cfg, "notify.force_chat", "") or "") or recent_chat(runtime)
    _notify(runtime, chat_id, text, kind="curator")

    updates: dict[str, Any] = {
        "curator_states": current,
        "curator_run_count": run_number,
        "cursor_semantic": CURSOR_SEMANTIC,
        "last_report": {"kind": "curator", "text": text, "commit": result.sha},
    }
    handled = ledger.ids_of(window)
    committed = not changes or not allowed or result.ok

    def apply(stored: dict[str, Any]) -> None:
        # Recompute against the on-disk state, and never wipe what an earlier failed
        # run still owes when this run had no window to look at.
        retry_now = {str(item) for item in stored.get("curator_retry") or []}
        updates["curator_run_count"] = max(int(_as_number(stored.get("curator_run_count"))) + 1, run_number)
        if committed:
            merged = ledger.settle(list(stored.get("settled_ids") or []), handled)
            new_cursor, remaining = ledger.advance_cursor(
                cursor_view, str(stored.get("last_entry_id") or "") or None, merged
            )
            stored.update(last_entry_id=new_cursor, settled_ids=remaining)
            # Same rule as the review pipeline: a debt another process recorded after
            # we read the state is not ours to clear. With no window this run
            # considered nothing at all.
            done = set(handled)
            stored["curator_retry"] = sorted(item for item in retry_now if item not in done)
            stored.update(updates)
        else:
            stored["curator_retry"] = ledger.settle(sorted(retry_now), handled)
            stored.update(updates)

    runtime.state.mutate(apply)
    return text


def _as_number(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _curator_message(counts: Mapping[str, Any], record: Mapping[str, Any]) -> str:
    stale = counts.get("marked_stale", 0)
    archived = counts.get("archived", 0)
    consolidated = len(record.get("consolidated") or [])
    return (
        f"chore(curator): {stale} stale, {archived} archived, {consolidated} consolidated\n\n"
        "Auto-committed from .curator_ledger.jsonl (ledger may include concurrent entries)"
    )
