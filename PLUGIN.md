# PLUGIN.md — how skillkeeper works

Technical companion to [README.md](README.md). Read this before changing behaviour.

## Module map

```
__init__.py                  register(ctx) → skillkeeper.bootstrap.register, imported inside the function
skillkeeper/
  bootstrap.py               hook wiring, single-flight worker, config reload, language sampling
  pipelines.py               the two pipelines (review, curator) and the shared commit step
  config.py                  TOML load/merge/validate, commented template
  ledger.py                  .curator_ledger.jsonl → entries → path set (tombstones) + cursor maths
  commit.py                  private-index commit engine (blobs, CAS, flock, empty-tree guard)
  detect.py                  completion detection: review thread vs quiet gap
  report.py                  analysis, auto decision, digest/diff rendering
  notify.py                  session → chat resolution, Feishu send, redaction
  state.py                   atomic JSON with an in-process lock + a per-file flock
  language.py                per-session language memory (written by the worker, never by a hook)
  langdetect.py + data/      script-level zh/en detection tables
  commands.py                /skillkeeper diff|report|config
  i18n.py + locales/*.json   report copy
skills/skillkeeper/SKILL.md  read-only skill the agent can load
```

Hard rule: **relative imports only**. Hermes loads `__init__.py` with
`spec_from_file_location` and does not add the plugin directory to `sys.path`, so
`from skillkeeper.bootstrap import …` fails in production even though pytest accepts it.
`tests/load_probe.py` reproduces the loader under `python -I` to keep that honest.

## The two pipelines

| Pipeline | Trigger | Commit scope | Notification |
| --- | --- | --- | --- |
| review | `on_skill_lifecycle` (unbounded, inline on the review thread); `post_tool_call(memory)` only as evidence | ledger entries with `actor=curator`, `action!=archive`, `evidence.session_id` in {this session} ∪ pending sessions, after the cursor | the session's Feishu chat |
| curator | `post_curator_run` (unbounded, callback only enqueues) | all `actor=curator` entries at or after the run's `started_at`, plus `.curator_state` | `notify.force_chat`, else the most recent known Feishu session |

`actor=agent` entries are never committed and never reported. The ledger file itself is **never**
committed — it only supplies the bytes (`actor=agent` lines are filtered out before the path set is
built). Add `.curator_ledger.jsonl` to the skills repository's `.gitignore`.

### The cursor: what a run settles

`state.json` holds one global watermark (`last_entry_id`) and the ids settled ahead of it
(`settled_ids`, bounded to 500). A run:

1. takes the cursor domain — every `actor=curator` entry, archive included;
2. keeps the entries **after the watermark that nobody has settled yet**;
3. filters its own view (review: this session ∪ `pending_sessions`, no `archive`; curator: at or
   after `started_at`);
4. commits, reports, then marks **exactly those ids** settled;
5. advances the watermark only over a *contiguous* run of settled entries, so an entry belonging to
   a session that has not finished keeps the watermark in place instead of being skipped.

### Review sequence

1. Hook fires → `is_background_review()` false → return (foreground edit, out of scope).
2. Thread name is not `bg-review` → this is the curator's consolidation fork → return; the curator
   pipeline reports it.
3. Record the session + the calling thread object, start the single-flight worker.
4. Worker polls every 200 ms. Completion is `not thread.is_alive()` (thread mode) or a quiet gap of
   `completion.idle_seconds` (idle mode, used for memory-only reviews where the hook runs on a
   throwaway worker).
5. On finish: read the ledger slice, compute the path set, commit the blob bytes, render and send
   the report, move the cursor.
6. Past `MAX_WAIT_SECONDS` (15 min) the run is deferred to `pending_sessions` — no message, no
   commit; the next run of either pipeline sweeps it and the report says how many entries were
   carried over.

### Ledger sweep (safety net)

Hooks are the fast path, not the only one. `post_tool_call` is a *bounded* hook: Hermes runs it
on a throwaway worker thread, so a review that edits a skill with `write_file`/`patch` carries no
review thread to watch, and some review writes raise no lifecycle event at all.

A daemon thread re-reads the ledger every `completion.sweep_seconds` (30 s) and finishes any
session whose `actor=curator` entries are older than `completion.sweep_grace_seconds` (90 s) and
still unsettled, within `completion.sweep_max_age_seconds` (1 h) so a fresh state file cannot set
it walking the whole ledger. Foreground edits (`actor=agent`) are never swept, and entries the curator pass
owns (no session id) stay with the curator pipeline. Both knobs live in `config.toml`.

The settled-id set is bounded at 2000 ids. If more than that is unsettled at once (many deferred
sessions plus a large window), the oldest settled ids fall out of the set and their entries are
delivered again; the empty-tree guard keeps that from becoming an empty commit, but the report can
list them twice. A ledger that gets rotated under the plugin keeps the watermark where it is: the
cursor is never guessed forward.

A fresh state file next to an old ledger (the plugin installed later, or `plugin-data` deleted) sees
every historical entry as unsettled: the watermark stays at `none`, each run re-scans the whole
ledger, and `settled_ids` grows until the 2000 cap. Commits are correct — only entries a run actually
carries are committed — but the state file is larger than it needs to be.

