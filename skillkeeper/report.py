"""Turn ledger entries into a human-readable change report.

Counts and headings come from the ledger blobs (the content as the review wrote
it), never from the worktree, so a later agent edit cannot skew the report.
"""
from __future__ import annotations

import difflib
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from . import i18n
from .commit import read_blob
from .ledger import relpath

LOGGER = logging.getLogger(__name__)

# Digest limits come from ``content.digest``; 0 means no limit (show everything).
_DEFAULT_DIGEST_FILES = 0
_DEFAULT_DIGEST_HEADINGS = 0
_MAX_MEMORY_LINES = 4


@dataclass
class FileDiff:
    rel: str
    action: str  # patch | create | write | delete
    skill: str = ""  # the skill directory this file belongs to
    added: int = 0
    removed: int = 0
    headings: list[str] = field(default_factory=list)
    max_block_chars: int = 0
    diff_lines: list[str] = field(default_factory=list)
    unreadable: bool = False


@dataclass
class Analysis:
    files: list[FileDiff] = field(default_factory=list)

    @property
    def added(self) -> int:
        return sum(item.added for item in self.files)

    @property
    def removed(self) -> int:
        return sum(item.removed for item in self.files)

    @property
    def max_block_chars(self) -> int:
        return max((item.max_block_chars for item in self.files), default=0)

    @property
    def empty(self) -> bool:
        return not self.files


def _states(entries: Iterable[dict[str, Any]], repo_root: Path) -> dict[str, dict[str, Any]]:
    """Per-path before/after fingerprints, last entry winning."""
    states: dict[str, dict[str, Any]] = {}
    for entry in entries:
        action = str(entry.get("action") or "patch")
        for item in entry.get("before") or []:
            rel = relpath((item or {}).get("path"), repo_root)
            if rel:
                states.setdefault(rel, {"before": None, "after": None, "action": action})
                states[rel]["before"] = str(item.get("sha256") or "")
        for item in entry.get("after") or []:
            rel = relpath((item or {}).get("path"), repo_root)
            if rel:
                states.setdefault(rel, {"before": None, "after": None, "action": action})
                states[rel]["after"] = str(item.get("sha256") or "")
                states[rel]["action"] = action
    return states


def _text(data: bytes | None) -> str | None:
    """Decoded text, ``None`` when the blob is missing or not UTF-8 (never "empty")."""
    if data is None:
        return None
    if not data:
        return ""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _diff_metrics(before: str, after: str, rel: str) -> tuple[list[str], int, int, list[str], int]:
    diff = list(
        difflib.unified_diff(
            before.splitlines(), after.splitlines(), fromfile=f"a/{rel}", tofile=f"b/{rel}", lineterm="", n=1
        )
    )
    added = removed = 0
    headings: list[str] = []
    block = best_block = 0
    for line in diff:
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            added += 1
            body = line[1:].strip()
            block += len(body)
            best_block = max(best_block, block)
            if body.startswith("#") or body.startswith("- ") or body.startswith("* "):
                heading = body.lstrip("#-* ").strip()
                if heading and heading not in headings:
                    headings.append(heading)
        elif line.startswith("-"):
            removed += 1
            block = 0
        else:
            block = 0
    return diff, added, removed, headings, best_block


def analyse(
    entries: Sequence[dict[str, Any]], repo_root: Path, hermes_home: Path
) -> Analysis:
    analysis = Analysis()
    for rel, state in sorted(_states(entries, repo_root).items()):
        before_sha = state.get("before") or None
        after_sha = state.get("after") or None
        before = _text(read_blob(hermes_home, before_sha)) if before_sha else ""
        after = _text(read_blob(hermes_home, after_sha)) if after_sha else ""
        action = "delete" if not after_sha else ("create" if not before_sha else str(state.get("action") or "patch"))
        if action == "write":
            action = "patch"
        item = FileDiff(rel=rel, action=action, skill=_owning_skill(rel, repo_root))
        if before is None or after is None:
            item.unreadable = True
            analysis.files.append(item)
            continue
        diff, added, removed, headings, block = _diff_metrics(before or "", after or "", rel)
        item.added, item.removed = added, removed
        item.headings = headings
        item.max_block_chars = block
        item.diff_lines = diff
        analysis.files.append(item)
    return analysis


