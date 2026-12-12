#!/usr/bin/env bash
# Print the tailnet DNS name of THIS machine (e.g. my-pc.tail1234.ts.net), or nothing when it cannot be found.
# Used by setup.sh to fill AI_TUTOR_PUBLIC_HOST instead of leaving the <machine>.<tailnet>.ts.net placeholder.
# Read-only: it only asks the Tailscale CLI (`tailscale status --json`, on WSL also the Windows install).
set -euo pipefail

candidates=()
command -v tailscale >/dev/null 2>&1 && candidates+=("tailscale")
# WSL: Tailscale usually runs on the Windows host, not inside the distribution
for exe in "/mnt/c/Program Files/Tailscale/tailscale.exe" "/mnt/c/Program Files (x86)/Tailscale/tailscale.exe"; do
  [ -x "$exe" ] && candidates+=("$exe")
done
[ "${#candidates[@]}" -gt 0 ] || exit 0

for ts in "${candidates[@]}"; do
  json="$("$ts" status --json 2>/dev/null || true)"
  [ -n "$json" ] || continue
  host="$("${AI_TUTOR_PYTHON:-python3}" - "$json" <<'PY' 2>/dev/null || true
import json, sys
try:
    d = json.loads(sys.argv[1])
except Exception:
    sys.exit(0)
name = (d.get("Self") or {}).get("DNSName") or ""
name = name.strip().rstrip(".").lower()
# accept only a plain DNS name; never print an IP or something odd
ok = name and all(c.isalnum() or c in ".-" for c in name) and "." in name and not name.replace(".", "").isdigit()
print(name if ok else "")
PY
)"
  if [ -n "$host" ]; then
    printf '%s\n' "$host"
    exit 0
  fi
done
exit 0
