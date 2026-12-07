from __future__ import annotations

from pathlib import Path

from skillkeeper import report
from tests.support import store_blob


def entry(before=(), after=(), action="patch", entry_id="e1") -> dict:
    return {
        "id": entry_id,
        "actor": "curator",
        "action": action,
        "skill": "demo",
        "evidence": {"session_id": "chat-1"},
        "before": [{"path": p, "sha256": s} for p, s in before],
        "after": [{"path": p, "sha256": s} for p, s in after],
    }


def test_analyse_counts_lines_and_headings(tmp_path: Path, home: Path) -> None:
    repo = tmp_path / "skills"
    repo.mkdir()
    path = repo / "skills" / "demo" / "SKILL.md"
    path.parent.mkdir(parents=True)
    before = store_blob(home, b"# Title\n\nold line\n")
    after = store_blob(home, b"# Title\n\nold line\n\n## New section\n\n- bullet one\n")
    analysis = report.analyse([entry([(str(path), before)], [(str(path), after)])], repo, home)

    assert len(analysis.files) == 1
    item = analysis.files[0]
    assert item.action == "patch"
    assert item.added == 4 and item.removed == 0
    assert "New section" in item.headings
    assert "bullet one" in item.headings
    assert analysis.added == 4


def test_analyse_marks_deleted_and_created(tmp_path: Path, home: Path) -> None:
    repo = tmp_path / "skills"
    repo.mkdir()
    gone = repo / "gone.md"
    new = repo / "new.md"
    gone_sha = store_blob(home, b"bye\n")
    new_sha = store_blob(home, b"hello\n")

    analysis = report.analyse(
        [
            entry([(str(gone), gone_sha)], [], action="delete", entry_id="d"),
            entry([], [(str(new), new_sha)], action="create", entry_id="c"),
        ],
        repo,
        home,
    )
    by_name = {Path(item.rel).name: item for item in analysis.files}
    assert by_name["gone.md"].action == "delete"
    assert by_name["new.md"].action == "create"


def test_choose_mode_uses_thresholds(tmp_path: Path, home: Path) -> None:
    repo = tmp_path / "skills"
    repo.mkdir()
    small = repo / "small.md"
    sha = store_blob(home, b"a\n")
    analysis = report.analyse([entry([], [(str(small), sha)], action="create")], repo, home)

    cfg = {
        "summary": {
            "mode": "auto",
            "auto": {"max_files": 2, "max_added_lines": 40, "max_block_chars": 1000},
        }
    }
    mode, reason = report.choose_mode(cfg, analysis)
    assert mode == "digest" and "file" in reason

    cfg["summary"]["auto"]["max_files"] = 0
    assert report.choose_mode(cfg, analysis)[0] == "llm"

    cfg["summary"]["mode"] = "digest"
    assert report.choose_mode(cfg, analysis) == ("digest", "config")


def test_render_review_digest(tmp_path: Path, home: Path) -> None:
    repo = tmp_path / "skills"
    repo.mkdir()
    path = repo / "demo.md"
    before = store_blob(home, b"a\n")
    after = store_blob(home, b"a\n\n## Added\n")
    analysis = report.analyse([entry([(str(path), before)], [(str(path), after)])], repo, home)

    cfg = {
        "content": {"mode": "summary"},
        "notify": {"include_content": True},
        "summary": {"mode": "digest", "auto": {}},
    }
    text = report.render_review(
        cfg,
        "zh-CN",
        analysis,
        memory_items=[{"target": "user", "text": "用户偏好：先预览"}],
        commit_sha="abcdef1234567890",
    )
    assert "后台复盘完成" in text
    assert "demo.md" in text
    assert "Added" in text
    assert "用户画像" in text
    assert "abcdef123456" in text


def test_render_review_hides_content_when_disabled(tmp_path: Path, home: Path) -> None:
    repo = tmp_path / "skills"
    repo.mkdir()
    path = repo / "demo.md"
    sha = store_blob(home, b"x\n")
    analysis = report.analyse([entry([], [(str(path), sha)], action="create")], repo, home)
    cfg = {"content": {"mode": "summary"}, "notify": {"include_content": False}, "summary": {"mode": "digest"}}
    text = report.render_review(cfg, "en", analysis, commit_sha="deadbeefcafe")
    assert "demo.md" not in text
    assert "deadbeefcafe" in text


def test_staged_memory_is_not_reported_as_written(tmp_path: Path, home: Path) -> None:
    cfg = {"content": {"mode": "summary"}, "notify": {"include_content": True}, "summary": {"mode": "digest"}}
    text = report.render_review(
        cfg,
        "en",
        report.Analysis(),
        memory_items=[{"target": "memory", "text": "secret note", "staged": True}],
    )
    assert "secret note" not in text
    assert "pending approval" in text


def test_render_curator_counts() -> None:
    text = report.render_curator(
        "en",
        run_number=25,
        duration="0.8s",
        counts={"checked": 49, "marked_stale": 7, "archived": 1, "reactivated": 0},
        transitions=["a: active→stale", "b: active→archived"],
        commit_sha="1234567890ab",
    )
    assert "Curator run #25" in text
    assert "stale 7" in text
    assert "a: active→stale" in text
    assert "1234567890ab" in text


def test_fallback_note_when_llm_produced_nothing(tmp_path: Path, home: Path) -> None:
    cfg = {"content": {"mode": "summary"}, "notify": {"include_content": True}, "summary": {"mode": "llm"}}
    text = report.render_review(
        cfg, "en", report.Analysis(), mode="llm", fallback="timeout", commit_sha=None
    )
    assert "llm unavailable → digest (timeout)" in text
