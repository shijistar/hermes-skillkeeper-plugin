# PLUGIN.md — how skillkeeper works

Technical companion to [README.md](README.md). Read this before changing behaviour.

## Module map

```
__init__.py                  register(ctx) → skillkeeper.bootstrap.register, imported inside the function
skillkeeper/
  bootstrap.py               hook wiring, single-flight worker, the two pipelines
  config.py                  TOML load/merge/validate, commented template
  ledger.py                  .curator_ledger.jsonl → entries → path set (tombstones)
  commit.py                  private-index commit engine (blobs, CAS, flock)
  detect.py                  completion detection: review thread vs quiet gap
  report.py                  analysis, auto decision, digest/diff rendering
  notify.py                  session → chat resolution, Feishu send, redaction
  state.py                   atomic JSON: cursor, last report, curator snapshot, language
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

`actor=agent` entries are never committed and never reported. `.curator_ledger.jsonl` is committed
as a whole file, so it can carry concurrent foreground lines; the report does not show them.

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
after the review write never enters the review commit. `flock .git/skillkeeper.lock` serialises two
processes; `try_commit()` logs and returns `None` on any `GitError`/`OSError` (fail-open).

## Reports

- `content.mode = diff` pastes the raw diff, bounded by `[content.diff]`.
- `content.mode = summary` (default) renders one line per file (`+N/−M`), up to five added
  headings, and the memory / user-profile lines.
- `summary.mode = auto` picks `digest` only when **all three** thresholds hold (`max_files`,
  `max_added_lines`, `max_block_chars`); otherwise it asks the active model.
- `llm` uses `ctx.llm.complete` with the user's active model — no provider/model config — and a
  wall-clock cap (`summary.llm_timeout_seconds`, including the wait for an auxiliary slot). On
  timeout/error it falls back to digest (`llm_failure = "digest"`) or to the skeleton without
  content (`"skip"`), and the message states why.
- Staged memory proposals are counted as「pending approval」, never as written.
- The auto decision is always printed, e.g. `auto→digest (2 files, +24/-2)`, so the choice is
  reproducible from the message alone.

## Config reference

| Key | Default | Meaning |
| --- | --- | --- |
| `content.mode` | `summary` | `diff` or `summary` |
| `content.diff.max_lines_per_file` / `max_lines_total` | `40` / `120` | diff bounds |
| `summary.mode` | `auto` | `auto`, `digest`, `llm` |
| `summary.llm_timeout_seconds` | `8` | wall clock, including the aux-slot wait |
| `summary.llm_failure` | `digest` | `digest` falls back to the digest body; `skip` keeps only the skeleton |
| `summary.auto.max_files` / `max_added_lines` / `max_block_chars` | `2` / `40` / `1000` | **all three** must hold for digest |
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

`test_commit.py` (engine), `test_ledger.py`, `test_config.py`, `test_detect.py`, `test_report.py`,
`test_notify.py`, `test_bootstrap.py`, `test_curator.py`, `test_pending.py`, `test_commands.py`,
`test_load.py` and `test_load_isolated.py` (loader gate). Run `python -m pytest -q`.
