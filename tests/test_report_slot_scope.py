"""The summary call under a host whose registry follows the Hermes home of the calling thread.

A multiplexed gateway loads this plugin under the profile (``register_auxiliary_task`` lands in
that profile's registry) and runs the summary on a worker thread, which does not inherit the
home override and therefore resolves the root registry — where the slot does not exist. These
tests pin both halves of the fix: the call runs under the plugin's own home, and a refusal of the
task key alone degrades to the plain route instead of dropping the note.
"""
import logging
import sys
import types

import pytest

from skillkeeper import bootstrap, report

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


class Result:
    text = "note"


class Llm:
    def __init__(self, refusal: str = "") -> None:
        self.calls: list[dict] = []
        self._refusal = refusal

    def complete(self, messages, **kwargs):
        self.calls.append(dict(kwargs))
        if self._refusal and len(self.calls) == 1:
            raise RuntimeError(self._refusal)
        return Result()


class Ctx:
    def __init__(self, llm) -> None:
        self.llm = llm


@pytest.fixture()
def overrides(monkeypatch):
    """``hermes_constants`` stand-in that records the home each call ran under."""
    seen: list[str] = []
    module = types.ModuleType("hermes_constants")
    module.set_hermes_home_override = lambda home: seen.append(str(home)) or len(seen)
    module.reset_hermes_home_override = lambda token: seen.append("reset")
    monkeypatch.setitem(sys.modules, "hermes_constants", module)
    return seen


def test_the_home_is_set_then_reset(tmp_path, overrides) -> None:
    call = bootstrap._ctx_llm(Ctx(Llm()), {"task": bootstrap.AUX_TASK_KEY}, home=tmp_path)
    assert call("prompt", 35.0) == "note"
    assert overrides == [str(tmp_path), "reset"]


def test_a_refused_task_is_retried_without_it(tmp_path, overrides, caplog) -> None:
    caplog.set_level(logging.WARNING, logger="skillkeeper.bootstrap")
    llm = Llm("Plugin 'skillkeeper' cannot route through auxiliary task 'skillkeeper_report' — ")
    call = bootstrap._ctx_llm(Ctx(llm), {"task": bootstrap.AUX_TASK_KEY}, home=tmp_path)
    assert call("prompt", 35.0) == "note"
    assert [sent.get("task") for sent in llm.calls] == [bootstrap.AUX_TASK_KEY, None]
    assert "refused the summary slot" in caplog.text


def test_another_failure_is_not_retried(tmp_path, overrides) -> None:
    llm = Llm("provider exploded")
    call = bootstrap._ctx_llm(Ctx(llm), {"task": bootstrap.AUX_TASK_KEY}, home=tmp_path)
    with pytest.raises(RuntimeError):
        call("prompt", 35.0)
    assert len(llm.calls) == 1


def test_without_a_slot_no_task_is_sent(tmp_path, overrides) -> None:
    llm = Llm()
    call = bootstrap._ctx_llm(Ctx(llm), {"task": None}, home=tmp_path)
    assert call("prompt", 10.0) == "note"
    assert "task" not in llm.calls[0]
    assert llm.calls[0]["timeout"] == 10.0


def test_a_host_without_the_helper_still_calls(tmp_path, monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "hermes_constants", None)  # import raises ImportError
    llm = Llm()
    call = bootstrap._ctx_llm(Ctx(llm), {"task": bootstrap.AUX_TASK_KEY}, home=tmp_path)
    assert call("prompt", 35.0) == "note"
    assert llm.calls[0]["task"] == bootstrap.AUX_TASK_KEY


class Runtime:
    """Just enough for ``_slot_note``: where the call records why the slot was skipped."""

    def __init__(self, status=None) -> None:
        self.llm_status = dict(status or {})


def test_a_refused_slot_is_recorded_for_the_report(tmp_path, overrides) -> None:
    status: dict[str, str] = {}
    llm = Llm("Plugin 'skillkeeper' cannot route through auxiliary task 'skillkeeper_report' — ")
    call = bootstrap._ctx_llm(
        Ctx(llm), {"task": bootstrap.AUX_TASK_KEY}, home=tmp_path, status=status
    )
    assert call is not None
    assert call("prompt", 35.0) == "note"
    assert status[bootstrap.STATUS_REFUSED].startswith("Plugin 'skillkeeper'")


def test_a_reworded_refusal_is_recorded_and_still_raised(tmp_path, overrides) -> None:
    """A refusal the matcher no longer knows must not vanish: the report explains it."""
    status: dict[str, str] = {}
    llm = Llm("Plugin 'skillkeeper' may not use task routing for 'skillkeeper_report'")
    call = bootstrap._ctx_llm(
        Ctx(llm), {"task": bootstrap.AUX_TASK_KEY}, home=tmp_path, status=status
    )
    assert call is not None
    with pytest.raises(RuntimeError):
        call("prompt", 35.0)
    assert "may not use task routing" in status[bootstrap.STATUS_UNMATCHED]
    assert len(llm.calls) == 1


def test_an_unrelated_failure_is_not_reported_as_a_refusal(tmp_path, overrides) -> None:
    status: dict[str, str] = {}
    call = bootstrap._ctx_llm(
        Ctx(Llm("connection reset")), {"task": bootstrap.AUX_TASK_KEY}, home=tmp_path, status=status
    )
    assert call is not None
    with pytest.raises(RuntimeError):
        call("prompt", 35.0)
    assert status == {}


def test_the_report_line_names_the_key_to_update() -> None:
    from skillkeeper import pipelines

    runtime = Runtime({bootstrap.STATUS_REFUSED: "refused: task key"})
    note = pipelines._slot_note(runtime, "zh-CN")
    assert note is not None and "_SLOT_REFUSAL" in note
    assert "refused: task key" in note
    assert runtime.llm_status == {}  # consumed: the next report must not repeat it


def test_a_reworded_refusal_line_says_the_wording_changed() -> None:
    from skillkeeper import pipelines

    note = pipelines._slot_note(Runtime({bootstrap.STATUS_UNMATCHED: "route through"}), "zh-CN")
    assert note is not None and "_SLOT_REFUSAL" in note
    assert "不匹配" in note


def test_the_warning_is_printed_below_the_summary() -> None:
    text = report.render_review(
        DIFF_CFG, "en", analysis(), llm_summary="the note", llm_warning="⚠️ slot refused"
    )
    assert text.index("the note") < text.index("⚠️ slot refused")
    assert text.index("⚠️ slot refused") < text.index("@@ -1 +1 @@")


def test_the_warning_is_printed_below_a_failed_summary() -> None:
    text = report.render_review(
        DIFF_CFG, "en", analysis(), fallback="timeout", llm_warning="⚠️ slot refused"
    )
    assert text.index("timeout") < text.index("⚠️ slot refused")
