# AGENTS.md

Working guide for humans and AI agents contributing to **hermes-skillkeeper-plugin** — a Hermes
plugin that commits the skills-library changes written by the background review and by the curator,
and reports what changed to the active Feishu conversation.

## Modules

| Path | What it is | Key files |
| --- | --- | --- |
| repo root | Hermes plugin package: manifest, thin entry point | `plugin.yaml`, `__init__.py` |
| `skillkeeper/` | Implementation modules, bottom-up (no import cycles) | `config.py`, `ledger.py`, `commit.py`, `detect.py`, `pipelines.py`, `report.py`, `notify.py`, `state.py`, `language.py`, `langdetect.py`, `bootstrap.py`, `commands.py`, `upstream.py`, `i18n.py` |
| `skillkeeper/locales/` | Report copy (`en`, `zh-CN`, `zh-TW`, `zh-HK`) | `*.json` |
| `skills/skillkeeper/` | Read-only skill registered with the plugin | `SKILL.md` |
| `docs/` | Design notes that outlive the code | `upstream-hooks.md`, `side-effects.md` |
| `scripts/` | Operator tools, not imported by the plugin | `upstream_seams.py` |
| `tests/` | pytest suites plus the isolated loader probe | `test_*.py`, `load_probe.py`, `support.py` |

The repository root **is** the plugin package (`plugin.yaml` + `__init__.py` live there). Hermes
loads `__init__.py` through `spec_from_file_location` and never adds the plugin directory to
`sys.path`, so every import stays relative and every subpackage import happens inside `register()`.

## Directory layout

```
hermes-skillkeeper-plugin/
├── AGENTS.md                     # this file
├── CHANGELOG.md                  # dated entries (## YYYY-MM-DD)
├── README.md                     # user-facing overview and install path
├── PLUGIN.md                     # pipelines, config reference, host contract
├── after-install.md              # follow-up steps rendered by `hermes plugins install`
├── __init__.py                   # thin entry point: delegates to skillkeeper.bootstrap.register
├── plugin.yaml                   # name, version, provides_hooks
├── config.example.toml           # template; every option carries a comment
├── config.toml                   # local, gitignored; written once by post-install.sh
├── post-install.sh               # idempotent: config + enable
├── requirements-dev.txt          # pytest only
├── docs/upstream-hooks.md        # Plan A: the upstream hook that would replace the private seams
├── scripts/upstream_seams.py     # manual post-upgrade probe (the plugin also self-checks)
├── skillkeeper/
│   ├── bootstrap.py              # hook wiring, single-flight worker, config reload, language sampling
│   ├── pipelines.py              # the two pipelines and the shared commit/settle step
│   ├── commands.py               # /skillkeeper diff|report|config
│   ├── commit.py                 # private-index commit engine (blobs, CAS, flock)
│   ├── config.py                 # defaults, TOML merge, validation, commented template
│   ├── detect.py                 # completion detection (review thread vs quiet gap)
│   ├── i18n.py                   # locale loading and fallback chain
│   ├── ledger.py                 # ledger reading, entry slices, path set, tombstones
│   ├── notify.py                 # session → chat resolution, Feishu delivery
│   ├── report.py                 # digest / diff / llm rendering, auto decision
│   ├── state.py                  # atomic JSON state: in-process RLock + per-file flock
│   ├── language.py               # per-session language memory (worker-written)
│   ├── langdetect.py             # script-level zh/en detection
│   ├── data/zh_variants.json     # detection tables (Unihan-derived)
│   ├── upstream.py               # public-seam probe (read-only, no Hermes imports)
│   └── locales/                  # report copy, one file per language
├── skills/skillkeeper/SKILL.md   # read-only skill for the agent
└── tests/                        # pytest + the subprocess loader probe
```

