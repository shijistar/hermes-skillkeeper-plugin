"""Turn ledger entries into a human-readable change report.

Counts and headings come from the ledger blobs (the content as the review wrote
it), never from the worktree, so a later agent edit cannot skew the report.
"""
from __future__ import annotations

import difflib
import logging
import re
import subprocess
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
    # Kept so ``content.diff.style = "word"`` can recompute the hunks inline; the unified
    # lines above stay the source for the model prompt and the fallback rendering.
    before_text: str = ""
    after_text: str = ""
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
                state = states.setdefault(rel, {"before": None, "after": None, "action": action})
                # The window may hold several edits of one path: keep the first "before"
                # so the diff spans the whole change, not just its last step.
                if state["before"] is None:
                    state["before"] = str(item.get("sha256") or "")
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
        item.before_text, item.after_text = before or "", after or ""
        analysis.files.append(item)
    return analysis


def _git(repo_root: Path, *args: str) -> str:
    """``git`` stdout for one command; a failure is a message for the caller, not a crash."""
    proc = subprocess.run(
        ["git", "-C", str(repo_root), *args], capture_output=True, text=True, timeout=30
    )
    if proc.returncode != 0:
        raise ValueError(proc.stderr.strip()[:200] or f"git {args[0]} failed")
    return proc.stdout


def _git_file(repo_root: Path, spec: str) -> str | None:
    """One blob as text, or None when it is missing or binary.

    Binary content would decode into noise the model then "summarises"; a file the report shows
    as unreadable is the honest answer, and it is what ``analyse`` does for a missing blob.
    """
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "show", spec], capture_output=True, timeout=30
    )
    if proc.returncode or b"\x00" in proc.stdout:
        return None
    return proc.stdout.decode("utf-8", "replace")


def from_git(repo_root: Path, sha: str) -> Analysis:
    """One commit as a report-shaped ``Analysis``, for a manual summary.

    A ledger entry carries no commit id, so a re-run cannot replay the window a report used; the
    commit is the only source. Paths come from ``show --name-status`` (a rename is read as a
    delete plus a create: two paths explain themselves better than a move), contents from
    ``<sha>^:path`` and ``<sha>:path``, and the metrics go through ``_diff_metrics`` so a manual
    run sees the same prompt shape as an automatic one.
    """
    repo_root = Path(repo_root)
    root = len(_git(repo_root, "rev-list", "--parents", "-n", "1", sha).split()) == 1
    analysis = Analysis()
    for line in _git(repo_root, "show", "--name-status", "--no-renames", "--format=", sha).splitlines():
        code, _, rel = line.partition("\t")
        if not rel or code[:1] not in {"A", "C", "D", "M", "T"}:
            continue
        action = {"A": "create", "D": "delete"}.get(code[:1], "patch")
        before = "" if root or action == "create" else _git_file(repo_root, f"{sha}^:{rel}")
        after = "" if action == "delete" else _git_file(repo_root, f"{sha}:{rel}")
        item = FileDiff(rel=rel, action=action, skill=_owning_skill(rel, repo_root))
        if before is None or after is None:
            item.unreadable = True
            analysis.files.append(item)
            continue
        diff, added, removed, headings, block = _diff_metrics(before, after, rel)
        item.added, item.removed = added, removed
        item.headings = headings
        item.max_block_chars = block
        item.diff_lines = diff
        item.before_text, item.after_text = before, after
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


def summary_enabled(cfg: Mapping[str, Any]) -> bool:
    """One switch for "let the model reorganise this into prose"."""
    return bool(cfg.get("summary", {}).get("enabled", True))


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
    llm_summary: str | None = None,
    fallback: str = "",
    llm_warning: str | None = None,
    no_repo: bool = False,
    commit_error: str = "",
    pending_dropped: int = 0,
) -> str:
    content_mode = str(cfg.get("content", {}).get("mode") or "digest")
    show_content = bool(cfg.get("notify", {}).get("include_content", True))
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

    if skills and show_content:
        if llm_summary:
            # Ahead of the body: the reader decides from this whether to read the diff.
            lines.append(llm_summary.strip())
            lines.append("")
        elif fallback:
            key = "fallback.diff.note" if content_mode == "diff" else "fallback.digest.note"
            lines.append(i18n.t(key, lang, reason=fallback))
        if llm_warning:
            # Why the summary did not use its slot — actionable, so it goes in the report and
            # not only in the log.
            lines.append(llm_warning.strip())
            lines.append("")
        if content_mode == "diff":
            lines.extend(_render_diff(cfg, analysis, lang))
        else:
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

    lines.extend(memory_lines)
    if staged:
        lines.append(i18n.t("staged.line", lang, n=staged))
    if pending:
        lines.append(i18n.t("pending.note", lang, n=pending))
    if pending_dropped:
        lines.append(i18n.t("pending.dropped", lang, n=pending_dropped))
    if commit_sha:
        lines.append(i18n.t("commit.line", lang, sha=commit_sha[:12]))
        # A failed summary is recoverable: name the command that runs it again for this commit,
        # right where the reader already is. Skipped when content is hidden (nothing to recover).
        if fallback and show_content:
            lines.append(i18n.t("summary.hint", lang, sha=commit_sha[:12]))
        # Digest lists files only; name the command that shows the change itself. Skipped
        # for diff mode (the change is already there) and when content is hidden.
        if content_mode != "diff" and show_content:
            lines.append(i18n.t("digest.hint", lang, sha=commit_sha[:12]))
    elif no_repo:
        lines.append(i18n.t("git.no_repo", lang))
    if commit_error:
        lines.append(i18n.t("commit.failed", lang, error=commit_error[:160]))
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# word style: mark the words that changed, not the whole line
# --------------------------------------------------------------------------- #
# A unified diff copies a changed line twice. Most curator edits replace a few words inside
# one line, where an inline mark reads faster and halves the message.
_MERGE_CHARS = 3  # an equal island shorter than this is folded into the change it splits


