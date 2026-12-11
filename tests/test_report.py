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
    assert "查看完整改动：/skillkeeper diff abcdef123456" in text


def test_diff_mode_does_not_print_the_digest_hint(tmp_path: Path, home: Path) -> None:
    repo = tmp_path / "skills"
    repo.mkdir()
    path = repo / "demo.md"
    sha = store_blob(home, b"x\n")
    analysis = report.analyse([entry([], [(str(path), sha)], action="create")], repo, home)
    cfg = {"content": {"mode": "diff", "diff": {"max_lines_per_file": 0, "max_lines_total": 0}},
           "notify": {"include_content": True}}
    text = report.render_review(cfg, "en", analysis, commit_sha="deadbeefcafe")
    assert "deadbeefcafe" in text
    assert "/skillkeeper diff" not in text


def test_digest_hint_is_hidden_with_the_content(tmp_path: Path, home: Path) -> None:
    repo = tmp_path / "skills"
    repo.mkdir()
    path = repo / "demo.md"
    sha = store_blob(home, b"x\n")
    analysis = report.analyse([entry([], [(str(path), sha)], action="create")], repo, home)
    cfg = {"content": {"mode": "digest"}, "notify": {"include_content": False}}
    text = report.render_review(cfg, "en", analysis, commit_sha="deadbeefcafe")
    assert "/skillkeeper diff" not in text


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


def test_fallback_note_names_the_body_the_reader_gets(tmp_path: Path, home: Path) -> None:
    repo = tmp_path / "skills"
    repo.mkdir()
    path = repo / "demo.md"
    sha = store_blob(home, b"a\n")
    analysis = report.analyse([entry([], [(str(path), sha)], action="create")], repo, home)
    for mode, expected in (("diff", "raw diff only"), ("digest", "digest only")):
        cfg = {"content": {"mode": mode}, "notify": {"include_content": True}}
        text = report.render_review(cfg, "en", analysis, fallback="timeout")
        assert expected in text

def test_the_first_before_is_kept_for_repeated_edits(tmp_path: Path, home: Path) -> None:
    """base -> v1 -> v2 in one window has to read as base -> v2, not v1 -> v2."""
    repo = tmp_path / "skills"
    repo.mkdir()
    path = repo / "skills" / "demo" / "SKILL.md"
    path.parent.mkdir(parents=True)
    v0 = store_blob(home, b"base\n")
    v1 = store_blob(home, b"base\none\n")
    v2 = store_blob(home, b"base\none\ntwo\n")
    rows = [
        entry([(str(path), v0)], [(str(path), v1)], entry_id="e1"),
        entry([(str(path), v1)], [(str(path), v2)], entry_id="e2"),
    ]

    item = report.analyse(rows, repo, home).files[0]

    assert (item.added, item.removed) == (2, 0)