## Build & test

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
python -m pytest -q                 # all suites, including the isolated loader probe
hermes plugins validate .           # manifest + isolated register() + security scan
python scripts/upstream_seams.py --hermes ~/.hermes/hermes-agent   # optional, same scan the plugin runs
```

`tests/test_load_isolated.py` runs `tests/load_probe.py` in `python -I`, which drops cwd and
`PYTHONPATH` the way the Hermes loader does. An in-process test cannot catch an accidental absolute
import, because `conftest.py` has already put the repo root on `sys.path`. To prove the gate bites,
copy the tree to a scratch directory, rewrite the relative import in `__init__.py` to an absolute
one, and run the probe — it must exit non-zero.

## Local development install (symlink)

Development and a published install are **mutually exclusive per plugin key**. Point the profile's
plugin slot at this repo:

```bash
git clone git@github.com:shijistar/hermes-skillkeeper-plugin.git
ln -s "$PWD/hermes-skillkeeper-plugin" ~/.hermes/profiles/<profile>/plugins/skillkeeper
~/.hermes/profiles/<profile>/plugins/skillkeeper/post-install.sh --profile <profile>
hermes -p <profile> plugins enable skillkeeper
```

- `hermes plugins install` refuses a symlinked slot; `plugins update`/`remove` refuse one too. To
  switch to a released copy, `rm` the link first (and the reverse for going back to a link).
- `plugins enable` reloads hooks in a running gateway; the hooks need no restart.
- Editing a loaded plugin keeps working only after
  `find . -name __pycache__ -prune -exec rm -rf {} +`, then
  `hermes -p <profile> plugins disable skillkeeper && hermes -p <profile> plugins enable skillkeeper`.
- Proof the body is live: `hermes -p <profile> plugins info skillkeeper` shows `Status: enabled`,
  and `grep -n 'skillkeeper:' ~/.hermes/profiles/<profile>/logs/gateway.log` shows the
  `registered (provenance seam ok)` line from `bootstrap.register()`.

## Invariants

1. **Relative imports only.** Any absolute import passes pytest and fails in production.
2. **Hook callbacks stay cheap.** `on_skill_lifecycle`, `pre_llm_call` and `post_curator_run` are
   unbounded and run inline on the caller's thread — record and enqueue, never do I/O there.
   `remember_session` and `sample_language` only touch memory; the worker flushes them.
   `post_tool_call` is bounded and runs on a throwaway `hermes-hook-*` worker, which is why the
   review thread is captured from `on_skill_lifecycle` instead.
3. **Fail open.** A ledger, blob, config or git failure logs a warning and returns; it never raises
   into Hermes and never blocks the turn.
4. **Bytes come from the ledger, not the worktree.** `commit.py` builds a private index and takes
   each file's content from the ledger blob when the on-disk hash differs. Never replace this with
   `git add` — `git add` stages whatever the file holds now, so a concurrent foreground edit leaks
   into the commit.
5. **One run = one commit, and nothing is committed twice.** Every review or curator run produces
   at most one commit, referenced by the report's sha. Which ledger entries are handled is decided
   by one shared watermark plus a bounded settled-id set (`ledger.settle` / `advance_cursor`): a run
   settles only what it actually handled, the watermark stops at the first unsettled entry, and a
   failed commit settles nothing. Never write `last_entry_id` from a run's own last id — that is the
   cross-session replay bug. Equally: a run clears only the debt it handled (the pending sessions and
   retry ids inside its own slice) — a concurrent process may have deferred more after this run read
   the state, and wiping that silently orphans the commit.
6. **Foreground edits are out of scope.** `actor=agent` ledger entries are neither committed nor
   reported; they stay in the working tree for the agent to commit itself.
7. **No upstream changes.** The plugin only uses public hooks and `ctx`. `tools.skill_provenance` and
   the `bg-review` thread name are the only private seams; both are documented in
   [docs/upstream-hooks.md](docs/upstream-hooks.md) with the upstream hook (Plan A) that would
   replace them. `completion.mode = "idle"` remains the fallback when the review thread is renamed.
8. **Every internal fact is a contract.** See [Compatibility contracts](#compatibility-contracts).
   `upstream.py` probes them once per install identity from `post_llm_call` (end of turn, daemon
   thread), writes a report, and the next session's prompt carries a pointer while anything is
   broken. Keep probes read-only and targeted; never re-introduce a whole-tree scan into a turn.
9. **English only.** Code comments, docstrings, README/PLUGIN/AGENTS/CHANGELOG, `after-install.md`,
   `docs/` and every comment in `config.example.toml` are English. The gate:

   ```bash
   git grep -nP '[\x{4e00}-\x{9fff}]' -- README.md PLUGIN.md AGENTS.md CHANGELOG.md \
     after-install.md docs config.example.toml 'skillkeeper/*.py' 'scripts/*.py'
   ```

   must return nothing. Chinese stays in `skillkeeper/locales/*.json`, in the skill's trigger
   examples, and in test fixtures that exercise the Chinese copy.

## Compatibility contracts

Hermes internals are a dependency surface, not a stable API. Anything this plugin reads from the
install — a module path, a function name, a thread name, an error string, a config key, a hook
name — can move in an upgrade and degrade a feature silently. So every such reliance is recorded
once, in `skillkeeper/upstream.py`:

```python
Contract(
    "aux.refusal_text",                       # <area>.<thing>
    "message",                                # api | message | behavior | config | feature
    "what we rely on, and what breaks without it",
    "agent/plugin_llm.py",                    # one known file, one read
    r"cannot route through auxiliary task",   # must still match
    "what to change: file, symbol, and the test that proves it",
)
```

Rules:

1. **Same commit.** Code that references a Hermes internal, or that waits for an upstream feature,
   adds its contract in the same commit. A reliance without a contract is an unreported breakage.
2. **`fix` is an instruction, not a symptom.** It names the file, the symbol and the test to run —
   it is what the operator (or the next session's model) acts on.
3. **Probes are cheap and read-only.** One known file, one regex, well under 10 ms. A
   whole-tree scan is not allowed here: the audit runs on a turn's path.
4. **Feature wishes go to `OPPORTUNITIES`.** Presence means "upstream shipped it, migrate";
   absence is normal. Contracts are the opposite: absence is the alarm.
5. **Both directions are tested.** Every contract needs a sample that matches (healthy tree) and a
   case that misses (`no match in …` / `missing file: …`) in `tests/test_compat_audit.py`.
6. **Delete on adoption.** When a dependency goes away, delete its contract and say so in
   `CHANGELOG.md`.

The loop: `post_llm_call` → `_run_compat_check` → report at
`plugin-data/<plugin>/compat/<identity>.md` (newest 10 kept) + one message per install identity →
`/skillkeeper config` shows the last result → the next session's system prompt carries a pointer
while `compat_check.broken` is non-empty. A notice that could not be sent is retried by the next
process without probing again. `python scripts/upstream_seams.py --hermes <tree>` runs the same
probes by hand (exit 1 on a break or an open seam). Two processes in one profile can each notify
once for the same identity — the check reads state before it writes; one gateway per profile is
the normal setup, and a duplicate message is the only cost.

## Commit and release flow

- Branch from `master`, conventional English commit subjects, push the branch, and wait for review
  before opening a PR.
- Bump `plugin.yaml`'s `version` and add a `## YYYY-MM-DD` section to `CHANGELOG.md` in the same
  commit as the behaviour change.
- Tags are cut on `master` after merge: `plugin@<version>`.
- Every change that touches `register()`'s control flow must re-run `hermes plugins validate .`,
  because `provides_hooks` must be wired on every branch or the plugin fails validation.

## Test map

| File | Covers |
| --- | --- |
| `test_commit.py` | fast path, blob surgery, delete/rename, CAS retry, concurrency, detached HEAD, missing blob |
| `test_ledger.py` | entry slicing, path union, last-writer-wins, tombstones, out-of-tree paths |
| `test_config.py` | defaults, deep merge, invalid values, commented template, `git.mode` |
| `test_detect.py` | thread vs idle completion, no early finish, event accumulation |
| `test_report.py` | line counts, headings, action classification, auto thresholds, staged memory |
| `test_notify.py` | chat resolution, retries, redaction |
| `test_bootstrap.py` | session scoping, foreground exclusion, no-op second finish, memory-only run |
| `test_curator.py` | run-window filtering, `.curator_state`, transitions, notify/git switches |
| `test_pending.py` | 15-minute cap → pending, carry-over commit, completion modes, git modes, llm fallback |
| `test_commands.py` | `/skillkeeper diff|report|config`, entry reconstruction, error wrapping |
| `test_upstream.py` | install root, identity (stamp/git/mtime), version |
| `test_compat_audit.py` | contract probes, missing vs reworded, report, one message per install, prompt section |
| `test_upstream_seams.py` | the CLI: clean tree exits 0, a new hook exits 1, bad path exits 2 |
| `test_cursor.py` | settlement, watermark, cross-session replay, double-pipeline dedupe |
| `test_state.py` | concurrent `mutate`, two store instances, corrupt file |
| `test_language.py` | per-session memory, debounce, TTL, flush |
| `test_langdetect.py` | en / zh-TW / zh-HK / no-evidence |
| `test_locales.py` | key + placeholder parity across the four languages |
| `test_hooks.py` | config reload, idle fallback, language sampling |
| `test_review_fixes.py` | empty tree, read-only `.git` recovery, archive window, llm timeout, unreadable blob |
| `test_load.py` / `test_load_isolated.py` | registration and the real loader path |
