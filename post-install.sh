#!/usr/bin/env bash
# Finish the skillkeeper installation for one Hermes profile.
#
#   ./post-install.sh                 # auto-detect the profile that owns the plugin
#   ./post-install.sh --profile coder # explicit
#
# Idempotent: safe to run twice. It never rewrites an existing config.toml.
set -euo pipefail

PLUGIN_NAME="skillkeeper"
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
if [ -f "$HERMES_HOME/config.yaml" ] && [ "$(basename "$(dirname "$HERMES_HOME")")" = "profiles" ]; then
  HERMES_HOME="$(dirname "$(dirname "$HERMES_HOME")")"
fi
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROFILE=""

while [ $# -gt 0 ]; do
  case "$1" in
    --profile) PROFILE="${2:-}"; shift 2 ;;
    -h|--help) sed -n '2,8p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

if [ -z "$PROFILE" ]; then
  for candidate in "$HERMES_HOME"/profiles/*/plugins/"$PLUGIN_NAME"; do
    if [ -d "$candidate" ]; then PROFILE="$(basename "$(dirname "$(dirname "$candidate")")")"; break; fi
  done
fi
if [ -z "$PROFILE" ]; then
  echo "==> cannot detect the profile that owns $PLUGIN_NAME; pass --profile <name>" >&2
  exit 1
fi

PLUGIN_DIR="$HERMES_HOME/profiles/$PROFILE/plugins/$PLUGIN_NAME"
if [ ! -d "$PLUGIN_DIR" ]; then
  echo "==> $PLUGIN_DIR does not exist; install the plugin first" >&2
  exit 1
fi

CONFIG="$PLUGIN_DIR/config.toml"
if [ -f "$CONFIG" ]; then
  echo "==> config.toml already exists, leaving it untouched"
else
  cp "$PLUGIN_DIR/config.example.toml" "$CONFIG"
  echo "==> wrote $CONFIG (edit it any time; the plugin re-reads it per run)"
fi

mkdir -p "$HERMES_HOME/profiles/$PROFILE/plugin-data/$PLUGIN_NAME"

if command -v hermes >/dev/null 2>&1; then
  if hermes -p "$PROFILE" plugins enable "$PLUGIN_NAME" >/dev/null 2>&1; then
    echo "==> enabled $PLUGIN_NAME for profile $PROFILE (gateway reloaded the hooks)"
  else
    echo "==> could not enable automatically; run: hermes -p $PROFILE plugins enable $PLUGIN_NAME" >&2
  fi
else
  echo "==> hermes is not on PATH; enable with: hermes -p $PROFILE plugins enable $PLUGIN_NAME"
fi

cat <<EOF

Next steps:
  1. Confirm:   hermes -p $PROFILE plugins info $PLUGIN_NAME
  2. In a chat: /skillkeeper config
  3. After the next background review or curator run:
       git -C "$HERMES_HOME/profiles/$PROFILE/skills" log --oneline -5
EOF
