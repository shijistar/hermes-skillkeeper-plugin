"""Cursor semantics: what a run settles, and how far the watermark may move.

The old cursor was "the last id of this session's slice", used as a global
watermark — a later session's run replayed history and walked the cursor
backwards. These tests pin the replacement: a run settles only what it handled,
and the watermark stops at the first entry nobody has settled.
"""
from __future__ import annotations

import json
from pathlib import Path

from skillkeeper import bootstrap, ledger


def write_ledger(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")


def entry(entry_id: str, rel: str, before: str | None, after: str, *, session: str) -> dict:
    return {
        "id": entry_id,
        "ts": "2026-12-07T00:00:00+00:00",
        "actor": "curator",
        "action": "patch" if before else "create",
        "skill": "demo",
        "evidence": {"session_id": session},
        "before": [{"path": rel, "sha256": before}] if before else [],
        "after": [{"path": rel, "sha256": after}],
    }


def make_runtime(tmp_path: Path, commits: list, *, committer=None):
    home = tmp_path / "home"
    (home / "skills" / "demo").mkdir(parents=True)
    (home / "plugin-data" / "skillkeeper").mkdir(parents=True)
    (home / ".curator_backups" / "blobs").mkdir(parents=True)
    skills = home / "skills"
    for name in ("a.md", "b.md", "c.md"):
        (skills / "demo" / name).write_text(f"{name}\n", encoding="utf-8")
    return skills, bootstrap.Skillkeeper(
        home=home,
        plugin_dir=tmp_path,
        cfg={
            "content": {"mode": "summary"},
            "summary": {"mode": "digest"},
            "notify": {"language": "en", "include_content": True},
            "completion": {"idle_seconds": 1},
            "git": {"mode": "on"},
        },
        sender=lambda chat, text: None,
        committer=committer or (lambda changes, message: commits.append(dict(changes)) or "sha"),
        chat_resolver=lambda session_id: "oc_chat",
    )


def test_cross_session_replay_is_gone(tmp_path: Path) -> None:
    """A finishes after B: A's old entries must not be committed or reported again."""
    commits: list[dict] = []
    skills, runtime = make_runtime(tmp_path, commits)
    a = str(skills / "demo" / "a.md")
    b = str(skills / "demo" / "b.md")
    write_ledger(
        skills / ".curator_ledger.jsonl",
        [entry("e1", a, None, "sha-a1", session="A")],
    )
    runtime.tracker.on_skill("A", None)
    assert runtime.finish_review("A")

    write_ledger(
        skills / ".curator_ledger.jsonl",
        [entry("e1", a, None, "sha-a1", session="A"), entry("e2", b, None, "sha-b1", session="B")],
    )
    runtime.tracker.on_skill("B", None)
    assert runtime.finish_review("B")

    # A wakes up again with a memory-only run: nothing new, nothing to replay.
    runtime.tracker.on_memory("A", target="memory", text="note")
    text = runtime.finish_review("A")

    assert len(commits) == 2, commits
    assert text and "note" in text and "a.md" not in text
    state = runtime.state.load()
    assert state["last_entry_id"] == "e2"
    assert state["settled_ids"] == []


def test_earlier_session_is_not_skipped_by_a_later_watermark(tmp_path: Path) -> None:
    """B finishes first; A's entry sits before B's and must still be committed once."""
    commits: list[dict] = []
    skills, runtime = make_runtime(tmp_path, commits)
    a = str(skills / "demo" / "a.md")
    b = str(skills / "demo" / "b.md")
    write_ledger(
        skills / ".curator_ledger.jsonl",
        [entry("e1", a, None, "sha-a1", session="A"), entry("e2", b, None, "sha-b1", session="B")],
    )

    runtime.tracker.on_skill("B", None)
    assert runtime.finish_review("B")
    # The watermark may not move past e1: session A has not settled it.
    state = runtime.state.load()
    assert state["last_entry_id"] is None
    assert state["settled_ids"] == ["e2"]

    runtime.tracker.on_skill("A", None)
    assert runtime.finish_review("A")

    assert commits == [{"demo/b.md": "sha-b1"}, {"demo/a.md": "sha-a1"}]
    state = runtime.state.load()
    assert state["last_entry_id"] == "e2"
    assert state["settled_ids"] == []


def test_failed_commit_keeps_the_entry_for_the_next_run(tmp_path: Path) -> None:
    outcomes: list[str | None] = [None, "sha-ok"]

    def committer(changes, message):
        outcome = outcomes.pop(0)
        if outcome:
            commits.append(dict(changes))
        return outcome

    commits: list[dict] = []
    skills, runtime = make_runtime(tmp_path, commits, committer=committer)
    a = str(skills / "demo" / "a.md")
    write_ledger(skills / ".curator_ledger.jsonl", [entry("e1", a, None, "sha-a1", session="A")])

    runtime.tracker.on_skill("A", None)
    text = runtime.finish_review("A")
    state = runtime.state.load()
    assert state.get("last_entry_id") is None
    assert state["pending_sessions"] == ["A"]
    assert text and "commit failed" in text

    # The next review of any session carries the deferred entry and settles it.
    runtime.tracker.on_memory("B", target="memory", text="unrelated")
    runtime.finish_review("B")
    state = runtime.state.load()
    assert state["last_entry_id"] == "e1"
    assert state["pending_sessions"] == []
    assert commits == [{"demo/a.md": "sha-a1"}]


def test_curator_and_review_do_not_commit_the_same_entry(tmp_path: Path) -> None:
    commits: list[dict] = []
    skills, runtime = make_runtime(tmp_path, commits)
    a = str(skills / "demo" / "a.md")
    a_sha = __import__("hashlib").sha256((skills / "demo" / "a.md").read_bytes()).hexdigest()
    write_ledger(skills / ".curator_ledger.jsonl", [entry("e1", a, None, a_sha, session="A")])

    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "run.json").write_text(
        json.dumps({"started_at": "2026-12-06T00:00:00+00:00", "auto_transitions": {"checked": 1}}),
        encoding="utf-8",
    )

    runtime.run_curator({"run_dir": str(run_dir)})
    assert len(commits) == 1

    runtime.tracker.on_skill("A", None)
    assert runtime.finish_review("A") is None  # nothing left for the review pipeline
    assert len(commits) == 1


