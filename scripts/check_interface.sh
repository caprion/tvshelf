#!/usr/bin/env bash
# Drive the interface with a real browser, against a throwaway copy of the data.
#
#   ./scripts/check_interface.sh
#
# The checker presses every button, which writes to the database, so it never
# touches yours: a copy is made, a second service is started on a spare port,
# and the copy is thrown away afterwards.
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
port="${TVSHELF_CHECK_PORT:-8791}"
work="$(mktemp -d)"
chrome="${TVSHELF_CHROME:-$HOME/.cache/ms-playwright/chromium-1228/chrome-linux64/chrome}"

cleanup() {
  [ -n "${server_pid:-}" ] && kill "$server_pid" 2>/dev/null || true
  rm -rf "$work"
}
trap cleanup EXIT

if [ ! -f "${TVSHELF_DB:-$repo/data/tvshelf.db}" ]; then
  echo "no database to copy - run 'python -m tvshelf.refresh --catalogue' first" >&2
  exit 1
fi

cp "${TVSHELF_DB:-$repo/data/tvshelf.db}" "$work/check.db"
echo "==> starting a temporary service on port ${port}"
TVSHELF_DB="$work/check.db" TVSHELF_PORT="$port" \
  python3 -m tvshelf.server --host 127.0.0.1 --port "$port" >"$work/server.log" 2>&1 &
server_pid=$!
sleep 2

echo "==> driving the interface"
TVSHELF_CHROME="$chrome" node "$repo/scripts/check_interface.js" "http://127.0.0.1:$port"
