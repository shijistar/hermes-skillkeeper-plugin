"""The loader gate: prove the plugin imports without the repo on sys.path.

An in-process import cannot fail this test: ``conftest.py`` already put the repo
root on ``sys.path``. Run the probe in ``python -I`` instead, which drops cwd and
``PYTHONPATH`` exactly like the Hermes loader does.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROBE = Path(__file__).resolve().parent / "load_probe.py"


def test_plugin_loads_without_the_repo_on_sys_path(tmp_path: Path) -> None:
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    env["HERMES_HOME"] = str(tmp_path / "home")
    (tmp_path / "home").mkdir()

    proc = subprocess.run(
        [sys.executable, "-I", str(PROBE), str(ROOT)],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
    )

    assert proc.returncode == 0, proc.stderr
    loaded = json.loads(proc.stdout.strip().splitlines()[-1])
    assert loaded["hooks"] == [
        "on_skill_lifecycle",
        "post_curator_run",
        "post_llm_call",
        "post_tool_call",
        "pre_llm_call",
    ]
    assert loaded["sections"] == ["skillkeeper-compat"]
    assert loaded["commands"] == ["skillkeeper"]
    assert loaded["skills"] == ["skillkeeper"]