def test_curator_without_started_at_reports_only(tmp_path: Path) -> None:
    commits: list[dict] = []
    skills, runtime = make_runtime(tmp_path, commits)
    a = str(skills / "demo" / "a.md")
    write_ledger(skills / ".curator_ledger.jsonl", [entry("e1", a, None, "sha-a1", session="A")])
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "run.json").write_text(json.dumps({"auto_transitions": {}}), encoding="utf-8")

    text = runtime.run_curator({"run_dir": str(run_dir)})

    assert commits == []
    assert text and "started_at" in text
    assert runtime.state.load().get("last_entry_id") is None


def test_a_concurrent_writer_does_not_lose_settled_ids(tmp_path: Path) -> None:
    """Another process may settle entries between our read and our write."""
    commits: list[dict] = []
    skills, runtime = make_runtime(tmp_path, commits)
    a = str(skills / "demo" / "a.md")
    write_ledger(skills / ".curator_ledger.jsonl", [entry("e1", a, None, "sha-a1", session="A")])

    real = runtime.state.mutate

    def racing(apply):
        # Simulate the other process settling one of its own entries first.
        real(lambda data: data.update(settled_ids=["e-foreign"], last_entry_id=None))
        return real(apply)

    runtime.state.mutate = racing
    runtime.tracker.on_skill("A", None)
    assert runtime.finish_review("A")

    settled = runtime.state.load()["settled_ids"]
    assert "e-foreign" in settled, settled
    assert "e1" in settled or runtime.state.load()["last_entry_id"] == "e1"


def test_a_concurrent_deferral_is_not_cleared_by_our_success(tmp_path: Path) -> None:
    """Another process may defer a session between our read and our write."""
    commits: list[dict] = []
    skills, runtime = make_runtime(tmp_path, commits)
    a = str(skills / "demo" / "a.md")
    write_ledger(skills / ".curator_ledger.jsonl", [entry("e1", a, None, "sha-a1", session="A")])

    real = runtime.state.mutate

    def racing(apply):
        real(lambda data: data.update(pending_sessions=["X"]))
        return real(apply)

    runtime.state.mutate = racing
    runtime.tracker.on_skill("A", None)
    assert runtime.finish_review("A")

    assert runtime.state.load()["pending_sessions"] == ["X"]


