# Changelog

Version lives in `plugin.yaml`; entries are dated.

## 2026-12-11

**Fixed:** nine review findings from the first PR pass, all in the commit/state path:

- `state.mutate` no longer rewrites a state file it cannot read (a permission error used to look
  like "no state" and drop the cursor, the retry debt and the pending sessions); a corrupt JSON
  body is still rebuilt. A failed save now sets `last_write_ok`, and the language memory and the
  recent-session cache keep their dirty flag until the write lands.
- `config.validate` coerces a scalar left in a table slot (`content = "diff"` is valid TOML) and
  `load()` falls back to the previous config instead of letting the plugin fail to construct.
- The 15-minute cap in `poll()` now covers every tracked run: in `thread` mode a run with no thread
  (memory-only, or a bounded hook that dropped it) is never "ready" and used to wait for a restart.
- `commit._content` reads the worktree file once and hashes that buffer, so an edit between the hash
  and the read can no longer be committed.
- The report keeps the **first** `before` digest per path, so several edits of one file in one
  window read as `base → final`, not `last step → final`.
- The sweep applies the quiet period to the session's **newest** entry; an aged entry no longer
  drags a review that is still writing into the commit.
- `/skillkeeper diff <entry>` diffs the union of before/after paths, so a deletion shows its text.
- `PLUGIN.md` no longer suggests baselining the cursor to the newest id unconditionally.

**New:** a compatibility audit that watches the plugin's contracts with the installed Hermes, not
just the upstream features it is waiting for. `upstream.py` now holds a `Contract` per internal
fact the plugin relies on — `aux.register_api`, `aux.registry_by_home`, `aux.refusal_text`,
`home.override_api`, `llm.complete_task`, three hook names, `prompt.section_api`, the `bg-review`
thread name, the `review.summary` event — each with a probe and the fix to apply when it stops
matching. An upgrade that moves a module, rewords a refusal or renames a hook now produces a
report at `plugin-data/<plugin>/compat/<identity>.md` (per contract: what is relied on,
the probe, what was observed, and the change to make), one message per install identity, and a
pointer in the **next session's system prompt** (`skillkeeper-compat`, dropped by the host
while nothing is broken) so the following conversation can fix it.

The audit is triggered from `post_llm_call` — end of turn, after the reply — not from the hook
path that a task is using, and it only re-probes when `install-stamp.json` / git HEAD changes. The
probes read single known files instead of the whole tree: **1 ms for 15 probes against
0.23.4**, where the previous whole-tree scan took 1035 ms over 2560 files. `AGENTS.md` records the
rule: a new internal reference or an expected upstream feature ships with its contract.

One message per install identity: a broken contract wins over a newly available seam (the seam
stays in the report and in `/skillkeeper config`), and a notice that could not be sent — no chat
known yet, or the send failed — is retried by the next process without probing again. Reports keep
the newest ten; a report that cannot be written is announced without a path instead of pointing at
a missing file.

**New:** `/skillkeeper summary [last|<sha>]` writes the summary for one commit on demand: the same
prompt and auxiliary slot a report uses, with the change rebuilt from `git show` (a ledger entry
carries no commit id). A report whose summary failed now ends with
`重新生成摘要：/skillkeeper summary <sha>`, so a timeout no longer costs the note for good. The
command also works with `summary.enabled = false` — that switch governs only the automatic run.

**Fixed:** a background report no longer says `llm 不可用` when the review runs inside a
multiplexed gateway. The registries that hold a plugin's auxiliary tasks are per Hermes home, and
the host takes that home from a context variable a fresh worker thread does not inherit: the
summary runs on the plugin's own pool, so it resolved the gateway's root home and could not find
the `skillkeeper_report` slot registered a moment earlier under the profile — the host answered
`cannot route through auxiliary task 'skillkeeper_report'`, and the note was dropped. The call now
runs with the plugin's profile home pinned, so registration and lookup land in one registry.
A host that refuses the key anyway no longer costs the note: the call is retried once on the plain
route (without the reasoning switch), and **the report says so** — a warning line names the reason
and the `_SLOT_REFUSAL` matcher to update, so a reworded host refusal surfaces in the push instead
of failing silently. A failure that looks like a refusal but no longer matches that matcher gets its
own warning line, pointing at the same key.

## 2026-12-09 — 0.6.2

**New:** `summary.reasoning = "off" | "default" | "minimal" | "low" | "medium" | "high"`
(default `off`). The summary is a note, not an analysis; on opencode-go the default thinking
budget measured 28–97s for a 7KB diff, against 12–18s with thinking off, and `medium` was
*slower* than leaving it alone. The value reaches the request through a registered auxiliary
slot (`skillkeeper_report`), because `ctx.llm.complete()` has no reasoning parameter; the slot
is also where `summary.llm_timeout_seconds` lands, and a config edit re-registers it without a
restart.

**Fixed:** `summary.llm_timeout_seconds` default is now 35 (was 8), and the caller waits
`timeout + 10` so the host's fallback ladder can finish instead of being cut off mid-flight —
which is what produced most `llm unavailable → timeout` notes.