def _owning_skill(rel: str, repo_root: Path) -> str:
    """The skill directory a repo-relative path lives in (empty when it is not in one)."""
    parts = Path(rel).parts
    for depth in range(len(parts) - 1, 0, -1):
        candidate = repo_root.joinpath(*parts[:depth])
        try:
            if (candidate / "SKILL.md").is_file():
                return parts[depth - 1]
        except OSError:
            break
    return ""


def choose_mode(cfg: Mapping[str, Any], analysis: Analysis) -> tuple[str, str]:
    """``("digest"|"llm", reason)`` — deterministic, so the note is reproducible."""
    configured = str(cfg.get("summary", {}).get("mode") or "auto")
    if configured in {"digest", "llm"}:
        return configured, "config"
    limits = cfg.get("summary", {}).get("auto", {}) or {}
    files = len(analysis.files)
    details = f"{files} file(s), +{analysis.added}/-{analysis.removed}"
    if (
        files <= int(limits.get("max_files", 2))
        and analysis.added <= int(limits.get("max_added_lines", 40))
        and analysis.max_block_chars <= int(limits.get("max_block_chars", 1000))
    ):
        return "digest", details
    return "llm", details


def wants_summary(cfg: Mapping[str, Any], mode: str) -> bool:
    """Should this report ask the model for prose?

    ``mode`` is what ``choose_mode`` picked; ``auto`` only answers "is the change small enough
    to skip a model call", which is the wrong question once the raw diff is what gets shown.
    """
    summary_mode = str(cfg.get("summary", {}).get("mode") or "auto")
    content_mode = str(cfg.get("content", {}).get("mode") or "summary")
    if mode == "llm":
        return True
    return content_mode == "diff" and summary_mode != "digest"


def _item_line(item: FileDiff, lang: str) -> str:
    path = Path(item.rel)
    if path.name == "SKILL.md":
        name = path.parent.name
    elif item.skill:
        # ``references/x.md`` alone does not say which skill changed.
        tail = Path(item.rel).parts
        start = tail.index(item.skill) + 1
        name = "/".join((item.skill, *tail[start:]))
    else:
        name = path.name
    if item.unreadable:
        return i18n.t("item.unreadable", lang, name=name)
    if item.action == "delete":
        return i18n.t("item.delete", lang, name=name)
    if item.action == "create":
        return i18n.t("item.create", lang, name=name, added=item.added)
    if item.rel.endswith((".md", ".txt", ".json", ".toml", ".yaml", ".yml", ".py")):
        return i18n.t("item.patch", lang, name=name, added=item.added, removed=item.removed)
    return i18n.t("item.write", lang, name=name, added=item.added)


def _memory_lines(memory_items: Sequence[Mapping[str, Any]], lang: str) -> tuple[list[str], int]:
    lines: list[str] = []
    staged = 0
    for item in memory_items:
        if item.get("staged"):
            staged += 1
            continue
        text = str(item.get("text") or "").strip().replace("\n", " ")
        if not text:
            continue
        text = text[:200] + ("…" if len(text) > 200 else "")
        key = "user.line" if item.get("target") == "user" else "memory.line"
        lines.append(i18n.t(key, lang, text=text))
    return lines[:_MAX_MEMORY_LINES], staged


