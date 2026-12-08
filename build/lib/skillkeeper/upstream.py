"""Look for a public background-review seam in the running Hermes tree.

The plugin detects reviews through three non-public details (a private module and
the ``bg-review`` thread name). If a Hermes upgrade ever ships a public hook, the
plugin should say so once instead of relying on the operator to run a script.

Everything here is read-only and cheap enough for a daemon thread: it reads the
top-level modules of the install, never imports Hermes, and never raises.
"""
from __future__ import annotations

import logging
import re
import subprocess
from pathlib import Path

LOGGER = logging.getLogger(__name__)

SCAN_DIRS = ("hermes_cli", "agent", "gateway", "tools", "plugins")
# Sub-packages matter (a hook added under ``tools/review/`` is a public seam too);
# tests and bytecode are noise and dominate the file count.
SKIP_DIRS = {"tests", "__pycache__", "node_modules", ".git"}

# Names that would mean "upstream shipped the seam". Anything here makes the
# migration in docs/upstream-hooks.md possible.
PUBLIC_PATTERNS = {
    "hook: post_background_review": r"""["']post_background_review["']""",
    "hook: background_review_started": r"""["']background_review_started["']""",
    "hook: background_review_finished": r"""["']background_review_finished["']""",
}

# What the plugin uses today, reported alongside so the check is self-explanatory.
CURRENT_PATTERNS = {
    "current seam: tools.provenance": r"""def\s+is_background_review\s*\(""",
    "current seam: review thread name": r"""["']bg-review["']""",
    "current seam: review.summary (gateway)": r"""["']review\.summary["']""",
}

# Checked in exactly these files: the question is whether the seam is *public*.
FILE_PATTERNS = {
    "public ctx: is_background_review": (
        "hermes_cli/plugins_context.py",
        r"def\s+is_background_review\s*\(",
    ),
    "plugin bus: review.summary": (
        "hermes_cli/plugin_events.py",
        r"review",
    ),
}


def find_root(home: Path | str) -> Path | None:
    """Locate the Hermes install that owns *home* (``~/.hermes[/profiles/<p>]``)."""
    home = Path(home)
    candidates = [
        home / "hermes-agent",
        home.parent / "hermes-agent",
        home.parent.parent / "hermes-agent",
    ]
    for candidate in candidates:
        if (candidate / "hermes_cli").is_dir():
            return candidate
    return None


def identity(root: Path) -> str | None:
    """A string that changes when the install changes: stamp, git HEAD, else mtime."""
    stamp = root / "install-stamp.json"
    if stamp.exists():
        try:
            stat = stamp.stat()
            return f"stamp:{stat.st_mtime_ns}:{stat.st_size}"
        except OSError:
            pass
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return f"git:{proc.stdout.strip()}"
    except (OSError, subprocess.SubprocessError):
        pass
    anchor = root / "hermes_cli" / "plugins_dispatch.py"
    try:
        return f"mtime:{anchor.stat().st_mtime_ns}"
    except OSError:
        return None


def scan(root: Path) -> dict[str, str | None]:
    """``name -> first file that matches`` for every probe (None = not found)."""
    findings: dict[str, str | None] = {
        name: None for name in (*PUBLIC_PATTERNS, *CURRENT_PATTERNS, *FILE_PATTERNS)
    }
    compiled = {
        name: re.compile(pattern) for name, pattern in (*PUBLIC_PATTERNS.items(), *CURRENT_PATTERNS.items())
    }
    for directory in SCAN_DIRS:
        base = root / directory
        if not base.is_dir():
            continue
        for path in base.rglob("*.py"):
            if SKIP_DIRS & set(path.relative_to(base).parts):
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for name, pattern in compiled.items():
                if findings[name] is None and pattern.search(text):
                    findings[name] = str(path.relative_to(root))
            if all(findings[name] for name in compiled):
                break
    for name, (relative, pattern) in FILE_PATTERNS.items():
        path = root / relative
        try:
            if re.search(pattern, path.read_text(encoding="utf-8", errors="replace")):
                findings[name] = relative
        except OSError:
            continue
    return findings


def public_seams(findings: dict[str, str | None]) -> list[str]:
    """The probes that would let the plugin drop its private detection."""
    return [
        name
        for name in (*PUBLIC_PATTERNS, *FILE_PATTERNS)
        if findings.get(name)
    ]
