"""Inline word marks: a replaced line pair becomes one line, unless that is longer."""
from __future__ import annotations

import difflib

from skillkeeper import report

REL = "software-development/hermes-plugin-feature-development/SKILL.md"


def analysis(before: str, after: str) -> report.Analysis:
    result = report.Analysis()
    item = report.FileDiff(rel=REL, action="patch")
    item.before_text, item.after_text = before, after
    item.diff_lines = list(
        difflib.unified_diff(
            before.splitlines(), after.splitlines(), fromfile=f"a/{REL}", tofile=f"b/{REL}", lineterm="", n=1
        )
    )
    result.files.append(item)
    return result


def cfg(style: str | None = "word") -> dict:
    diff: dict = {"max_lines_per_file": 0, "max_lines_total": 0}
    if style:
        diff["style"] = style
    return {"content": {"mode": "diff", "diff": diff}, "notify": {"include_content": True}}


def body(text: str) -> list[str]:
    """The rendered diff body, without the report title and the two file headers."""
    lines = text.splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith("--- "))
    return [line for line in lines[start + 2:] if not line.startswith("@@")]


def test_word_style_marks_only_the_changed_words() -> None:
    text = report.render_review(
        cfg(), "en", analysis("  Run the checks by hand.\n", "  Run scripts/skill_audit.py --scan first.\n")
    )
    lines = body(text)
    assert len(lines) == 1
    assert "[-the checks by hand-]" in lines[0]
    assert "{+scripts/skill_audit.py --scan first+}" in lines[0]


def test_word_style_splits_chinese_per_character() -> None:
    text = report.render_review(
        cfg(), "zh-CN", analysis("先手工过一遍，再读报告。\n", "先跑确定性扫描，再读报告。\n")
    )
    lines = body(text)
    assert len(lines) == 1
    assert "[-手工过一遍-]" in lines[0]
    assert "{+跑确定性扫描+}" in lines[0]
    assert "，再读报告。" in lines[0]


def test_a_rewrite_falls_back_to_two_lines() -> None:
    text = report.render_review(
        cfg(), "en", analysis("Run the checks by hand.\n", "Entirely different guidance for the reader.\n")
    )
    assert body(text) == ["-Run the checks by hand.", "+Entirely different guidance for the reader."]
    assert "[-" not in text


def test_an_unequal_block_keeps_the_two_line_form() -> None:
    """Positional pairing across 2→3 lines is a guess; nothing is marked inline."""
    text = report.render_review(
        cfg(), "en", analysis("a\none\ntwo\n", "a\nONE\nTWO\nTHREE\n")
    )
    assert body(text) == [" a", "-one", "-two", "+ONE", "+TWO", "+THREE"]


def test_a_number_only_change_keeps_the_two_line_form() -> None:
    text = report.render_review(cfg(), "en", analysis("version: 1.38.10\n", "version: 1.39.0\n"))
    assert body(text) == ["-version: 1.38.10", "+version: 1.39.0"]


def test_an_unreadable_file_renders_nothing_in_word_mode() -> None:
    """Unified shows no body for a missing blob; word used to invent two header lines."""
    item = report.FileDiff(rel="s/SKILL.md", action="patch", unreadable=True)
    analysis = report.Analysis()
    analysis.files.append(item)
    text = report.render_review(cfg(), "en", analysis)
    assert "--- a/s/SKILL.md" not in text


def test_a_created_file_header_starts_at_zero() -> None:
    assert report._word_hunks("", "one\ntwo\n", "s/SKILL.md")[2] == "@@ -0,0 +1,2 @@"


def test_unified_and_the_default_are_the_raw_diff() -> None:
    item = analysis("a\nb\n", "a\nc\n").files[0]
    for style in ("unified", None):
        text = report.render_review(cfg(style), "en", analysis("a\nb\n", "a\nc\n"))
        assert "[-" not in text
        for line in item.diff_lines:
            assert line in text
