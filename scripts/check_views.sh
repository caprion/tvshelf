#!/usr/bin/env bash
# Render every view of the interface in a real browser and report what loaded.
# Usage: check_views.sh [base-url]
set -u
base="${1:-http://100.89.222.50:8765}"
chrome="$HOME/.cache/ms-playwright/chromium-1228/chrome-linux64/chrome"
tmp=$(mktemp -d)

check() {
  local name="$1" url="$2"
  local dom
  dom=$(timeout 60 "$chrome" --headless=new --no-sandbox --disable-gpu --dump-dom \
        --virtual-time-budget=8000 "$url" 2>/dev/null)
  local status errors cards
  status=$(printf '%s' "$dom" | grep -oE 'id="status" role="status">[^<]*' | sed 's/.*>//' | head -1)
  errors=$(printf '%s' "$dom" | grep -o "Could not load" | wc -l)
  cards=$(printf '%s' "$dom" | grep -o "<article" | wc -l)
  printf '%-26s status=%-28s cards=%-4s errors=%s\n' "$name" "${status:-none}" "$cards" "$errors"
}

check "picked for you (films)"  "$base/#picked-movie"
check "picked for you (series)" "$base/#picked-tv"
check "underrated"             "$base/?type=tv#underrated"
check "your subscriptions"     "$base/?type=tv#catalogue"
check "your subscriptions"     "$base/?type=movie#catalogue"
check "watch later"            "$base/#queue"
check "history"                "$base/#history"
rm -rf "$tmp"
