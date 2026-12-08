from __future__ import annotations

import json
from pathlib import Path

from skillkeeper import bootstrap
from tests.support import store_blob


def entry(path: Path, sha: str, *, session: str, eid: str) -> dict:
    return {
        "id": eid,
        "ts": "2026-12-07T00:00:00+00:00",
        "actor": "curator",
        "action": "patch",
        "skill": "demo",
        "evidence": {"session_id": session},
        "before": [],
        "after": [{"path": str(path), "sha256": sha}],
    }


def write_ledger(repo: Path, rows: list[dict]) -> None:
    (repo / ".curator_ledger.jsonl").write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8"
    )


def make_runtime(tmp_path: Path, *, cfg: dict | None = None, clock=None, llm=None):
    import time

    clock = clock or time.monotonic
    sent: list[tuple[str, str]] = []
    commits: list[tuple[dict, str]] = []
    base = {
        "content": {"mode": "summary"},
        "summary": {"mode": "digest"},
        "notify": {"include_content": True, "language": "en", "review": True},
        "completion": {"mode": "idle", "idle_seconds": 1},
        "git": {"mode": "on"},
    }
    base.update(cfg or {})
    runtime = bootstrap.Skillkeeper(
        home=tmp_path,
        plugin_dir=tmp_path,
        cfg=base,
        clock=clock,
        sender=lambda chat, text: sent.append((chat, text)),
        committer=lambda changes, message: commits.append((dict(changes), message)) or "feedface1234",
        llm=llm,
        chat_resolver=lambda session_id: "oc_chat",
    )
    runtime._ensure_worker = lambda: None  # drive poll()/finish_review() deterministically
    (tmp_path / ".curator_backups" / "blobs").mkdir(parents=True, exist_ok=True)
    return runtime, sent, commits


class Alive:
    def is_alive(self) -> bool:
        return True


def test_timeout_defers_then_next_run_commits_and_notes_the_carryover(tmp_path: Path) -> None:
    skills = tmp_path / "skills"
    skills.mkdir()
    first = skills / "a.md"
    first.write_text("one\n", encoding="utf-8")
    first_sha = store_blob(tmp_path, b"one\n")
    write_ledger(skills, [entry(first, first_sha, session="chat-1", eid="e1")])

    now = [0.0]
    runtime, sent, commits = make_runtime(tmp_path, clock=lambda: now[0])
    runtime.on_skill_event(session_id="chat-1", thread=None)

    now[0] = 2.0
    assert runtime.tracker.is_ready("chat-1")  # idle gap elapsed, so the run would be closed
    now[0] = 901.0  # ...but it is past the 15-minute cap
    runtime.poll()

    assert runtime.state.load()["pending_sessions"] == ["chat-1"]
    assert sent == [] and commits == []

    second = skills / "b.md"
    second.write_text("two\n", encoding="utf-8")
    second_sha = store_blob(tmp_path, b"two\n")
    write_ledger(
        skills,
        [
            entry(first, first_sha, session="chat-1", eid="e1"),
            entry(second, second_sha, session="chat-2", eid="e2"),
        ],
    )
    now[0] = 910.0
    runtime.on_skill_event(session_id="chat-2", thread=None)
    now[0] = 912.0
    text = runtime.finish_review("chat-2")

    assert text and "1 entr" in text and "earlier timed-out" in text
    assert commits and set(commits[0][0]) == {"a.md", "b.md"}
    assert runtime.state.load()["pending_sessions"] == []


def test_idle_mode_ignores_a_live_review_thread(tmp_path: Path) -> None:
    now = [0.0]
    runtime, _, _ = make_runtime(tmp_path, clock=lambda: now[0])
    runtime.on_skill_event(session_id="chat-1", thread=Alive())

    now[0] = 2.0
    assert runtime.tracker.is_ready("chat-1")


def test_thread_mode_never_falls_back_to_the_idle_gap(tmp_path: Path) -> None:
    now = [0.0]
    cfg = {"completion": {"mode": "thread", "idle_seconds": 1}}
    runtime, _, _ = make_runtime(tmp_path, cfg=cfg, clock=lambda: now[0])
    runtime.on_skill_event(session_id="chat-1", thread=None)

    now[0] = 10_000.0
    assert not runtime.tracker.is_ready("chat-1")


