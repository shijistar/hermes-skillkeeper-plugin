from __future__ import annotations

from skillkeeper.detect import CompletionTracker


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeThread:
    def __init__(self) -> None:
        self.alive = True

    def is_alive(self) -> bool:
        return self.alive


def test_thread_mode_finishes_when_the_thread_dies() -> None:
    clock = FakeClock()
    tracker = CompletionTracker(clock=clock)
    thread = FakeThread()
    tracker.on_skill("s1", thread)

    assert tracker.is_ready("s1") is False
    thread.alive = False
    assert tracker.is_ready("s1") is True


def test_idle_mode_waits_for_a_quiet_gap() -> None:
    clock = FakeClock()
    tracker = CompletionTracker(idle_seconds=20, clock=clock)
    tracker.on_memory("s1", target="memory", text="note")

    clock.advance(19)
    assert tracker.is_ready("s1") is False
    clock.advance(1)
    assert tracker.is_ready("s1") is True


def test_new_events_reset_the_idle_window() -> None:
    clock = FakeClock()
    tracker = CompletionTracker(idle_seconds=20, clock=clock)
    tracker.on_memory("s1", target="user", text="a")
    clock.advance(15)
    tracker.on_memory("s1", target="user", text="b")
    clock.advance(19)
    assert tracker.is_ready("s1") is False
    clock.advance(1)
    assert tracker.is_ready("s1") is True


def test_skill_event_upgrades_an_idle_run_to_thread_mode() -> None:
    clock = FakeClock()
    tracker = CompletionTracker(idle_seconds=5, clock=clock)
    tracker.on_memory("s1", target="memory", text="x")
    thread = FakeThread()
    tracker.on_skill("s1", thread)

    clock.advance(60)  # idle would have fired, but the thread is the stronger signal
    assert tracker.is_ready("s1") is False
    thread.alive = False
    assert tracker.is_ready("s1") is True


def test_events_are_split_by_kind_and_pop_clears() -> None:
    clock = FakeClock()
    tracker = CompletionTracker(clock=clock)
    tracker.on_skill("s1", FakeThread())
    tracker.on_memory("s1", target="user", text="prefers previews", staged=True)

    run = tracker.pop("s1")
    assert run is not None
    assert sum(1 for event in run.events if event.kind == "skill") == 1
    assert len(run.memory) == 1
    assert run.memory[0].target == "user"
    assert run.memory[0].staged is True
    assert tracker.pop("s1") is None


def test_ready_sessions_lists_each_finished_session() -> None:
    clock = FakeClock()
    tracker = CompletionTracker(idle_seconds=5, clock=clock)
    thread_a = FakeThread()
    tracker.on_skill("a", thread_a)
    thread_b = FakeThread()
    thread_b.alive = False
    tracker.on_skill("b", thread_b)

    assert tracker.ready_sessions() == ["b"]
    thread_a.alive = False
    assert sorted(tracker.ready_sessions()) == ["a", "b"]
