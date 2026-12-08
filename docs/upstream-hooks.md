# Upstream hooks (Plan A) — the cheaper design we could not use

This is the alternative that was rejected during design, kept here on purpose. If
Hermes ever ships the hooks it needs, the plugin can drop most of its machinery.

The user's constraint at design time: **do not modify the Hermes tree**; upstream
changes may only travel as a pull request. That ruled Plan A out for this release,
so the plugin imitates the missing seam with public hooks plus three private
details. Re-check after every upgrade with:

```bash
python scripts/upstream_seams.py --hermes ~/.hermes/hermes-agent
```

Exit code `1` means a usable public seam appeared — migrate before the next release.

## The plugin checks by itself

Since 0.2.0 the plugin does not wait for you to run the script. On the first hook or
`/skillkeeper` command after a Hermes install changes, a daemon thread scans the install
and records the result in `plugin-data/skillkeeper/state.json` (`upstream_check`). If a
public seam exists it sends one message to `notify.force_chat` (or the most recent Feishu
chat) pointing here; the same seam is not reported twice for the same install, but a new
install identity notifies again. A failed probe only logs a warning.

The install identity is the `install-stamp.json` stamp, else `git rev-parse HEAD`, else
the mtime of `hermes_cli/plugins_dispatch.py`. The scan reads the top-level modules of
`hermes_cli/`, `agent/`, `gateway/`, `tools/` and `plugins/` — about 2k files, well under
a second, and it never imports Hermes.

## What the plugin actually needs

| # | Question | Plan A source | What we do today |
| - | -------- | ------------- | ---------------- |
| 1 | Am I inside a background review? | hook payload / `ctx` flag | `from tools.skill_provenance import is_background_review` (private module) |
| 2 | When did the review finish? | `post_background_review` hook | `on_skill_lifecycle` captures the `bg-review` thread and polls `is_alive()`; memory-only runs fall back to a quiet gap |
| 3 | What did it change? | hook payload with the ledger entry ids | read `.curator_ledger.jsonl` and slice by session/cursor |
| 4 | Which chat do reports go to? | hook payload with `session_id` | resolve `session_id` → Feishu `chat_id` through `state.db` |

Only #1 and #2 are fragile. #3 and #4 would stay either way (the ledger is the
source of truth for content; the chat lookup is needed for any channel).

## Plan A, concretely

Upstream adds one unbounded hook after the review fork returns:

```
post_background_review(session_id, actions, skill_entries, memory_entries,
                       duration_seconds, status="ok"|"error"|"cancelled")
```

and a public way to answer #1, either as a hook field (`origin="background_review"`)
or as `ctx.is_background_review()`.

## What it would delete from this plugin

| Module | Fate |
| ------ | ---- |
| `detect.py` (`CompletionTracker`, thread polling, idle gap) | deleted |
| `bootstrap.py` single-flight worker, `MAX_WAIT_SECONDS`, `pending_sessions` | deleted — the hook fires once, after the run |
| the `tools.skill_provenance` import and its registration probe | deleted |
| `completion.mode` / `completion.idle_seconds` config | deleted |
| thread-name and `is_background_review` tests | replaced by a hook-payload test |

Kept: `ledger.py`, `commit.py`, `report.py`, `notify.py`, `commands.py`, `i18n.py`,
`state.py` — the commit engine and the reporting are independent of how completion
is detected.

Estimated result: roughly 350–450 lines and two config keys less, and the plugin
would no longer care about thread names or private modules.

## Migration checklist (when the probe says a seam exists)

1. Read the upstream hook contract: bounded or unbounded, payload fields, whether it
   fires for `dry_run` and for cancelled runs.
2. Keep `git.mode`, `notify.*`, `content.*`, `summary.*`; delete `completion.*`.
3. Replace `on_skill_lifecycle` handling with the new hook; delete `detect.py` and the
   worker/pending machinery; keep the cursor in `state.py`.
4. Re-run the rehearsal (`scratch/skillkeeper_rehearsal.py` shape) against a clone of
   the skills repo, then the real review/curator checks in `accept/criteria.md`.
5. Bump the minor version and note the removed config keys in `CHANGELOG.md`
   (a config key disappearing is a breaking change for users' `config.toml`).

## Signals to watch in upstream releases

- changelog entries mentioning "plugin hook", "background review", "review lifecycle";
- new names in the hook registry (`_HOOK_TIMEOUT_BOUNDED_HOOKS`, `invoke_hook`);
- `review.summary` moving from the gateway session stream onto the plugin event bus.

`scripts/upstream_seams.py` looks for the first two; the third would show up as a
`review.summary` hit inside `hermes_cli/plugins_*.py` rather than `gateway/`.
