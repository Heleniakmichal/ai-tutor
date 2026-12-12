#!/usr/bin/env bash
# Choose (or change) the password you sign in with on the phone. Run it in a terminal on the computer.
#
#   scripts/set-password.sh            # asks twice, nothing is echoed; the password is stored HASHED (scrypt) in state/
#   scripts/set-password.sh --clear    # remove the password again (token link only)
#
# Changing or clearing the password signs every browser out. A running server notices at once; no restart is needed.
# The password is never written to .env, never put on a command line and never printed. For scripts only:
#   printf '%s\n' "$PW" | scripts/set-password.sh --stdin
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${AI_TUTOR_VENV:-$ROOT/.venv}/bin/python"
[ -x "$PY" ] || { echo "ERROR: $PY not found - run scripts/setup.sh first" >&2; exit 1; }

case "${1:-}" in
  "")        exec "$PY" -m ai_tutor --set-password ;;
  --stdin)   exec "$PY" -m ai_tutor --set-password --password-stdin ;;
  --clear)   exec "$PY" -m ai_tutor --clear-password ;;
  -h|--help) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  *)         echo "unknown option: $1 (see --help)" >&2; exit 2 ;;
esac
