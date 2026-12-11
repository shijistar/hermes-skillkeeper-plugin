from __future__ import annotations

import tomllib
from pathlib import Path

from skillkeeper import config


def test_defaults_load_when_file_is_missing(tmp_path: Path) -> None:
    cfg = config.load(tmp_path / "absent.toml")
    assert config.get(cfg, "content.mode") == "diff"
    assert config.get(cfg, "summary.enabled") is True
    assert config.get(cfg, "notify.include_content") is True


def test_partial_file_is_merged_over_defaults(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[content]\nmode = "digest"\n[summary]\nenabled = false\n', encoding="utf-8")
    cfg = config.load(path)
    assert config.get(cfg, "content.mode") == "digest"
    assert config.get(cfg, "summary.enabled") is False
    assert config.get(cfg, "content.diff.max_lines_total") == 120
    assert config.get(cfg, "content.diff.style") == "unified"


def test_diff_style_validation(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[content.diff]\nstyle = "word"\n', encoding="utf-8")
    assert config.get(config.load(path), "content.diff.style") == "word"
    path.write_text('[content.diff]\nstyle = "inline"\n', encoding="utf-8")
    assert config.get(config.load(path), "content.diff.style") == "unified"


def test_invalid_values_fall_back(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        '[content]\nmode = "nonsense"\n[summary]\nenabled = "yes"\nllm_timeout_seconds = -3\n'
        '[notify]\nlanguage = "fr"\n',
        encoding="utf-8",
    )
    cfg = config.load(path)
    assert config.get(cfg, "content.mode") == "diff"
    assert config.get(cfg, "summary.enabled") is True
    assert config.get(cfg, "summary.llm_timeout_seconds") == 35.0
    assert config.get(cfg, "summary.reasoning") == "off"
    assert config.get(cfg, "notify.language") == "auto"


def test_rendered_config_parses_and_matches_defaults() -> None:
    rendered = config.render_default_config()
    assert "# skillkeeper" in rendered
    parsed = tomllib.loads(rendered)
    cfg = config.validate(config._merge(config.DEFAULTS, parsed))
    assert cfg["summary"]["enabled"] is True
    assert cfg["content"]["mode"] == "diff"
    assert cfg["completion"]["mode"] == "auto"


def test_zero_means_no_limit() -> None:
    """The config comments promise ``0 = no limit``; validation must not turn it into 40."""
    cfg = config.validate({"content": {"diff": {"max_lines_per_file": 0, "max_lines_total": 0}}})
    assert cfg["content"]["diff"]["max_lines_per_file"] == 0
    assert cfg["content"]["diff"]["max_lines_total"] == 0


def test_example_config_matches_the_current_schema() -> None:
    """It drifted once: config.example.toml still documented the pre-0.5.0 shape."""
    path = Path(__file__).resolve().parents[1] / "config.example.toml"
    parsed = tomllib.loads(path.read_text(encoding="utf-8"))
    assert set(parsed["summary"]) == {"enabled", "reasoning", "llm_timeout_seconds"}
    assert parsed["content"]["mode"] in {"diff", "digest"}
    assert parsed["content"]["diff"]["style"] == "unified"


def test_git_mode_validation(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[git]\nmode = "off"\n', encoding="utf-8")
    assert config.get(config.load(path), "git.mode") == "off"
    path.write_text('[git]\nmode = "yes"\n', encoding="utf-8")
    assert config.get(config.load(path), "git.mode") == "auto"
    assert config.get(config.load(None), "git.mode") == "auto"

def test_a_scalar_in_a_table_slot_falls_back_to_defaults(tmp_path: Path) -> None:
    """`content = "diff"` is valid TOML; it must not reach `.get()` as a string."""
    path = tmp_path / "config.toml"
    path.write_text('content = "diff"\nnotify = 3\n', encoding="utf-8")

    cfg = config.load(path)

    assert isinstance(cfg["content"], dict) and isinstance(cfg["notify"], dict)
    assert cfg["content"]["diff"]["style"] == "unified"


def test_a_scalar_inside_a_table_is_replaced(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("[content]\ndiff = false\n", encoding="utf-8")

    cfg = config.load(path)

    assert isinstance(cfg["content"]["diff"], dict)
