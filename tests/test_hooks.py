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


def test_other_modes_need_the_review_thread() -> None:
    review = FakeThread("bg-review")
    accept, returned = bootstrap._lifecycle_thread("auto", review)
    assert accept is True and returned is review
    accept, _ = bootstrap._lifecycle_thread("auto", FakeThread("curator-consolidate"))
    assert accept is False
    accept, _ = bootstrap._lifecycle_thread("thread", FakeThread("bg-review"))
    assert accept is True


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
