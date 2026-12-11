# Upstream hooks (Plan A) — the cheaper design we could not use

This is the alternative that was rejected during design, kept here on purpose. If
Hermes ever ships the hooks it needs, the plugin can drop most of its machinery.

The user's constraint at design time: **do not modify the Hermes tree**; upstream
changes may only travel as a pull request. That ruled Plan A out for this release,
so the plugin imitates the missing seam with public hooks plus three private
details. The same file also holds the plugin's *contracts* with the install (see
`skillkeeper/upstream.py` and `AGENTS.md` → Compatibility contracts): a probe and a
fix per internal fact, so an upgrade that moves something is reported instead of
degrading a feature silently. Re-check after every upgrade with:

```bash
python scripts/upstream_seams.py --hermes ~/.hermes/hermes-agent
```

Exit code `1` has two meanings since 0.6.5: a contract no longer matches (the fix lines
say which and what to change), or a usable public seam appeared (migrate before the next
release). `2` means the path is not a Hermes tree.

## The plugin checks by itself

Since 0.6.5 the plugin does not wait for you to run the script, and it no longer scans the
whole tree. `post_llm_call` — end of turn, after the reply — starts one daemon thread per
process; the thread compares the install identity first and only runs the probes when it
changed, so a normal turn costs one `stat`.

Results land in `plugin-data/skillkeeper/state.json` under `compat_check` (`identity`, `at`,
`status`, `report`, `broken`, `opportunities`, `elapsed_ms`, `notified`), and the detail goes
to `plugin-data/skillkeeper/compat/<identity>.md`: per broken contract, what is relied on,
the probe, what was observed, and the change to make. One message per install identity goes
to `notify.force_chat` (or the most recent Feishu chat); breaks win over a new seam, and the
seam stays visible in the report and in `/skillkeeper config`. A notice that could not be
sent (no chat known yet, or the send failed) is retried by the next process without probing
again. While `compat_check.broken` is non-empty, the next session's system prompt carries a
`skillkeeper-compat` paragraph pointing at the report; the host drops the section when it is
empty. The legacy `upstream_check` key in an old state file is ignored and can be deleted.

The install identity is the `install-stamp.json` stamp, else `git rev-parse HEAD`, else the
mtime of `hermes_cli/plugins_dispatch.py`. Every probe reads one known file (11 contracts +
4 opportunities, ~1 ms on 0.23.4) and nothing imports Hermes.

One window is accepted rather than closed: two processes in the same profile (a second
gateway) can each probe and notify once for the same identity, because the check reads state
before it writes. One gateway per profile is the normal setup; a duplicate message is the
only cost.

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
