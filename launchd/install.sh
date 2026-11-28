#!/bin/sh
# Installs the two launchd agents: sync every 30 minutes, and the web app (kept running).
set -e
cd "$(dirname "$0")/.."
uv sync -q
MSGLIB="$(pwd)/.venv/bin/msglib"
ROOT="$(.venv/bin/python -c 'from msglib import config; print(config.load().root)')"
mkdir -p "$ROOT/logs" ~/Library/LaunchAgents
for name in com.msglib.sync com.msglib.web; do
  dest=~/Library/LaunchAgents/$name.plist
  launchctl bootout "gui/$(id -u)/$name" 2>/dev/null || true
  sed -e "s#__MSGLIB__#$MSGLIB#" -e "s#__LOGS__#$ROOT/logs#" "launchd/$name.plist" > "$dest"
  launchctl bootstrap "gui/$(id -u)" "$dest"
  echo "loaded $name"
done
