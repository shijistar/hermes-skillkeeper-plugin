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
| Foreground agent `skill_manage` | ❌ left alone | ❌ |

The commit contains the content **as the review wrote it** (taken from the ledger's
content-addressed blobs), so an edit the agent makes afterwards never leaks into it.

## Install

```bash
hermes plugins install shijistar/hermes-skillkeeper-plugin
cd ~/.hermes/profiles/<profile>/plugins/skillkeeper && ./post-install.sh --profile <profile>
hermes gateway restart        # hooks load at startup
```

Enable the plugin for the profile if it is not already (`plugins.enabled` in `config.yaml`).

## Configure

`post-install.sh` writes `config.toml` from `config.example.toml` once and never overwrites it.
The keys that matter:

| Key | Default | Meaning |
|---|---|---|
| `content.mode` | `summary` | `diff` pastes the raw diff; `summary` renders a digest |
| `summary.mode` | `auto` | `auto` picks `digest` or `llm` per change |
| `summary.auto.max_files` / `max_added_lines` / `max_block_chars` | `2` / `40` / `1000` | all three must hold to use `digest` |
| `summary.llm_timeout_seconds` | `8` | wall-clock cap, including the wait for an auxiliary slot |
| `notify.include_content` | `true` | show skill/memory text in the message (turn off for group chats) |
| `notify.language` | `auto` | `auto` follows the session language |
| `notify.force_chat` | empty | where curator reports go; empty = most recent Feishu chat |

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
look when you ask "刚才 review 改了什么".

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

- `.curator_ledger.jsonl` is committed as a whole file, so it can carry ledger lines written by
  the foreground agent. Skill files themselves are never mixed.
- Two reviews in the same skills repo at the same time are reported as one message.
- The completion detection relies on the `bg-review` thread name; if upstream renames it, set
  `completion.mode = "idle"`.
- Re-syncing the index overwrites staged content for the same paths; avoid staging skill files by
  hand while a review is running.
- Requires git ≥ 2.39.

## Uninstall

```bash
hermes plugins disable skillkeeper
rm -rf ~/.hermes/profiles/<profile>/plugin-data/skillkeeper
```

Commits already made are ordinary git history — revert them with `git revert`.