def test_notify_review_false_still_commits(tmp_path: Path) -> None:
    skills = tmp_path / "skills"
    skills.mkdir()
    target = skills / "a.md"
    target.write_text("x\n", encoding="utf-8")
    sha = store_blob(tmp_path, b"x\n")
    write_ledger(skills, [entry(target, sha, session="chat-1", eid="e1")])

    cfg = {"notify": {"include_content": True, "language": "en", "review": False}}
    runtime, sent, commits = make_runtime(tmp_path, cfg=cfg)
    runtime.on_skill_event(session_id="chat-1", thread=None)

    assert runtime.finish_review("chat-1")
    assert commits and not sent


def test_git_disabled_reports_without_committing(tmp_path: Path) -> None:
    skills = tmp_path / "skills"
    skills.mkdir()
    target = skills / "a.md"
    target.write_text("x\n", encoding="utf-8")
    sha = store_blob(tmp_path, b"x\n")
    write_ledger(skills, [entry(target, sha, session="chat-1", eid="e1")])

    runtime, sent, commits = make_runtime(tmp_path, cfg={"git": {"mode": "off"}})
    runtime.on_skill_event(session_id="chat-1", thread=None)

    assert runtime.finish_review("chat-1")
    assert sent and not commits


def test_auto_decision_is_printed(tmp_path: Path) -> None:
    skills = tmp_path / "skills"
    skills.mkdir()
    target = skills / "a.md"
    target.write_text("x\n", encoding="utf-8")
    sha = store_blob(tmp_path, b"x\n")
    write_ledger(skills, [entry(target, sha, session="chat-1", eid="e1")])

    runtime, _, _ = make_runtime(tmp_path, cfg={"summary": {"mode": "auto"}})
    runtime.on_skill_event(session_id="chat-1", thread=None)

    text = runtime.finish_review("chat-1")

    assert text and "auto→digest (1 files, +1/-0)" in text


def test_llm_failure_skip_hides_content_but_keeps_the_skeleton(tmp_path: Path) -> None:
    skills = tmp_path / "skills"
    skills.mkdir()
    target = skills / "a.md"
    target.write_text("x\n", encoding="utf-8")
    sha = store_blob(tmp_path, b"x\n")
    write_ledger(skills, [entry(target, sha, session="chat-1", eid="e1")])

    def boom(prompt: str, timeout: float):
        raise RuntimeError("provider down")

    cfg = {"summary": {"mode": "llm", "llm_failure": "skip"}}
    runtime, _, _ = make_runtime(tmp_path, cfg=cfg, llm=boom)
    runtime.on_skill_event(session_id="chat-1", thread=None)

    text = runtime.finish_review("chat-1")

    assert text and "Background review finished" in text
    assert "a.md" not in text
    assert "llm unavailable" in text


def test_auto_mode_reports_without_committing_outside_a_repo(tmp_path: Path) -> None:
    skills = tmp_path / "skills"  # plain directory: not a git repository
    skills.mkdir()
    target = skills / "a.md"
    target.write_text("x\n", encoding="utf-8")
    sha = store_blob(tmp_path, b"x\n")
    write_ledger(skills, [entry(target, sha, session="chat-1", eid="e1")])

    runtime, sent, commits = make_runtime(tmp_path, cfg={"git": {"mode": "auto"}})
    runtime.on_skill_event(session_id="chat-1", thread=None)
    text = runtime.finish_review("chat-1")

    assert text and "not a git repository" in text
    assert sent and not commits


def test_auto_mode_commits_inside_a_repo(tmp_path: Path, repo: Path) -> None:
    target = repo / "a.md"
    target.write_text("x\n", encoding="utf-8")
    sha = store_blob(tmp_path, b"x\n")
    write_ledger(repo, [entry(target, sha, session="chat-1", eid="e1")])

    runtime, sent, commits = make_runtime(tmp_path, cfg={"git": {"mode": "auto"}})
    runtime.on_skill_event(session_id="chat-1", thread=None)
    text = runtime.finish_review("chat-1")

    assert text and commits
    assert "not a git repository" not in text


def test_off_mode_never_mentions_the_repository(tmp_path: Path) -> None:
    skills = tmp_path / "skills"
    skills.mkdir()
    target = skills / "a.md"
    target.write_text("x\n", encoding="utf-8")
    sha = store_blob(tmp_path, b"x\n")
    write_ledger(skills, [entry(target, sha, session="chat-1", eid="e1")])

    runtime, sent, commits = make_runtime(tmp_path, cfg={"git": {"mode": "off"}})
    runtime.on_skill_event(session_id="chat-1", thread=None)
    text = runtime.finish_review("chat-1")

    assert text and not commits
    assert "not a git repository" not in text
