"""``/skillkeeper`` command: show the raw change behind a report."""
from __future__ import annotations

import difflib
import subprocess
from typing import Any

from . import commit, config as config_mod, ledger, pipelines, report


def _git_show(skills, sha: str, path: str | None) -> str:
    args = ["git", "-C", str(skills), "show", "--stat", "--patch", sha]
    if path:
        args += ["--", path]
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=30)
    except subprocess.SubprocessError as exc:
        return f"git show {sha} failed: {exc}"
    if proc.returncode != 0:
        return f"git show {sha} failed: {proc.stderr.strip()[:200]}"
    return proc.stdout


def _entry_diff(runtime: Any, entry_id: str) -> str:
    entries = ledger.read_entries(runtime.ledger_path)
    match = next((entry for entry in entries if entry.get("id") == entry_id), None)
    if match is None:
        return f"no ledger entry {entry_id}"
    out: list[str] = []
    before_by = {
        (item.get("path") or ""): item.get("sha256")
        for item in match.get("before") or []
        if item.get("path")
    }
    after_by = {
        (item.get("path") or ""): item.get("sha256")
        for item in match.get("after") or []
        if item.get("path")
    }
    # The union, not just `after`: a deletion (before only) used to print "no text diff".
    for rel in sorted(set(before_by) | set(after_by)):
        before_sha = before_by.get(rel)
        after_sha = after_by.get(rel)
        before = commit.read_blob(runtime.home, before_sha) if before_sha else b""
        after = (commit.read_blob(runtime.home, after_sha) if after_sha else b"") or b""
        out.extend(
            difflib.unified_diff(
                (before or b"").decode("utf-8", "replace").splitlines(),
                after.decode("utf-8", "replace").splitlines(),
                fromfile=f"a/{rel}",
                tofile=f"b/{rel}",
                lineterm="",
            )
        )
    return "\n".join(out) or "entry has no text diff"


def _last_commit(runtime: Any) -> str | None:
    data = runtime.state.load()
    report_data = data.get("last_report") or {}
    return report_data.get("commit")


def handle(runtime: Any, raw_args: str, session_id: str = "") -> str:
    tokens = (raw_args or "").split()
    if not tokens:
        return usage()
    command, rest = tokens[0], tokens[1:]
    if command == "config":
        return render_config(runtime)
    if command == "report":
        data = runtime.state.load()
        last = data.get("last_report") or {}
        return str(last.get("text") or "no report yet")
    if command == "diff":
        target = rest[0] if rest else "last"
        path = None
        if "--skill" in rest:
            index = rest.index("--skill")
            if index + 1 < len(rest):
                path = rest[index + 1]
        if target == "last":
            sha = _last_commit(runtime)
            if not sha:
                return "no committed change yet"
            return _git_show(runtime.skills, sha, path)
        if len(target) >= 7 and all(c in "0123456789abcdef" for c in target):
            return _git_show(runtime.skills, target, path)
        return _entry_diff(runtime, target)
    if command == "summary":
        # Re-run the model on one commit, on demand: a report whose summary failed leaves the
        # reader a line pointing here (``summary.hint``). ``last`` follows ``diff last``.
        target = rest[0] if rest else "last"
        sha = _last_commit(runtime) if target == "last" else target
        if not sha:
            return "no committed change yet"
        if len(sha) < 7 or any(c not in "0123456789abcdef" for c in sha.lower()):
            return f"not a commit id: {sha}"
        try:
            return pipelines.rerun_summary(runtime, sha, runtime.language(session_id))
        except ValueError as exc:
            return f"summary failed: {exc}"
    return usage()


def usage() -> str:
    return (
        "/skillkeeper diff [last|<sha>|<entry-id>] [--skill <name>]\n"
        "/skillkeeper summary [last|<sha>]\n"
        "/skillkeeper report\n"
        "/skillkeeper config"
    )


def render_config(runtime: Any) -> str:
    cfg = runtime.cfg
    data = runtime.state.load()
    lines = [
        f"content.mode = {config_mod.get(cfg, 'content.mode')}",
        f"content.diff.style = {config_mod.get(cfg, 'content.diff.style')}",
        f"content.diff.max_lines_per_file = {config_mod.get(cfg, 'content.diff.max_lines_per_file')}",
        f"content.diff.max_lines_total = {config_mod.get(cfg, 'content.diff.max_lines_total')}",
        f"summary.enabled = {config_mod.get(cfg, 'summary.enabled')}",
        f"summary.reasoning = {config_mod.get(cfg, 'summary.reasoning')}",
        f"summary.llm_timeout_seconds = {config_mod.get(cfg, 'summary.llm_timeout_seconds')}",
        f"notify.review = {config_mod.get(cfg, 'notify.review')}",
        f"notify.curator = {config_mod.get(cfg, 'notify.curator')}",
        f"notify.include_content = {config_mod.get(cfg, 'notify.include_content')}",
        f"notify.force_chat = {config_mod.get(cfg, 'notify.force_chat') or '(most recent chat)'}",
        f"notify.language = {config_mod.get(cfg, 'notify.language')}",
        f"git.mode = {config_mod.get(cfg, 'git.mode')}",
        f"completion.mode = {config_mod.get(cfg, 'completion.mode')}",
        f"completion.idle_seconds = {config_mod.get(cfg, 'completion.idle_seconds')}",
        f"cursor = {data.get('last_entry_id') or 'none'}",
        f"settled not yet contiguous = {len(data.get('settled_ids') or [])}",
    ]
    if data.get("pending_sessions"):
        lines.append(f"pending sessions = {len(data['pending_sessions'])}")
    last = data.get("last_report") or {}
    if last:
        lines.append(f"last report = {last.get('kind')} @ {last.get('commit') or 'no commit'}")
    compat = data.get("compat_check") or {}
    if compat:
        # `report missing` rather than an empty slot: a reader must see that the detail file
        # they are pointed at is not there.
        where = compat.get("report") or "report missing"
        broken = compat.get("broken") or []
        opportunities = compat.get("opportunities") or []
        detail = f"{len(broken)} broken: {', '.join(broken)}" if broken else "no broken contract"
        if opportunities:
            detail += f"; opportunities: {', '.join(opportunities)}"
        lines.append(f"compat = {compat.get('status')} @ {compat.get('at')} ({detail} | {where})")
    return "\n".join(lines)


def make_handler(runtime: Any):
    # The host passes ``session_id`` when the handler declares it, so the summary uses the
    # language the session actually speaks (``notify.language = auto``).
    def handler(raw_args: str, session_id: str = "") -> str:
        try:
            # No audit here: `post_llm_call` runs it at the end of the turn, so a command
            # never pays for it and never races the reply.
            reloader = getattr(runtime, "reload_config", None)
            if reloader:
                reloader()  # a hand edit must show up in `/skillkeeper config`
            return handle(runtime, raw_args, session_id)
        except Exception as exc:  # noqa: BLE001 - a slash command must not raise
            return f"skillkeeper error: {exc}"

    return handler
