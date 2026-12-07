from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path


def git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=str(root), check=True, capture_output=True, text=True
    )


def run_git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True)


def sha_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def store_blob(home: Path, data: bytes) -> str:
    digest = hashlib.sha256(data).hexdigest()
    path = home / ".curator_backups" / "blobs" / digest
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return digest


def head_bytes(repo: Path, rel: str) -> bytes:
    return subprocess.run(
        ["git", "show", f"HEAD:{rel}"], cwd=str(repo), capture_output=True
    ).stdout


def porcelain(repo: Path) -> str:
    return run_git(repo, "status", "--porcelain").stdout.strip()


def head_count(repo: Path) -> int:
    return int(run_git(repo, "rev-list", "--count", "HEAD").stdout.strip())
