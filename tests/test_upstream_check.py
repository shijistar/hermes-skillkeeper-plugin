from __future__ import annotations

import os
from pathlib import Path

from skillkeeper import bootstrap

CFG = {
    "content": {"mode": "summary"},
    "summary": {"mode": "digest"},
    "notify": {"include_content": True, "language": "en", "review": True, "curator": True,
               "force_chat": "oc_chat"},
    "completion": {"idle_seconds": 1},
    "git": {"mode": "on"},
}


def make_hermes(home: Path, body: str) -> Path:
    root = home / "hermes-agent"
    (root / "hermes_cli").mkdir(parents=True)
    (root / "hermes_cli" / "plugins_dispatch.py").write_text(body, encoding="utf-8")
    return root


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


def test_public_hook_triggers_one_notification(tmp_path: Path) -> None:
    home = tmp_path / "home"
    make_hermes(home, 'invoke_hook("post_background_review", payload)\n')
    sent: list = []
    runtime = runtime_for(home, sent)

    runtime._run_upstream_check()

    assert len(sent) == 1
    assert sent[0][0] == "oc_chat"
    assert "post_background_review" in sent[0][1]
    assert "docs/upstream-hooks.md" in sent[0][1]
    state = runtime.state.load()["upstream_check"]
    assert state["seams"] == ["hook: post_background_review"]
    assert state["notified"] is True

    runtime._run_upstream_check()  # same install: no duplicate
    assert len(sent) == 1


def test_an_upgrade_with_the_same_seam_notifies_again(tmp_path: Path) -> None:
    home = tmp_path / "home"
    dispatch = make_hermes(home, 'invoke_hook("post_background_review", payload)\n') / "hermes_cli/plugins_dispatch.py"
    sent: list = []
    runtime = runtime_for(home, sent)
    runtime._run_upstream_check()
    assert len(sent) == 1

    os.utime(dispatch, (1, 1))  # a new install identity
    runtime._run_upstream_check()

    assert len(sent) == 2


def test_no_seams_sends_nothing(tmp_path: Path) -> None:
    home = tmp_path / "home"
    make_hermes(home, "HOOKS = []\n")
    sent: list = []
    runtime = runtime_for(home, sent)

    runtime._run_upstream_check()

    assert sent == []
    assert runtime.state.load()["upstream_check"]["seams"] == []


def test_missing_tree_is_a_quiet_noop(tmp_path: Path) -> None:
    sent: list = []
    runtime = runtime_for(tmp_path / "home", sent)

    runtime._run_upstream_check()

    assert sent == []
    assert "upstream_check" not in runtime.state.load()


def test_ensure_only_starts_one_thread(tmp_path: Path) -> None:
    sent: list = []
    runtime = runtime_for(tmp_path / "home", sent)

    runtime._ensure_upstream_check()
    runtime._ensure_upstream_check()

    assert runtime._upstream_started is True
