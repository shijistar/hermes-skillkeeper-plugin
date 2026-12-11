"""Audit the plugin's contracts with the installed Hermes tree.

Two questions, one pass:

* **Opportunity** — did upstream grow a seam the plugin asked for? A public review hook would
  let it drop the private detection it uses today. Good news, reported once.
* **Contract** — do the internals the plugin relies on still look the way it expects? An
  upgrade can rename a module, reword an error string or drop a hook name, and each of those
  degrades the plugin silently. A contract carries both its probe and its fix, so the audit can
  leave behind a report that a reader — or the next session's model — can act on.

Read-only and targeted: most probes read one known file, a trailing ``/`` scans one subtree.
Nothing here imports Hermes or raises: an audit must never break the turn that runs it.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import re
import subprocess
import time
from pathlib import Path

LOGGER = logging.getLogger(__name__)

@dataclasses.dataclass(frozen=True)
class Contract:
    """One thing the plugin needs from Hermes, and what to do when it is gone."""

    id: str
    kind: str          # api | message | behavior | config | feature
    what: str          # what is relied on and what breaks without it
    file: str          # path under the install root; one file, one read
    pattern: str       # regex that must still match there
    fix: str           # where to look and what to change


# Every entry is a fact this plugin depends on. A probe that stops matching is not an error --
# it means an upgrade moved something the plugin still believes in, and a human must re-point it.
CONTRACTS: tuple[Contract, ...] = (
    Contract(
        "aux.register_api",
        "api",
        "ctx.register_auxiliary_task makes the summary task a user-visible slot; without it the "
        "summary keeps the default route and loses its reasoning level and timeout",
        "hermes_cli/plugins_context.py",
        r"def\s+register_auxiliary_task\s*\(",
        "move start_aux_slot() in bootstrap.py onto the replacement API, then run "
        "tests/test_report_slot_scope.py",
    ),
    Contract(
        "aux.registry_by_home",
        "behavior",
        "plugin auxiliary tasks are looked up per Hermes home, which is why the summary call "
        "pins the profile home for its worker thread; if the scoping changes, the pin is wrong",
        "agent/auxiliary_task_config.py",
        r"get_plugin_auxiliary_tasks|plugin_auxiliary_tasks",
        "re-derive how the registry is scoped and make _scoped_home() in bootstrap.py match it, "
        "or the gateway will refuse the slot call again; tests/test_report_slot_scope.py is the guard",
    ),
    Contract(
        "aux.refusal_text",
        "message",
        "the host's wording for a refused auxiliary task is what triggers the retry without "
        "task=; a reworded message turns that fallback off",
        "agent/plugin_llm.py",
        r"cannot route through auxiliary task",
        "update _SLOT_REFUSAL in bootstrap.py, or match the new structured error code; check "
        "tests/test_report_slot_scope.py still covers both branches",
    ),
    Contract(
        "home.override_api",
        "api",
        "the home-override context makes the pool thread resolve the same plugin registry as "
        "the caller; without it a multi-profile gateway refuses the slot call",
        "hermes_constants.py",
        r"hermes_home_override",
        "the _scoped_home() pin in bootstrap.py is now a no-op — find the new scope mechanism or "
        "the profile's slot call fails again; tests/test_report_slot_scope.py covers the pin",
    ),
    Contract(
        "llm.complete_task",
        "api",
        "ctx.llm.complete(..., task=...) is the only way to route a call through the slot",
        "agent/plugin_llm.py",
        r"def\s+complete\s*\(",
        "check complete()'s parameters and update _summarize() / rerun_summary() in pipelines.py; "
        "tests/test_pending.py (llm fallback) and tests/test_compat_audit.py are the guards",
    ),
    Contract(
        "hook.skill_lifecycle",
        "config",
        "on_skill_lifecycle is how a background review's skill writes reach the ledger",
        "hermes_cli/plugins.py",
        r"""["']on_skill_lifecycle["']""",
        "re-point on_skill_event at the hook that replaced it (plugin.yaml + bootstrap.register), "
        "then tests/test_load_isolated.py must list the new name",
    ),
    Contract(
        "hook.post_curator_run",
        "config",
        "post_curator_run is how a curator pass reaches the report pipeline",
        "hermes_cli/plugins.py",
        r"""["']post_curator_run["']""",
        "re-point on_curator_run at the replacement hook (plugin.yaml + bootstrap.register), "
        "then tests/test_load_isolated.py must list the new name",
    ),
    Contract(
        "hook.post_llm_call",
        "config",
        "post_llm_call is where the compatibility audit is triggered: end of turn, after the reply",
        "hermes_cli/plugins.py",
        r"""["']post_llm_call["']""",
        "register the hook that now fires at the end of a turn, or the audit never runs; "
        "tests/test_load_isolated.py lists the hooks, tests/test_compat_audit.py covers the trigger",
    ),
    Contract(
        "prompt.section_api",
        "api",
        "register_system_prompt_section is how an unresolved audit reaches the next session's model",
        "hermes_cli/plugins_context.py",
        r"def\s+register_system_prompt_section\s*\(",
        "find the new way to inject session context and update the _compat_section registration; "
        "tests/test_load_isolated.py asserts the section id, tests/test_compat_audit.py its text",
    ),
    Contract(
        "review.thread_name",
        "message",
        "the ``bg-review`` thread name is how a finished review is recognised today",
        "run_agent.py",
        r"""["']bg-review["']""",
        "completion.mode = idle already exists as the fallback: set it, or use the new signal; "
        "tests/test_detect.py guards thread-vs-idle completion",
    ),
    Contract(
        "review.summary_event",
        "config",
        "the gateway publishes review.summary on the plugin bus; the plugin subscribes to it",
        "hermes_cli/gateway_agent.py",
        r"review\.summary|_on_review_summary",
        "update the subscription name in bootstrap.register and the report trigger; "
        "tests/test_commands.py and tests/test_bootstrap.py cover the report path",
    ),
)

