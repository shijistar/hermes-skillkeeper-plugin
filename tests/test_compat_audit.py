"""The compatibility audit: probes, report file, state, message, prompt section.

An upgrade can rename a module, reword an error string or drop a hook name, and every one of
those degrades the plugin silently. These tests pin the whole loop: what a broken contract looks
like, what the report says about it, when a message goes out (once per install), and that the
next session's model gets a pointer only while something is still broken.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from skillkeeper import bootstrap, upstream
from tests.support import contract_install

CFG = {
    "content": {"mode": "summary"},
    "summary": {"mode": "digest"},
    "notify": {"include_content": True, "language": "en", "review": True, "curator": True,
               "force_chat": "oc_chat"},
    "completion": {"idle_seconds": 1},
    "git": {"mode": "on"},
}


def runtime_for(home: Path, sent: list) -> bootstrap.Skillkeeper:
    (home / "skills").mkdir(parents=True, exist_ok=True)
    (home / "plugin-data" / "skillkeeper").mkdir(parents=True, exist_ok=True)
    return bootstrap.Skillkeeper(
        home=home,
        plugin_dir=home,
        cfg=dict(CFG),
        sender=lambda chat, text: sent.append((chat, text)),
        chat_resolver=lambda session_id: "oc_chat",
    )


# -- probing ------------------------------------------------------------------ #
def test_a_healthy_install_breaks_nothing(tmp_path: Path) -> None:
    result = upstream.check_contracts(contract_install(tmp_path / "home"))

    assert result.breaks == []
    assert result.ok is True
    assert result.opportunities == []


def test_every_contract_is_probed(tmp_path: Path) -> None:
    result = upstream.check_contracts(contract_install(tmp_path / "home", present=set()))

    assert [contract.id for contract, _ in result.breaks] == [c.id for c in upstream.CONTRACTS]
    assert all(observed.startswith("no match in") for _, observed in result.breaks)


def test_a_moved_module_is_named_as_missing(tmp_path: Path) -> None:
    root = contract_install(tmp_path / "home")
    (root / "agent" / "plugin_llm.py").unlink()

    observed = {contract.id: seen for contract, seen in upstream.check_contracts(root).breaks}

    assert observed["aux.refusal_text"] == "missing file: agent/plugin_llm.py"


def test_a_reworded_line_is_reported_as_no_match(tmp_path: Path) -> None:
    root = contract_install(tmp_path / "home")
    (root / "agent" / "plugin_llm.py").write_text("pass\n", encoding="utf-8")

    observed = {contract.id: seen for contract, seen in upstream.check_contracts(root).breaks}

    assert observed["aux.refusal_text"] == "no match in agent/plugin_llm.py"


def test_a_public_seam_is_reported_as_an_opportunity(tmp_path: Path) -> None:
    root = contract_install(tmp_path / "home")
    (root / "hermes_cli" / "plugins.py").write_text(
        "VALID_HOOKS = {'on_skill_lifecycle', 'post_curator_run', 'post_llm_call',"
        " 'post_background_review'}\n",
        encoding="utf-8",
    )

    result = upstream.check_contracts(root)

    assert [contract.id for contract, _ in result.opportunities] == ["hook.post_background_review"]
    assert result.ok is True


def test_the_version_comes_from_the_stamp(tmp_path: Path) -> None:
    assert upstream.version(contract_install(tmp_path / "home")) == "9.9.9"


# -- the report --------------------------------------------------------------- #
def test_the_report_says_what_broke_and_how_to_fix_it(tmp_path: Path) -> None:
    root = contract_install(tmp_path / "home", present=set())
    text = upstream.render_report(
        identity_value="stamp:1:2", version_value="9.9.9", when="now", check=upstream.check_contracts(root)
    )

    assert "# Hermes compatibility audit" in text
    assert "- hermes: 9.9.9" in text
    assert "### aux.refusal_text (message)" in text
    assert "- relies on:" in text
    assert "`cannot route through auxiliary task` in `agent/plugin_llm.py`" in text
    assert "- observed: " in text
    assert "update _SLOT_REFUSAL in bootstrap.py" in text


def test_a_clean_report_says_so(tmp_path: Path) -> None:
    text = upstream.render_report(
        identity_value="stamp:1:2",
        version_value="9.9.9",
        when="now",
        check=upstream.check_contracts(contract_install(tmp_path / "home")),
    )

    assert "Every contract holds" in text
    assert "## Broken contracts" not in text


# -- the runtime side --------------------------------------------------------- #
def test_breaks_are_pushed_once_and_recorded(tmp_path: Path) -> None:
    home = tmp_path / "home"
    contract_install(home, present=set())
    sent: list = []
    runtime = runtime_for(home, sent)

    runtime._run_compat_check(lang="en")

    assert len(sent) == 1
    chat, text = sent[0]
    assert chat == "oc_chat"
    assert "aux.refusal_text" in text
    stored = runtime.state.load()["compat_check"]
    assert stored["status"] == "broken"
    assert len(stored["broken"]) == len(upstream.CONTRACTS)
    report = Path(stored["report"])
    assert report.exists()
    assert "## Broken contracts" in report.read_text(encoding="utf-8")
    assert stored["notified"] is True


def test_the_same_install_is_not_audited_twice(tmp_path: Path) -> None:
    home = tmp_path / "home"
    contract_install(home, present=set())
    sent: list = []
    runtime = runtime_for(home, sent)

    runtime._run_compat_check(lang="en")
    first = runtime.state.load()["compat_check"]["at"]
    runtime._run_compat_check(lang="en")

    assert len(sent) == 1
    assert runtime.state.load()["compat_check"]["at"] == first


def test_a_new_install_checks_again(tmp_path: Path) -> None:
    home = tmp_path / "home"
    root = contract_install(home, present=set())
    sent: list = []
    runtime = runtime_for(home, sent)

    runtime._run_compat_check(lang="en")
    os.utime(root / "install-stamp.json", (1, 1))  # a fresh install identity
    runtime._run_compat_check(lang="en")

    assert len(sent) == 2


def test_a_clean_install_sends_nothing_but_still_records(tmp_path: Path) -> None:
    home = tmp_path / "home"
    contract_install(home)
    sent: list = []
    runtime = runtime_for(home, sent)

    runtime._run_compat_check(lang="en")

    assert sent == []
    stored = runtime.state.load()["compat_check"]
    assert stored["status"] == "ok"
    assert stored["broken"] == []


def test_the_prompt_section_is_silent_while_everything_holds(tmp_path: Path) -> None:
    home = tmp_path / "home"
    contract_install(home)
    runtime = runtime_for(home, [])
    runtime._run_compat_check(lang="en")

    assert runtime._compat_section({"session_id": "s1"}) == ""


def test_the_prompt_section_points_at_the_report(tmp_path: Path) -> None:
    home = tmp_path / "home"
    contract_install(home, present=set())
    runtime = runtime_for(home, [])
    runtime._run_compat_check(lang="en")

    text = runtime._compat_section({"session_id": "s1"})
    stored = runtime.state.load()["compat_check"]

    assert stored["report"] in text
    assert "aux.refusal_text" in text
    assert len(text) <= 600


def test_the_prompt_section_follows_the_configured_language(tmp_path: Path) -> None:
    home = tmp_path / "home"
    contract_install(home, present=set())
    runtime = runtime_for(home, [])
    runtime.cfg = dict(CFG, notify=dict(CFG["notify"], language="zh-CN"))
    runtime._run_compat_check(lang="zh-CN")

    assert "兼容性审计" in runtime._compat_section({"session_id": "s1"})


def test_ensure_only_starts_one_thread(tmp_path: Path) -> None:
    home = tmp_path / "home"
    contract_install(home, present=set())
    runtime = runtime_for(home, [])

    runtime._ensure_compat_check()
    runtime._ensure_compat_check()

    assert runtime._upstream_started is True


# -- one message, retried if it never went out -------------------------------- #
def test_a_break_and_a_seam_send_one_message(tmp_path: Path) -> None:
    """Both at once is one upgrade; two messages would be noise, so the break wins."""
    home = tmp_path / "home"
    root = contract_install(home)
    (root / "hermes_cli" / "plugins.py").write_text(
        "VALID_HOOKS = {'on_skill_lifecycle', 'post_curator_run', 'post_llm_call',"
        " 'post_background_review'}\n",
        encoding="utf-8",
    )
    (root / "agent" / "plugin_llm.py").unlink()
    sent: list = []

    runtime_for(home, sent)._run_compat_check(lang="en")

    assert len(sent) == 1
    assert "aux.refusal_text" in sent[0][1]
    assert "post_background_review" not in sent[0][1]


def test_an_unsent_notice_is_retried_without_probing_again(tmp_path: Path, monkeypatch) -> None:
    """A gateway that started before any chat was known still owes the message."""
    home = tmp_path / "home"
    contract_install(home, present=set())
    sent: list = []
    runtime = runtime_for(home, sent)
    runtime.cfg = dict(CFG, notify=dict(CFG["notify"], force_chat=""))
    monkeypatch.setattr(bootstrap.pipelines, "recent_chat", lambda runtime: None)

    runtime._run_compat_check(lang="en")

    assert sent == []
    assert runtime.state.load()["compat_check"]["notified"] is False

    probes: list = []
    monkeypatch.setattr(bootstrap.upstream, "check_contracts", lambda root: probes.append(root))
    runtime.cfg = dict(CFG)  # now there is a chat to send to
    runtime._run_compat_check(lang="en")

    assert len(sent) == 1
    assert probes == []  # the same install: only the notice was owed
    assert runtime.state.load()["compat_check"]["notified"] is True


def test_a_report_that_could_not_be_written_drops_the_path(
    tmp_path: Path, monkeypatch
) -> None:
    home = tmp_path / "home"
    contract_install(home, present=set())
    sent: list = []
    runtime = runtime_for(home, sent)
    monkeypatch.setattr(bootstrap.Skillkeeper, "_write_compat_report", lambda *args, **kwargs: None)

    runtime._run_compat_check(lang="en")

    assert runtime.state.load()["compat_check"]["report"] == ""
    assert "could not be written" in sent[0][1]


def test_only_the_newest_ten_reports_are_kept(tmp_path: Path) -> None:
    home = tmp_path / "home"
    contract_install(home, present=set())
    runtime = runtime_for(home, [])
    folder = runtime.state.path.parent / "compat"
    folder.mkdir(parents=True)
    for index in range(12):
        stale = folder / f"old-{index}.md"
        stale.write_text("x", encoding="utf-8")
        os.utime(stale, (1000 + index, 1000 + index))

    runtime._run_compat_check(lang="en")

    assert len(list(folder.glob("*.md"))) == 10


def test_an_unreadable_contract_file_is_named(tmp_path: Path) -> None:
    root = contract_install(tmp_path / "home")
    target = root / "hermes_constants.py"
    target.chmod(0o000)
    try:
        observed = {contract.id: seen for contract, seen in upstream.check_contracts(root).breaks}
    finally:
        target.chmod(0o644)

    assert observed["home.override_api"].startswith("unreadable: hermes_constants.py")
