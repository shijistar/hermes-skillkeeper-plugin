# AGENTS.md

Working guide for humans and AI agents contributing to **hermes-skillkeeper-plugin** — a Hermes
plugin that commits the skills-library changes written by the background review and by the curator,
and reports what changed to the active Feishu conversation.

## Modules

| Path | What it is | Key files |
| --- | --- | --- |
| repo root | Hermes plugin package: manifest, thin entry point | `plugin.yaml`, `__init__.py` |
| `skillkeeper/` | Implementation modules, bottom-up (no import cycles) | `config.py`, `ledger.py`, `commit.py`, `detect.py`, `report.py`, `notify.py`, `state.py`, `bootstrap.py`, `commands.py`, `i18n.py` |
| `skillkeeper/locales/` | Report copy (`en`, `zh-CN`, `zh-TW`, `zh-HK`) | `*.json` |
| `skills/skillkeeper/` | Read-only skill registered with the plugin | `SKILL.md` |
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
├── skillkeeper/
│   ├── bootstrap.py              # hook wiring, single-flight worker, review/curator pipelines
│   ├── commands.py               # /skillkeeper diff|report|config
│   ├── commit.py                 # private-index commit engine (blobs, CAS, flock)
│   ├── config.py                 # defaults, TOML merge, validation, commented template
│   ├── detect.py                 # completion detection (review thread vs quiet gap)
│   ├── i18n.py                   # locale loading and fallback chain
│   ├── ledger.py                 # ledger reading, entry slices, path set, tombstones
│   ├── notify.py                 # session → chat resolution, Feishu delivery
│   ├── report.py                 # digest / diff / llm rendering, auto decision
│   ├── state.py                  # atomic JSON state (cursor, last report, snapshots)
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
2. **Hook callbacks stay cheap.** `on_skill_lifecycle` and `post_curator_run` are unbounded and run
   inline on the caller's thread — record and enqueue, never do I/O there. `post_tool_call` is
   bounded and runs on a throwaway `hermes-hook-*` worker, which is why the review thread is
   captured from `on_skill_lifecycle` instead.
3. **Fail open.** A ledger, blob, config or git failure logs a warning and returns; it never raises
   into Hermes and never blocks the turn.
4. **Bytes come from the ledger, not the worktree.** `commit.py` builds a private index and takes
   each file's content from the ledger blob when the on-disk hash differs. Never replace this with
   `git add` — `git add` stages whatever the file holds now, so a concurrent foreground edit leaks
   into the commit.
5. **One run = one commit.** Every review or curator run produces at most one commit, referenced by
   the report's sha.
6. **Foreground edits are out of scope.** `actor=agent` ledger entries are neither committed nor
   reported; they stay in the working tree for the agent to commit itself.
7. **No upstream changes.** The plugin only uses public hooks and `ctx`; `tools.skill_provenance` is
   the single private seam (no public replacement exists) and it is probed once at registration so a
   move shows up as a logged warning. `completion.mode = "idle"` is the fallback when the review
   thread is renamed.
8. **English only.** Code comments, docstrings, README/PLUGIN/AGENTS/CHANGELOG, `after-install.md`
   and every comment in `config.example.toml` are English. The gate:

   ```bash
   git grep -nP '[\x{4e00}-\x{9fff}]' -- README.md PLUGIN.md AGENTS.md CHANGELOG.md \
     after-install.md config.example.toml 'skillkeeper/*.py'
   ```

   must return nothing. Chinese stays in `skillkeeper/locales/*.json`, in the skill's trigger
   examples, and in test fixtures that exercise the Chinese copy.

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
| `test_config.py` | defaults, deep merge, invalid values, commented template |
| `test_detect.py` | thread vs idle completion, no early finish, event accumulation |
| `test_report.py` | line counts, headings, action classification, auto thresholds, staged memory |
| `test_notify.py` | chat resolution, retries, redaction |
| `test_bootstrap.py` | session scoping, foreground exclusion, no-op second finish, memory-only run |
| `test_curator.py` | run-window filtering, `.curator_state`, transitions, notify/git switches |
| `test_pending.py` | 15-minute cap → pending, carry-over commit, completion modes, llm fallback |
| `test_commands.py` | `/skillkeeper diff|report|config`, entry reconstruction, error wrapping |
| `test_load.py` / `test_load_isolated.py` | registration and the real loader path |
