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


# -- a fake Hermes install for the compatibility audit ------------------------- #
# One line per contract that still matches its probe. Kept literal on purpose: if a probe's
# regex stops matching, the audit's own test says which sample went stale instead of hiding it.
CONTRACT_SAMPLES = {
    "aux.register_api": "    def register_auxiliary_task(self, key, **kwargs):\n        ...\n",
    "aux.registry_by_home": "def get_plugin_auxiliary_tasks(home):\n    ...\n",
    "aux.refusal_text": 'raise PluginLlmTrustError("cannot route through auxiliary task")',
    "home.override_api": "def set_hermes_home_override(home):\n    ...\n",
    "llm.complete_task": "    def complete(self, messages, **kwargs):\n        ...\n",
    "hook.skill_lifecycle": 'VALID_HOOKS = {"on_skill_lifecycle"}',
    "hook.post_curator_run": 'VALID_HOOKS = {"post_curator_run"}',
    "hook.post_llm_call": 'VALID_HOOKS = {"post_llm_call"}',
    "prompt.section_api": (
        "    def register_system_prompt_section(self, section_id, content, *, position):\n"
        "        ...\n"
    ),
    "review.thread_name": 'thread = threading.Thread(name="bg-review")',
    "review.summary_event": 'EVENTS = ("review.summary",)',
}

def contract_install(home: Path, present: set[str] | None = None) -> Path:
    """A fake install tree: contracts in *present* get a matching line, the rest a stub."""
    from skillkeeper import upstream

    wanted = set(CONTRACT_SAMPLES) if present is None else present
    root = home / "hermes-agent"
    bodies: dict[str, list[str]] = {}
    for contract in (*upstream.CONTRACTS, *upstream.OPPORTUNITIES):
        where = contract.file
        if where.endswith("/"):
            where = f"{where}seam.py"
        line = CONTRACT_SAMPLES.get(contract.id, "stub\n") if contract.id in wanted else "stub\n"
        bodies.setdefault(where, [])
        if line not in bodies[where]:  # one file may carry several contracts
            bodies[where].append(line)
    for where, lines in bodies.items():
        target = root / where
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("".join(lines), encoding="utf-8")
    (root / "install-stamp.json").write_text('{"baseVersion": "9.9.9"}', encoding="utf-8")
    return root

