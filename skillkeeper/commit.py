"""Commit exactly the review/curator paths, even when the worktree moved on.

The engine never touches the real index until the commit exists: it builds the
tree through a private index (``.git/skillkeeper-index``), asserts every blob,
moves the branch with a compare-and-swap, and only then re-syncs the index for
the committed paths.
"""
from __future__ import annotations

import fcntl
import hashlib
import logging
import os
import subprocess
import time
from pathlib import Path
from typing import Mapping

LOGGER = logging.getLogger(__name__)

_INDEX_FILE = "skillkeeper-index"
_LOCK_FILE = "skillkeeper.lock"
_DEFAULT_AUTHOR = ("skillkeeper", "skillkeeper@localhost")


class GitError(RuntimeError):
    """Any git step that makes the commit unsafe to continue."""


def _git(
    repo: Path,
    *args: str,
    env: Mapping[str, str] | None = None,
    input_bytes: bytes | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[bytes]:
    full_env = os.environ.copy()
    if env:
        full_env.update({key: str(value) for key, value in env.items()})
    proc = subprocess.run(
        ["git", *args], cwd=str(repo), env=full_env, input=input_bytes, capture_output=True
    )
    if check and proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip()
        raise GitError(f"git {' '.join(args)} failed ({proc.returncode}): {detail}")
    return proc


def _out(proc: subprocess.CompletedProcess[bytes]) -> str:
    return proc.stdout.decode("utf-8", "replace").strip()


def git_dir(repo: Path) -> Path:
    return Path(_out(_git(Path(repo), "rev-parse", "--absolute-git-dir")))


def is_git_repo(repo: Path | str) -> bool:
    """True when *repo* is inside a work tree, so commits are possible.

    Used by ``git.mode = "auto"``: a skills directory that is not a repository is
    reported but not committed, with no failing git calls on every run.
    """
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0 and proc.stdout.strip() == "true"


def current_branch(repo: Path) -> str:
    proc = _git(Path(repo), "symbolic-ref", "--short", "-q", "HEAD", check=False)
    branch = _out(proc)
    if proc.returncode != 0 or not branch:
        raise GitError("detached HEAD: refusing to guess a branch")
    return branch


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def blobs_dir(hermes_home: Path | str) -> Path:
    return Path(hermes_home) / ".curator_backups" / "blobs"


def read_blob(hermes_home: Path | str, sha256: str) -> bytes | None:
    candidate = blobs_dir(hermes_home) / str(sha256)
    try:
        return candidate.read_bytes()
    except OSError:
        return None


def _author_env(repo: Path) -> dict[str, str]:
    name = _out(_git(repo, "config", "user.name", check=False))
    email = _out(_git(repo, "config", "user.email", check=False))
    if name and email:
        return {}
    name = name or _DEFAULT_AUTHOR[0]
    email = email or _DEFAULT_AUTHOR[1]
    return {
        "GIT_AUTHOR_NAME": name,
        "GIT_AUTHOR_EMAIL": email,
        "GIT_COMMITTER_NAME": name,
        "GIT_COMMITTER_EMAIL": email,
    }


def _file_mode(path: Path) -> str:
    try:
        executable = bool(path.stat().st_mode & 0o111)
    except OSError:
        executable = False
    return "100755" if executable else "100644"


def _content(repo: Path, rel: str, expected: str, hermes_home: Path) -> bytes:
    disk = repo / rel
    if disk.is_file():
        try:
            if sha256_file(disk) == expected:
                return disk.read_bytes()
        except OSError:
            pass
    blob = read_blob(hermes_home, expected)
    if blob is None:
        raise GitError(f"no content for {rel}: ledger blob {expected[:12]} is missing")
    return blob


def _verify_tree(repo: Path, tree: str, expected: dict[str, str], removed: list[str]) -> None:
    for rel, oid in expected.items():
        proc = _git(repo, "ls-tree", tree, "--", rel)
        fields = _out(proc).split()
        if len(fields) < 3 or fields[2] != oid:
            raise GitError(f"tree mismatch for {rel}: expected {oid[:12]}, got {_out(proc)!r}")
    for rel in removed:
        proc = _git(repo, "ls-tree", tree, "--", rel)
        if _out(proc):
            raise GitError(f"{rel} should be absent from the tree but is present")


def _sync_index(repo: Path, rels: list[str], attempts: int = 5) -> None:
    for attempt in range(attempts):
        proc = _git(repo, "reset", "-q", "HEAD", "--", *rels, check=False)
        if proc.returncode == 0:
            return
        time.sleep(0.1 * (attempt + 1))
    LOGGER.warning("skillkeeper: index re-sync failed for %d path(s); will retry later", len(rels))


def commit_changes(
    repo: Path | str,
    changes: Mapping[str, str | None],
    message: str,
    *,
    hermes_home: Path | str,
    max_attempts: int = 3,
) -> str | None:
    """Commit ``{relpath: sha256|None}``; returns the new commit id, or None when empty.

    Raises :class:`GitError` on failure — callers wrap this in ``try_commit``.
    """
    repo = Path(repo)
    home = Path(hermes_home)
    if not changes:
        return None
    meta = git_dir(repo)
    rels = sorted(changes)
    expected_paths = [rel for rel, sha in changes.items() if sha]
    removed_paths = [rel for rel, sha in changes.items() if not sha]
    index_path = meta / _INDEX_FILE
    author = _author_env(repo)
    branch = current_branch(repo)

    with open(meta / _LOCK_FILE, "a+", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            return _commit_locked(
                repo, home, index_path, branch, author, changes, expected_paths,
                removed_paths, rels, message, max_attempts,
            )
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _commit_locked(
    repo: Path,
    home: Path,
    index_path: Path,
    branch: str,
    author: dict[str, str],
    changes: Mapping[str, str | None],
    expected_paths: list[str],
    removed_paths: list[str],
    rels: list[str],
    message: str,
    max_attempts: int,
) -> str:
    last_error: Exception | None = None
    for attempt in range(max_attempts):
        try:
            if index_path.exists():
                index_path.unlink()
            old = _out(_git(repo, "rev-parse", "HEAD"))
            env = {"GIT_INDEX_FILE": str(index_path)}
            _git(repo, "read-tree", "HEAD", env=env)
            expected: dict[str, str] = {}
            for rel in expected_paths:
                data = _content(repo, rel, str(changes[rel]), home)
                oid = _out(_git(repo, "hash-object", "-w", "--stdin", env=env, input_bytes=data))
                _git(repo, "update-index", "--add", "--cacheinfo", _file_mode(repo / rel), oid, rel, env=env)
                expected[rel] = oid
            for rel in removed_paths:
                _git(repo, "update-index", "--force-remove", "--", rel, env=env, check=False)
            tree = _out(_git(repo, "write-tree", env=env))
            _verify_tree(repo, tree, expected, removed_paths)
            commit = _out(
                _git(repo, "commit-tree", tree, "-p", old, "-m", message, env={**env, **author})
            )
            _git(repo, "update-ref", f"refs/heads/{branch}", commit, old)
        except GitError as exc:
            last_error = exc
            time.sleep(0.05 * (attempt + 1))
            continue
        finally:
            if index_path.exists():
                index_path.unlink()
        _sync_index(repo, rels)
        return commit
    raise GitError(f"commit failed after {max_attempts} attempts: {last_error}")


def try_commit(
    repo: Path | str,
    changes: Mapping[str, str | None],
    message: str,
    *,
    hermes_home: Path | str,
) -> str | None:
    """Fail-open wrapper for hook paths: logs and returns None instead of raising."""
    try:
        return commit_changes(repo, changes, message, hermes_home=hermes_home)
    except (GitError, OSError) as exc:
        LOGGER.warning("skillkeeper: commit skipped (%s)", exc)
        return None