def test_migration_keeps_a_legacy_deferral(tmp_path: Path) -> None:
    """A 0.2.x pending session is debt, not history: migrating must not settle it."""
    commits: list[dict] = []
    skills, runtime = make_runtime(tmp_path, commits)
    a = str(skills / "demo" / "a.md")
    b = str(skills / "demo" / "b.md")
    write_ledger(
        skills / ".curator_ledger.jsonl",
        [entry("e1", a, None, "sha-a1", session="A"), entry("e2", b, None, "sha-b1", session="B")],
    )
    runtime.state.update(last_entry_id="e2", pending_sessions=["B"])  # 0.2.x shape

    # The next review carries the deferred session, whichever session triggers it.
    runtime.tracker.on_skill("A", None)
    assert runtime.finish_review("A")

    assert commits == [{"demo/b.md": "sha-b1"}]
    state = runtime.state.load()
    assert state["pending_sessions"] == []
    assert state["last_entry_id"] == "e2"


def test_legacy_cursor_is_migrated_without_replay(tmp_path: Path) -> None:
    """A 0.2.x watermark can be anywhere: existing history must not be re-committed."""
    commits: list[dict] = []
    skills, runtime = make_runtime(tmp_path, commits)
    a = str(skills / "demo" / "a.md")
    b = str(skills / "demo" / "b.md")
    write_ledger(
        skills / ".curator_ledger.jsonl",
        [entry("e1", a, None, "sha-a1", session="A"), entry("e2", b, None, "sha-b1", session="B")],
    )
    runtime.state.update(last_entry_id="e1", last_report={"kind": "review"})  # 0.2.x shape

    runtime.tracker.on_skill("B", None)
    assert runtime.finish_review("B") is None  # nothing new for B after the migration

    write_ledger(
        skills / ".curator_ledger.jsonl",
        [
            entry("e1", a, None, "sha-a1", session="A"),
            entry("e2", b, None, "sha-b1", session="B"),
            entry("e3", a, "sha-a1", "sha-a2", session="A"),
        ],
    )
    runtime.tracker.on_skill("A", None)
    assert runtime.finish_review("A")

    assert commits == [{"demo/a.md": "sha-a2"}]
    state = runtime.state.load()
    assert state["last_entry_id"] == "e3"
    assert state["cursor_semantic"] == "v2"
    assert state["settled_ids"] == []


def test_advance_cursor_stops_at_the_first_gap() -> None:
    entries = [{"id": "e1"}, {"id": "e2"}, {"id": "e3"}]
    cursor, remaining = ledger.advance_cursor(entries, None, ["e1", "e3"])
    assert cursor == "e1"
    assert remaining == ["e3"]

    cursor, remaining = ledger.advance_cursor(entries, "e1", ["e1", "e2", "e3"])
    assert cursor == "e3"
    assert remaining == []


def test_settled_ids_are_bounded() -> None:
    bounded = ledger.settle([], [f"e{i}" for i in range(ledger.MAX_SETTLED + 20)])
    assert len(bounded) == ledger.MAX_SETTLED
    assert bounded[-1] == f"e{ledger.MAX_SETTLED + 19}"


def test_unknown_cursor_keeps_the_watermark() -> None:
    cursor, remaining = ledger.advance_cursor([{"id": "e9"}], "e1", ["e9"])
    assert cursor == "e1"
    assert remaining == ["e9"]


def test_a_review_report_falls_back_to_force_chat(tmp_path: Path) -> None:
    """A session with no Feishu row (CLI, sub-session) must not silently drop the report."""
    commits: list[dict] = []
    skills, runtime = make_runtime(tmp_path, commits)
    sent: list[tuple[str, str]] = []
    runtime._chat_resolver = lambda session_id: None          # nothing in the sessions table
    runtime._sender = lambda chat, text: sent.append((chat, text))
    runtime.cfg = {**runtime.cfg, "notify": {**runtime.cfg["notify"], "force_chat": "oc_fallback"}}
    a = str(skills / "demo" / "a.md")
    write_ledger(skills / ".curator_ledger.jsonl", [entry("e1", a, None, "sha-a1", session="A")])

    runtime.tracker.on_skill("A", None)
    assert runtime.finish_review("A")

    assert sent and sent[0][0] == "oc_fallback"
