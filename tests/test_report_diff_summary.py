"""A raw diff explains nothing on its own: diff mode still gets prose from the model."""
from __future__ import annotations

from skillkeeper import report

DIFF_CFG = {
    "content": {"mode": "diff", "diff": {"max_lines_per_file": 0, "max_lines_total": 0}},
    "notify": {"include_content": True},
}


def analysis() -> report.Analysis:
    result = report.Analysis()
    item = report.FileDiff(rel="demo-skill/SKILL.md", action="patch", added=2, removed=1)
    item.diff_lines = ["--- a/demo-skill/SKILL.md", "+++ b/demo-skill/SKILL.md", "@@ -1 +1 @@", "-old", "+new"]
    result.files.append(item)
    return result


def test_diff_mode_puts_the_summary_above_the_diff() -> None:
    text = report.render_review(DIFF_CFG, "en", analysis(), llm_summary="The rule about hooks moved.")
    assert text.index("The rule about hooks moved.") < text.index("@@ -1 +1 @@")


def test_diff_mode_says_so_when_the_model_was_unavailable() -> None:
    """Silence here used to read as "nothing worth summarising" rather than "no model"."""
    text = report.render_review(DIFF_CFG, "en", analysis(), fallback="timeout")
    assert "timeout" in text
    assert "@@ -1 +1 @@" in text


def test_wants_summary_follows_the_diff_setting_not_the_size_threshold() -> None:
    cfg = {"content": {"mode": "diff"}, "summary": {"mode": "auto"}}
    assert report.wants_summary(cfg, "digest") is True   # small change, but shown as raw diff
    assert report.wants_summary({**cfg, "summary": {"mode": "digest"}}, "digest") is False
    assert report.wants_summary({"content": {"mode": "summary"}}, "digest") is False
    assert report.wants_summary({"content": {"mode": "summary"}}, "llm") is True


def test_diff_mode_drops_the_mode_note_it_would_contradict() -> None:
    """The note said "auto→digest" directly under a diff that carried a model summary."""
    text = report.render_review(
        DIFF_CFG, "en", analysis(), llm_summary="Summary.", auto_note="auto→digest (1 files, +2/-1)"
    )
    assert "auto→digest" not in text
    assert "Summary." in text
