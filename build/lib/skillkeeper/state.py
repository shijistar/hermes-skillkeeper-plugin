"""Small JSON state store (last report, curator snapshot, commit cursor).

Two kinds of writer share this file: threads inside one process (the worker, the
hook callbacks, the upgrade probe, the CLI) and a second Hermes process running
the same profile. ``mutate`` serialises the read-modify-write with an in-process
``RLock`` and an advisory ``flock`` on a sibling lock file. Readers stay
lock-free: ``save`` writes a temp file and ``os.replace`` it, so a read can never
see a half-written document.
"""
from __future__ import annotations

import fcntl
import json
import logging
import os
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

LOGGER = logging.getLogger(__name__)


class StateStore:
    """Atomic single-file JSON; a corrupt file is treated as empty."""

    def __init__(self, path: Path | str, *, lock_path: Path | str | None = None) -> None:
        self.path = Path(path)
        self.lock_path = Path(lock_path) if lock_path else self.path.with_name(self.path.name + ".lock")
        self._lock = threading.RLock()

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

    def mutate(self, apply: Callable[[dict[str, Any]], Any]) -> dict[str, Any]:
        """Read-modify-write under both locks.

        ``apply`` may mutate the dict in place or return the replacement; a
        returned dict wins. An exception inside ``apply`` leaves the file as it was.
        """
        with self._lock, self._file_lock():
            data = self.load()
            result = apply(data)
            if isinstance(result, dict):
                data = result
            self.save(data)
            return data

    def update(self, **values: Any) -> dict[str, Any]:
        return self.mutate(lambda data: data.update(values))

    @contextmanager
    def _file_lock(self) -> Iterator[None]:
        """Best-effort inter-process lock: a failure degrades to the in-process one."""
        handle = None
        try:
            self.lock_path.parent.mkdir(parents=True, exist_ok=True)
            handle = open(self.lock_path, "a+", encoding="utf-8")
        except OSError as exc:
            LOGGER.warning("skillkeeper: state lock %s unavailable: %s", self.lock_path, exc)
        if handle is None:
            yield
            return
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            finally:
                handle.close()
