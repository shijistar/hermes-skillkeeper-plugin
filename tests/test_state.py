"""State store: one file, many writers."""
from __future__ import annotations

import json

import threading
from pathlib import Path

from skillkeeper.state import StateStore


def test_concurrent_mutate_keeps_every_key(tmp_path: Path) -> None:
    """Two writers inside one process must not lose each other's fields."""
    store = StateStore(tmp_path / "state.json")

    def worker(index: int) -> None:
        for step in range(20):
            store.mutate(lambda data: data.update({f"k{index}-{step}": step}))

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(store.load()) == 160


def test_two_instances_serialise_through_the_lock_file(tmp_path: Path) -> None:
    """A second Hermes process is another ``StateStore``: only flock serialises it."""
    first = StateStore(tmp_path / "state.json")
    second = StateStore(tmp_path / "state.json")

    def worker(store: StateStore, name: str) -> None:
        for step in range(20):
            store.update(**{f"{name}-{step}": step})

    threads = [
        threading.Thread(target=worker, args=(first, "a")),
        threading.Thread(target=worker, args=(second, "b")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    data = first.load()
    assert len(data) == 40
    assert (tmp_path / "state.json.lock").exists()


def test_corrupt_state_reads_as_empty_and_is_rewritten(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    store.path.write_text("{not json", encoding="utf-8")
    assert store.load() == {}
    store.update(last_entry_id="e1")
    assert store.load()["last_entry_id"] == "e1"

def test_mutate_leaves_an_unreadable_state_file_alone(tmp_path: Path) -> None:
    """A permission error is not "empty state": rewriting would drop the cursor and retries."""
    path = tmp_path / "state.json"
    store = StateStore(path)
    store.update(last_entry_id="e1", settled_ids=["a"])
    before = path.read_text(encoding="utf-8")
    path.chmod(0o000)
    try:
        store.mutate(lambda data: data.update(pending_sessions=["s1"]))
        assert store.last_write_ok is False
    finally:
        path.chmod(0o644)

    assert path.read_text(encoding="utf-8") == before


def test_a_corrupt_state_file_is_still_rebuilt(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text("{", encoding="utf-8")
    store = StateStore(path)

    store.mutate(lambda data: data.update(last_entry_id="e1"))

    assert json.loads(path.read_text(encoding="utf-8"))["last_entry_id"] == "e1"


def test_mutate_reports_a_failed_save(tmp_path: Path, monkeypatch) -> None:
    store = StateStore(tmp_path / "state.json")
    monkeypatch.setattr(store, "save", lambda data: False)

    store.mutate(lambda data: data.update(last_entry_id="e1"))

    assert store.last_write_ok is False
