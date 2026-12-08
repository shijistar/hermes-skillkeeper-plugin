#!/usr/bin/env python3
"""Check a Hermes tree for the public seams this plugin would rather use.

Today the plugin depends on non-public details (see docs/upstream-hooks.md):

* ``tools.skill_provenance.is_background_review`` — "am I inside a review?"
* the review thread name ``bg-review`` — "is the review still running?"
* ``review.summary`` lives on the gateway stream, not the plugin event bus.

Run this after every Hermes upgrade:

    python scripts/upstream_seams.py --hermes ~/.hermes/hermes-agent

It only reads files. Exit code 1 means a preferred public seam appeared and the
plugin should be migrated; 0 means the current path is still the only one.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

# Scanned across the whole tree (top-level sources only, tests excluded).
TREE_PROBES = {
    "hook: post_background_review": r"""["']post_background_review["']""",
    "hook: background_review_started": r"""["']background_review_started["']""",
    "hook: background_review_finished": r"""["']background_review_finished["']""",
    "current seam: tools.skill_provenance": r"def\s+is_background_review\s*\(",
    "current seam: review thread name": r"""["']bg-review["']""",
    "current seam: review.summary (gateway)": r"""["']review\.summary["']""",
}

# Scanned only in these files, because the interesting question is "is it public?".
FILE_PROBES = {
    "public ctx: is_background_review": (
        "hermes_cli/plugins_context.py",
        r"def\s+is_background_review\s*\(",
    ),
    "plugin bus: review.summary": (
        "hermes_cli/plugin_events.py",
        r"review",
    ),
}

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "tests", "test"}


def scan_tree(root: Path) -> dict[str, str | None]:
    found: dict[str, str | None] = {name: None for name in TREE_PROBES}
    wanted = {name: re.compile(pattern) for name, pattern in TREE_PROBES.items()}
    for path in root.rglob("*.py"):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for name, pattern in wanted.items():
            if found[name] is None and pattern.search(text):
                found[name] = str(path.relative_to(root))
    return found


def scan_file(root: Path, relative: str, pattern: str) -> str | None:
    path = root / relative
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return relative if re.search(pattern, text) else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hermes", default=str(Path.home() / ".hermes/hermes-agent"))
    args = parser.parse_args()
    root = Path(args.hermes).expanduser()
    if not (root / "hermes_cli").is_dir():
        print(f"not a Hermes tree: {root}")
        return 2

    results = scan_tree(root)
    for name, (relative, pattern) in FILE_PROBES.items():
        results[name] = scan_file(root, relative, pattern)

    for name, where in results.items():
        print(f"{name:38s} {'found' if where else 'missing'}" + (f"  ({where})" if where else ""))

    public = [name for name in results if name.startswith(("hook:", "public ctx:", "plugin bus:")) and results[name]]
    if public:
        print(f"\nA public seam exists ({', '.join(public)}) — migrate per docs/upstream-hooks.md.")
        return 1
    print("\nNo public review seam yet; keep the current detection path.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
