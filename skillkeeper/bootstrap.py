"""Hook wiring, the single-flight worker, and the runtime the pipelines share.

The pipelines themselves live in :mod:`skillkeeper.pipelines`; this module only
turns Hermes events into work, keeps the worker alive, and owns the knobs
(config reload, language memory, the injected committer) they read.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from . import (
    commit,
    config as config_mod,
    i18n,
    langdetect,
    language as language_mod,
    ledger,
    sweep as sweep_mod,
    notify,
    pipelines,
    upstream,
)
from .detect import CompletionTracker
from .state import StateStore

LOGGER = logging.getLogger(__name__)

POLL_INTERVAL = 0.2
MAX_WAIT_SECONDS = 15 * 60
RESYNC_INTERVAL = 30.0
RECENT_SESSIONS = 200
LIFECYCLE_THREAD = "bg-review"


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
        committer: Callable[[Mapping[str, str | None], str], Any] | None = None,
        llm: Callable[[str, float], str | None] | None = None,
        chat_resolver: Callable[[str], str | None] | None = None,
    ) -> None:
        self.home = Path(home)
        self.plugin_dir = Path(plugin_dir)
        self.skills = self.home / "skills"
        self.ledger_path = self.skills / ".curator_ledger.jsonl"
        self.cfg_path = self.plugin_dir / "config.toml"
        self._cfg_injected = cfg is not None
        self.cfg = dict(cfg) if cfg is not None else config_mod.load(self.cfg_path)
        self.state = StateStore.from_context(ctx, self.home)
        self.language_memory = language_mod.LanguageMemory(self.state)
        self.clock = clock
        self.tracker = CompletionTracker(idle_seconds=self._idle_seconds(), clock=clock)
        self._sender = sender or (lambda chat, text: notify.send_text(chat, text, home=self.home))
        self._committer = committer or self._default_committer
        self._llm = llm
        # The host's auxiliary-task slot carries what `ctx.llm.complete()` cannot express:
        # the reasoning level and the timeout. Filled by start_aux_slot(); empty when the
        # host has no such API, in which case the summary simply keeps the default route.
        self.aux_slot: dict[str, Any] = {"task": None}
        # Why the last summary call skipped the slot, so the report can say it out loud.
        self.llm_status: dict[str, str] = {}
        self._aux_defaults: dict[str, Any] | None = None
        self._ctx = ctx
        self._chat_resolver = chat_resolver or (
            lambda session_id: notify.resolve_chat_id(session_id, home=self.home)
        )
        self._worker: threading.Thread | None = None
        self._stop = threading.Event()
        # Set by stop() (ctx.on_unload). The host leaves wired hooks in place until a
        # gateway restart, so every entry point must stay inert from here on.
        self._closed = False
        self._run_started_at: dict[str, float] = {}
        self._upstream_lock = threading.Lock()
        self._upstream_started = False
        self._sweeper: threading.Thread | None = None
        self._ledger_seen: tuple[int, int] | None = None
        self._session_lock = threading.Lock()
        self._recent: list[str] = list(self.state.load().get("recent_sessions") or [])
        self._recent_dirty = False
        self._unsynced_at = 0.0

    # -- configuration ---------------------------------------------------
    def _idle_seconds(self) -> float:
        mode = str(config_mod.get(self.cfg, "completion.mode", "auto"))
        if mode == "thread":
            return float("inf")  # thread only; memory-only runs fall through to the cap
        return float(config_mod.get(self.cfg, "completion.idle_seconds", 20.0))

    def reload_config(self) -> None:
        """Re-read ``config.toml`` so a hand edit applies without a restart.

        A ``cfg`` passed to the constructor is a test fixture and stays fixed.
        """
        if self._cfg_injected:
            return
        self.cfg = config_mod.load(self.cfg_path, previous=self.cfg)
        idle = self._idle_seconds()
        if self.tracker.idle_seconds != idle:
            self.tracker.set_idle_seconds(idle)
        if _aux_defaults(self.cfg) != self._aux_defaults:
            self.start_aux_slot()

    def start_aux_slot(self) -> None:
        """Register (or re-register) the auxiliary slot the summary call routes through.

        ``reasoning`` and ``llm_timeout_seconds`` live on the slot because the plugin LLM
        API has no per-call parameter for either. Re-registering the same key from the same
        plugin is allowed by the host, which is how a config edit lands without a restart.
        """
        if self._ctx is None:
            return
        self._aux_defaults = _aux_defaults(self.cfg)
        self.aux_slot["task"] = _register_aux_task(self._ctx, self.cfg)

    def language(self, session_id: str) -> str:
        configured = str(config_mod.get(self.cfg, "notify.language", "auto"))
        if configured != "auto":
            return configured
        remembered = self.language_memory.get(session_id) if session_id else None
        return remembered or "en"

    def recent_sessions(self) -> list[str]:
        with self._session_lock:
            return list(self._recent)

    def remember_session(self, session_id: str) -> None:
        """Memory only: this runs in an unbounded hook and must never do I/O."""
        if not session_id:
            return
        with self._session_lock:
            self._recent = [item for item in self._recent if item != session_id][-RECENT_SESSIONS:]
            self._recent.append(session_id)
            self._recent_dirty = True

    # -- commits ---------------------------------------------------------
    def _default_committer(self, changes: Mapping[str, str | None], message: str) -> commit.CommitResult:
        return commit.try_commit(
            self.skills, changes, message, hermes_home=self.home, on_unsynced=self.remember_unsynced
        )

    def commit_now(self, changes: Mapping[str, str | None], message: str) -> commit.CommitResult:
        """Run the committer and normalise what an injected one may return."""
        result = self._committer(dict(changes), message)
        if isinstance(result, commit.CommitResult):
            return result
        if isinstance(result, str) and result:
            return commit.CommitResult(sha=result)
        return commit.CommitResult(error="committer produced no commit id")

    def remember_unsynced(self, paths: list[str]) -> None:
        """Persist the paths whose index entry could not be re-synced after a commit.

        In state, not memory: a gateway restart between the commit and the next run
        would otherwise leave a stale real index that nobody retries.
        """
        wanted = {str(path) for path in paths}
        self.state.mutate(
            lambda data: data.update(
                unsynced_paths=sorted({str(p) for p in data.get("unsynced_paths") or []} | wanted)
            )
        )

    # -- hooks -----------------------------------------------------------
    def on_skill_event(self, *, session_id: str, thread: Any) -> None:
        if self._closed or not session_id:
            return
        if str(config_mod.get(self.cfg, "completion.mode", "auto")) == "idle":
            thread = None  # forced quiet-gap detection (host renamed the review thread)
        self._run_started_at.setdefault(session_id, self.clock())
        self.tracker.on_skill(session_id, thread)
        self._ensure_worker()

    def on_memory_event(
        self, *, session_id: str, target: str, text: str, staged: bool = False
    ) -> None:
        if self._closed or not session_id:
            return
        self._run_started_at.setdefault(session_id, self.clock())
        self.tracker.on_memory(session_id, target=target, text=text, staged=staged)
        self._ensure_worker()

    def on_file_edit(self, *, session_id: str, thread: Any, path: str) -> None:
        """A background review edited a skill file with a plain file tool.

        ``on_skill_lifecycle`` only fires for ``skill_manage``; a review that patches a
        skill with ``write_file``/``patch`` still lands in the ledger, so it has to drive
        the same completion tracking or its entries are never committed.
        """
        if self._closed or not session_id or not path:
            return
        try:
            target = Path(path).resolve()
            root = self.skills.resolve()
        except (OSError, RuntimeError):
            return
        if target != root and root not in target.parents:
            return
        self.remember_session(session_id)
        self.on_skill_event(session_id=session_id, thread=thread)

    # -- ledger sweep ------------------------------------------------------
    def start_sweeper(self) -> None:
        sweep_mod.start(self)

    def sweep(self) -> None:
        sweep_mod.sweep(self)

    def on_curator_run(self, payload: Mapping[str, Any]) -> None:
        if self._closed or payload.get("dry_run"):
            return  # a dry run changed nothing: no commit, no report, no state
        # Bounded event (once per curator pass), and the process that ran the pass may exit
        # the moment it returns — `hermes curator run` on the CLI does exactly that — so this
        # cannot wait for the 200 ms worker tick.
        try:
            self.run_curator(dict(payload))
        except Exception:  # noqa: BLE001
            LOGGER.exception("skillkeeper: curator run failed")

    def sample_language(
        self,
        *,
        user_message: Any = "",
        platform: str = "",
        parent_session_id: str = "",
        session_id: str = "",
    ) -> None:
        """Remember which language the user writes in (``notify.language = auto``)."""
        if self._closed or (platform or "").lower() != "feishu" or parent_session_id:
            return
        text = _message_text(user_message).strip()
        if not text:
            return
        detected = langdetect.classify(text)
        if detected is None:
            # Chinese with no variant evidence: seed zh-CN once, never override.
            if self.language_memory.get(session_id) is None and langdetect.has_cjk(text):
                self.language_memory.observe(session_id, "zh-CN")
            return
        self.language_memory.observe(session_id, detected)

    # -- compatibility audit ---------------------------------------------
    def _ensure_compat_check(self, *, lang: str = "") -> None:
        """Start the audit once per process, at the end of a turn (never mid-task)."""
        with self._upstream_lock:
            if self._upstream_started:
                return
            self._upstream_started = True
        threading.Thread(
            target=self._run_compat_check,
            kwargs={"lang": lang},
            name="skillkeeper-upstream",
            daemon=True,
        ).start()

    def _run_compat_check(self, *, lang: str = "") -> None:
        """Compare the install against every contract, once per install identity.

        The probes only run when the identity changed (an upgrade or a profile switch), so a
        normal turn costs one stat. Findings go to a report file first and to a message second:
        the file is what the next session's model reads and acts on.
        """
        try:
            root = upstream.find_root(self.home)
            if root is None:
                return
            identity = upstream.identity(root)
            if not identity:
                return
            last = self.state.load().get("compat_check") or {}
            if str(last.get("identity") or "") == identity:
                self._retry_compat_notice(last, lang)
                return
            result = upstream.check_contracts(root)
            when = time.strftime("%Y-%m-%dT%H:%M:%S%z")
            report = self._write_compat_report(identity, root, result, when)
            broken = [contract.id for contract, _ in result.breaks]
            opportunities = [contract.id for contract, _ in result.opportunities]
            LOGGER.info(
                "skillkeeper: compat audit (%s) -> %d broken, %d opportunity, %d ms -> %s",
                identity[:24], len(broken), len(opportunities), result.elapsed_ms,
                report or "report not written",
            )
            notified = self._announce(broken, opportunities, report, lang)
            self.state.mutate(
                lambda stored: stored.update(
                    compat_check={
                        "identity": identity,
                        "at": when,
                        "status": "ok" if result.ok else "broken",
                        "report": str(report) if report else "",
                        "broken": broken,
                        "opportunities": opportunities,
                        "elapsed_ms": result.elapsed_ms,
                        "notified": notified,
                    }
                )
            )
        except Exception as exc:  # noqa: BLE001 - an audit must never disturb the hooks
            LOGGER.warning("skillkeeper: compat audit failed: %s", exc)

    def _retry_compat_notice(self, last: Mapping[str, Any], lang: str) -> None:
        """This install was probed already; only an unsent message can still be owed.

        A gateway that restarted before any chat was known has no address to send to, and the
        next process must not lose the notice just because the identity did not change.
        """
        if last.get("notified"):
            LOGGER.debug("skillkeeper: compat audit unchanged (%s)", str(last.get("identity"))[:24])
            return
        broken = [str(item) for item in last.get("broken") or []]
        opportunities = [str(item) for item in last.get("opportunities") or []]
        if not broken and not opportunities:
            return
        report = Path(str(last["report"])) if last.get("report") else None
        if not self._announce(broken, opportunities, report, lang):
            return
        self.state.mutate(
            lambda stored: stored.update(
                compat_check={**(stored.get("compat_check") or {}), "notified": True}
            )
        )

    def _write_compat_report(
        self, identity: str, root: Path, result: upstream.CompatResult, when: str
    ) -> Path | None:
        """One markdown file per install identity: the record a reader can act on later.

        None when it could not be written: the message then omits the path instead of pointing
        the reader at a file that is not there.
        """
        slug = "".join(ch if ch.isalnum() or ch in "._-" else "-" for ch in identity)[:60]
        path = self.state.path.parent / "compat" / f"{slug}.md"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                upstream.render_report(
                    identity_value=identity,
                    version_value=upstream.version(root),
                    when=when,
                    check=result,
                ),
                encoding="utf-8",
            )
        except OSError as exc:
            LOGGER.warning("skillkeeper: cannot write the compat audit report: %s", exc)
            return None
        self._prune_compat_reports(path)
        return path

    def _prune_compat_reports(self, current: Path, keep: int = 10) -> None:
        """Keep the newest *keep* reports: one per identity, and identities do accumulate."""
        try:
            reports = sorted(
                current.parent.glob("*.md"), key=lambda path: path.stat().st_mtime, reverse=True
            )
        except OSError:
            return
        for stale in reports[keep:]:
            try:
                stale.unlink()
            except OSError:
                return

    def _announce(
        self, broken: list[str], opportunities: list[str], report: Path | None, lang: str
    ) -> bool:
        """One message per install identity: the breaks, or else the new seam.

        Two messages for one upgrade would be noise; the seam is the quieter of the two and it
        is still in the report and in `/skillkeeper config`.
        """
        if not broken and not opportunities:
            return False
        chat_id = str(config_mod.get(self.cfg, "notify.force_chat", "") or "") or pipelines.recent_chat(self)
        if not chat_id:
            LOGGER.info("skillkeeper: compat audit found changes but no chat to notify")
            return False
        language = lang or self.language("")
        try:
            if broken:
                if report is not None:
                    self._sender(chat_id, i18n.t(
                        "compat.breaks", language,
                        n=len(broken), ids=", ".join(broken), path=str(report),
                    ))
                else:
                    self._sender(chat_id, i18n.t(
                        "compat.breaks.no_report", language,
                        n=len(broken), ids=", ".join(broken),
                    ))
            else:
                self._sender(chat_id, i18n.t(
                    "upstream.note", language, seams=", ".join(opportunities)
                ))
        except Exception:  # noqa: BLE001 - a failed push must not lose the state write
            LOGGER.warning("skillkeeper: compat audit message failed", exc_info=True)
            return False
        return True

    def _compat_section(self, info: Mapping[str, Any]) -> str:
        """Prompt paragraph for the next session: only while something is still broken."""
        try:
            stored = self.state.load().get("compat_check") or {}
        except Exception:  # noqa: BLE001 - a prompt section must never fail the prompt
            return ""
        broken = [str(item) for item in stored.get("broken") or []]
        report = str(stored.get("report") or "")
        if not broken or not report or not Path(report).exists():
            return ""
        shown = ", ".join(broken[:4]) + (f" (+{len(broken) - 4})" if len(broken) > 4 else "")
        lang = self.language(str(info.get("session_id") or ""))
        return i18n.t("compat.section", lang, n=len(broken), ids=shown, path=report)

    # -- worker ----------------------------------------------------------
    def _ensure_worker(self) -> None:
        if self._closed:
            return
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
        self._closed = True
        self._stop.set()
        try:
            self.flush()
        except Exception:  # noqa: BLE001 - shutdown must not raise into the host
            LOGGER.warning("skillkeeper: final flush failed", exc_info=True)

    def flush(self) -> None:
        """Persist what the hot paths only kept in memory."""
        self.language_memory.flush()
        with self._session_lock:
            if not self._recent_dirty:
                return
            recent, self._recent_dirty = list(self._recent[-RECENT_SESSIONS:]), False
        self.state.mutate(lambda stored: stored.update(recent_sessions=recent))
        if not self.state.last_write_ok:
            with self._session_lock:
                self._recent_dirty = True  # not on disk: keep it for the next tick

    def poll(self) -> None:
        if self._closed:
            return
        self.flush()
        self._retry_unsynced()
        now = self.clock()
        for session_id in self.tracker.tracked():
            started = self._run_started_at.get(session_id, now)
            if now - started > MAX_WAIT_SECONDS:
                # The cap covers every tracked run: in `thread` mode a run with no thread
                # (memory-only, or a bounded hook that dropped it) is never "ready", and
                # without this it would sit here until the process restarted.
                self._defer(session_id, reason="timeout")
                continue
            if not self.tracker.is_ready(session_id):
                continue
            self.finish_review(session_id)

    def _retry_unsynced(self) -> None:
        # Throttled before the read, so an idle worker does not touch the state file
        # every 200 ms.
        if self.clock() - self._unsynced_at < RESYNC_INTERVAL:
            return
        self._unsynced_at = self.clock()
        pending = [str(path) for path in self.state.load().get("unsynced_paths") or []]
        if not pending:
            return
        failed = commit.sync_index(self.skills, pending)
        attempted = set(pending)

        def apply(data: dict[str, Any]) -> None:
            # Another commit may have recorded debt while sync_index ran; only the paths this
            # attempt actually handled may leave the list.
            added = {str(item) for item in data.get("unsynced_paths") or []} - attempted
            data["unsynced_paths"] = sorted(added | set(failed))

        self.state.mutate(apply)

    # -- pipelines (thin, so the public API stays here) -------------------
    def finish_review(self, session_id: str) -> str | None:
        return pipelines.run_review(self, session_id)

    def run_curator(self, payload: Mapping[str, Any]) -> str | None:
        return pipelines.run_curator(self, payload)

    def _defer(self, session_id: str, *, reason: str) -> None:
        LOGGER.warning("skillkeeper: review %s deferred (%s)", session_id, reason)
        self.tracker.pop(session_id)
        self._run_started_at.pop(session_id, None)

        def apply(stored: dict[str, Any]) -> None:
            pending = list(stored.get("pending_sessions") or [])
            if session_id not in pending:
                pending.append(session_id)
            dropped = max(0, len(pending) - pipelines.PENDING_LIMIT)
            if dropped:
                LOGGER.warning("skillkeeper: dropping %d pending session(s) over the cap", dropped)
            stored["pending_sessions"] = pending[-pipelines.PENDING_LIMIT:]
            stored["pending_dropped"] = dropped

        self.state.mutate(apply)


def _message_text(user_message: Any) -> str:
    """Flatten whatever Hermes hands ``pre_llm_call`` into text."""
    if isinstance(user_message, str):
        return user_message
    if isinstance(user_message, list):
        parts: list[str] = []
        for item in user_message:
            if isinstance(item, dict):
                if item.get("type") in (None, "text") and isinstance(item.get("text"), str):
                    parts.append(item["text"])
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    return ""


# --------------------------------------------------------------------------- #
# Hermes wiring
# --------------------------------------------------------------------------- #
def _is_background_review() -> bool:
    try:
        from tools.skill_provenance import is_background_review

        return bool(is_background_review())
    except Exception:  # noqa: BLE001 - running outside Hermes (tests, CLI probes)
        return False


def _lifecycle_thread(mode: str, thread: Any) -> tuple[bool, Any]:
    """``(accept, thread)`` for one ``on_skill_lifecycle`` event.

    ``idle`` mode cannot trust the thread name (an upgrade may rename the review
    thread), so it accepts every event and detects completion by the quiet gap.
    Every other mode only accepts the review thread: curator consolidation writes
    from a differently named thread and belongs to the curator pipeline.
    """
    if mode == "idle":
        return True, None
    if getattr(thread, "name", "") == LIFECYCLE_THREAD:
        return True, thread
    if mode == "thread":
        return False, None
    # auto: Hermes may run this hook on a pool worker (ThreadPoolExecutor-N), where the
    # review thread is not visible. The event still belongs to this session, so accept it
    # and let the quiet gap decide when the run is over.
    return True, None


_FILE_TOOLS = {"write_file", "patch", "multi_patch", "apply_patch"}


def _tool_path(args: Any) -> str:
    """The single path a file-writing tool reported, or ``""``."""
    payload: Any = args
    if isinstance(args, str):
        try:
            payload = json.loads(args)
        except ValueError:
            return ""
    if not isinstance(payload, dict):
        return ""
    for key in ("path", "file_path", "target_file", "filename"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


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


AUX_TASK_KEY = "skillkeeper_report"

# The host's refusal when a plugin asks for a task key it "did not register": it answered the
# lookup from a registry that never saw this plugin's registration (see ``_scoped_home``).
_SLOT_REFUSAL = "cannot route through auxiliary task"
# Anything a refusal tends to say. A failure that matches one of these but not ``_SLOT_REFUSAL``
# is reported as "the host reworded the refusal", so the matcher gets fixed instead of the note
# quietly disappearing.
_REFUSAL_HINTS = ("auxiliary task", "task routing", "did not register", "route through")
STATUS_REFUSED = "slot_refused"
STATUS_UNMATCHED = "slot_refusal_unmatched"


def _remember(status: dict[str, str] | None, key: str, reason: str) -> None:
    """Record why the slot route was not used, for the note the report prints."""
    if status is not None:
        status[key] = reason[:160]


@contextlib.contextmanager
def _scoped_home(home: Path | str | None):
    """Pin *home* while the host resolves the plugin registries.

    Registries are per Hermes home, and the host takes the home from a context variable that a
    fresh worker thread does not inherit. The summary runs on ``_LLM_POOL``, so in a multiplexed
    gateway (``HERMES_HOME`` at the root, this plugin loaded under the profile) the call looks up
    the root registry, cannot find the slot registered a moment earlier, and refuses the task
    key. Pinning the profile home around the call keeps both sides on one registry.

    No-op when the host exposes no helper: an older host simply keeps its old behaviour.
    """
    try:
        from hermes_constants import reset_hermes_home_override, set_hermes_home_override
    except Exception:  # noqa: BLE001 - module absent/moved: fall through to an unpinned call
        yield
        return
    token = set_hermes_home_override(str(home))
    try:
        yield
    finally:
        reset_hermes_home_override(token)


def _reasoning_extra(cfg: dict[str, Any]) -> dict[str, Any]:
    """``summary.reasoning`` as the request-body fragment the host auxiliary slot carries.

    ``off`` is the nested switch because that is the shape every OpenAI-compatible endpoint
    honours; a named level goes top-level because the nested one is ignored by gateways that
    only read ``reasoning_effort``.
    """
    level = str(config_mod.get(cfg, "summary.reasoning", "off")).strip().lower()
    if level in {"off", "none", "disabled", "false"}:
        return {"reasoning": {"enabled": False}}
    if level in {"", "default", "auto"}:
        return {}
    return {"reasoning_effort": level}


def _aux_defaults(cfg: dict[str, Any]) -> dict[str, Any]:
    """What the registered slot would look like — compared on reload to skip a re-register."""
    defaults: dict[str, Any] = {
        "provider": "auto",
        "model": "",
        "timeout": float(config_mod.get(cfg, "summary.llm_timeout_seconds", 35.0)),
    }
    extra = _reasoning_extra(cfg)
    if extra:
        defaults["extra_body"] = extra
    return defaults


def _register_aux_task(ctx: Any, cfg: dict[str, Any]) -> str | None:
    """Register the summary's auxiliary slot; ``None`` when the host has no such API.

    A host without ``register_auxiliary_task`` is not an error: the call still works, it
    just runs with the provider defaults, so ``summary.reasoning`` is logged as ignored.
    """
    register = getattr(ctx, "register_auxiliary_task", None)
    if not callable(register):
        LOGGER.info("skillkeeper: host has no register_auxiliary_task; summary.reasoning is ignored")
        return None
    try:
        register(
            AUX_TASK_KEY,
            display_name="Skillkeeper report",
            description="Writes the note above a background-review report",
            defaults=_aux_defaults(cfg),
        )
    except Exception:  # noqa: BLE001 - a host change must not disable the report itself
        LOGGER.warning("skillkeeper: could not register the report slot", exc_info=True)
        return None
    return AUX_TASK_KEY


def _ctx_llm(
    ctx: Any,
    slot: dict[str, Any] | None = None,
    home: Path | str | None = None,
    status: dict[str, str] | None = None,
) -> Callable[[str, float], str | None] | None:
    """The summary call: the host's ``complete()``, on this plugin's home and task slot.

    ``home`` pins the profile for the call (``_scoped_home``), so the slot key resolves in the
    registry that holds it even when the call runs on a worker thread of a multiplexed gateway.
    ``status`` receives why the slot route was not used, so the report can say so instead of
    only a log line.
    """
    llm = getattr(ctx, "llm", None)
    complete = getattr(llm, "complete", None)
    if complete is None:
        return None

    def call(prompt: str, timeout: float) -> str | None:
        messages = [{"role": "user", "content": prompt}]
        kwargs: dict[str, Any] = {
            "timeout": max(1.0, float(timeout)),
            "purpose": "skillkeeper-report",
        }
        if status is not None:
            status.clear()
        task = (slot or {}).get("task")
        if task:
            kwargs["task"] = task
        try:
            with _scoped_home(home):
                result = complete(messages, **kwargs)
        except Exception as exc:  # noqa: BLE001 - only a refused slot is retried, see below
            reason = str(exc)
            if "task" not in kwargs:
                raise
            if _SLOT_REFUSAL not in reason:
                # A refusal the matcher no longer recognises (host reworded it): the note still
                # fails, but the report says why so the wording can be updated.
                if any(hint in reason.lower() for hint in _REFUSAL_HINTS):
                    _remember(status, STATUS_UNMATCHED, reason)
                raise
            # The host refused the task key itself. The note matters more than the reasoning
            # switch: keep the report by rerunning on the plain route, and say so in the log.
            LOGGER.warning("skillkeeper: host refused the summary slot (%s); retrying without it", exc)
            _remember(status, STATUS_REFUSED, reason)
            kwargs.pop("task", None)
            with _scoped_home(home):
                result = complete(messages, **kwargs)
        return str(getattr(result, "text", "") or "")

    return call


def profile_home(ctx: Any) -> Path:
    """The HERMES_HOME of the profile this plugin is loaded for.

    A multiplexed gateway runs with ``HERMES_HOME`` at the Hermes root and serves every
    profile from there, so the env var names the root, not the profile; ``ctx.profile_name``
    is the reliable answer. A single-profile CLI already points ``HERMES_HOME`` at the
    profile directory, where ``<root>/profiles/<name>`` does not exist, so that case falls
    through unchanged.
    """
    root = Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))
    try:
        raw = getattr(ctx, "profile_name", "")
        name = str(raw() if callable(raw) else raw or "")
    except Exception:  # noqa: BLE001
        name = ""
    if name and name != "default":
        candidate = root / "profiles" / name
        if candidate.is_dir():
            return candidate
    return root


def register(ctx: Any) -> None:
    """Wire the hooks. Everything here is defensive: a broken plugin must not hurt Hermes."""
    home = profile_home(ctx)
    plugin_dir = Path(__file__).resolve().parent.parent
    runtime = Skillkeeper(home=home, plugin_dir=plugin_dir, ctx=ctx)
    # The closure reads the slot on every call, so the registration below lands before the
    # first report without re-creating the runtime.
    runtime._llm = _ctx_llm(ctx, runtime.aux_slot, home, runtime.llm_status)
    runtime.start_aux_slot()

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

    def trace(hook: str, **extra: Any) -> None:
        """`debug.hooks = true` in config.toml: what Hermes actually hands the plugin."""
        try:
            if not bool(config_mod.get(runtime.cfg, "debug.hooks", False)):
                return
        except Exception:  # noqa: BLE001
            return
        detail = " ".join(f"{key}={value}" for key, value in extra.items())
        LOGGER.info(
            "skillkeeper-hook %s background=%s thread=%s %s",
            hook, _is_background_review(), threading.current_thread().name, detail,
        )

    def on_skill_lifecycle(**kwargs: Any) -> None:
        trace("on_skill_lifecycle", action=kwargs.get("action"), session=kwargs.get("session_id"))
        if not _is_background_review():
            return
        mode = str(config_mod.get(runtime.cfg, "completion.mode", "auto"))
        accept, thread = _lifecycle_thread(mode, threading.current_thread())
        if not accept:
            return
        session_id = str(kwargs.get("session_id") or "")
        runtime.remember_session(session_id)
        runtime.on_skill_event(session_id=session_id, thread=thread)

    def on_post_tool_call(**kwargs: Any) -> None:
        if kwargs.get("tool_name") in {"memory", *_FILE_TOOLS}:
            trace("post_tool_call", tool=kwargs.get("tool_name"), session=kwargs.get("session_id"))
        if not _is_background_review():
            return
        session_id = str(kwargs.get("session_id") or "")
        tool = str(kwargs.get("tool_name") or "")
        if tool == "memory":
            target, text, staged = _parse_memory(kwargs.get("args"), kwargs.get("result"))
            runtime.on_memory_event(session_id=session_id, target=target, text=text, staged=staged)
            return
        if tool not in _FILE_TOOLS:
            return
        # This hook is bounded: Hermes runs it on a throwaway worker, so the current thread
        # says nothing about the review. Silent events only, the idle gap decides completion.
        runtime.on_file_edit(
            session_id=session_id, thread=None, path=_tool_path(kwargs.get("args"))
        )

    def on_post_curator_run(**kwargs: Any) -> None:
        trace("post_curator_run", dry_run=kwargs.get("dry_run"))
        runtime.on_curator_run(kwargs)

    def on_pre_llm_call(**kwargs: Any) -> None:
        trace("pre_llm_call", session=kwargs.get("session_id"))
        runtime.sample_language(
            user_message=kwargs.get("user_message", ""),
            platform=str(kwargs.get("platform") or ""),
            parent_session_id=str(kwargs.get("parent_session_id") or ""),
            session_id=str(kwargs.get("session_id") or ""),
        )

    def on_post_llm_call(**kwargs: Any) -> None:
        # End of turn: the reply is written and the tools are idle, so the audit's read-only
        # probes never sit between the user and the answer.
        session_id = str(kwargs.get("session_id") or "")
        trace("post_llm_call", session=session_id)
        runtime._ensure_compat_check(lang=runtime.language(session_id))

    ctx.register_hook("on_skill_lifecycle", on_skill_lifecycle)
    ctx.register_hook("post_tool_call", on_post_tool_call)
    ctx.register_hook("post_curator_run", on_post_curator_run)
    ctx.register_hook("pre_llm_call", on_pre_llm_call)
    ctx.register_hook("post_llm_call", on_post_llm_call)
    # What an upgrade broke reaches the next session's model as a short prompt paragraph; the
    # host drops an empty section, so it costs nothing while every contract holds.
    register_section = getattr(ctx, "register_system_prompt_section", None)
    if callable(register_section):
        try:
            register_section(
                "skillkeeper-compat",
                runtime._compat_section,
                position="after_memory",
                max_chars=600,
            )
        except Exception:  # noqa: BLE001 - an older host without prompt sections
            LOGGER.warning("skillkeeper: compat prompt section skipped", exc_info=True)

    unload = getattr(ctx, "on_unload", None)
    if callable(unload):
        unload(runtime.stop)

    # Safety net for the reviews whose hooks never reach us (see Skillkeeper.sweep).
    try:
        runtime.start_sweeper()
    except Exception:  # noqa: BLE001
        LOGGER.warning("skillkeeper: ledger sweep could not start", exc_info=True)

    try:
        from .commands import make_handler

        register_command = getattr(ctx, "register_command", None)
        if callable(register_command):
            register_command(
                "skillkeeper",
                handler=make_handler(runtime),
                description="Inspect what a background review or curator run changed, or re-run a summary.",
                args_hint=(
                    "diff [last|<sha>|<entry-id>] [--skill <name>] | summary [last|<sha>] | "
                    "report | config"
                ),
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
