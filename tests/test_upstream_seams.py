from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "upstream_seams.py"


def run(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--hermes", str(root)],
        capture_output=True,
        text=True,
    )


def make_tree(tmp_path: Path, body: str) -> Path:
    root = tmp_path / "hermes"
    (root / "hermes_cli").mkdir(parents=True)
    (root / "hermes_cli" / "plugins_dispatch.py").write_text(body, encoding="utf-8")
    (root / "hermes_cli" / "plugins_context.py").write_text("class Ctx:\n    pass\n", encoding="utf-8")
    (root / "hermes_cli" / "plugin_events.py").write_text("", encoding="utf-8")
    return root


def test_reports_missing_seams_and_exits_zero(tmp_path: Path) -> None:
    proc = run(make_tree(tmp_path, "HOOKS = ['on_skill_lifecycle']\n"))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "hook: post_background_review" in proc.stdout and "missing" in proc.stdout


def test_reports_a_new_public_hook_and_exits_one(tmp_path: Path) -> None:
    proc = run(make_tree(tmp_path, 'invoke_hook("post_background_review", payload)\n'))
    assert proc.returncode == 1
    assert "hook: post_background_review" in proc.stdout and "found  (hermes_cli" in proc.stdout
    assert "migrate" in proc.stdout


def test_rejects_a_non_hermes_directory(tmp_path: Path) -> None:
    proc = run(tmp_path)
    assert proc.returncode == 2
    assert "not a Hermes tree" in proc.stdout