## 2026-12-09 — 0.6.1

**New:** a digest report ends with the command that shows the change itself —
`查看完整改动：/skillkeeper diff <sha>`. Diff mode does not print it (the diff is already in the
message), and it is suppressed with `notify.include_content = false` so a shared group does not
advertise the reader's local command.

## 2026-12-09 — 0.6.0

**New:** `content.diff.style = "unified" | "word"` (default `unified`). A replaced line pair
is rendered as one line with `[-old-]{+new+}`, so a one-word edit no longer copies the whole
line twice. Tokens are split per word in Latin text and per character in CJK; when the inline
form would be longer than the two lines it replaces (a rewritten paragraph), it falls back to
the normal `-`/`+` pair.

**Fixed:** the notification redactor masked every 32+ character token, which is exactly the
length of a skill directory name — `software-development/hermes-plugin-feature-development/SKILL.md`
arrived as `software-development/***/SKILL.md`, so the report no longer said which skill changed.
The blanket rule now exempts lowercase hyphenated slugs and keeps matching credential shapes
(`sk-`, `Bearer`, `ghp_`/`github_pat_`, `xox?-`, `AKIA…`, JWT).

**Fixed:** `content.diff.max_lines_per_file` / `max_lines_total = 0` now really means "no limit".
Validation used to reject 0 and fall back to 40/120, so the documented way to show the whole
diff silently truncated it.

**Fixed:** `config.example.toml` still documented the pre-0.5.0 schema (`content.mode = "summary"`,
`summary.mode`, `summary.llm_failure`, `[summary.auto]`) that the code no longer reads.

## 2026-12-09 — 0.5.0

**Breaking config change** (no released users): `content.mode` is now `diff | digest` and the
model is one switch, `summary.enabled`. Removed: `summary.mode` (`auto|digest|llm`),
`summary.llm_failure`, `summary.auto.{max_files,max_added_lines,max_block_chars}`.

- The old shape had two axes that shared one renderer: `content.mode` chose the body, `summary.mode`
  chose whether a model ran, and `auto` picked between them with three thresholds. Every
  combination of the two had to be reasoned about by hand, which is how "diff mode never calls the
  model" survived as a special case. Four combinations, two settings, no interaction:
  `diff|digest` × `summary.enabled: true|false`.
- The model now sees the hunks, not just file names and headings — up to 6000 characters of diff —
  and is asked to reorganise without inventing a motive, in the session's language. That is what
  makes an English `SKILL.md` produce a Chinese note. Its length is its own call: no fixed sentence
  count, no fixed number of points.
- The summary renders above the body; when the call fails the body is shown as-is with a line
  saying why (`llm unavailable → raw diff only` / `→ digest only`), never silently.
- `auto` thresholds, `choose_mode()`, the `auto→digest` footer and the `llm_failure = "skip"` mode
  are gone; memory-only runs no longer call the model at all.

## 2026-12-09

- **Diff mode keeps the model summary.** `content.mode = "diff"` used to skip the model call
  outright, so a long diff arrived with no explanation at all — and the `auto` thresholds had already
  decided "two files, small" means "no prose needed". A diff now always gets prose unless
  `summary.mode = "digest"` was set explicitly; the summary renders above the diff, and when the model
  is unavailable the report says so (`llm unavailable → raw diff only`) instead of staying silent.
  The `auto→digest` footer is dropped in diff mode: it described a rendering choice the reader
  cannot see, and read as a contradiction under a diff the model had just explained.
- **Ledger sweep (safety net).** Hooks are the fast path, not the only one: `post_tool_call` is a
  bounded hook and Hermes runs it on a throwaway worker thread, and `on_skill_lifecycle` is not
  guaranteed to carry the review thread either. A 30 s sweep now finishes any session whose
  `actor=curator` entries are older than a 90 s grace period and still unsettled (bounded to the last
  hour, so a fresh state file cannot set it walking the whole ledger). Foreground edits
  (`actor=agent`) are never swept, and entries the curator pass owns stay with the curator pipeline.
  New: `completion.sweep_seconds`, `sweep_grace_seconds`, `sweep_max_age_seconds`.
- The sweep re-checks entries that merely *aged* into the grace period. Skipping a tick whenever the
  ledger was byte-identical meant an entry written during the previous tick was never picked up.
- `on_skill_lifecycle` in `auto` mode falls back to the quiet gap when the thread is not the review
  thread, instead of dropping the event: Hermes runs the hook on `ThreadPoolExecutor-N` workers.
- The digest shows every file and its headings; the old "hide headings when more than three files
  changed" rule left real reports as a column of `+N/-N`. Limits live in `content.digest`
  (`max_files`, `max_headings`, `0` = unlimited, the new default).
- `content.mode = "diff"` honours `0` as "no limit" too (it used to mean "show nothing").
- A reference file renders as `<skill>/references/<file>` instead of a bare basename, so a report
  says which skill changed.
