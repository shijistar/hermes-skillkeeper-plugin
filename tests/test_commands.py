from __future__ import annotations

import json
import subprocess
from pathlib import Path

from skillkeeper import bootstrap, commands
from tests.support import store_blob

CFG = {
    "content": {"mode": "diff"},
    "summary": {"enabled": True},
    "notify": {"include_content": True, "language": "en"},
    "completion": {"idle_seconds": 1},
}


def make_runtime(repo: Path) -> bootstrap.Skillkeeper:
    home = repo.parent
    (home / ".curator_backups" / "blobs").mkdir(parents=True, exist_ok=True)
    return bootstrap.Skillkeeper(
        home=home,
        plugin_dir=home,
        cfg=CFG,
        sender=lambda chat, text: None,
        committer=lambda changes, message: "deadbeefcafe",
        chat_resolver=lambda session_id: "oc_chat",
    )


def head_sha(repo: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True, text=True, check=True
    ).stdout.strip()


def test_empty_args_print_usage(repo: Path) -> None:
    runtime = make_runtime(repo)
    assert "/skillkeeper diff" in commands.handle(runtime, "")
    assert "/skillkeeper config" in commands.handle(runtime, "bogus")


def test_config_reports_effective_values(repo: Path) -> None:
    runtime = make_runtime(repo)
    runtime.state.update(last_entry_id="entry-7", last_report={"kind": "review", "commit": "abc123"})

    text = commands.handle(runtime, "config")

    assert "content.mode = diff" in text
    assert "summary.enabled = True" in text
    assert "cursor = entry-7" in text
    assert "last report = review @ abc123" in text


def test_report_prints_last_report(repo: Path) -> None:
    runtime = make_runtime(repo)
    assert commands.handle(runtime, "report") == "no report yet"
    runtime.state.update(last_report={"kind": "review", "text": "🧠 done"})
    assert commands.handle(runtime, "report") == "🧠 done"


def test_diff_last_uses_the_committed_sha(repo: Path) -> None:
    runtime = make_runtime(repo)
    runtime.state.update(last_report={"kind": "review", "commit": head_sha(repo)})

    text = commands.handle(runtime, "diff last")

    assert "a.md" in text
    assert "+v1" in text


def test_diff_sha_and_skill_filter(repo: Path) -> None:
    runtime = make_runtime(repo)
    sha = head_sha(repo)

    assert "+b1" in commands.handle(runtime, f"diff {sha} --skill b.md")
    assert "a.md" not in commands.handle(runtime, f"diff {sha} --skill b.md")


def test_diff_entry_rebuilds_from_blobs_without_a_commit(repo: Path) -> None:
    runtime = make_runtime(repo)
    target = repo / "a.md"
    before = store_blob(repo.parent, b"v1\n")
    after = store_blob(repo.parent, b"v1\nv2\n")
    (repo / ".curator_ledger.jsonl").write_text(
        json.dumps(
            {
                "id": "entry-1",
                "actor": "curator",
                "action": "patch",
                "before": [{"path": str(target), "sha256": before}],
                "after": [{"path": str(target), "sha256": after}],
            }
        )
        + "\n",
        encoding="utf-8",
    )

    text = commands.handle(runtime, "diff entry-1")

    assert "+v2" in text and "a.md" in text
    assert commands.handle(runtime, "diff entry-missing") == "no ledger entry entry-missing"


def test_handler_converts_exceptions_to_text() -> None:
    handler = commands.make_handler(None)
    assert handler("config").startswith("skillkeeper error:")

def test_an_entry_diff_shows_a_deleted_file(repo: Path) -> None:
    """A deletion has only `before`; the diff must not print "no text diff"."""
    runtime = make_runtime(repo)
    sha = store_blob(repo.parent, b"bye\n")
    row = {
        "id": "e-del",
        "actor": "curator",
        "action": "delete",
        "skill": "demo",
        "evidence": {"session_id": "chat-1"},
        "before": [{"path": str(repo / "gone.md"), "sha256": sha}],
        "after": [],
    }
    runtime.ledger_path.write_text(json.dumps(row) + "\n", encoding="utf-8")

    out = commands.handle(runtime, "diff e-del")

    assert "-bye" in out
