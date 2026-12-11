"""Language memory: per-session, debounced, and never written from the hot path."""
from __future__ import annotations

from pathlib import Path

from skillkeeper.language import LanguageMemory, TTL_SECONDS
from skillkeeper.state import StateStore


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


def make(tmp_path: Path, clock=None) -> tuple[LanguageMemory, StateStore]:
    store = StateStore(tmp_path / "state.json")
    return LanguageMemory(store, clock=clock or Clock()), store


def test_observe_then_get(tmp_path: Path) -> None:
    memory, _ = make(tmp_path)
    memory.observe("s1", "zh-CN")
    assert memory.get("s1") == "zh-CN"
    assert memory.get("s2") is None


def test_a_switch_needs_two_samples(tmp_path: Path) -> None:
    memory, _ = make(tmp_path)
    memory.observe("s1", "zh-CN")
    memory.observe("s1", "zh-TW")
    assert memory.get("s1") == "zh-CN"
    memory.observe("s1", "zh-TW")
    assert memory.get("s1") == "zh-TW"


def test_english_never_displaces_chinese(tmp_path: Path) -> None:
    memory, _ = make(tmp_path)
    memory.observe("s1", "zh-CN")
    for _ in range(5):
        memory.observe("s1", "en")
    assert memory.get("s1") == "zh-CN"


def test_entries_expire(tmp_path: Path) -> None:
    clock = Clock()
    memory, _ = make(tmp_path, clock)
    memory.observe("s1", "zh-CN")
    clock.now += TTL_SECONDS + 1
    assert memory.get("s1") is None


def test_nothing_is_persisted_until_flush(tmp_path: Path) -> None:
    memory, store = make(tmp_path)
    memory.observe("s1", "zh-CN")
    assert store.load().get("langs") is None
    assert memory.flush() is True
    assert "lang:session:s1" in store.load()["langs"]
    assert memory.flush() is False  # nothing dirty


def test_memory_survives_a_restart(tmp_path: Path) -> None:
    clock = Clock()
    memory, store = make(tmp_path, clock)
    memory.observe("s1", "zh-HK")
    memory.flush()
    restarted = LanguageMemory(store, clock=clock)
    assert restarted.get("s1") == "zh-HK"


def test_two_processes_merge_instead_of_overwriting(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    first = LanguageMemory(store)
    second = LanguageMemory(store)

    first.observe("s1", "zh-CN")
    first.flush()
    second.observe("s2", "zh-TW")
    second.flush()

    saved = store.load()["langs"]
    assert "lang:session:s1" in saved and "lang:session:s2" in saved

def test_a_failed_flush_keeps_the_samples_for_the_next_one(tmp_path: Path, monkeypatch) -> None:
    memory, store = make(tmp_path)
    memory.observe("s1", "zh-CN")
    monkeypatch.setattr(store, "save", lambda data: False)

    assert memory.flush() is False

    monkeypatch.undo()
    assert memory.flush() is True
    assert "s1" in (tmp_path / "state.json").read_text(encoding="utf-8")
