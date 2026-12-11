from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent.parent


class FakeContext:
    def __init__(self) -> None:
        self.hooks: dict[str, Callable[..., None]] = {}

    def register_hook(self, name: str, callback) -> None:  # noqa: ANN001 - test double
        self.hooks[name] = callback
        assert callable(callback)


def load_plugin():
    spec = importlib.util.spec_from_file_location(
        "skillkeeper_plugin", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["skillkeeper_plugin"] = module
    spec.loader.exec_module(module)
    return module


def test_register_is_importable_and_wires_every_hook(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    module = load_plugin()
    ctx = FakeContext()
    module.register(ctx)
    assert sorted(ctx.hooks) == [
        "on_skill_lifecycle",
        "post_curator_run",
        "post_llm_call",
        "post_tool_call",
        "pre_llm_call",
    ]


def test_hooks_are_noops_outside_a_background_review(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    home = tmp_path / "home"
    (home / "skills").mkdir(parents=True)
    module = load_plugin()
    ctx = FakeContext()
    module.register(ctx)

    # Foreground traffic: is_background_review() is False, so nothing may be tracked.
    ctx.hooks["on_skill_lifecycle"](action="patch", skill_name="demo", session_id="s1")
    ctx.hooks["post_tool_call"](
        tool_name="memory", args={"target": "user", "content": "x"}, result="{}", session_id="s1"
    )
    ctx.hooks["post_curator_run"](run_dir=str(tmp_path), run_json_path="", dry_run=True)

    assert not (home / "plugin-data" / "skillkeeper" / "state.json").exists()


def test_register_claims_the_summary_slot(tmp_path: Path, monkeypatch) -> None:
    """The reasoning/timeout carrier is registered at load, not on the first report."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    module = load_plugin()
    calls: list[tuple[str, dict]] = []

    class Ctx(FakeContext):
        def register_auxiliary_task(self, key: str, **kwargs) -> None:  # noqa: ANN003
            calls.append((key, kwargs))

    module.register(Ctx())
    assert [key for key, _ in calls] == ["skillkeeper_report"]
    defaults = calls[0][1]["defaults"]
    assert defaults["provider"] == "auto"
    assert defaults["timeout"] > 1


def test_a_rejected_prompt_section_still_wires_every_hook(tmp_path: Path, monkeypatch) -> None:
    """An older host may validate position/max_chars more strictly; the hooks must survive it."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    module = load_plugin()

    class Strict(FakeContext):
        def register_system_prompt_section(self, *args, **kwargs) -> None:  # noqa: ANN002
            raise ValueError("position not supported")

    ctx = Strict()
    module.register(ctx)

    assert sorted(ctx.hooks) == [
        "on_skill_lifecycle",
        "post_curator_run",
        "post_llm_call",
        "post_tool_call",
        "pre_llm_call",
    ]