def _inline(old: str, new: str) -> str | None:
    """``old`` rewritten in place with ``[-…-]``/``{+…+}``; ``None`` for anything else.

    Only a single contiguous replacement is shown inline: that is the shape of a phrase
    being rewritten, and it stays readable. Scattered edits (a paragraph rewritten around
    a few shared words) keep the two-line form, where nothing has to be aligned by eye.
    Equal islands shorter than ``_MERGE_CHARS`` are folded into the change they split.
    """
    ops = difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes()
    if all(op[0] == "equal" for op in ops):
        return None
    regions: list[tuple[int, int, int, int]] = []
    index = 0
    while index < len(ops):
        tag, i1, i2, j1, j2 = ops[index]
        if tag == "equal":
            index += 1
            continue
        old_end, new_end = i2, j2
        index += 1
        while index < len(ops):
            follows = ops[index]
            if follows[0] == "equal":
                # Trailing punctuation belongs outside the marks; a long kept run ends it.
                if index == len(ops) - 1 or len(old[follows[1]:follows[2]]) >= _MERGE_CHARS:
                    break
            old_end, new_end = follows[2], follows[4]
            index += 1
        regions.append((i1, old_end, j1, new_end))
    if len(regions) != 1:
        return None
    i1, old_end, j1, new_end = regions[0]
    left, right = old[i1:old_end], new[j1:new_end]
    kept = (old[:i1] + old[old_end:]).strip()
    if not kept or len(kept) < 0.10 * max(len(old), len(new)) or not (left or right):
        return None
    if not any(char.isalpha() for char in left + right):
        # ``1.38.10`` → ``1.39.0`` has nothing word-like to mark; two lines read better.
        return None
    marked = f"[-{left}-]" if left else ""
    marked += f"{{+{right}+}}" if right else ""
    return f"{old[:i1]}{marked}{old[old_end:]}"


def _word_hunks(before: str, after: str, rel: str, context: int = 1) -> list[str]:
    """A unified diff whose one-line replacements are collapsed into inline marks.

    Line counts in ``@@`` stay the source/target counts of the whole hunk; the body may
    have fewer lines because a replaced pair is one line, which is the point. A block with
    several lines on either side is positional guesswork, so it keeps the two-line form.
    """
    old_lines, new_lines = before.splitlines(), after.splitlines()
    out = [f"--- a/{rel}", f"+++ b/{rel}"]
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    for group in matcher.get_grouped_opcodes(context):
        old_start, new_start = group[0][1], group[0][3]
        old_count, new_count = group[-1][2] - old_start, group[-1][4] - new_start
        out.append(
            f"@@ -{old_start + 1 if old_count else old_start},{old_count} "
            f"+{new_start + 1 if new_count else new_start},{new_count} @@"
        )
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                out.extend(f" {line}" for line in old_lines[i1:i2])
            elif tag == "delete":
                out.extend(f"-{line}" for line in old_lines[i1:i2])
            elif tag == "insert":
                out.extend(f"+{line}" for line in new_lines[j1:j2])
            else:
                olds, news = old_lines[i1:i2], new_lines[j1:j2]
                if len(olds) != len(news):
                    # Unequal blocks: positional pairing would be a guess.
                    out.extend(f"-{line}" for line in olds)
                    out.extend(f"+{line}" for line in news)
                    continue
                for old, new in zip(olds, news):
                    inline = _inline(old, new)
                    if inline is None:
                        out.append(f"-{old}")
                        out.append(f"+{new}")
                    else:
                        out.append(f" {inline}")
    return out


def _render_diff(cfg: Mapping[str, Any], analysis: Analysis, lang: str) -> list[str]:
    limits = cfg.get("content", {}).get("diff", {}) or {}
    style = str(limits.get("style") or "unified")
    per_file = int(limits.get("max_lines_per_file", 40))
    total = int(limits.get("max_lines_total", 120))
    out: list[str] = []
    used = 0
    for item in analysis.files:
        if 0 < total <= used:
            out.append(i18n.t("truncated", lang, n=1))
            break
        body = item.diff_lines
        if style == "word" and not item.unreadable:
            body = _word_hunks(item.before_text, item.after_text, item.rel)
        lines = body if per_file <= 0 else body[:per_file]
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
