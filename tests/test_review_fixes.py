"""Regression tests for the acceptance gaps the code review listed (A9/A14/A15/S9 + empty tree)."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from skillkeeper import commit as commit_mod, report
from tests.support import sha_of, store_blob
from tests.test_cursor import entry, make_runtime, write_ledger
from tests.test_pending import make_runtime as make_pending_runtime


def test_identical_content_produces_no_commit(repo: Path, home: Path) -> None:
    """The tree would equal HEAD: an empty commit is noise, not a change."""
    result = commit_mod.commit_changes(
        repo, {"a.md": sha_of(repo / "a.md")}, "noop", hermes_home=home
    )
    assert result.empty and result.sha is None


def test_readonly_git_dir_fails_open_and_then_recovers(repo: Path, home: Path) -> None:
    (repo / "b.md").write_text("b2\n", encoding="utf-8")
    digest = store_blob(home, b"b2\n")
    meta = repo / ".git"

    os.chmod(meta, 0o500)
    try:
        failed = commit_mod.try_commit(repo, {"b.md": digest}, "review: b", hermes_home=home)
    finally:
        os.chmod(meta, 0o755)

    assert failed.sha is None and failed.error

    recovered = commit_mod.try_commit(repo, {"b.md": digest}, "review: b", hermes_home=home)
    assert recovered.sha


def test_archive_entries_wait_for_the_curator_window(tmp_path: Path) -> None:
    commits: list[dict] = []
    skills, runtime = make_runtime(tmp_path, commits)
    a = str(skills / "demo" / "a.md")
    archived = entry("e1", a, None, "sha-a1", session="A")
    archived["action"] = "archive"
    write_ledger(skills / ".curator_ledger.jsonl", [archived])

    runtime.tracker.on_skill("A", None)
    assert runtime.finish_review("A") is None
    assert commits == []

    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "run.json").write_text(
        json.dumps({"started_at": "2026-12-06T00:00:00+00:00", "auto_transitions": {"archived": 1}}),
        encoding="utf-8",
    )
    runtime.run_curator({"run_dir": str(run_dir)})

    assert commits == [{"demo/a.md": "sha-a1"}]
    assert runtime.state.load()["last_entry_id"] == "e1"


def test_curator_retries_a_failed_commit_after_the_window_moves(tmp_path: Path) -> None:
    attempts: list[dict] = []

    def committer(changes, message):
        attempts.append(dict(changes))
        return None if len(attempts) == 1 else "sha-ok"

    skills, runtime = make_runtime(tmp_path, [], committer=committer)
    a = str(skills / "demo" / "a.md")
    write_ledger(skills / ".curator_ledger.jsonl", [entry("e1", a, None, "sha-a1", session="A")])

    first = tmp_path / "run1"
    first.mkdir()
    (first / "run.json").write_text(
        json.dumps({"started_at": "2026-12-05T00:00:00+00:00"}), encoding="utf-8"
    )
    runtime.run_curator({"run_dir": str(first)})
    state = runtime.state.load()
    assert state["curator_retry"] == ["e1"]
    assert state.get("last_entry_id") is None

    # A later window no longer covers e1 by timestamp; the retry set still does.
    second = tmp_path / "run2"
    second.mkdir()
    (second / "run.json").write_text(
        # Strictly after the entry's ts, so only the retry set can still carry it.
        json.dumps({"started_at": "2026-12-08T00:00:00+00:00"}), encoding="utf-8"
    )
    runtime.run_curator({"run_dir": str(second)})

    assert attempts == [{"demo/a.md": "sha-a1"}, {"demo/a.md": "sha-a1"}]
    state = runtime.state.load()
    assert state["curator_retry"] == []
    assert state["last_entry_id"] == "e1"


def test_llm_timeout_degrades_to_digest(tmp_path: Path) -> None:
    def slow_llm(prompt: str, timeout: float) -> str:
        time.sleep(0.2)
        return "too late"

    cfg = {
        "summary": {"mode": "llm", "llm_timeout_seconds": 0.01, "llm_failure": "digest"},
        "notify": {"include_content": True, "language": "en", "review": True},
    }
    runtime, sent, _ = make_pending_runtime(tmp_path, cfg=cfg, llm=slow_llm)
    runtime.tracker.on_memory("chat-1", target="memory", text="note")

    text = runtime.finish_review("chat-1")

    assert text and "llm unavailable" in text
    assert "too late" not in text


def test_missing_blob_is_reported_as_unreadable(repo: Path, home: Path) -> None:
    target = repo / "a.md"
    entry_row = {
        "id": "e1",
        "actor": "curator",
        "action": "patch",
        "before": [{"path": str(target), "sha256": sha_of(target)}],
        "after": [{"path": str(target), "sha256": "0" * 64}],  # never stored
    }

    analysis = report.analyse([entry_row], repo, home)

    assert analysis.files and analysis.files[0].unreadable is True
    text = report.render_review(
        {"content": {"mode": "summary"}, "notify": {"include_content": True}},
        "en",
        analysis,
    )
    assert "content unavailable" in text


def test_a_concurrent_curator_retry_is_not_cleared_by_our_success(tmp_path: Path) -> None:
    commits: list[dict] = []
    skills, runtime = make_runtime(tmp_path, commits)
    a = str(skills / "demo" / "a.md")
    write_ledger(skills / ".curator_ledger.jsonl", [entry("e1", a, None, "sha-a1", session="A")])

    real = runtime.state.mutate

    def racing(apply):
        real(lambda data: data.update(curator_retry=["e9"]))
        return real(apply)

    runtime.state.mutate = racing
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "run.json").write_text(
        json.dumps({"started_at": "2026-12-05T00:00:00+00:00"}), encoding="utf-8"
    )
    runtime.run_curator({"run_dir": str(run_dir)})

    assert runtime.state.load()["curator_retry"] == ["e9"]
