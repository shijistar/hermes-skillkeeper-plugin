from __future__ import annotations

import hashlib

import threading
from pathlib import Path

import pytest

from skillkeeper import commit as commit_mod
from tests.support import git, head_bytes, head_count, porcelain, run_git, sha_of, store_blob


def test_fast_path_commits_and_leaves_a_clean_tree(repo: Path, home: Path) -> None:
    (repo / "a.md").write_text("v2\n", encoding="utf-8")
    new = commit_mod.commit_changes(
        repo, {"a.md": sha_of(repo / "a.md")}, "review: a", hermes_home=home
    )
    assert new
    assert head_bytes(repo, "a.md") == b"v2\n"
    assert porcelain(repo) == ""


def test_blob_content_wins_when_the_worktree_moved_on(repo: Path, home: Path) -> None:
    review = b"review version\n"
    digest = store_blob(home, review)
    (repo / "a.md").write_text("agent version\n", encoding="utf-8")

    commit_mod.commit_changes(repo, {"a.md": digest}, "review: a", hermes_home=home)

    assert head_bytes(repo, "a.md") == review
    assert (repo / "a.md").read_text(encoding="utf-8") == "agent version\n"
    assert porcelain(repo) == "M a.md"


def test_deletion_is_committed_and_the_tree_stays_clean(repo: Path, home: Path) -> None:
    (repo / "b.md").unlink()
    commit_mod.commit_changes(repo, {"b.md": None}, "review: drop b", hermes_home=home)

    assert run_git(repo, "cat-file", "-e", "HEAD:b.md").returncode != 0
    assert porcelain(repo) == ""


def test_rename_commits_both_sides(repo: Path, home: Path) -> None:
    (repo / "a.md").unlink()
    (repo / "c.md").write_text("c\n", encoding="utf-8")
    commit_mod.commit_changes(
        repo, {"a.md": None, "c.md": sha_of(repo / "c.md")}, "review: a -> c", hermes_home=home
    )

    assert run_git(repo, "cat-file", "-e", "HEAD:a.md").returncode != 0
    assert head_bytes(repo, "c.md") == b"c\n"
    assert porcelain(repo) == ""


def test_empty_change_set_is_a_noop(repo: Path, home: Path) -> None:
    before = head_count(repo)
    result = commit_mod.commit_changes(repo, {}, "nothing", hermes_home=home)
    assert result.empty and result.sha is None
    assert head_count(repo) == before


def test_detached_head_is_refused(repo: Path, home: Path) -> None:
    git(repo, "checkout", "-q", "--detach")
    with pytest.raises(commit_mod.GitError):
        commit_mod.commit_changes(repo, {"a.md": sha_of(repo / "a.md")}, "x", hermes_home=home)


def test_missing_blob_fails_open(repo: Path, home: Path) -> None:
    with pytest.raises(commit_mod.GitError):
        commit_mod.commit_changes(repo, {"gone.md": "0" * 64}, "x", hermes_home=home)
    failed = commit_mod.try_commit(repo, {"gone.md": "0" * 64}, "x", hermes_home=home)
    assert failed.sha is None and "no content" in failed.error


def test_concurrent_commits_serialise(repo: Path, home: Path) -> None:
    files = {}
    for name in ("c.md", "d.md"):
        (repo / name).write_text(f"{name}\n", encoding="utf-8")
        files[name] = sha_of(repo / name)

    errors: list[BaseException] = []
    barrier = threading.Barrier(2)

    def worker(rel: str) -> None:
        try:
            barrier.wait()
            commit_mod.commit_changes(repo, {rel: files[rel]}, f"review: {rel}", hermes_home=home)
        except BaseException as exc:  # pragma: no cover - asserted below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(name,)) for name in files]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert errors == []
    assert head_count(repo) == 3  # init + two commits
    assert porcelain(repo) == ""
    assert head_bytes(repo, "c.md") == b"c.md\n"
    assert head_bytes(repo, "d.md") == b"d.md\n"

def test_content_hashes_the_single_read(tmp_path: Path) -> None:
    """One read: hashing a second read would commit bytes nobody reviewed."""
    from skillkeeper import commit

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.md").write_text("hello\n", encoding="utf-8")
    digest = hashlib.sha256(b"hello\n").hexdigest()

    assert commit._content(repo, "a.md", digest, tmp_path) == b"hello\n"