Baselining by hand is the only way to skip that history: stop the reviews first (or wait for an idle
moment), then write `cursor_semantic = "v2"` and a `last_entry_id` **only after confirming that
every entry up to it is already committed**. That watermark is taken as settled without checking the
ledger, so naming the newest id while a review is still in flight marks its entries handled: they are
never committed and never reported. `pending_sessions` and any entry after the watermark stay
unsettled, which is what you want; an entry before it is skipped for good.

A failed commit settles nothing (the entries stay unsettled and the session joins
`pending_sessions`), and a commit whose tree equals HEAD settles without creating an empty commit.
Both pipelines share this bookkeeping, which is what stops the same ledger entry from being
committed twice.

## Commit engine

`commit.py` never touches the real index until the commit exists:

```
read-tree HEAD (GIT_INDEX_FILE=.git/skillkeeper-index)
  → hash-object -w each blob / -force-remove tombstones
  → write-tree → ls-tree assertion per path
  → commit-tree → update-ref refs/heads/<branch> <new> <old>   (CAS)
  → git reset -q HEAD -- <paths>                                (re-sync the real index)
```

Content comes from the ledger blob whenever the on-disk sha differs, so a foreground edit that lands
after the review write never enters the review commit. A tree identical to `HEAD` is **not**
committed: `commit_changes` returns `CommitResult(sha=None, empty=True)` so the caller can settle the
entries without adding noise. `flock .git/skillkeeper.lock` serialises two processes and every git
call has a 30 s timeout; `try_commit()` returns `CommitResult(error=…)` on any `GitError`/`OSError`
(fail-open). When the post-commit index re-sync fails, the paths are retried by the worker every 30 s.

## Reports

- `content.mode` picks the body and nothing else: `diff` pastes the raw diff (bounded by
  `[content.diff]`), `digest` renders one line per file (`+N/−M`) plus its headings.
- `summary.enabled` (default on) asks the model to reorganise that body into prose. It is one
  switch, not a mode: the body is still shown underneath, so the two settings cannot contradict
  each other and a failed call costs only the note.
- The model sees the actual hunks (bounded to 6000 characters), not just file names, so it can
  reorganise without inventing content; it answers in the session's language, which is how an
  English `SKILL.md` still gets a Chinese summary.
- The call goes through `ctx.llm.complete` with the user's active model — no provider/model
  config — capped by `summary.llm_timeout_seconds` (including the wait for an auxiliary slot).
  On timeout/error the body is shown as-is with a line saying why.
- Staged memory proposals are counted as「pending approval」, never as written.
- The auto decision is always printed, e.g. `auto→digest (2 files, +24/-2)`, so the choice is
  reproducible from the message alone.

## Config reference

| Key | Default | Meaning |
| --- | --- | --- |
| `content.mode` | `diff` | `diff` or `digest` |
| `content.diff.max_lines_per_file` / `max_lines_total` | `40` / `120` | diff bounds |
| `summary.enabled` | `true` | reorganise the body into prose with the model |
| `summary.llm_timeout_seconds` | `8` | wall clock, including the aux-slot wait |
| `notify.review` | `true` | send the review report |
| `notify.curator` | `true` | send the curator report |
| `notify.force_chat` | empty | curator target; empty = most recent known Feishu session |
| `notify.include_content` | `true` | show skill/memory text (turn off for shared groups) |
| `notify.language` | `auto` | `auto`, `en`, `zh-CN`, `zh-TW`, `zh-HK` |
| `git.mode` | `auto` | commits: `auto` when the skills directory is a git repository, else reports only; `on` always tries; `off` never |
| `completion.mode` | `auto` | `auto` = thread when available, else quiet gap; `idle` = always quiet gap; `thread` = thread only (memory-only runs then wait for the 15-minute cap) |
| `completion.idle_seconds` | `20` | quiet gap for the idle path |

`/skillkeeper config` prints the effective values, not the file.

## Host contract

- Hooks available: `on_skill_lifecycle` (unbounded, inline), `post_tool_call` (bounded,
  `hermes-hook-*` worker), `post_curator_run` (unbounded, inline).
- `is_background_review()` is true for both a per-turn review and the curator's LLM consolidation
  fork; the thread name is what separates them.
- `plugins_dispatch` runs both kinds under `contextvars.copy_context()`, so the provenance flags are
  readable in either case.
- `ctx.llm.complete(messages, timeout=…, purpose=…)` returns an object with `.text`.
- The plugin state lives in `<ctx.state.data_dir>/state.json` when available, otherwise
  `<HERMES_HOME>/plugin-data/skillkeeper/state.json`.

### Upstream seams and Plan A

Two details are not public API: `tools.skill_provenance.is_background_review` and the
`bg-review` thread name. [docs/upstream-hooks.md](docs/upstream-hooks.md) describes the
upstream hook (Plan A) that would replace both, what it would delete, and the migration
checklist. After every Hermes upgrade run:

```bash
python scripts/upstream_seams.py --hermes ~/.hermes/hermes-agent
```

## Tests

`test_commit.py` (engine), `test_ledger.py`, `test_cursor.py` (settlement/watermark semantics),
`test_state.py` (concurrent writers), `test_config.py`, `test_detect.py`, `test_report.py`,
`test_notify.py`, `test_bootstrap.py`, `test_curator.py`, `test_pending.py`, `test_commands.py`,
`test_language.py`, `test_langdetect.py`, `test_locales.py`, `test_hooks.py`,
`test_review_fixes.py` (A9/A14/A15/S9 regressions), `test_load.py` and `test_load_isolated.py`
(loader gate). Run `python -m pytest -q`.
