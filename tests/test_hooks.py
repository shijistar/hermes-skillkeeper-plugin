"""The hook-level behaviours the review flagged: config reload, idle fallback, language."""
from __future__ import annotations

from pathlib import Path

from skillkeeper import bootstrap


class FakeThread:
    def __init__(self, name: str) -> None:
        self.name = name


def make_runtime(tmp_path: Path, config: str = "") -> bootstrap.Skillkeeper:
    plugin = tmp_path / "plugin"
    plugin.mkdir(parents=True, exist_ok=True)
    if config:
        (plugin / "config.toml").write_text(config, encoding="utf-8")
    home = tmp_path / "home"
    (home / "skills").mkdir(parents=True, exist_ok=True)
    return bootstrap.Skillkeeper(home=home, plugin_dir=plugin)


def test_config_edit_applies_without_a_restart(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path, '[notify]\nlanguage = "zh-CN"\n')
    assert runtime.language("s1") == "zh-CN"

    (tmp_path / "plugin" / "config.toml").write_text('[notify]\nlanguage = "en"\n', encoding="utf-8")
    runtime.reload_config()

    assert runtime.language("s1") == "en"


def test_broken_config_keeps_the_previous_values(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path, '[completion]\nidle_seconds = 5\n')
    assert runtime.tracker.idle_seconds == 5

    (tmp_path / "plugin" / "config.toml").write_text("this is not = = toml", encoding="utf-8")
    runtime.reload_config()

    assert runtime.tracker.idle_seconds == 5  # still the last good document


def test_idle_mode_accepts_a_renamed_review_thread() -> None:
    accept, thread = bootstrap._lifecycle_thread("idle", FakeThread("review-something-else"))
    assert accept is True and thread is None


def test_auto_tracks_a_pool_worker_by_the_quiet_gap() -> None:
    """Hermes may run the hook on ThreadPoolExecutor-N; the review thread is invisible."""
    review = FakeThread("bg-review")
    accept, returned = bootstrap._lifecycle_thread("auto", review)
    assert accept is True and returned is review

    accept, returned = bootstrap._lifecycle_thread("auto", FakeThread("ThreadPoolExecutor-28_0"))
    assert accept is True and returned is None  # accepted, completion by idle gap

    accept, returned = bootstrap._lifecycle_thread("thread", FakeThread("ThreadPoolExecutor-28_0"))
    assert accept is False and returned is None  # explicit thread mode stays strict


def test_language_sampler_remembers_the_user_script(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path, '[notify]\nlanguage = "auto"\n')

    runtime.sample_language(user_message="今天天气不错，帮我看看", platform="feishu", session_id="s1")
    assert runtime.language("s1") == "zh-CN"

    runtime.sample_language(user_message="hello there", platform="feishu", session_id="s2")
    assert runtime.language("s2") == "en"


def test_language_sampler_ignores_other_platforms_and_sub_sessions(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path, '[notify]\nlanguage = "auto"\n')

    runtime.sample_language(user_message="你好", platform="local", session_id="s1")
    runtime.sample_language(
        user_message="你好", platform="feishu", parent_session_id="parent", session_id="s2"
    )
    assert runtime.language("s1") == "en"
    assert runtime.language("s2") == "en"


def test_sampling_does_not_write_state_until_the_worker_flushes(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path, '[notify]\nlanguage = "auto"\n')
    runtime.sample_language(user_message="今天天气不错", platform="feishu", session_id="s1")

    assert runtime.state.load().get("langs") is None

    runtime.flush()
    assert runtime.state.load()["langs"]