- Reports are sent with the **profile's** Feishu app: a multiplexed gateway exports the root
  `FEISHU_APP_ID`, and that app is not a member of the profile's chats (Feishu `230002 Bot/User can
  NOT be out of the chat`). Credentials now come from `<profile>/.env`, then `<root>/.env`, then the
  environment; a failed send logs the chat and the app id.
- `debug.hooks = true` logs every hook with `is_background_review()` and the thread name.
- New [docs/audit-plan.md](docs/audit-plan.md): design for `/skillkeeper audit` (ledger vs commit
  reconciliation) and its daily cron. Not implemented yet.

## 2026-12-08

- A disabled/unloaded plugin is now inert immediately: `on_unload` sets a closed flag and every hook,
  the worker and the language sampler return without doing anything. The host keeps wired callbacks
  alive until a gateway restart, so without this the plugin could still commit after being removed.
- New [docs/side-effects.md](docs/side-effects.md): every file the plugin writes or reads, every
  network call and every in-process registration, plus the two-line cleanup that leaves the skills
  repository exactly as it would be without the plugin.
- The README no longer lists the foreground agent as a source the plugin manages (it never did:
  `actor=agent` entries are ignored).

- **Cursor semantics rewritten.** One global watermark plus a bounded settled-id set; a run settles
  only what it handled, the watermark stops at the first unsettled entry, and a failed commit settles
  nothing. Fixes the cross-session replay that produced empty commits, duplicate reports and a
  watermark that walked backwards, and stops the review and curator pipelines from committing the
  same entry twice.
- A successful run clears only the debt it handled: a concurrent Hermes process may defer sessions
  or record `curator_retry` ids after this run read the state, and those are merged instead of
  wiped (their entries would otherwise never be committed).
- The cursor migration (0.2.x state) now keeps legacy `pending_sessions` debt unsettled, so those
  entries are still carried and committed after an upgrade.
- Language memory merges per session across processes instead of overwriting the whole `langs` key.
- The post-commit index re-sync debt lives in `state.json` (`unsynced_paths`), so a gateway restart
  between the commit and the next run no longer leaves a stale index entry behind.
- Build artefacts (`build/`, `*.egg-info/`) are untracked and `.gitignore`d; they had been committed
  by mistake and drifted from the source.
- A commit whose tree equals `HEAD` is no longer created (it settles the entries instead).
- `StateStore` serialises its writers: an in-process `RLock` plus an advisory `flock`, so a second
  Hermes process cannot lose fields. `remember_session` and the language sampler now only touch
  memory; the worker flushes them. Cursor bookkeeping is recomputed inside the locked
  read-modify-write, so a concurrent process's settled ids and pending sessions are merged rather
  than overwritten.
- `config.toml` edits apply without a restart (and a broken file keeps the last good values).
- `completion.mode = "idle"` now really is the fallback when upstream renames the review thread.
- `notify.language = "auto"` now works: a `pre_llm_call` sampler classifies the user's script per
  session (`langdetect.py` + `data/zh_variants.json`), with a 30-day TTL and no English takeover.
- The LLM summary prompt, the diff truncation note and the memory lines follow the report language.
- Every git call has a 30 s timeout; a failed post-commit index re-sync is retried by the worker.
- A curator run without `started_at` reports without committing; truncated lists say `… (+N)`.
- Missing blobs are rendered as "content unavailable" instead of as empty files.

- Ship the remaining test coverage: `/skillkeeper` commands, the curator pipeline (run window,
  `.curator_state`, transitions) and the 15-minute pending sweep.
- Add the isolated loader probe (`python -I`), AGENTS/PLUGIN/after-install docs and CI.
- Honest switches: `notify.review`, `notify.curator`, `summary.llm_failure` and
  `completion.mode` now change behaviour instead of being documented only. `thread` mode no longer
  pretends a memory-only run can finish.
- `git.mode = auto|on|off`: `auto` commits only when the skills directory is a git repository and
  otherwise reports without committing, so a non-repository skills library needs no setup.
- Reports carry the auto decision (`auto→digest (N files, +X/-Y)`) and the number of entries carried
  over from a timed-out run, as the plan requires.
- `post-install.sh` enables the plugin instead of asking for a gateway restart.
- `/skillkeeper diff <sha>` accepts a full 40-character commit id.
- `docs/upstream-hooks.md` records the upstream-hook design (Plan A) and
  `scripts/upstream_seams.py` checks an installed Hermes for it after an upgrade.
- After an upgrade the plugin checks for that hook by itself on the first hook or
  `/skillkeeper` command, and sends one message per install that exposes it.

## 2026-12-07

- Initial plugin: commits background-review and curator changes to the skills library from the
  ledger's content-addressed blobs, so later foreground edits never leak into those commits.
- Adds `/skillkeeper diff|report|config` and a read-only `skillkeeper:skillkeeper` skill.
- Configurable reports: `diff` or `summary`, with `summary.mode = auto|digest|llm` and tunable
  auto thresholds.
- Feishu reports after each review and curator run, localized in `en`, `zh-CN`, `zh-TW`, `zh-HK`.
