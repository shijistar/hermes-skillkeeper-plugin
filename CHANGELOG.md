# Changelog

Version lives in `plugin.yaml`; entries are dated.

## 2026-12-08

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
