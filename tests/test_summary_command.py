"""Manual summary: ``/skillkeeper summary [last|<sha>]`` and the report line that points at it.

A report's summary can fail (or be off when the reader wants it); the command re-runs the same
prompt on one commit. Ledger entries carry no commit id, so the analysis is rebuilt from git —
these tests pin that rebuild, the command's argument handling, and the hint the report prints.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from skillkeeper import commands, report
from tests.support import git


def cfg(include: bool = True) -> dict:
    return {
        "content": {"mode": "diff", "diff": {"max_lines_per_file": 0, "max_lines_total": 0}},
        "notify": {"include_content": include},
    }


def analysis() -> report.Analysis:
    result = report.Analysis()
    item = report.FileDiff(rel="demo-skill/SKILL.md", action="patch", added=2, removed=1)
    item.diff_lines = ["--- a/x", "+++ b/x", "@@ -1 +1 @@", "-old", "+new"]
    result.files.append(item)
    return result


def commit_all(repo: Path, message: str) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD").stdout.strip()


class Runtime:
    """Just enough for the command: a repo, a state file and an injected model."""

    def __init__(self, repo: Path, *, llm=None, state: str = "", include: bool = True) -> None:
        self.skills = repo
        self.home = repo
        self.cfg = cfg(include)
        self._llm = llm
        self._state = {"last_report": {"commit": state}} if state else {}
        self.state = self
        self.reload_config = lambda: None

    def load(self) -> dict:
        return dict(self._state)

    def language(self, session_id: str) -> str:  # noqa: ARG002 - the command only needs a code
        return "en"


# -- rebuilding one commit ---------------------------------------------------- #
def test_from_git_reads_a_patch(repo: Path) -> None:
    (repo / "a.md").write_text("v2\n## heading\n", encoding="utf-8")
    item = {i.rel: i for i in report.from_git(repo, commit_all(repo, "second")).files}["a.md"]
    assert item.action == "patch"
    assert item.added >= 1 and item.removed >= 1
    assert "heading" in item.headings
    assert any(line.startswith("+") for line in item.diff_lines)


def test_from_git_marks_a_create_and_a_delete(repo: Path) -> None:
    (repo / "b.md").unlink()
    (repo / "c.md").write_text("c\n", encoding="utf-8")
    by_rel = {i.rel: i for i in report.from_git(repo, commit_all(repo, "add and drop")).files}
    assert by_rel["c.md"].action == "create"
    assert by_rel["b.md"].action == "delete"


def test_from_git_treats_the_root_commit_as_creates(repo: Path) -> None:
    root = git(repo, "rev-list", "--max-parents=0", "HEAD").stdout.strip()
    files = report.from_git(repo, root).files
    assert {item.action for item in files} == {"create"}
    assert "a.md" in {item.rel for item in files}


def test_a_binary_file_is_marked_unreadable(repo: Path) -> None:
    (repo / "blob.bin").write_bytes(b"\x00\x01\x02")
    sha = commit_all(repo, "binary")
    item = {i.rel: i for i in report.from_git(repo, sha).files}["blob.bin"]
    assert item.unreadable is True


def test_an_unknown_commit_is_an_error(repo: Path) -> None:
    with pytest.raises(ValueError):
        report.from_git(repo, "deadbeef")


# -- the command -------------------------------------------------------------- #
def test_summary_says_so_when_nothing_was_committed(repo: Path) -> None:
    assert "no committed change yet" in commands.handle(Runtime(repo), "summary last")


def test_summary_reruns_the_model_on_the_last_commit(repo: Path) -> None:
    (repo / "a.md").write_text("v2\n", encoding="utf-8")
    sha = commit_all(repo, "second")
    seen: dict = {}

    def llm(prompt: str, timeout: float) -> str:
        seen.update(prompt=prompt, timeout=timeout)
        return "the note"

    assert commands.handle(Runtime(repo, llm=llm, state=sha), "summary") == "the note"
    assert "## a.md" in seen["prompt"]      # the file list the report also sends
    assert "+v2" in seen["prompt"]          # and the hunks, not just names
    assert seen["timeout"] == 35.0


def test_summary_takes_an_explicit_commit(repo: Path) -> None:
    (repo / "a.md").write_text("v2\n", encoding="utf-8")
    sha = commit_all(repo, "second")
    out = commands.handle(Runtime(repo, llm=lambda p, t: "note"), f"summary {sha}")
    assert out == "note"


def test_summary_rejects_an_argument_that_is_not_a_commit(repo: Path) -> None:
    assert commands.handle(Runtime(repo), "summary nope").startswith("not a commit id:")


def test_summary_reports_a_failed_lookup(repo: Path) -> None:
    out = commands.handle(Runtime(repo, llm=lambda p, t: "note"), f"summary {'0' * 40}")
    assert out.startswith("summary failed:")


def test_summary_reports_a_provider_failure(repo: Path) -> None:
    (repo / "a.md").write_text("v2\n", encoding="utf-8")
    sha = commit_all(repo, "second")

    def llm(prompt: str, timeout: float) -> str:
        raise RuntimeError("connection reset")

    assert "connection reset" in commands.handle(Runtime(repo, llm=llm, state=sha), "summary")


def test_summary_reports_an_empty_answer(repo: Path) -> None:
    (repo / "a.md").write_text("v2\n", encoding="utf-8")
    sha = commit_all(repo, "second")
    out = commands.handle(Runtime(repo, llm=lambda p, t: "   ", state=sha), "summary")
    assert out == "the model returned an empty summary"


def test_the_handler_hands_the_session_to_the_command(repo: Path) -> None:
    seen: dict = {}

    class Talkative(Runtime):
        def language(self, session_id: str) -> str:
            seen["session"] = session_id
            return "en"

    (repo / "a.md").write_text("v2\n", encoding="utf-8")
    handler = commands.make_handler(
        Talkative(repo, llm=lambda p, t: "note", state=commit_all(repo, "second"))
    )
    assert handler("summary", session_id="s1") == "note"
    assert seen["session"] == "s1"


# -- the hint the report prints ----------------------------------------------- #
def test_a_failed_summary_points_at_the_command() -> None:
    text = report.render_review(
        cfg(), "en", analysis(), fallback="timeout", commit_sha="a" * 40
    )
    assert "/skillkeeper summary " + "a" * 12 in text
    assert text.index("timeout") < text.index("/skillkeeper summary")


def test_a_successful_summary_does_not_advertise_the_command() -> None:
    text = report.render_review(
        cfg(), "en", analysis(), llm_summary="the note", commit_sha="a" * 40
    )
    assert "/skillkeeper summary" not in text


def test_hidden_content_does_not_advertise_the_command() -> None:
    text = report.render_review(
        cfg(include=False), "en", analysis(), fallback="timeout", commit_sha="a" * 40
    )
    assert "/skillkeeper summary" not in text
