"""The ledger sweep: the safety net for reviews whose hooks never reached the plugin."""
from __future__ import annotations

import datetime
from pathlib import Path

from tests.test_cursor import entry, make_runtime, write_ledger


def with_grace(runtime, seconds: float, max_age: float = 10 ** 7):
    runtime.cfg = {
        **runtime.cfg,
        "completion": {
            **runtime.cfg["completion"],
            "sweep_grace_seconds": seconds,
            "sweep_max_age_seconds": max_age,
        },
    }
    return runtime


def test_sweep_finishes_a_session_that_no_hook_claimed(tmp_path: Path) -> None:
    commits: list[dict] = []
    skills, runtime = make_runtime(tmp_path, commits)
    with_grace(runtime, 0)
    a = str(skills / "demo" / "a.md")
    write_ledger(skills / ".curator_ledger.jsonl", [entry("e1", a, None, "sha-a1", session="A")])

    runtime.sweep()

    assert commits == [{"demo/a.md": "sha-a1"}]


def test_sweep_waits_for_the_grace_period(tmp_path: Path) -> None:
    commits: list[dict] = []
    skills, runtime = make_runtime(tmp_path, commits)
    with_grace(runtime, 3600)  # the review may still be writing
    row = entry("e1", str(skills / "demo" / "a.md"), None, "sha-a1", session="A")
    row["ts"] = datetime.datetime.now(datetime.timezone.utc).isoformat()  # written just now
    write_ledger(skills / ".curator_ledger.jsonl", [row])

    runtime.sweep()

    assert commits == []


def test_sweep_never_touches_foreground_edits(tmp_path: Path) -> None:
    commits: list[dict] = []
    skills, runtime = make_runtime(tmp_path, commits)
    with_grace(runtime, 0)
    row = entry("e1", str(skills / "demo" / "a.md"), None, "sha-a1", session="A")
    row["actor"] = "agent"  # the foreground agent wrote this one
    write_ledger(skills / ".curator_ledger.jsonl", [row])

    runtime.sweep()

    assert commits == []


def test_sweep_does_not_recommit_what_it_settled(tmp_path: Path) -> None:
    commits: list[dict] = []
    skills, runtime = make_runtime(tmp_path, commits)
    with_grace(runtime, 0)
    write_ledger(
        skills / ".curator_ledger.jsonl",
        [entry("e1", str(skills / "demo" / "a.md"), None, "sha-a1", session="A")],
    )

    runtime.sweep()
    runtime._ledger_seen = None  # pretend the file changed again
    runtime.sweep()

    assert commits == [{"demo/a.md": "sha-a1"}]


def test_sweep_ignores_entries_older_than_its_horizon(tmp_path: Path) -> None:
    """A fresh state file sees the whole ledger; old sessions must not stall the sweep."""
    commits: list[dict] = []
    skills, runtime = make_runtime(tmp_path, commits)
    runtime.cfg = {
        **runtime.cfg,
        "completion": {
            **runtime.cfg["completion"],
            "sweep_grace_seconds": 0,
            "sweep_max_age_seconds": 60,
        },
    }
    write_ledger(
        skills / ".curator_ledger.jsonl",
        [entry("e1", str(skills / "demo" / "a.md"), None, "sha-a1", session="A")],
    )

    runtime.sweep()  # the fixture entry is a day old

    assert commits == []


def test_a_later_sweep_picks_up_entries_that_aged_in(tmp_path: Path) -> None:
    """The ledger does not change while an entry waits out the grace period."""
    commits: list[dict] = []
    skills, runtime = make_runtime(tmp_path, commits)
    with_grace(runtime, 3600)
    row = entry("e1", str(skills / "demo" / "a.md"), None, "sha-a1", session="A")
    row["ts"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    write_ledger(skills / ".curator_ledger.jsonl", [row])
    runtime.sweep()
    assert commits == []

    with_grace(runtime, 0)  # the same file, now eligible
    runtime.sweep()
    assert commits == [{"demo/a.md": "sha-a1"}]

def test_an_aged_entry_does_not_bypass_the_grace_for_a_fresh_one(tmp_path: Path) -> None:
    """The quiet period belongs to the session's newest entry, not its oldest."""
    commits: list[dict] = []
    skills, runtime = make_runtime(tmp_path, commits)
    with_grace(runtime, 3600)
    now = datetime.datetime.now(datetime.timezone.utc)
    path = str(skills / "demo" / "a.md")
    aged = entry("e1", path, None, "sha-a1", session="A")
    aged["ts"] = (now - datetime.timedelta(hours=2)).isoformat()
    fresh = entry("e2", path, None, "sha-a2", session="A")
    fresh["ts"] = now.isoformat()
    write_ledger(skills / ".curator_ledger.jsonl", [aged, fresh])

    runtime.sweep()

    assert commits == []
