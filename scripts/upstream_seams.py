#!/usr/bin/env python3
"""Audit a Hermes tree against the contracts this plugin depends on.

The audit lives in ``skillkeeper/upstream.py`` — the plugin runs the same code itself, at the end
of the first turn after an install changes. This CLI is the manual counterpart:

    python scripts/upstream_seams.py --hermes ~/.hermes/hermes-agent

Exit 0: every contract holds and no seam is open. Exit 1: a contract no longer matches, or a
public seam appeared — see the printed fix lines and docs/upstream-hooks.md. Exit 2: the path is
not a Hermes tree.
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

    result = upstream.check_contracts(root)
    print(
        f"hermes {upstream.version(root) or 'unknown'}: {len(result.breaks)} broken, "
        f"{len(result.opportunities)} opportunity(ies), {result.elapsed_ms} ms"
    )
    for contract, observed in result.breaks:
        print(f"  BROKEN {contract.id:36s} {observed}")
        print(f"         {contract.fix}")
    for contract, observed in result.opportunities:
        print(f"  SEAM   {contract.id:36s} found in {observed}")

    if result.breaks:
        print("\nA contract no longer matches this Hermes — see the fix lines above.")
        return 1
    if result.opportunities:
        print("\nA public seam exists — migrate per docs/upstream-hooks.md.")
        return 1
    print("\nEvery contract holds; no public seam yet.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
