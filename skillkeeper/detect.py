"""Decide when a background review has finished.

Two signals, because the hooks differ:

* ``on_skill_lifecycle`` is unbounded and runs *inside* the review thread, so the
  thread object we capture there is the review itself — poll ``is_alive()``.
* ``post_tool_call`` is bounded and runs on a throwaway hook worker, so the thread
  is useless; there we fall back to an idle gap with no further review events.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class ReviewEvent:
    kind: str  # "skill" | "memory"
    target: str = ""
    text: str = ""
    staged: bool = False
    at: float = 0.0


@dataclass
class Run:
    session_id: str
    thread: Any = None
    mode: str = "idle"  # "thread" | "idle"
    events: list[ReviewEvent] = field(default_factory=list)
    last_event_at: float = 0.0
    started_at: float = 0.0

    @property
    def memory(self) -> list[ReviewEvent]:
        return [event for event in self.events if event.kind == "memory"]


class CompletionTracker:
    """Tracks the in-flight review per session and reports when each is done."""

    def __init__(
        self,
        *,
        idle_seconds: float = 20.0,
        clock: Callable[[], float] = time.monotonic,
        is_alive: Callable[[Any], bool] | None = None,
    ) -> None:
        self._idle_seconds = float(idle_seconds)
        self._clock = clock
        self._is_alive = is_alive or (lambda thread: bool(getattr(thread, "is_alive")()))
        self._runs: dict[str, Run] = {}
        self._lock = threading.Lock()

    # -- events ---------------------------------------------------------
    def on_skill(self, session_id: str, thread: Any = None) -> Run:
        with self._lock:
            run = self._runs.get(session_id)
            now = self._clock()
            if run is None:
                run = Run(session_id=session_id, thread=thread, mode="thread" if thread else "idle",
                          started_at=now)
                self._runs[session_id] = run
            elif thread is not None and run.thread is None:
                run.thread = thread
                run.mode = "thread"
            run.last_event_at = now
            run.events.append(ReviewEvent(kind="skill", at=now))
            return run

    def on_memory(
        self, session_id: str, *, target: str, text: str, staged: bool = False, thread: Any = None
    ) -> Run:
        with self._lock:
            run = self._runs.get(session_id)
            now = self._clock()
            if run is None:
                run = Run(session_id=session_id, thread=thread, mode="thread" if thread else "idle",
                          started_at=now)
                self._runs[session_id] = run
            run.last_event_at = now
            run.events.append(ReviewEvent(kind="memory", target=target, text=text, staged=staged, at=now))
            return run

    # -- completion -----------------------------------------------------
    def _is_ready_locked(self, run: Run) -> bool:
        if run.thread is not None:
            return not self._is_alive(run.thread)
        return (self._clock() - run.last_event_at) >= self._idle_seconds

    def is_ready(self, session_id: str) -> bool:
        with self._lock:
            run = self._runs.get(session_id)
            return bool(run) and self._is_ready_locked(run)

    def set_idle_seconds(self, value: float) -> None:
        """Apply a ``config.toml`` edit to the runs that are already in flight."""
        with self._lock:
            self._idle_seconds = float(value)

    @property
    def idle_seconds(self) -> float:
        with self._lock:
            return self._idle_seconds

    def ready_sessions(self) -> list[str]:
        with self._lock:
            return [session_id for session_id, run in self._runs.items() if self._is_ready_locked(run)]

    def tracked(self) -> list[str]:
        """Every session still being tracked, ready or not (the timeout cap needs them)."""
        with self._lock:
            return list(self._runs)

    def has(self, session_id: str) -> bool:
        """True while a review for this session is still being tracked."""
        with self._lock:
            return session_id in self._runs

    def pop(self, session_id: str) -> Run | None:
        with self._lock:
            return self._runs.pop(session_id, None)
