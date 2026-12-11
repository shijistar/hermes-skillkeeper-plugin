"""The digest shows what changed, not only how many lines."""
from __future__ import annotations

from skillkeeper import i18n, report


def analysis(files: int, headings: int) -> report.Analysis:
    result = report.Analysis()
    for index in range(files):
        item = report.FileDiff(rel=f"demo/s{index}.md", action="patch", added=3, removed=1)
        item.headings = [f"section {index}.{n}" for n in range(headings)]
        result.files.append(item)
    return result


CFG = {"content": {"mode": "summary"}, "notify": {"include_content": True}}


def test_every_file_keeps_its_headings_by_default() -> None:
    """More than three files used to drop every heading — the report became a row of numbers."""
    text = report.render_review(CFG, "en", analysis(files=6, headings=2))
    assert "section 5.1" in text


def test_configured_limits_still_apply() -> None:
    cfg = {**CFG, "content": {"mode": "summary", "digest": {"max_files": 1, "max_headings": 1}}}
    text = report.render_review(cfg, "en", analysis(files=3, headings=3))
    assert "section 0.0" in text
    assert "section 0.1" not in text
    assert "section 2.0" not in text


def test_unlimited_headings_are_not_truncated_in_the_metrics() -> None:
    after = "\n".join(f"## heading {n}\nbody {n}" for n in range(9))
    _, _, _, headings, _ = report._diff_metrics("", after, "demo/a.md")
    assert len(headings) == 9


def test_a_reference_file_is_shown_with_its_skill(tmp_path) -> None:
    skill = tmp_path / "software-development" / "demo-skill"
    (skill / "references").mkdir(parents=True)
    (skill / "SKILL.md").write_text("x", encoding="utf-8")
    rel = "software-development/demo-skill/references/contract.md"
    assert report._owning_skill(rel, tmp_path) == "demo-skill"
    item = report.FileDiff(rel=rel, action="patch", skill="demo-skill", added=1)
    assert "demo-skill/references/contract.md" in report._item_line(item, "en")


def test_diff_mode_zero_means_no_limit() -> None:
    item = report.FileDiff(rel="demo/a.md", action="patch")
    item.diff_lines = [f"+line {n}" for n in range(30)]
    analysis = report.Analysis(files=[item])
    cfg = {"content": {"mode": "diff", "diff": {"max_lines_per_file": 0, "max_lines_total": 0}}}
    text = report.render_review(cfg, "en", analysis)
    assert "+line 29" in text
