#!/usr/bin/env bash
# Print the private link for the phone (contains the access token: treat it like a password).
#
#   scripts/show-link.sh                                     # http://127.0.0.1:8765/#t=...   (this machine only)
#   scripts/show-link.sh --base-url https://<machine>.<tailnet>.ts.net
#   scripts/show-link.sh --auto                              # best effort: ask the Tailscale CLI for this machine's name
#   scripts/show-link.sh --rotate-token                      # invalidate every old link and cookie, then show the new link
#
# The token sits in the URL fragment (#t=...): browsers never send it to any server. The first visit exchanges it
# for an HttpOnly cookie and removes it from the address bar.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${AI_TUTOR_VENV:-$ROOT/.venv}/bin/python"

args=(); auto=0; rotate=0
while [ $# -gt 0 ]; do
  case "$1" in
    --auto) auto=1; shift ;;
    --rotate-token) rotate=1; shift ;;
    -h|--help) sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) args+=("$1"); shift ;;
  esac
done

[ -x "$PY" ] || { echo "ERROR: $PY not found - run scripts/setup.sh first" >&2; exit 1; }

if [ "$rotate" = 1 ]; then
  "$PY" -m ai_tutor --rotate-token     # a running server picks the new token up immediately
fi

if [ "$auto" = 1 ]; then
  ts=""
  for c in tailscale tailscale.exe "/mnt/c/Program Files/Tailscale/tailscale.exe"; do
    if command -v "$c" >/dev/null 2>&1 || [ -x "$c" ]; then ts="$c"; break; fi
  done
  [ -n "$ts" ] || { echo "ERROR: no Tailscale CLI found; pass --base-url https://<machine>.<tailnet>.ts.net" >&2; exit 1; }
  name="$("$ts" status --json 2>/dev/null | "$PY" -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))')" || true
  [ -n "${name:-}" ] || { echo "ERROR: could not read this machine's Tailscale name (is Tailscale logged in?)" >&2; exit 1; }
  args+=(--base-url "https://$name")
fi

exec "$PY" -m ai_tutor --show-link "${args[@]+"${args[@]}"}"
