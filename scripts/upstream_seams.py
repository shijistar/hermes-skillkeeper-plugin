#!/usr/bin/env python3
"""Check a Hermes tree for the public seam this plugin would rather use.

The scan lives in ``skillkeeper/upstream.py`` — the plugin runs the same code itself
once per Hermes install. This CLI is the manual counterpart:

    python scripts/upstream_seams.py --hermes ~/.hermes/hermes-agent

Exit code 1 means a public review seam appeared — migrate per
docs/upstream-hooks.md. Exit code 2 means the path is not a Hermes tree.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from skillkeeper import upstream  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hermes", default=str(Path.home() / ".hermes/hermes-agent"))
    args = parser.parse_args()
    root = Path(args.hermes).expanduser()
    if not (root / "hermes_cli").is_dir():
        print(f"not a Hermes tree: {root}")
        return 2

    findings = upstream.scan(root)
    for name, where in findings.items():
        print(f"{name:42s} {'found' if where else 'missing'}" + (f"  ({where})" if where else ""))

    seams = upstream.public_seams(findings)
    if seams:
        print(f"\nA public seam exists ({', '.join(seams)}) — migrate per docs/upstream-hooks.md.")
        return 1
    print("\nNo public review seam yet; keep the current detection path.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
