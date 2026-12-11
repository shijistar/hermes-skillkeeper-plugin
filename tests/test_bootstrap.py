from __future__ import annotations

import json
from pathlib import Path

from skillkeeper import bootstrap
from tests.support import store_blob


def write_ledger(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")


def make_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "skills").mkdir(parents=True)
    (home / "plugin-data" / "skillkeeper").mkdir(parents=True)
    (home / ".curator_backups" / "blobs").mkdir(parents=True)
    return home


def entry(rel: str, before: str | None, after: str | None, *, session: str = "chat-1", actor: str = "curator") -> dict:
    return {
        "id": f"id-{rel}-{after}",
        "ts": "2026-12-07T00:00:00+00:00",
        "actor": actor,
        "action": "patch",
        "skill": "demo",
        "evidence": {"session_id": session},
        "before": [{"path": rel, "sha256": before}] if before else [],
        "after": [{"path": rel, "sha256": after}] if after else [],
    }


def test_review_commits_only_its_own_entries(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    skills = home / "skills"
    target = skills / "demo" / "SKILL.md"
    target.parent.mkdir(parents=True)
    target.write_text("review content\n", encoding="utf-8")

    before = store_blob(home, b"old\n")
    after = store_blob(home, b"old\n\n## New\n")
    write_ledger(
        skills / ".curator_ledger.jsonl",
        [
            entry(str(target), before, after, session="chat-1"),
            entry(str(target), after, after, session="chat-2"),  # another session
            entry(str(target), after, after, session="chat-1", actor="agent"),  # foreground
        ],
    )

    sent: list[tuple[str, str]] = []
    commits: list[tuple[dict, str]] = []
    runtime = bootstrap.Skillkeeper(
        home=home,
        plugin_dir=tmp_path,
        cfg={
            "content": {"mode": "summary", "diff": {"max_lines_per_file": 40, "max_lines_total": 120}},
            "summary": {"mode": "digest", "auto": {"max_files": 2, "max_added_lines": 40, "max_block_chars": 1000}},
            "notify": {"include_content": True, "language": "en"},
            "completion": {"idle_seconds": 1},
            "git": {"mode": "on"},
        },
        sender=lambda chat, text: sent.append((chat, text)),
        committer=lambda changes, message: commits.append((dict(changes), message)) or "sha-1",
        chat_resolver=lambda session_id: "oc_chat",
    )
    runtime.tracker.on_skill("chat-1", None)  # drive finish directly, no worker race

    text = runtime.finish_review("chat-1")

    assert text and "demo" in text
    assert commits and commits[0][0] == {"demo/SKILL.md": after}
    assert sent and sent[0][0] == "oc_chat"
    assert "New" in sent[0][1]
    assert runtime.state.load()["last_entry_id"].startswith("id-")


def test_second_finish_with_no_new_entries_is_a_noop(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    skills = home / "skills"
    target = skills / "demo.md"
    target.write_text("x\n", encoding="utf-8")
    after = store_blob(home, b"x\n")
    write_ledger(skills / ".curator_ledger.jsonl", [entry(str(target), None, after)])

    commits: list[dict] = []
    runtime = bootstrap.Skillkeeper(
        home=home,
        plugin_dir=tmp_path,
        cfg={"content": {"mode": "summary"}, "summary": {"mode": "digest"}, "notify": {"language": "en"}, "git": {"mode": "on"}},
        sender=lambda chat, text: None,
        committer=lambda changes, message: commits.append(dict(changes)) or "sha",
        chat_resolver=lambda session_id: "oc_chat",
    )
    runtime.tracker.on_skill("chat-1", None)
    assert runtime.finish_review("chat-1")
    runtime.tracker.on_skill("chat-1", None)
    assert runtime.finish_review("chat-1") is None
    assert len(commits) == 1


def test_memory_only_review_reports_without_committing(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    (home / "skills" / ".curator_ledger.jsonl").write_text("", encoding="utf-8")
    sent: list[str] = []
    commits: list[dict] = []
    runtime = bootstrap.Skillkeeper(
        home=home,
        plugin_dir=tmp_path,
        cfg={
            "content": {"mode": "summary"},
            "summary": {"mode": "digest"},
            "notify": {"include_content": True, "language": "en"},
        },
        sender=lambda chat, text: sent.append(text),
        committer=lambda changes, message: commits.append(dict(changes)) or "sha",
        chat_resolver=lambda session_id: "oc_chat",
    )
    runtime.tracker.on_memory("chat-1", target="user", text="prefers previews")
    text = runtime.finish_review("chat-1")

    assert commits == []
    assert text and "prefers previews" in text
    assert sent
