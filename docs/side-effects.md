# Side effects and removability

What this plugin touches outside its own directory, and what is left behind when you remove it.
Everything here is verified against the code in this repository (`git grep` over
`skillkeeper/*.py` for every write, `subprocess` and network call), not from the design notes.

## 1. Files it writes

| Path | When | What |
| --- | --- | --- |
| `<HERMES_HOME>/plugin-data/skillkeeper/state.json` (the host may hand out `plugin-data/agent-plugin-<name>-<hash>/` instead — in the coder profile it does) | after every report, cursor move, language sample (flushed by the worker) | report text, watermark + settled ids, curator snapshot, deferred sessions, unsynced index paths |
| `<HERMES_HOME>/plugin-data/skillkeeper/state.json.lock` | first write | empty file used as the `flock` target |
| `<HERMES_HOME>/plugin-data/skillkeeper/.state-XXXX` | during a write | temporary file, `os.replace`d onto `state.json`; only left behind if the process is killed mid-write |
| `<skills>/.git/skillkeeper-index` | every commit attempt | private index; `.git` objects are written from it, the real index is never used to build the tree |
| `<skills>/.git/skillkeeper.lock` | every commit attempt | empty `flock` file that serialises commits |
| `<skills>/.git/objects/**`, `<skills>/.git/refs/heads/<branch>` | a successful commit | the commit itself (`hash-object -w`, `commit-tree`, `update-ref <ref> <new> <old>`) |
| the skills repo's **real index** | after a successful commit | `git reset -q HEAD -- <the committed paths>` only; other staged paths are untouched |

`ctx.state.data_dir` wins when the host provides one — the coder profile gets
`plugin-data/agent-plugin-skillkeeper-104b1515/`. Derive it from the host, never hard-code it:
the hash changes with the plugin's location.

## 2. Files it reads

- `<skills>/.curator_ledger.jsonl`, `<HERMES_HOME>/.curator_backups/blobs/<sha256>`, `<skills>/.usage.json`,
  `<skills>/.curator_state`, the skills repo's git metadata.
- `<HERMES_HOME>/state.db` (and sibling profile databases) with `mode=ro`, to map a session to its chat.
- `<HERMES_HOME>/.env` (or the parent `.env`) for `FEISHU_APP_ID/SECRET/DOMAIN`.
- The Hermes install tree, once per process, via a read-only `rglob` + `git rev-parse` for the
  upstream-seam probe.

Nothing in this list is opened for writing.

## 3. Network

- `https://open.feishu.cn` (or `open.larksuite.com` for `FEISHU_DOMAIN=lark`):
  `auth/v3/tenant_access_token/internal` and `im/v1/messages`.
- Nothing else. No telemetry, no update check, no LLM call of its own beyond the host-provided
  `ctx.llm.complete` used for an optional summary.

## 4. In-process registration (removed on unload)

| Surface | Effect while enabled | On unload |
| --- | --- | --- |
| hooks `on_skill_lifecycle`, `post_tool_call`, `post_curator_run`, `pre_llm_call` | observe only; `pre_llm_call` returns `None`, so no prompt content is injected and no turn is ever blocked | the host leaves wired callbacks in place until a gateway restart, but `runtime.stop()` sets a closed flag and every entry point returns immediately |
| command `/skillkeeper` | adds one slash command | removed with the plugin |
| skill `skillkeeper:skillkeeper` | adds one read-only skill to `skills_list` / the system prompt | removed with the plugin; the file is **not** copied into `~/.hermes/skills/` |
| worker thread `skillkeeper-worker` (daemon) | 200 ms poll while a review is pending; curator passes run inline in the hook (the CLI process can exit immediately after one) | stopped by `on_unload`; cannot be restarted (closed flag) |
| thread `skillkeeper-upstream` (daemon) | one read-only probe per process | exits on its own |
| one-slot `ThreadPoolExecutor` | created at import, a thread exists only while an LLM summary runs | daemon thread, no state |

## 5. What it deliberately does **not** do

- No writes to the Hermes install tree (`~/.hermes/hermes-agent`), `config.yaml`, the profile's
  `config.yaml`, other profiles, `~/.hermes/skills`, or the system (no `sudo`, launchd, cron,
  shell rc, package installs).
- No `git add`, `git checkout`, `git stash`, branch switching, history rewrite or `push`. The only
  ref it moves is the current branch, forward, with a compare-and-swap (`update-ref <ref> <new> <old>`).
- No repository hooks run: `commit-tree` bypasses `pre-commit`/`commit-msg` by design.
- No modification of the ledger, the blobs, `.usage.json`, `.curator_state`; they are read-only inputs.
- Removing the plugin leaves the skills repository's history intact — those commits are ordinary git
  commits and are undone with `git revert`.

## 6. Removing the plugin

```bash
hermes plugins disable skillkeeper      # stop it now (a gateway restart detaches the hooks)
hermes plugins remove skillkeeper
rm -rf ~/.hermes/profiles/<profile>/plugin-data/skillkeeper
rm -f  ~/.hermes/profiles/<profile>/skills/.git/skillkeeper-index \
       ~/.hermes/profiles/<profile>/skills/.git/skillkeeper.lock
```

The last two files are empty bookkeeping and harmless, but deleting them leaves the repository
exactly as it would be without the plugin. Commits already made are not touched.
