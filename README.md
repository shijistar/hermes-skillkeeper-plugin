# hermes-skillkeeper-plugin

Precise, ledger-driven auto-commit for the Hermes skills library, plus a change report after
every **background review** and **curator run**.

Hermes writes to `~/.hermes/profiles/<profile>/skills` from several places. This plugin commits
the two that happen on their own — the post-turn background review and the weekly curator — and
tells the active Feishu conversation what changed. It does **not** touch the foreground agent's
own edits: those are left in the working tree on purpose.

## What it does

| Source | Committed | Notified |
|---|---|---|
| Background review (`bg-review`) | ✅ `chore(skills): background review …` | ✅ to the session chat |
| Curator (archive / prune / consolidation) | ✅ `chore(curator): N stale, …` | ✅ to `notify.force_chat` or the most recent Feishu chat |

When the skills directory is not a git repository (and `git.mode = "auto"`, the default), the
reports still go out and carry a `not a git repository` line instead of a commit id.

The commit contains the content **as the review wrote it** (taken from the ledger's
content-addressed blobs), so an edit the agent makes afterwards never leaks into it.

## Install

```bash
hermes plugins install shijistar/hermes-skillkeeper-plugin
~/.hermes/profiles/<profile>/plugins/skillkeeper/post-install.sh --profile <profile>
```

`post-install.sh` writes `config.toml` once (never overwrites it) and enables the plugin; the
running gateway reloads the hooks, so no restart is needed. See [after-install.md](after-install.md)
for the exact verification commands. To switch to a local checkout later, see the symlink recipe in
[AGENTS.md](AGENTS.md) — install and symlink are mutually exclusive per profile.

## Configure

`post-install.sh` writes `config.toml` from `config.example.toml` once and never overwrites it.
The keys that matter:

| Key | Default | Meaning |
|---|---|---|
| `content.mode` | `summary` | `diff` pastes the raw diff; `summary` renders a digest |
| `summary.mode` | `auto` | `auto` picks `digest` or `llm` per change |
| `summary.auto.max_files` / `max_added_lines` / `max_block_chars` | `2` / `40` / `1000` | all three must hold to use `digest` |
| `summary.llm_timeout_seconds` | `8` | wall-clock cap, including the wait for an auxiliary slot |
| `summary.llm_failure` | `digest` | `digest` falls back to the digest body; `skip` keeps only title + counts + sha |
| `notify.review` / `notify.curator` | `true` / `true` | send the respective report |
| `notify.include_content` | `true` | show skill/memory text in the message (turn off for group chats) |
| `notify.language` | `auto` | `auto` follows the session language |
| `notify.force_chat` | empty | where curator reports go; empty = most recent Feishu chat |
| `git.mode` | `auto` | `auto` = commit when the skills directory is a git repository, else report only; `on` = always try; `off` = never commit |
| `completion.mode` | `auto` | `auto` = review thread when available, else quiet gap; `idle` = always quiet gap |

`llm` mode uses the active model — no provider or model config needed.

## Use

```
/skillkeeper diff last                 # raw diff of the last committed change
/skillkeeper diff <sha>                # any commit
/skillkeeper diff <entry-id>           # one ledger mutation (even if never committed)
/skillkeeper report                    # re-print the last report
/skillkeeper config                    # effective values + last commit
```

The plugin also registers a read-only `skillkeeper:skillkeeper` skill so the agent knows where to
look when you ask what the last background review changed.

## What a report looks like

```
🧠 Background review finished · 2 skill(s)
• hermes-agent  patch +18/-2
    + Feishu group @ mention diagnosis
• skill-library-maintenance  patch +6/-0
• user profile  prefers previews before edits
commit: 486297f
auto→digest (2 files, +24/-2)
```

## Troubleshooting

| Symptom | Check |
|---|---|
| No commit at all | is the plugin enabled? `hermes plugins list`; gateway logs for `skillkeeper:` |
| Commit but no message | `notify.review`, and whether the session is a Feishu chat (CLI sessions have no chat; set `notify.force_chat`) |
| `git status` shows `MM` | the index re-sync failed; the worker retries, or run `git reset -q HEAD -- <path>` |
| Message says `llm unavailable → digest` | provider timeout or auxiliary slots busy; lower `llm_timeout_seconds` or set `summary.mode = "digest"` |

## Known limits

- The ledger file is never committed; it only supplies the bytes. Foreground (`actor=agent`)
  entries are filtered out before the commit and the report, so they never appear as review work.
  Add `.curator_ledger.jsonl` to the skills repository's `.gitignore`.
- Concurrent reviews are reported per session: each finished review sends its own message to its own
  chat, and the shared cursor keeps their commits from overlapping.
- The completion detection relies on the `bg-review` thread name; if upstream renames it, set
  `completion.mode = "idle"`. A public upstream hook would remove that seam entirely — see
  [docs/upstream-hooks.md](docs/upstream-hooks.md) and `scripts/upstream_seams.py`.
- Re-syncing the index overwrites staged content for the same paths; avoid staging skill files by
  hand while a review is running, and check `git status` for `MM` if you do.

## Uninstall

```bash
hermes plugins disable skillkeeper
hermes plugins remove skillkeeper
rm -rf ~/.hermes/profiles/<profile>/plugin-data/*skillkeeper*
rm -f  ~/.hermes/profiles/<profile>/skills/.git/skillkeeper-index \
       ~/.hermes/profiles/<profile>/skills/.git/skillkeeper.lock
```

Commits already made are ordinary git history — revert them with `git revert`. The plugin's own
state lives under the profile's `plugin-data/skillkeeper/`; deleting that directory resets the
cursor, the settled-id set, the curator snapshot and the language memory. Everything the plugin
writes, reads and registers is listed in [docs/side-effects.md](docs/side-effects.md) — it touches
nothing outside the skills repository, its own data directory and the Feishu API.