def render_review(
    cfg: Mapping[str, Any],
    lang: str,
    analysis: Analysis,
    *,
    memory_items: Sequence[Mapping[str, Any]] = (),
    commit_sha: str | None = None,
    pending: int = 0,
    mode: str = "digest",
    reason: str = "",
    llm_summary: str | None = None,
    fallback: str = "",
    auto_note: str | None = None,
    skeleton: bool = False,
    no_repo: bool = False,
    commit_error: str = "",
    pending_dropped: int = 0,
) -> str:
    content_mode = str(cfg.get("content", {}).get("mode") or "summary")
    show_content = not skeleton and bool(cfg.get("notify", {}).get("include_content", True))
    skills = len(analysis.files)
    lines: list[str] = []

    if skills:
        lines.append(i18n.t("review.title", lang, skills=skills))
    elif memory_items:
        lines.append(i18n.t("review.title_memory", lang))

    memory_lines: list[str] = []
    staged = 0
    if show_content:
        memory_lines, staged = _memory_lines(memory_items, lang)

    if content_mode == "diff" and skills and show_content:
        if llm_summary:
            lines.append(llm_summary.strip())
            lines.append("")
        elif fallback:
            lines.append(i18n.t("fallback.diff.note", lang, reason=fallback))
        lines.extend(_render_diff(cfg, analysis, lang))
        lines.extend(memory_lines)
        if staged:
            lines.append(i18n.t("staged.line", lang, n=staged))
    else:
        if show_content:
            limits = cfg.get("content", {}).get("digest", {}) or {}
            max_files = int(limits.get("max_files", _DEFAULT_DIGEST_FILES) or 0)
            max_headings = int(limits.get("max_headings", _DEFAULT_DIGEST_HEADINGS) or 0)
            shown = analysis.files if max_files <= 0 else analysis.files[:max_files]
            for item in shown:
                lines.append(_item_line(item, lang))
                headings = item.headings if max_headings <= 0 else item.headings[:max_headings]
                for heading in headings:
                    lines.append(i18n.t("heading", lang, text=heading))
            if max_files > 0 and skills > max_files:
                lines.append(i18n.t("truncated", lang, n=skills - max_files))
        if llm_summary:
            lines.append(llm_summary.strip())
        lines.extend(memory_lines)
        if staged:
            lines.append(i18n.t("staged.line", lang, n=staged))

    if pending:
        lines.append(i18n.t("pending.note", lang, n=pending))
    if pending_dropped:
        lines.append(i18n.t("pending.dropped", lang, n=pending_dropped))
    if commit_sha:
        lines.append(i18n.t("commit.line", lang, sha=commit_sha[:12]))
    elif no_repo:
        lines.append(i18n.t("git.no_repo", lang))
    if commit_error:
        lines.append(i18n.t("commit.failed", lang, error=commit_error[:160]))
    # In diff mode the mode label would contradict the summary above the diff:
    # “auto→digest” describes a rendering choice the reader cannot see.
    if auto_note and content_mode != "diff":
        lines.append(auto_note)
    if mode == "llm" and not llm_summary and fallback:
        lines.append(i18n.t("fallback.note", lang, reason=fallback))
    return "\n".join(lines)


def _render_diff(cfg: Mapping[str, Any], analysis: Analysis, lang: str) -> list[str]:
    limits = cfg.get("content", {}).get("diff", {}) or {}
    per_file = int(limits.get("max_lines_per_file", 40))
    total = int(limits.get("max_lines_total", 120))
    out: list[str] = []
    used = 0
    for item in analysis.files:
        if 0 < total <= used:
            out.append(i18n.t("truncated", lang, n=1))
            break
        lines = item.diff_lines if per_file <= 0 else item.diff_lines[:per_file]
        for line in lines:
            if 0 < total <= used:
                break
            out.append(line)
            used += 1
    return out


def render_curator(
    lang: str,
    *,
    run_number: int | str,
    duration: str,
    counts: Mapping[str, Any],
    transitions: Sequence[str] = (),
    consolidated: Sequence[str] = (),
    llm_summary: str | None = None,
    llm_error: str | None = None,
    commit_sha: str | None = None,
    no_repo: bool = False,
    window_unknown: bool = False,
    commit_error: str = "",
) -> str:
    lines = [i18n.t("curator.title", lang, run=run_number, duration=duration)]
    lines.append(
        i18n.t(
            "curator.counts",
            lang,
            checked=counts.get("checked", 0),
            stale=counts.get("marked_stale", 0),
            archived=counts.get("archived", 0),
            reactivated=counts.get("reactivated", 0),
        )
    )
    if transitions:
        lines.append(i18n.t("curator.transitions", lang, items=_joined(transitions, 6)))
    if consolidated:
        lines.append(i18n.t("curator.consolidated", lang, items=_joined(consolidated, 3)))
    if llm_error:
        lines.append(i18n.t("curator.llm_error", lang, error=str(llm_error)[:120]))
    elif llm_summary is not None and str(llm_summary).strip():
        lines.append(str(llm_summary).strip())
    elif not transitions and not consolidated and not counts.get("marked_stale"):
        lines.append(i18n.t("curator.no_changes", lang))
    if window_unknown:
        lines.append(i18n.t("curator.window_unknown", lang))
    if commit_sha:
        lines.append(i18n.t("commit.line", lang, sha=commit_sha[:12]))
    elif no_repo:
        lines.append(i18n.t("git.no_repo", lang))
    if commit_error:
        lines.append(i18n.t("commit.failed", lang, error=commit_error[:160]))
    return "\n".join(lines)


def _joined(items: Sequence[str], limit: int) -> str:
    """``a, b, c … (+N)`` so a truncated list never looks complete."""
    shown = list(items)[:limit]
    rest = len(items) - len(shown)
    return ", ".join(shown) + (f" … (+{rest})" if rest > 0 else "")
