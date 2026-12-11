---
name: skillkeeper
description: Inspect what a background review or curator run committed to the skills library, and show the raw diff behind a report.
---

# Skillkeeper

Use this skill when the user asks what Hermes changed on its own — "刚才 review 改了什么",
"看下那次 curator 的记录", "把原始 diff 给我" — or when a `chore(skills)` / `chore(curator)`
commit needs to be explained.

## What the plugin does

- Commits the skills-library changes written by **background review** and by **curator**
  (never the foreground agent's own edits).
- Sends one Feishu message per finished review / curator run, containing the changed skills,
  line counts, added headings, and memory / user-profile updates, plus the commit id.

## How to answer

1. **Find the change**: `git -C ~/.hermes/profiles/<profile>/skills log --oneline --grep='^chore(skills)\|^chore(curator)'`
2. **Show the diff**: `git -C ~/.hermes/profiles/<profile>/skills show <sha>`
3. **Prefer the ledger when the commit is missing**: every mutation is in
   `.curator_ledger.jsonl` (`actor=curator`), with `before`/`after` sha256 per path.
   The content lives in `<profile>/.curator_backups/blobs/<sha256>`.
4. **Restore one mutation**: `hermes curator rollback <entry-id>`.

## Rules

- Never claim a change exists without checking the commit or the ledger entry.
- If the report says `auto→digest`, the raw diff is still available — show it on request.
- The ledger is never committed; it only supplies the bytes. It may contain foreground
  (`actor=agent`) entries that the plugin ignored — do not present those as part of a review.
