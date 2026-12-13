#!/usr/bin/env bash
# Run the newest Life Inbox with one command, and keep it up to date.
#
#   ./scripts/run-latest.sh
#
# It pulls the latest code, installs anything new, applies database changes, and starts the app.
# While it runs it checks GitHub every 20 seconds. When a teammate pushes, the new code is pulled
# and the app reloads by itself, so a browser refresh is all it takes to see the update.
#
# Set LIFE_INBOX_BRANCH to follow a different branch. Your own uncommitted changes are never
# overwritten: if they would be in the way, the update waits and says so.
set -u
cd "$(dirname "$0")/.."

BRANCH="${LIFE_INBOX_BRANCH:-$(git rev-parse --abbrev-ref HEAD)}"
PYTHON_BIN="${PYTHON:-python3}"

if [ ! -d .venv ]; then
  echo "Setting up a Python environment (first run only)…"
  "$PYTHON_BIN" -m venv .venv || { echo "Could not create .venv. Is Python 3 installed?"; exit 1; }
fi
# shellcheck disable=SC1091
. .venv/bin/activate

install_if_changed() {
  local now
  now="$(shasum requirements.txt 2>/dev/null | cut -d' ' -f1)"
  if [ "$now" != "$(cat .venv/.requirements-hash 2>/dev/null)" ]; then
    echo "Installing packages…"
    pip install -q -r requirements.txt && echo "$now" > .venv/.requirements-hash
  fi
}

update_code() {
  git fetch -q origin "$BRANCH" 2>/dev/null || { echo "(offline: staying on the current version)"; return 1; }
  if [ "$(git rev-parse HEAD)" = "$(git rev-parse "origin/$BRANCH" 2>/dev/null)" ]; then return 1; fi
  if git merge --ff-only -q "origin/$BRANCH" 2>/dev/null; then
    echo "Updated to $(git log -1 --format='%h %s')"
    return 0
  fi
  echo "A new version is on GitHub, but your local changes are in the way. Commit or stash them, then it will update."
  return 1
}

apply_changes() {
  install_if_changed
  python -m alembic upgrade head >/dev/null 2>&1 || python -m alembic upgrade head
}

update_code >/dev/null
apply_changes

if [ "${LIFE_INBOX_NO_SERVE:-}" = "1" ]; then
  echo "Up to date: $(git log -1 --format='%h %s')"
  exit 0
fi

# Keep checking in the background; the server reloads on its own when Python files change.
(
  while sleep 20; do
    if update_code; then apply_changes; fi
  done
) &
WATCHER=$!
trap 'kill "$WATCHER" 2>/dev/null' EXIT INT TERM

echo
echo "Life Inbox is starting at http://127.0.0.1:8000"
echo "Leave this window open. New versions pulled from GitHub appear after a browser refresh."
echo
LIFE_INBOX_ALLOW_DEV_LOGIN="${LIFE_INBOX_ALLOW_DEV_LOGIN:-false}" \
  python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
