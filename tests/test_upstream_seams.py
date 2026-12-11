"""The manual counterpart of the audit: ``scripts/upstream_seams.py``.

The plugin runs the same probes itself; this CLI is what a person (or CI) runs against a tree.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from tests.support import contract_install

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "upstream_seams.py"


def run(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--hermes", str(root)],
        capture_output=True,
        text=True,
    )


def test_a_clean_tree_exits_zero(tmp_path: Path) -> None:
    proc = run(contract_install(tmp_path / "home"))

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "0 broken" in proc.stdout
    assert "Every contract holds" in proc.stdout


def test_a_broken_contract_exits_one_with_the_fix(tmp_path: Path) -> None:
    proc = run(contract_install(tmp_path / "home", present={"aux.refusal_text"}))

    assert proc.returncode == 1
    assert "BROKEN" in proc.stdout
    assert "aux.register_api" in proc.stdout
    assert "start_aux_slot()" in proc.stdout  # the fix, not just the symptom


def test_a_public_seam_exits_one_and_says_migrate(tmp_path: Path) -> None:
    root = contract_install(tmp_path / "home")
    (root / "hermes_cli" / "plugins.py").write_text(
        "VALID_HOOKS = {'on_skill_lifecycle', 'post_curator_run', 'post_llm_call',"
        " 'post_background_review'}\n",
        encoding="utf-8",
    )

    proc = run(root)

    assert proc.returncode == 1
    assert "SEAM" in proc.stdout and "post_background_review" in proc.stdout
    assert "migrate" in proc.stdout


def test_rejects_a_non_hermes_directory(tmp_path: Path) -> None:
    proc = run(tmp_path)

    assert proc.returncode == 2
    assert "not a Hermes tree" in proc.stdout