def test_unsynced_index_paths_survive_a_restart(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    runtime.remember_unsynced(["demo/a.md", "demo/b.md"])

    assert runtime.state.load()["unsynced_paths"] == ["demo/a.md", "demo/b.md"]

    restarted = make_runtime(tmp_path)  # same home and plugin dir
    assert restarted.state.load()["unsynced_paths"] == ["demo/a.md", "demo/b.md"]


def test_a_stopped_runtime_is_inert(tmp_path: Path) -> None:
    """The host keeps wired hooks after unload; from stop() on they must do nothing."""
    runtime = make_runtime(tmp_path)
    runtime.stop()

    runtime.on_skill_event(session_id="s1", thread=None)
    runtime.on_memory_event(session_id="s1", target="memory", text="x")
    runtime.on_curator_run({"run_dir": str(tmp_path)})
    runtime.sample_language(user_message="你好", platform="feishu", session_id="s1")
    runtime.poll()

    assert runtime._worker is None  # no worker was started back up
    assert runtime.tracker.pop("s1") is None  # nothing was recorded
    assert runtime.state.load().get("langs") is None


def test_the_default_sender_and_chat_resolver_are_wired(tmp_path: Path, monkeypatch) -> None:
    """They used to reference an unimported module: every report died with NameError."""
    from skillkeeper import notify

    sent: list[tuple] = []
    monkeypatch.setattr(notify, "resolve_chat_id", lambda session_id, home=None: "oc_test")
    monkeypatch.setattr(notify, "send_text", lambda chat, text, home=None: sent.append((chat, text)))

    runtime = make_runtime(tmp_path)
    assert runtime._chat_resolver("s1") == "oc_test"
    runtime._sender("oc_test", "hello")
    assert sent == [("oc_test", "hello")]


def test_profile_home_follows_the_multiplexed_profile(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "hermes"
    (root / "profiles" / "coder").mkdir(parents=True)

    class Ctx:
        profile_name = "coder"

    monkeypatch.setenv("HERMES_HOME", str(root))
    assert bootstrap.profile_home(Ctx()) == root / "profiles" / "coder"

    # A single-profile CLI already has HERMES_HOME at the profile dir.
    monkeypatch.setenv("HERMES_HOME", str(root / "profiles" / "coder"))
    assert bootstrap.profile_home(Ctx()) == root / "profiles" / "coder"


def test_a_curator_pass_commits_without_waiting_for_the_worker(tmp_path: Path) -> None:
    """`hermes curator run` exits the moment the hook returns; the worker never ticks."""
    import json

    import subprocess

    repo = tmp_path / "home" / "skills"
    (repo / "demo").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=False)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-qm", "init"],
        check=False,
    )
    blob = tmp_path / ".curator_backups" / "blobs" / ("a" * 64)
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(b"v2\n")
    (repo / "demo" / "a.md").write_text("v2\n", encoding="utf-8")

    commits: list[dict] = []
    plugin = tmp_path / "plugin"
    plugin.mkdir()
    runtime = bootstrap.Skillkeeper(
        home=tmp_path / "home",
        plugin_dir=plugin,
        committer=lambda changes, message: commits.append(dict(changes)) or "cafe12345678",
        sender=lambda chat, text: None,
        chat_resolver=lambda session_id: "oc_chat",
    )
    row = {
        "id": "e1", "ts": "2026-12-07T00:00:00+00:00", "actor": "curator", "action": "patch",
        "skill": "demo", "evidence": {"session_id": "chat-1"},
        "before": [{"path": str(repo / "demo" / "a.md"), "sha256": "b" * 64}],
        "after": [{"path": str(repo / "demo" / "a.md"), "sha256": "a" * 64}],
    }
    (repo / ".curator_ledger.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")

    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "run.json").write_text(
        json.dumps({"started_at": "2026-12-05T00:00:00+00:00"}), encoding="utf-8"
    )

    runtime.on_curator_run({"run_dir": str(run_dir)})  # deliberately no poll()

    assert commits == [{"demo/a.md": "a" * 64}]


def test_a_review_that_writes_a_skill_file_directly_is_tracked(tmp_path: Path) -> None:
    """`skill_manage` fires on_skill_lifecycle; write_file/patch does not, but still edits skills."""
    runtime = make_runtime(tmp_path)
    skill_file = tmp_path / "home" / "skills" / "demo" / "SKILL.md"
    skill_file.parent.mkdir(parents=True, exist_ok=True)
    skill_file.write_text("x", encoding="utf-8")

    # Anything outside the skills directory is none of our business.
    runtime.on_file_edit(session_id="s1", thread=None, path=str(tmp_path / "notes.md"))
    assert runtime.tracker.pop("s1") is None

    runtime.on_file_edit(session_id="s1", thread=None, path=str(skill_file))
    assert runtime.tracker.pop("s1") is not None  # the review is now on the clock


def test_the_tool_path_reads_the_usual_argument_shapes() -> None:
    assert bootstrap._tool_path({"path": "/a/b"}) == "/a/b"
    assert bootstrap._tool_path({"file_path": "/a/c"}) == "/a/c"
    assert bootstrap._tool_path('{"path": "/a/d"}') == "/a/d"
    assert bootstrap._tool_path({"content": "x"}) == ""
    assert bootstrap._tool_path("not json") == ""
