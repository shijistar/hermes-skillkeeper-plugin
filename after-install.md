# Finish the install

`post-install.sh` ships inside the plugin and does the mechanical part: it writes
`config.toml` from the example when none exists and enables the plugin for the profile it
belongs to.

## Ask Hermes to run it

Ask Hermes from a chat in the profile you installed into:

> Run post-install.sh inside the skillkeeper plugin.

## Or run it manually

Default profile:

```bash
~/.hermes/plugins/skillkeeper/post-install.sh
```

Named profile:

```bash
~/.hermes/profiles/<profile>/plugins/skillkeeper/post-install.sh
```

The script finds the profile that owns the plugin on its own. Pass `--profile <name>`
when several profiles have it, and set `HERMES_HOME` when your Hermes home is not
`~/.hermes`:

```bash
HERMES_HOME=/data/hermes ~/.hermes/profiles/<profile>/plugins/skillkeeper/post-install.sh
```

What it does:

1. Copies `config.example.toml` to `config.toml` **only when it is absent** — an existing
   `config.toml` is never rewritten.
2. `hermes [-p <profile>] plugins enable skillkeeper` — the official entry point, so
   `plugins.disabled` and the version check are handled for you. The gateway reloads plugin
   hooks; no restart is needed.

Re-running is safe: the config copy is skipped and `plugins enable` is idempotent.

## Verify

```bash
hermes -p <profile> plugins info skillkeeper      # Status: enabled
grep -n 'skillkeeper' ~/.hermes/profiles/<profile>/logs/gateway.log
```

In a chat, `/skillkeeper config` prints the effective values and the last commit.

## What happens on the first run

- The next background review that writes a skill produces one `chore(skills): …` commit and one
  Feishu message in that session.
- A review that only wrote memory sends a message and creates no commit.
- The next curator run produces one `chore(curator): …` commit and one message.
- Foreground agent edits are left uncommitted on purpose.

Edit `config.toml` to change the report mode, language, or notification switches; the plugin reads
it on each run, so no restart is needed. If nothing arrives, read the troubleshooting table in
[README.md](README.md).
