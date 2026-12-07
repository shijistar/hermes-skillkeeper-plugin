from __future__ import annotations

import json
from pathlib import Path

from skillkeeper import bootstrap
from tests.support import store_blob

CFG = {
    "content": {"mode": "summary"},
    "summary": {"mode": "digest"},
    "notify": {"include_content": True, "language": "en", "curator": True, "force_chat": "oc_chat"},
    "completion": {"idle_seconds": 1},
    "git": {"enabled": True},
}


def entry(path: Path, before: str | None, after: str | None, *, ts: str, eid: str, actor: str = "curator") -> dict:
    return {
        "id": eid,
        "ts": ts,
        "actor": actor,
        "action": "patch",
        "skill": "demo",
        "evidence": {"session_id": "chat-1"},
        "before": [{"path": str(path), "sha256": before}] if before else [],
        "after": [{"path": str(path), "sha256": after}] if after else [],
    }


def write_ledger(repo: Path, rows: list[dict]) -> None:
    (repo / ".curator_ledger.jsonl").write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8"
    )


def make_run(tmp_path: Path, *, started_at: str = "2026-12-06T17:49:04.412524+00:00") -> dict:
    run_dir = tmp_path / "curator-run"
    run_dir.mkdir(parents=True, exist_ok=True)
    record = {
        "started_at": started_at,
        "duration_seconds": 0.8,
        "auto_transitions": {"marked_stale": 2, "archived": 1, "reactivated": 0, "checked": 10},
        "consolidated": ["skill-a", "skill-b"],
        "llm_summary": "skipped (consolidation off)",
        "llm_error": None,
    }
    (run_dir / "run.json").write_text(json.dumps(record), encoding="utf-8")
    return {"run_dir": str(run_dir), "run_json_path": str(run_dir / "run.json")}


def make_runtime(tmp_path: Path, repo: Path, cfg: dict | None = None, chat: str | None = "oc_chat"):
    sent: list[tuple[str, str]] = []
    commits: list[tuple[dict, str]] = []
    runtime = bootstrap.Skillkeeper(
        home=tmp_path,
        plugin_dir=tmp_path,
        cfg=dict(cfg or CFG),
        sender=lambda chat_id, text: sent.append((chat_id, text)),
        committer=lambda changes, message: commits.append((dict(changes), message)) or "cafe12345678",
        chat_resolver=lambda session_id: chat,
    )
    (tmp_path / ".curator_backups" / "blobs").mkdir(parents=True, exist_ok=True)
    return runtime, sent, commits


def test_curator_commits_window_and_reports_state_changes(tmp_path: Path, repo: Path) -> None:
    after = store_blob(tmp_path, b"v2\n")
    (repo / "demo.md").write_text("v2\n", encoding="utf-8")
    (repo / ".curator_state").write_text("{}", encoding="utf-8")
    (repo / ".usage.json").write_text(json.dumps({"demo": {"state": "stale"}}), encoding="utf-8")
    write_ledger(
        repo,
        [
            entry(repo / "demo.md", None, after, ts="2026-12-06T10:00:00+00:00", eid="old"),
            entry(repo / "demo.md", None, after, ts="2026-12-06T17:49:05+00:00", eid="fresh"),
            entry(repo / "demo.md", None, after, ts="2026-12-06T17:49:06+00:00", eid="agent", actor="agent"),
        ],
    )
    runtime, sent, commits = make_runtime(tmp_path, repo)
    runtime.state.update(curator_states={"demo": "active"})

    text = runtime.run_curator(make_run(tmp_path))

    assert text and "Curator run #1" in text
    assert commits, "the window must produce a commit"
    changes, message = commits[0]
    assert set(changes) == {"demo.md", ".curator_state"}
    assert message.startswith("chore(curator): 2 stale, 1 archived, 2 consolidated")
    assert sent and sent[0][0] == "oc_chat"
    assert "demo: active→stale" in sent[0][1]
    assert "consolidated: skill-a, skill-b" in sent[0][1]
    assert runtime.state.load()["curator_states"] == {"demo": "stale"}


def test_notify_curator_false_still_commits(tmp_path: Path, repo: Path) -> None:
    after = store_blob(tmp_path, b"v2\n")
    (repo / "demo.md").write_text("v2\n", encoding="utf-8")
    write_ledger(repo, [entry(repo / "demo.md", None, after, ts="2026-12-06T17:49:05+00:00", eid="fresh")])
    cfg = json.loads(json.dumps(CFG))
    cfg["notify"]["curator"] = False
    runtime, sent, commits = make_runtime(tmp_path, repo, cfg=cfg)

    runtime.run_curator(make_run(tmp_path))

    assert commits and not sent


def test_git_disabled_reports_without_committing(tmp_path: Path, repo: Path) -> None:
    after = store_blob(tmp_path, b"v2\n")
    (repo / "demo.md").write_text("v2\n", encoding="utf-8")
    write_ledger(repo, [entry(repo / "demo.md", None, after, ts="2026-12-06T17:49:05+00:00", eid="fresh")])
    cfg = json.loads(json.dumps(CFG))
    cfg["git"]["enabled"] = False
    runtime, sent, commits = make_runtime(tmp_path, repo, cfg=cfg)

    text = runtime.run_curator(make_run(tmp_path))

    assert text and sent and not commits


def test_missing_run_json_still_reports(tmp_path: Path, repo: Path) -> None:
    write_ledger(repo, [])
    runtime, sent, commits = make_runtime(tmp_path, repo)

    text = runtime.run_curator({"run_dir": str(tmp_path / "nope")})

    assert text and "Curator run #1" in text
    assert sent and not commits
