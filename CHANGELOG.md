# Changelog

Version lives in `plugin.yaml`; entries are dated.

## 2026-12-07

- Initial plugin: commits background-review and curator changes to the skills library from the
  ledger's content-addressed blobs, so later foreground edits never leak into those commits.
- Adds `/skillkeeper diff|report|config` and a read-only `skillkeeper:skillkeeper` skill.
- Configurable reports: `diff` or `summary`, with `summary.mode = auto|digest|llm` and tunable
  auto thresholds.
- Feishu reports after each review and curator run, localized in `en`, `zh-CN`, `zh-TW`, `zh-HK`.
