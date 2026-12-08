"""Orchestration: hook handlers, the completion worker, and the two pipelines."""
from __future__ import annotations

import concurrent.futures
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from . import commit, config as config_mod, i18n, ledger, notify, report, upstream
from .detect import CompletionTracker
from .state import StateStore

LOGGER = logging.getLogger(__name__)

POLL_INTERVAL = 0.2
MAX_WAIT_SECONDS = 15 * 60
TAIL_GRACE_SECONDS = 300


class Skillkeeper:
    def __init__(
        self,
        *,
        home: Path | str,
        plugin_dir: Path | str,
        ctx: Any = None,
        cfg: Mapping[str, Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sender: Callable[[str, str], Any] | None = None,
        committer: Callable[[Mapping[str, str | None], str], str | None] | None = None,
        llm: Callable[[str, float], str | None] | None = None,
        chat_resolver: Callable[[str], str | None] | None = None,
    ) -> None:
        self.home = Path(home)
        self.plugin_dir = Path(plugin_dir)
        self.skills = self.home / "skills"
        self.ledger_path = self.skills / ".curator_ledger.jsonl"
        self.cfg = dict(cfg) if cfg is not None else config_mod.load(self.plugin_dir / "config.toml")
        self.state = StateStore.from_context(ctx, self.home)
        self.clock = clock
        self.completion_mode = str(config_mod.get(self.cfg, "completion.mode", "auto"))
        idle_seconds = float(config_mod.get(self.cfg, "completion.idle_seconds", 20.0))
        if self.completion_mode == "thread":
            idle_seconds = float("inf")  # thread only; memory-only runs fall through to the 15-min cap
        self.tracker = CompletionTracker(idle_seconds=idle_seconds, clock=clock)
        self._sender = sender or (lambda chat, text: notify.send_text(chat, text, home=self.home))
        self._committer = committer or (
            lambda changes, message: commit.try_commit(
                self.skills, changes, message, hermes_home=self.home
            )
        )
        self._llm = llm
        self._chat_resolver = chat_resolver or (
            lambda session_id: notify.resolve_chat_id(session_id, home=self.home)
        )
        self._worker: threading.Thread | None = None
        self._stop = threading.Event()
        self._run_started_at: dict[str, float] = {}
        self._pending_curator: list[dict[str, Any]] = []
        self._upstream_lock = threading.Lock()
        self._upstream_started = False

    # -- hooks ----------------------------------------------------------
    def on_skill_event(self, *, session_id: str, thread: Any) -> None:
        if not session_id:
            return
        self._ensure_upstream_check()
        if str(config_mod.get(self.cfg, "completion.mode", "auto")) == "idle":
            thread = None  # forced quiet-gap detection (host renamed the review thread)
        self._run_started_at.setdefault(session_id, self.clock())
        self.tracker.on_skill(session_id, thread)
        self._ensure_worker()

    def on_memory_event(
        self, *, session_id: str, target: str, text: str, staged: bool = False
    ) -> None:
        if not session_id:
            return
        self._ensure_upstream_check()
        self._run_started_at.setdefault(session_id, self.clock())
        self.tracker.on_memory(session_id, target=target, text=text, staged=staged)
        self._ensure_worker()

    def on_curator_run(self, payload: Mapping[str, Any]) -> None:
        self._ensure_upstream_check()
        self._pending_curator.append(dict(payload))
        self._ensure_worker()

    # -- upstream seam check --------------------------------------------
    def _ensure_upstream_check(self) -> None:
        """Run the "did Hermes grow a public review hook?" probe once per process."""
        with self._upstream_lock:
            if self._upstream_started:
                return
            self._upstream_started = True
        threading.Thread(
            target=self._run_upstream_check, name="skillkeeper-upstream", daemon=True
        ).start()

    def _run_upstream_check(self) -> None:
        try:
            root = upstream.find_root(self.home)
            if root is None:
                return
            identity = upstream.identity(root)
            if not identity:
                return
            data = self.state.load()
            last = data.get("upstream_check") or {}
            same_install = str(last.get("identity") or "") == identity
            seams = list(last.get("seams") or []) if same_install else []
            if not same_install:
                seams = upstream.public_seams(upstream.scan(root))
            LOGGER.info(
                "skillkeeper: upstream seam check (%s) -> %s",
                identity[:24],
                ", ".join(seams) or "none",
            )
            notified = bool(last.get("notified")) and same_install
            if seams and not notified:
                chat_id = str(config_mod.get(self.cfg, "notify.force_chat", "") or "") or self._recent_chat()
                if chat_id:
                    lang = str(config_mod.get(self.cfg, "notify.language", "auto"))
                    if lang == "auto":
                        lang = self._language("", data)
                    self._sender(chat_id, i18n.t("upstream.note", lang, seams=", ".join(seams)))
                    notified = True
                else:
                    LOGGER.info("skillkeeper: upstream seam found but no chat to notify")
            self.state.update(
                upstream_check={
                    "identity": identity,
                    "seams": seams,
                    "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                    "notified": notified,
                }
            )
        except Exception as exc:  # noqa: BLE001 - a probe must never disturb the hooks
            LOGGER.warning("skillkeeper: upstream seam check failed: %s", exc)

    # -- worker ---------------------------------------------------------
    def _ensure_worker(self) -> None:
        if self._worker and self._worker.is_alive():
            return
        self._stop.clear()
        self._worker = threading.Thread(target=self._loop, name="skillkeeper-worker", daemon=True)
        self._worker.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll()
            except Exception:  # noqa: BLE001 - the worker must survive anything
                LOGGER.warning("skillkeeper: poll failed", exc_info=True)
            time.sleep(POLL_INTERVAL)

    def stop(self) -> None:
        self._stop.set()

    def poll(self) -> None:
        for payload in list(self._pending_curator):
            self._pending_curator.remove(payload)
            self.run_curator(payload)
        now = self.clock()
        for session_id in self.tracker.ready_sessions():
            started = self._run_started_at.get(session_id, now)
            if now - started > MAX_WAIT_SECONDS:
                self._defer(session_id, reason="timeout")
                continue
            self.finish_review(session_id)

    # -- review pipeline ------------------------------------------------
    def finish_review(self, session_id: str) -> str | None:
        run = self.tracker.pop(session_id)
        self._run_started_at.pop(session_id, None)
        if run is None:
            return None
        data = self.state.load()
        cursor = data.get("last_entry_id")
        pending_sessions = set(data.get("pending_sessions") or [])
        entries = ledger.read_entries(self.ledger_path)
        scoped = ledger.excluding_actions(ledger.by_actor(entries, "curator"), {"archive"})
        scoped = ledger.with_sessions(scoped, {session_id} | pending_sessions)
        scoped = ledger.entries_after(scoped, cursor)
        if not scoped and not run.memory:
            return None

        changes = ledger.change_set(scoped, self.skills)
        message = self._review_message(scoped, changes)
        commit_sha = None
        allowed, no_repo = self._commit_allowed()
        if changes and allowed:
            commit_sha = self._committer(changes, message)

        analysis = report.analyse(scoped, self.skills, self.home)
        mode, reason = report.choose_mode(self.cfg, analysis)
        lang = self._language(session_id, data)
        auto_note = None
        if reason != "config":
            auto_note = i18n.t(
                "auto.note",
                lang,
                mode=mode,
                files=len(analysis.files),
                added=analysis.added,
                removed=analysis.removed,
            )
        llm_summary, fallback = (None, "")
        skeleton = False
        if mode == "llm" and str(config_mod.get(self.cfg, "content.mode")) != "diff":
            llm_summary, fallback = self._summarize(analysis, run)
            if not llm_summary:
                skeleton = str(config_mod.get(self.cfg, "summary.llm_failure", "digest")) == "skip"
        carried = sum(
            1
            for item in scoped
            if str((item.get("evidence") or {}).get("session_id") or "") in pending_sessions
        )
        text = report.render_review(
            self.cfg,
            lang,
            analysis,
            memory_items=[{"target": e.target, "text": e.text, "staged": e.staged} for e in run.memory],
            commit_sha=commit_sha,
            pending=carried,
            mode=mode,
            reason=reason,
            llm_summary=llm_summary,
            fallback=fallback,
            auto_note=auto_note,
            skeleton=skeleton,
            no_repo=no_repo and bool(changes),
        )
        chat_id = self._chat_resolver(session_id)
        if chat_id and bool(config_mod.get(self.cfg, "notify.review", True)):
            self._sender(chat_id, text)
        elif chat_id:
            LOGGER.info("skillkeeper: notify.review = false; report not sent")
        else:
            LOGGER.info("skillkeeper: no Feishu chat for session %s; report not sent", session_id)
        self.state.update(
            last_entry_id=ledger.last_id(scoped) or cursor,
            last_report={"kind": "review", "text": text, "commit": commit_sha, "session_id": session_id},
            pending_sessions=[],
        )
        return text

    def _review_message(self, entries: list[dict[str, Any]], changes: Mapping[str, str | None]) -> str:
        skills = sorted({str(entry.get("skill") or "") for entry in entries} - {""})
        patched = sum(1 for entry in entries if entry.get("action") in {"patch", "edit", "write_file"})
        created = sum(1 for entry in entries if entry.get("action") == "create")
        removed = sum(1 for entry in entries if entry.get("action") in {"delete", "remove_file"})
        parts = [f"{patched} patch" if patched else "", f"{created} new" if created else "",
                 f"{removed} removed" if removed else ""]
        summary = ", ".join(part for part in parts if part) or "changes"
        names = ", ".join(skills[:4]) + ("…" if len(skills) > 4 else "")
        return f"chore(skills): background review — {summary} ({names})\n\nAuto-committed from .curator_ledger.jsonl ({len(entries)} entries; ledger may include concurrent entries)"

    def _summarize(self, analysis: report.Analysis, run: Any) -> tuple[str | None, str]:
        if self._llm is None:
            return None, "llm disabled"
        prompt = _llm_prompt(analysis, run)
        timeout = float(config_mod.get(self.cfg, "summary.llm_timeout_seconds", 8.0))
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        future = pool.submit(self._llm, prompt, timeout)
        try:
            text = future.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            return None, "timeout"
        except Exception as exc:  # noqa: BLE001 - any provider failure degrades to digest
            return None, str(exc)[:80]
        finally:
            pool.shutdown(wait=False)
        return (str(text).strip() or None), ("" if text else "empty response")

    def _commit_allowed(self) -> tuple[bool, bool]:
        """``(may_commit, skipped_because_not_a_repo)`` for ``git.mode``."""
        mode = str(config_mod.get(self.cfg, "git.mode", "auto"))
        if mode == "off":
            return False, False
        if mode == "on":
            return True, False
        if commit.is_git_repo(self.skills):
            return True, False
        LOGGER.info("skillkeeper: %s is not a git repository; reporting without committing", self.skills)
        return False, True

    def _language(self, session_id: str, data: Mapping[str, Any]) -> str:
        configured = str(config_mod.get(self.cfg, "notify.language", "auto"))
        if configured != "auto":
            return configured
        remembered = data.get("session_language") or {}
        return str(remembered.get(session_id) or "en")

    # -- curator pipeline ----------------------------------------------
    def run_curator(self, payload: Mapping[str, Any]) -> str | None:
        run_dir = payload.get("run_dir") or ""
        run_json = Path(str(payload.get("run_json_path") or (Path(str(run_dir)) / "run.json")))
        record: dict[str, Any] = {}
        try:
            record = json.loads(run_json.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            LOGGER.warning("skillkeeper: cannot read %s: %s", run_json, exc)
        counts = dict(record.get("auto_transitions") or {})
        started = str(record.get("started_at") or "")
        entries = ledger.read_entries(self.ledger_path)
        scoped = [entry for entry in entries if entry.get("actor") == "curator"]
        if started:
            scoped = [entry for entry in scoped if str(entry.get("ts") or "") >= started]
        changes = ledger.change_set(scoped, self.skills)
        state_file = self.skills / ".curator_state"
        if state_file.exists():
            changes[".curator_state"] = commit.sha256_file(state_file)
        commit_sha = None
        allowed, no_repo = self._commit_allowed()
        if changes and allowed:
            commit_sha = self._committer(changes, self._curator_message(counts, record))

        data = self.state.load()
        previous = dict(data.get("curator_states") or {})
        current = _skill_states(self.skills)
        transitions = _transitions(previous, current)
        lang = str(config_mod.get(self.cfg, "notify.language", "auto"))
        if lang == "auto":
            lang = self._language("", data)
        text = report.render_curator(
            lang,
            run_number=len(data.get("curator_runs") or []) + 1,
            duration=f"{float(record.get('duration_seconds') or 0):.1f}s",
            counts=counts,
            transitions=transitions,
            consolidated=list(record.get("consolidated") or [])[:3],
            llm_summary=record.get("llm_summary") if record.get("llm_summary") != "skipped (consolidation off)" else None,
            llm_error=record.get("llm_error"),
            commit_sha=commit_sha,
            no_repo=no_repo and bool(changes),
        )
        chat_id = str(config_mod.get(self.cfg, "notify.force_chat", "") or "") or self._recent_chat()
        if chat_id:
            if bool(config_mod.get(self.cfg, "notify.curator", True)):
                self._sender(chat_id, text)
            else:
                LOGGER.info("skillkeeper: notify.curator = false; report not sent")
        self.state.update(
            curator_states=current,
            last_report={"kind": "curator", "text": text, "commit": commit_sha},
        )
        return text

    def _curator_message(self, counts: Mapping[str, Any], record: Mapping[str, Any]) -> str:
        stale = counts.get("marked_stale", 0)
        archived = counts.get("archived", 0)
        consolidated = len(record.get("consolidated") or [])
        return (
            f"chore(curator): {stale} stale, {archived} archived, {consolidated} consolidated\n\n"
            "Auto-committed from .curator_ledger.jsonl (ledger may include concurrent entries)"
        )

    def _recent_chat(self) -> str | None:
        data = self.state.load()
        for session_id in reversed(list(data.get("recent_sessions") or [])):
            chat = self._chat_resolver(str(session_id))
            if chat:
                return chat
        return None

    def remember_session(self, session_id: str, language: str = "") -> None:
        data = self.state.load()
        recent = [item for item in data.get("recent_sessions") or [] if item != session_id]
        recent.append(session_id)
        remembered = dict(data.get("session_language") or {})
        if language:
            remembered[session_id] = language
        self.state.update(recent_sessions=recent[-200:], session_language=dict(list(remembered.items())[-200:]))

    def _defer(self, session_id: str, *, reason: str) -> None:
        LOGGER.warning("skillkeeper: review %s deferred (%s)", session_id, reason)
        data = self.state.load()
        pending = list(data.get("pending_sessions") or [])
        if session_id not in pending:
            pending.append(session_id)
        self.tracker.pop(session_id)
        self._run_started_at.pop(session_id, None)
        self.state.update(pending_sessions=pending[-20:])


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


def _llm_prompt(analysis: report.Analysis, run: Any) -> str:
    lines = ["Summarize this background review for the user in 2-3 short sentences, Chinese."]
    for item in analysis.files:
        lines.append(f"- {item.rel}: +{item.added}/-{item.removed}")
        for heading in item.headings[:3]:
            lines.append(f"  · {heading}")
    for event in run.memory:
        if not event.staged:
            lines.append(f"- {event.target} memory: {event.text[:200]}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Hermes wiring
# --------------------------------------------------------------------------- #

def _is_background_review() -> bool:
    try:
        from tools.skill_provenance import is_background_review

        return bool(is_background_review())
    except Exception:  # noqa: BLE001 - running outside Hermes (tests, CLI probes)
        return False


def _parse_memory(args: Any, result: Any) -> tuple[str, str, bool]:
    """``(target, text, staged)`` from a memory-tool call."""
    payload = args if isinstance(args, dict) else {}
    target = str(payload.get("target") or "memory")
    pieces: list[str] = []
    for operation in payload.get("operations") or []:
        if isinstance(operation, dict):
            for key in ("content", "text", "new_text", "value"):
                value = operation.get(key)
                if isinstance(value, str) and value.strip():
                    pieces.append(value.strip())
                    break
    for key in ("content", "text"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            pieces.append(value.strip())
    staged = False
    parsed: Any = result
    if isinstance(result, str):
        try:
            parsed = json.loads(result)
        except ValueError:
            parsed = None
    if isinstance(parsed, dict):
        staged = bool(parsed.get("staged"))
    return target, " / ".join(pieces)[:300], staged


def _ctx_llm(ctx: Any) -> Callable[[str, float], str | None] | None:
    llm = getattr(ctx, "llm", None)
    complete = getattr(llm, "complete", None)
    if complete is None:
        return None

    def call(prompt: str, timeout: float) -> str | None:
        result = complete(
            [{"role": "user", "content": prompt}],
            timeout=max(1.0, float(timeout)),
            purpose="skillkeeper-report",
        )
        return str(getattr(result, "text", "") or "")

    return call


def register(ctx: Any) -> None:
    """Wire the hooks. Everything here is defensive: a broken plugin must not hurt Hermes."""
    import os

    home = Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))
    plugin_dir = Path(__file__).resolve().parent.parent
    runtime = Skillkeeper(home=home, plugin_dir=plugin_dir, ctx=ctx, llm=_ctx_llm(ctx))

    # The only private seam in this plugin: Hermes exposes no public "am I in a background
    # review" API. Probe it once so an upgrade that moves the module is visible in the log
    # instead of silently disabling both pipelines.
    try:
        from tools.skill_provenance import is_background_review as _probe  # noqa: F401
    except Exception:  # noqa: BLE001
        LOGGER.warning(
            "skillkeeper: tools.skill_provenance is unavailable; background-review detection is OFF"
        )
    else:
        LOGGER.info("skillkeeper: registered (provenance seam ok)")

    def on_skill_lifecycle(**kwargs: Any) -> None:
        if not _is_background_review():
            return
        thread = threading.current_thread()
        if getattr(thread, "name", "") != "bg-review":
            return  # curator consolidation writer — handled by the curator pipeline
        session_id = str(kwargs.get("session_id") or "")
        runtime.remember_session(session_id)
        runtime.on_skill_event(session_id=session_id, thread=thread)

    def on_post_tool_call(**kwargs: Any) -> None:
        if kwargs.get("tool_name") != "memory" or not _is_background_review():
            return
        session_id = str(kwargs.get("session_id") or "")
        target, text, staged = _parse_memory(kwargs.get("args"), kwargs.get("result"))
        runtime.on_memory_event(session_id=session_id, target=target, text=text, staged=staged)

    def on_post_curator_run(**kwargs: Any) -> None:
        runtime.on_curator_run(kwargs)

    ctx.register_hook("on_skill_lifecycle", on_skill_lifecycle)
    ctx.register_hook("post_tool_call", on_post_tool_call)
    ctx.register_hook("post_curator_run", on_post_curator_run)

    try:
        from .commands import make_handler

        register_command = getattr(ctx, "register_command", None)
        if callable(register_command):
            register_command(
                "skillkeeper",
                handler=make_handler(runtime),
                description="Inspect what a background review or curator run changed.",
                args_hint="diff [last|<sha>|<entry-id>] [--skill <name>] | report | config",
            )
    except Exception:  # noqa: BLE001 - an older host without plugin commands
        LOGGER.debug("skillkeeper: command registration skipped", exc_info=True)

    try:
        register_skill = getattr(ctx, "register_skill", None)
        skill_md = plugin_dir / "skills" / "skillkeeper" / "SKILL.md"
        if callable(register_skill) and skill_md.exists():
            register_skill(
                "skillkeeper",
                skill_md,
                description="Inspect the raw change behind a review/curator report.",
            )
    except Exception:  # noqa: BLE001 - an older host without plugin skills
        LOGGER.debug("skillkeeper: skill registration skipped", exc_info=True)
