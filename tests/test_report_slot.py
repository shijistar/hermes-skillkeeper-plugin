"""The summary call's auxiliary slot: reasoning, timeout, and the task key that carries them."""
from pathlib import Path

from skillkeeper import bootstrap, config


class SlotCtx:
    """Just enough of a PluginContext for the slot registration."""

    def __init__(self) -> None:
        self.registered: list[tuple[str, dict]] = []

    def register_auxiliary_task(self, key: str, **kwargs) -> None:
        self.registered.append((key, kwargs))


def runtime_for(tmp_path: Path, ctx=None, **cfg) -> bootstrap.Skillkeeper:
    merged = config.validate(config._merge(config.DEFAULTS, cfg))
    return bootstrap.Skillkeeper(home=tmp_path, plugin_dir=tmp_path, ctx=ctx, cfg=merged)


def test_reasoning_off_is_the_nested_switch_that_gateways_honour() -> None:
    cfg = config.validate(config._merge(config.DEFAULTS, {"summary": {"reasoning": "off"}}))
    assert bootstrap._reasoning_extra(cfg) == {"reasoning": {"enabled": False}}


def test_a_named_level_goes_to_the_top_level_key() -> None:
    cfg = config.validate(config._merge(config.DEFAULTS, {"summary": {"reasoning": "low"}}))
    assert bootstrap._reasoning_extra(cfg) == {"reasoning_effort": "low"}


def test_default_asks_for_nothing() -> None:
    cfg = config.validate(config._merge(config.DEFAULTS, {"summary": {"reasoning": "default"}}))
    assert bootstrap._reasoning_extra(cfg) == {}


def test_an_unknown_level_falls_back_to_off(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[summary]\nreasoning = "turbo"\n', encoding="utf-8")
    assert config.get(config.load(path), "summary.reasoning") == "off"


def test_the_slot_carries_reasoning_and_timeout(tmp_path: Path) -> None:
    ctx = SlotCtx()
    rt = runtime_for(tmp_path, ctx=ctx, summary={"reasoning": "low", "llm_timeout_seconds": 35.0})
    rt.start_aux_slot()
    assert rt.aux_slot["task"] == bootstrap.AUX_TASK_KEY
    key, kwargs = ctx.registered[-1]
    assert key == bootstrap.AUX_TASK_KEY
    assert kwargs["defaults"] == {
        "provider": "auto",
        "model": "",
        "timeout": 35.0,
        "extra_body": {"reasoning_effort": "low"},
    }


def test_a_host_without_the_api_keeps_the_summary_and_says_so(tmp_path: Path, caplog) -> None:
    import logging

    caplog.set_level(logging.INFO, logger="skillkeeper.bootstrap")

    class NoApi:
        pass

    rt = runtime_for(tmp_path, ctx=NoApi())
    rt.start_aux_slot()
    assert rt.aux_slot["task"] is None
    assert "summary.reasoning is ignored" in caplog.text


def test_the_call_passes_the_registered_task(tmp_path: Path) -> None:
    seen: dict = {}

    class Result:
        text = "note"

    class Llm:
        def complete(self, messages, **kwargs):
            seen.update(kwargs)
            return Result()

    class Ctx:
        llm = Llm()

    call = bootstrap._ctx_llm(Ctx(), {"task": bootstrap.AUX_TASK_KEY})
    assert call("prompt", 35.0) == "note"
    assert seen["task"] == bootstrap.AUX_TASK_KEY
    assert seen["timeout"] == 35.0


def test_an_edited_config_re_registers_the_slot(tmp_path: Path) -> None:
    ctx = SlotCtx()
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text("[summary]\nreasoning = \"off\"\n", encoding="utf-8")
    rt = bootstrap.Skillkeeper(home=tmp_path, plugin_dir=tmp_path, ctx=ctx)
    rt.start_aux_slot()
    assert ctx.registered[-1][1]["defaults"]["extra_body"] == {"reasoning": {"enabled": False}}

    cfg_path.write_text("[summary]\nreasoning = \"default\"\n", encoding="utf-8")
    rt.reload_config()
    assert "extra_body" not in ctx.registered[-1][1]["defaults"]


def test_an_unchanged_config_does_not_re_register(tmp_path: Path) -> None:
    ctx = SlotCtx()
    (tmp_path / "config.toml").write_text("[summary]\nreasoning = \"off\"\n", encoding="utf-8")
    rt = bootstrap.Skillkeeper(home=tmp_path, plugin_dir=tmp_path, ctx=ctx)
    rt.start_aux_slot()
    count = len(ctx.registered)
    rt.reload_config()
    assert len(ctx.registered) == count
