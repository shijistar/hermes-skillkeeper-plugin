from __future__ import annotations

import os
import subprocess
from pathlib import Path

from skillkeeper import upstream


def make_tree(root: Path, body: str) -> Path:
    (root / "hermes_cli").mkdir(parents=True, exist_ok=True)
    (root / "hermes_cli" / "plugins_dispatch.py").write_text(body, encoding="utf-8")
    return root


def test_find_root_prefers_the_sibling_install(tmp_path: Path) -> None:
    home = tmp_path / "home"
    make_tree(home / "hermes-agent", "x = 1\n")

    assert upstream.find_root(home) == home / "hermes-agent"
    assert upstream.find_root(tmp_path / "elsewhere") is None


def test_identity_uses_git_then_mtime(tmp_path: Path) -> None:
    root = make_tree(tmp_path / "hermes", "x = 1\n")
    if (root / ".git").exists():
        return
    first = upstream.identity(root)
    assert first is not None and first.startswith("mtime:")

    os.utime(root / "hermes_cli" / "plugins_dispatch.py", (1, 1))
    assert upstream.identity(root) != first


def test_identity_uses_an_install_stamp(tmp_path: Path) -> None:
    root = make_tree(tmp_path / "hermes", "x = 1\n")
    (root / "install-stamp.json").write_text("{}", encoding="utf-8")

    assert upstream.identity(root).startswith("stamp:")


def test_scan_reports_a_public_hook_and_current_seams(tmp_path: Path) -> None:
    root = make_tree(
        tmp_path / "hermes",
        'invoke_hook("post_background_review", payload)\n'
        "threading.current_thread().name == 'bg-review'\n",
    )

    findings = upstream.scan(root)

    assert findings["hook: post_background_review"] == "hermes_cli/plugins_dispatch.py"
    assert findings["current seam: review thread name"] == "hermes_cli/plugins_dispatch.py"
    assert upstream.public_seams(findings) == ["hook: post_background_review"]


def test_scan_is_clean_without_seams(tmp_path: Path) -> None:
    root = make_tree(tmp_path / "hermes", "HOOKS = []\n")

    assert upstream.public_seams(upstream.scan(root)) == []
