#!/usr/bin/env bash
# Install ai-tutor as a systemd USER service (starts at login, restarts on failure).
#
#   scripts/install-service.sh                 # install + enable --now as ai-tutor.service on port 8765
#   scripts/install-service.sh --dry-run       # print the generated unit, change nothing
#   scripts/install-service.sh --uninstall     # stop + disable + remove the unit
#   scripts/install-service.sh --name ai-tutor-2 --port 8766
#
# The unit is generated from systemd/ai-tutor.service.template with the CURRENT paths (repo, venv python, PATH that
# contains opencode/node as found right now). Re-run it after moving the repo or upgrading node.
# Needs a systemd user session: on WSL2 enable systemd first (see README, "Windows host").
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NAME="ai-tutor"
PORT="${AI_TUTOR_PORT:-8765}"
VENV="${AI_TUTOR_VENV:-$ROOT/.venv}"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
DRY=0; UNINSTALL=0; NO_SYSTEMCTL=0

while [ $# -gt 0 ]; do
  case "$1" in
    --name) NAME="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --venv) VENV="$2"; shift 2 ;;
    --unit-dir) UNIT_DIR="$2"; NO_SYSTEMCTL=1; shift 2 ;;   # write the file only (testing); no systemctl calls
    --dry-run) DRY=1; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done
case "$NAME" in *[!A-Za-z0-9_.@-]*|"") echo "bad --name" >&2; exit 2 ;; esac
case "$PORT" in *[!0-9]*|"") echo "bad --port" >&2; exit 2 ;; esac
UNIT="$UNIT_DIR/$NAME.service"

if [ "$UNINSTALL" = 1 ]; then
  if [ "$NO_SYSTEMCTL" = 0 ]; then
    systemctl --user disable --now "$NAME.service" 2>/dev/null || true
  fi
  rm -f "$UNIT"
  [ "$NO_SYSTEMCTL" = 0 ] && systemctl --user daemon-reload
  echo "removed $UNIT"
  exit 0
fi

PY="$VENV/bin/python"
[ -x "$PY" ] || { echo "ERROR: $PY not found - run scripts/setup.sh first" >&2; exit 1; }

# PATH for the service: the folders that contain opencode and node right now + the usual ones
svc_path=""
for tool in opencode node; do
  p="$(command -v "$tool" 2>/dev/null || true)"
  [ -n "$p" ] && svc_path="$svc_path:$(dirname "$(readlink -f "$p")")" && svc_path="$svc_path:$(dirname "$p")"
done
svc_path="${svc_path#:}:$HOME/.local/bin:$HOME/.opencode/bin:/usr/local/bin:/usr/bin:/bin"
svc_path="$(printf '%s' "$svc_path" | awk -v RS=: -v ORS=: '!seen[$0]++' | sed 's/:$//')"

render() {
  sed -e "s|@@PORT@@|$PORT|g" -e "s|@@PYTHON@@|$PY|g" -e "s|@@ROOT@@|$ROOT|g" \
      -e "s|@@PATH@@|$svc_path|g" -e "s|@@NAME@@|$NAME|g" "$ROOT/systemd/ai-tutor.service.template"
}

if [ "$DRY" = 1 ]; then render; exit 0; fi

mkdir -p "$UNIT_DIR"
render > "$UNIT"
echo "wrote $UNIT"
if [ "$NO_SYSTEMCTL" = 1 ]; then exit 0; fi

if ! systemctl --user show-environment >/dev/null 2>&1; then
  echo "ERROR: no systemd user session. On WSL2 add to /etc/wsl.conf:  [boot]  systemd=true  and run 'wsl --shutdown' from Windows." >&2
  exit 1
fi
systemctl --user daemon-reload
systemctl --user enable --now "$NAME.service"
sleep 2
systemctl --user --no-pager --lines=5 status "$NAME.service" || true
cat <<EOT

Installed. Useful:
  journalctl --user -u $NAME -f          logs
  systemctl --user restart $NAME         restart (e.g. after editing .env)
  scripts/install-service.sh --uninstall remove it
To keep it running when you are not logged in (Linux servers):  sudo loginctl enable-linger $USER
On WSL2 the service starts when the WSL distro starts (WSL does not start with Windows by itself - see README).
EOT
