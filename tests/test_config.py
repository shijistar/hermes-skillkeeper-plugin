from __future__ import annotations

import tomllib
from pathlib import Path

from skillkeeper import config


def test_defaults_load_when_file_is_missing(tmp_path: Path) -> None:
    cfg = config.load(tmp_path / "absent.toml")
    assert config.get(cfg, "summary.mode") == "auto"
    assert config.get(cfg, "summary.auto.max_files") == 2
    assert config.get(cfg, "notify.include_content") is True


def test_partial_file_is_merged_over_defaults(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[summary]\nmode = "digest"\n[summary.auto]\nmax_files = 5\n', encoding="utf-8")
    cfg = config.load(path)
    assert config.get(cfg, "summary.mode") == "digest"
    assert config.get(cfg, "summary.auto.max_files") == 5
    assert config.get(cfg, "summary.auto.max_added_lines") == 40


def test_invalid_values_fall_back(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        '[content]\nmode = "nonsense"\n[summary]\nmode = "x"\nllm_timeout_seconds = -3\n'
        '[notify]\nlanguage = "fr"\n',
        encoding="utf-8",
    )
    cfg = config.load(path)
    assert config.get(cfg, "content.mode") == "summary"
    assert config.get(cfg, "summary.mode") == "auto"
    assert config.get(cfg, "summary.llm_timeout_seconds") == 8.0
    assert config.get(cfg, "notify.language") == "auto"


def test_rendered_config_parses_and_matches_defaults() -> None:
    rendered = config.render_default_config()
    assert "# skillkeeper" in rendered
    parsed = tomllib.loads(rendered)
    cfg = config.validate(config._merge(config.DEFAULTS, parsed))
    assert cfg["summary"]["auto"]["max_files"] == 2
    assert cfg["content"]["mode"] == "summary"
    assert cfg["completion"]["mode"] == "auto"


def test_git_mode_validation(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[git]\nmode = "off"\n', encoding="utf-8")
    assert config.get(config.load(path), "git.mode") == "off"
    path.write_text('[git]\nmode = "yes"\n', encoding="utf-8")
    assert config.get(config.load(path), "git.mode") == "auto"
    assert config.get(config.load(None), "git.mode") == "auto"
