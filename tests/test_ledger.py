from __future__ import annotations

import json
from pathlib import Path

from skillkeeper import ledger


def write_ledger(path: Path, entries: list[dict]) -> None:
    path.write_text(
        "\n".join(json.dumps(entry, ensure_ascii=False) for entry in entries) + "\n",
        encoding="utf-8",
    )


def entry(entry_id: str, actor: str, action: str, before=(), after=(), session="s1") -> dict:
    return {
        "id": entry_id,
        "ts": "2026-12-07T00:00:00+00:00",
        "actor": actor,
        "action": action,
        "skill": "demo",
        "evidence": {"session_id": session} if session else {},
        "before": [{"path": p, "sha256": s} for p, s in before],
        "after": [{"path": p, "sha256": s} for p, s in after],
    }


def test_read_entries_skips_malformed_lines(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    path.write_text('{"id": "a"}\nnot json\n\n{"id": "b"}\n', encoding="utf-8")
    assert [item["id"] for item in ledger.read_entries(path)] == ["a", "b"]


def test_read_entries_missing_file(tmp_path: Path) -> None:
    assert ledger.read_entries(tmp_path / "nope.jsonl") == []


def test_entries_after_uses_ids_and_survives_trims() -> None:
    entries = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
    assert [e["id"] for e in ledger.entries_after(entries, "a")] == ["b", "c"]
    assert [e["id"] for e in ledger.entries_after(entries, None)] == ["a", "b", "c"]
    assert [e["id"] for e in ledger.entries_after(entries, "gone")] == ["a", "b", "c"]


def test_change_set_last_touch_wins(tmp_path: Path) -> None:
    repo = tmp_path / "skills"
    repo.mkdir()
    a = str(repo / "a.md")
    b = str(repo / "b.md")
    entries = [
        entry("1", "curator", "patch", before=[(a, "old")], after=[(a, "new")]),
        entry("2", "curator", "patch", before=[(a, "new")], after=[(a, "newer")], session="s1"),
    ]
    assert ledger.change_set(entries, repo) == {"a.md": "newer"}
    entries.append(entry("3", "curator", "delete", before=[(a, "newer")], after=[], session="s1"))
    assert ledger.change_set(entries, repo) == {"a.md": None}
    entries.append(entry("4", "curator", "create", before=[], after=[(b, "b1")], session="s1"))
    assert ledger.change_set(entries, repo) == {"a.md": None, "b.md": "b1"}


def test_change_set_ignores_paths_outside_the_repo(tmp_path: Path) -> None:
    repo = tmp_path / "skills"
    repo.mkdir()
    inside = str(repo / "a.md")
    outside = str(tmp_path / "elsewhere.md")
    entries = [entry("1", "curator", "patch", before=[], after=[(inside, "s"), (outside, "t")])]
    assert ledger.change_set(entries, repo) == {"a.md": "s"}


def test_filters(tmp_path: Path) -> None:
    entries = [
        entry("1", "curator", "archive", session=""),
        entry("2", "curator", "patch", session="chat-1"),
        entry("3", "agent", "patch", session="chat-1"),
    ]
    assert [e["id"] for e in ledger.by_actor(entries, "curator")] == ["1", "2"]
    assert [e["id"] for e in ledger.excluding_actions(entries, {"archive"})] == ["2", "3"]
    assert [e["id"] for e in ledger.with_sessions(entries, {"chat-1"})] == ["2", "3"]
    assert [e["id"] for e in ledger.with_sessions(entries, set())] == ["1", "2", "3"]