# Upstream shipping one of these means the plugin can drop a private detail. Presence is good
# news, absence is normal — the opposite of a contract.
OPPORTUNITIES: tuple[Contract, ...] = (
    Contract(
        "hook.post_background_review",
        "feature",
        "a public hook after a background review finishes would replace the private thread-name "
        "detection entirely",
        "hermes_cli/plugins.py",
        r"""["']post_background_review["']""",
        "docs/upstream-hooks.md: migrate on_skill_event/completion tracking onto the hook",
    ),
    Contract(
        "hook.background_review_started",
        "feature",
        "a public start hook would make review start detection exact",
        "hermes_cli/plugins.py",
        r"""["']background_review_started["']""",
        "docs/upstream-hooks.md: use the hook instead of the first-seen heuristic",
    ),
    Contract(
        "hook.background_review_finished",
        "feature",
        "a public finish hook would replace the idle-gap completion rule",
        "hermes_cli/plugins.py",
        r"""["']background_review_finished["']""",
        "docs/upstream-hooks.md: finish the review on the hook, not on a timer",
    ),
    Contract(
        "ctx.is_background_review",
        "feature",
        "a context method would replace tools.skill_provenance.is_background_review",
        "hermes_cli/plugins_context.py",
        r"def\s+is_background_review\s*\(",
        "docs/upstream-hooks.md: drop the provenance import in bootstrap.register",
    ),
)


@dataclasses.dataclass
class CompatResult:
    """What one pass found: the facts that moved, and the seams that appeared."""

    breaks: list[tuple[Contract, str]]
    opportunities: list[tuple[Contract, str]]
    elapsed_ms: int

    @property
    def ok(self) -> bool:
        return not self.breaks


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


def version(root: Path) -> str:
    """The install's own version string, for the audit header (empty when unknown)."""
    try:
        data = json.loads((root / "install-stamp.json").read_text(encoding="utf-8"))
        for key in ("baseVersion", "version", "hermes_version"):
            value = data.get(key)
            if isinstance(value, str) and value:
                return value
        commit = data.get("commit")
        if isinstance(commit, str) and commit:
            return commit[:12]
    except (OSError, ValueError, AttributeError):
        pass
    try:
        text = (root / "hermes_cli" / "__init__.py").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    match = re.search(r"""__version__\s*=\s*["']([^"']+)""", text)
    return match.group(1) if match else ""


def probe(root: Path, contract: Contract) -> tuple[bool, str]:
    """``(still there?, what was observed)``; the observation goes into the report verbatim."""
    path = root / contract.file
    if not path.is_file():
        return False, f"missing file: {contract.file}"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:  # permissions, a directory where a file used to be, ...
        return False, f"unreadable: {contract.file} ({exc.__class__.__name__})"
    if re.search(contract.pattern, text):
        return True, contract.file
    return False, f"no match in {contract.file}"


def check_contracts(root: Path) -> CompatResult:
    """Probe every contract and opportunity once.

    A malformed pattern raises ``re.error``; the caller traps it, because an audit that fails
    must cost a log line, not a turn.
    """
    started = time.perf_counter()
    breaks: list[tuple[Contract, str]] = []
    for contract in CONTRACTS:
        found, observed = probe(root, contract)
        if not found:
            breaks.append((contract, observed))
    opportunities: list[tuple[Contract, str]] = []
    for contract in OPPORTUNITIES:
        found, observed = probe(root, contract)
        if found:
            opportunities.append((contract, observed))
    return CompatResult(breaks, opportunities, int((time.perf_counter() - started) * 1000))


def render_report(*, identity_value: str, version_value: str, when: str, check: CompatResult) -> str:
    """The on-disk record: what moved, why it matters, and what to change."""
    lines = [
        "# Hermes compatibility audit",
        "",
        f"- install: `{identity_value}`",
        f"- hermes: {version_value or 'unknown'}",
        f"- ran: {when}",
        f"- probes: {len(CONTRACTS) + len(OPPORTUNITIES)} in {check.elapsed_ms} ms",
        f"- result: {len(check.breaks)} broken, {len(check.opportunities)} opportunity(ies)",
        "",
    ]
    if check.breaks:
        lines += ["## Broken contracts", ""]
        for contract, observed in check.breaks:
            lines += [
                f"### {contract.id} ({contract.kind})",
                "",
                f"- relies on: {contract.what}",
                f"- probe: `{contract.pattern}` in `{contract.file}`",
                f"- observed: {observed}",
                f"- fix: {contract.fix}",
                "",
            ]
    if check.opportunities:
        lines += ["## Opportunities", ""]
        for contract, observed in check.opportunities:
            lines += [
                f"- **{contract.id}** — found in `{observed}`: {contract.what}",
                f"  - next: {contract.fix}",
            ]
        lines.append("")
    if check.ok and not check.opportunities:
        lines += ["Every contract holds; no opportunity is open.", ""]
    return "\n".join(lines)
