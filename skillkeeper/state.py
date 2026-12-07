"""Small JSON state store (last report, curator snapshot, commit cursor)."""
from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger(__name__)


class StateStore:
    """Atomic single-file JSON; a corrupt file is treated as empty."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    @classmethod
    def from_context(cls, ctx: Any, home: Path) -> "StateStore":
        state = getattr(ctx, "state", None)
        directory = getattr(state, "data_dir", None)
        if directory:
            return cls(Path(directory) / "state.json")
        return cls(home / "plugin-data" / "skillkeeper" / "state.json")

    def load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            LOGGER.warning("skillkeeper: cannot read state %s: %s", self.path, exc)
            return {}
        return data if isinstance(data, dict) else {}

    def save(self, data: dict[str, Any]) -> bool:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle, temp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".state-")
            with os.fdopen(handle, "w", encoding="utf-8") as sink:
                json.dump(data, sink, ensure_ascii=False)
            os.replace(temp, self.path)
            return True
        except OSError as exc:
            LOGGER.warning("skillkeeper: cannot write state %s: %s", self.path, exc)
            return False

    def update(self, **values: Any) -> dict[str, Any]:
        data = self.load()
        data.update(values)
        self.save(data)
        return data
