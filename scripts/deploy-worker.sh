#!/usr/bin/env bash
# Make a second computer the permanent voice worker of the public server (docs/adr/0004). Run scripts/deploy-vps.sh first.
#
#   scripts/deploy-worker.sh <worker-host> <server-host>            configure the server, put the code on the worker
#   scripts/deploy-worker.sh <worker-host> <server-host> --status   what runs, and whether the server reaches it
#   scripts/deploy-worker.sh <worker-host> <server-host> --off      the server stops using it; run a deploy to go back on
#
# <worker-host>: ssh name of the worker machine, any user; no root is needed by this script.
# <server-host>: ssh name of the public server, as root. Its sshd is not reconfigured.
#
# Installing or updating the worker itself needs root on that machine. This script only puts the files there and prints
# the command for its owner (scripts/worker-setup.sh says what it does):
#
#   ssh -t <worker-host> 'sudo ai-tutor-worker-setup/setup.sh <checksum>'
#
# On the server:
#   account aivoicetunnel          no shell; its key may only listen on 127.0.0.1:8766
#   /etc/ai-tutor/worker-secret    the shared secret (mode 600, user ai-tutor)
#   /etc/ai-tutor/worker.env       the app's worker settings, also merged into /etc/ai-tutor/env
#
# A secret or key that has to travel goes over SSH: never on a command line, never printed. To replace them, delete
# /etc/ai-tutor-worker/{secret,tunnel_ed25519} on the worker (root) and /etc/ai-tutor/worker-secret on the server, then
# deploy and run the setup again.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT=8766
TIMEOUT=6                       # seconds the app waits for one sentence before it speaks it itself
ACCOUNT=aivoicetunnel
CONF=/etc/ai-tutor
SETUP=ai-tutor-worker-setup     # folder in the home of the ssh user on the worker

die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
say() { printf '\n==> %s\n' "$*"; }
usage() { sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; }

[ $# -ge 2 ] && [ $# -le 3 ] || { usage >&2; exit 2; }
WORKER="$1" SERVER="$2"
for h in "$WORKER" "$SERVER"; do case "$h" in -*|"") die "bad ssh host" ;; esac; done
case "${3:-}" in
  "") MODE=deploy ;;
  --status) MODE=status ;;
  --off) MODE=off ;;
  *) usage >&2; exit 2 ;;
esac

server_lib() {
  cat <<EOF
set -euo pipefail
umask 077
PORT=$PORT TIMEOUT=$TIMEOUT ACCOUNT=$ACCOUNT CONF=$CONF
EOF
  cat <<'EOF'
say() { printf '\n==> %s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
ACCOUNT_HOME=/var/lib/$ACCOUNT
merge_env() {  # env = env without the worker's lines + worker.env (when there is one). Fails when nothing changed.
  local tmp
  tmp="$(mktemp "$CONF/env.XXXXXX")"
  { grep -v '^AI_TUTOR_WORKER_' "$CONF/env" || true; [ ! -f "$CONF/worker.env" ] || cat "$CONF/worker.env"; } >"$tmp"
  if cmp -s "$tmp" "$CONF/env"; then rm -f "$tmp"; return 1; fi
  chown ai-tutor:ai-tutor "$tmp" && chmod 600 "$tmp" && mv "$tmp" "$CONF/env"
}
restart_app() {
  local i
  say "Restarting ai-tutor on the server"
  systemctl restart ai-tutor
  for i in $(seq 1 60); do
    [ "$(curl -s -o /dev/null -w '%{http_code}' -H 'Accept: text/html' http://127.0.0.1:8765/)" = 401 ] && return 0
    sleep 2
  done
  die "ai-tutor does not answer after the restart: journalctl -u ai-tutor"
}
key_line() {  # key_line <options> <public key>: what the tunnel account accepts. root's files: it cannot change them
  id "$ACCOUNT" >/dev/null 2>&1 ||
    useradd --system --user-group --home-dir "$ACCOUNT_HOME" --no-create-home --shell /usr/sbin/nologin "$ACCOUNT"
  install -d -m 755 -o root -g root "$ACCOUNT_HOME" "$ACCOUNT_HOME/.ssh"
  printf '%s %s\n' "$1" "$2" >"$ACCOUNT_HOME/.ssh/authorized_keys.new"
  chmod 644 "$ACCOUNT_HOME/.ssh/authorized_keys.new"
  mv "$ACCOUNT_HOME/.ssh/authorized_keys.new" "$ACCOUNT_HOME/.ssh/authorized_keys"
}
listening() { grep -q '127\.0\.0\.1:' <<<"$(ss -lntpH "sport = :$PORT")"; }
reaches() {  # the app's own client, as the app's user with the app's settings, asks the worker through the tunnel
  local app=/opt/ai-tutor/current
  (cd "$app" && runuser -u ai-tutor -- env AI_TUTOR_ENV_FILE="$CONF/env" PYTHONPATH="$app/src" \
     PYTHONDONTWRITEBYTECODE=1 "$app/venv/bin/python" -c \
     'import sys; from ai_tutor import tts; sys.exit(0 if tts.remote().health() else 1)')
}
EOF
}

# In braces: bash reads the script whole before any command in it can eat the rest.
on_server() { { server_lib; echo '{'; cat; echo '}'; } | ssh -o BatchMode=yes "$SERVER" bash -s -- "$@"; }
on_worker() { ssh -o BatchMode=yes "$WORKER" "$@"; }

if [ "$MODE" = status ]; then
  say "Server"
  on_server <<'EOF' || echo "cannot ask the server"
echo "app settings:"; grep '^AI_TUTOR_WORKER_' "$CONF/env" | sed 's/^/  /' || echo "  none: the worker is off"
ss -lntpH "sport = :$PORT" | awk '{print "tunnel port: " $4 " " $NF}' | grep . || echo "tunnel port: nothing listens"
if grep -q '^AI_TUTOR_WORKER_URL=' "$CONF/env"; then
  if reaches 2>/dev/null; then echo "server -> worker: OK"; else echo "server -> worker: NOT reachable (the app speaks itself)"; fi
fi
journalctl -u ai-tutor --no-pager -o short --since -1d | grep -F '[voice] remote' | tail -3 || true
EOF
  say "Worker"
  on_worker bash -s <<'EOF' || echo "cannot ask the worker (switched off, or not reachable from here)"
{
for u in ai-tutor-tts-worker ai-tutor-tts-tunnel; do
  echo "$u: $(systemctl is-active $u 2>/dev/null || true), $(systemctl is-enabled $u 2>/dev/null || true)"
  if systemctl --user is-active --quiet $u 2>/dev/null; then echo "  (still runs as a user service of $(id -un))"; fi
done
echo "installed: $(cut -c1-16 /opt/ai-tutor-worker/current/.sha256 2>/dev/null || echo 'not installed under its own account')"
code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 http://127.0.0.1:8766/health || true)"
if [ "$code" = 401 ]; then echo "port 8766: the worker listens and asks for the secret"; else echo "port 8766: no worker"; fi
journalctl -u ai-tutor-tts-worker --no-pager -n 200 -o short 2>/dev/null | grep -F 'worker synth' | tail -5 || true
}
EOF
  exit 0
fi

if [ "$MODE" = off ]; then
  say "Server: the app stops using the worker"
  on_server <<'EOF'
rm -f "$CONF/worker.env"
if merge_env; then restart_app; else echo "the app was not using it"; fi
keys="$ACCOUNT_HOME/.ssh/authorized_keys"
if [ -f "$keys" ]; then       # the key still logs in (so nothing piles up failed logins) but may no longer forward
  key_line 'restrict,command="/bin/false"' "$(grep -o 'ssh-ed25519 .*' "$keys")"
  pkill -u "$ACCOUNT" || true
fi
echo "off"
EOF
  printf '\nThe services on the worker still run and can no longer reach the server. To stop them too (its owner):\n'
  printf "  ssh -t %s 'sudo %s/setup.sh --off'\n" "$WORKER" "$SETUP"
  exit 0
fi

# ------------------------------------------------------------------------------------------------ deploy
cd "$ROOT"
LOCAL="$(mktemp -d)"
trap 'rm -rf -- "$LOCAL"' EXIT

# where the worker connects to: what `ssh <server-host>` means on this computer
address="$(ssh -G "$SERVER" </dev/null 2>/dev/null)"
HOST="$(awk '$1 == "hostname" { print $2 }' <<<"$address")"
SSH_PORT="$(awk '$1 == "port" { print $2 }' <<<"$address")"
[[ "$HOST" =~ ^[A-Za-z0-9][A-Za-z0-9.-]*$ && "$SSH_PORT" =~ ^[0-9]+$ ]] || die "cannot work out the server's SSH address"

say "Checking both machines"
on_server <<'EOF'
[ -f "$CONF/env" ] && [ -x /opt/ai-tutor/current/venv/bin/python ] || die "deploy the app first: scripts/deploy-vps.sh"
grep -qx 'AI_TUTOR_TTS=supertonic:.*' "$CONF/env" || die "the app's voice is not Supertonic, the only engine of the worker"
effective="$(sshd -T)"
grep -qE '^allowtcpforwarding (yes|remote)$' <<<"$effective" || die "sshd does not allow remote forwarding (not changed here)"
grep -qx 'clientaliveinterval 0' <<<"$effective" &&
  echo "warn sshd has no ClientAliveInterval: after a network drop the port can stay taken for a long time"
echo "server ok"
EOF
on_worker 'for c in python3 curl ssh ssh-keygen ss nsenter systemctl; do command -v $c >/dev/null || { echo "missing: $c"; exit 1; }; done
  [ "$(uname -m)" = x86_64 ] || { echo "only x86_64"; exit 1; }; echo "worker ok"' || die "the worker machine will not do"

say "Packing the code"
mkdir "$LOCAL/code"
# tracked and new files, never ignored ones (.env, state/, models/)
git ls-files -z --cached --others --exclude-standard -- src requirements.txt requirements-optional.txt \
    scripts/download_models.py scripts/models.manifest.json systemd/ai-tutor-tts-worker.service systemd/ai-tutor-tts-tunnel.service \
    LICENSE THIRD_PARTY_NOTICES.md |
  tar --null -T - -cf - | tar -xf - -C "$LOCAL/code"
# the host key comes over the already trusted root connection, not from a scan
host_key="$(ssh -o BatchMode=yes "$SERVER" 'cat /etc/ssh/ssh_host_ed25519_key.pub' | awk '{ print $1 " " $2 }')"
[[ "$host_key" =~ ^ssh-ed25519\ [A-Za-z0-9+/=]+$ ]] || die "cannot read the server's host key"
printf '%s\n' "HOST=$HOST" "PORT=$SSH_PORT" "USER=$ACCOUNT" "HOSTKEY=$host_key" >"$LOCAL/code/server.conf"
# same content, same checksum
tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner --mode=u=rwX,go=rX -C "$LOCAL/code" \
    -cf "$LOCAL/payload.tar" .
payload_sha="$(sha256sum "$LOCAL/payload.tar" | cut -d' ' -f1)"
setup_sha="$(sha256sum scripts/worker-setup.sh | cut -d' ' -f1)"

say "Worker: putting the files in ~/$SETUP"
on_worker "umask 077 && mkdir -p $SETUP && chmod 700 $SETUP && rm -f $SETUP/setup.sh &&
  cat >$SETUP/setup.sh && chmod 500 $SETUP/setup.sh" <scripts/worker-setup.sh
on_worker "umask 077 && cat >$SETUP/payload.tar" <"$LOCAL/payload.tar"

say "Server: the secret, the account of the tunnel and the app's settings"
# "unsent" marks a secret the worker may not have yet: set when it is made, cleared once the server reaches the worker
unsent="$(on_server <<'EOF'
if [ -s "$CONF/worker-secret" ]; then
  [ ! -e "$CONF/worker-secret.unsent" ] || echo unsent
  exit 0
fi
touch "$CONF/worker-secret.unsent"
python3 -c 'import secrets; print(secrets.token_urlsafe(32))' >"$CONF/worker-secret.new"
chown ai-tutor:ai-tutor "$CONF/worker-secret.new"
mv "$CONF/worker-secret.new" "$CONF/worker-secret"
echo unsent
EOF
)"
# The worker gets the server's secret only when it has none of its own (or may have an older one).
if [ "$unsent" = unsent ] ||
   ! on_worker 'test -s /etc/ai-tutor-worker/secret || test -s .config/ai-tutor-worker/secret'; then
  ssh -o BatchMode=yes "$SERVER" "cat $CONF/worker-secret" | on_worker "umask 077 && cat >$SETUP/secret"
  echo "the secret is staged for the setup"
fi
# The key that will be in use after the next setup: a staged one, else the installed one, else the earlier setup's.
# A .pub file counts only next to its private key.
public_key="$(on_worker "if [ -s $SETUP/tunnel_key ]; then ssh-keygen -y -P '' -f $SETUP/tunnel_key
  elif [ -s /etc/ai-tutor-worker/tunnel_ed25519 ]; then cat /etc/ai-tutor-worker/tunnel_ed25519.pub
  elif [ -s .config/ai-tutor-worker/tunnel_ed25519 ]; then cat .config/ai-tutor-worker/tunnel_ed25519.pub
  fi")"
if [ -z "$public_key" ]; then
  ssh-keygen -q -t ed25519 -N '' -C ai-tutor-tts-tunnel -f "$LOCAL/tunnel_key"
  on_worker "umask 077 && cat >$SETUP/tunnel_key" <"$LOCAL/tunnel_key"
  public_key="$(cat "$LOCAL/tunnel_key.pub")"
  echo "a new tunnel key is staged for the setup"
fi
public_key="$(awk '{ print $1 " " $2 }' <<<"$public_key")"
[[ "$public_key" =~ ^ssh-ed25519\ [A-Za-z0-9+/=]+$ ]] || die "unexpected public key on the worker"
on_server "$(base64 -w0 <<<"$public_key ai-tutor-tts-tunnel")" <<'EOF'
# restrict = nothing; port-forwarding gives forwarding back, permitlisten / permitopen narrow it: one port to listen on,
# and as the only allowed destination a port where nothing listens (so no -L, -D or -W to anything)
key_line "restrict,port-forwarding,permitlisten=\"127.0.0.1:$PORT\",permitopen=\"127.0.0.1:1\",command=\"/bin/false\"" \
  "$(base64 -d <<<"$1")"
printf '%s\n' "AI_TUTOR_WORKER_URL=http://127.0.0.1:$PORT" "AI_TUTOR_WORKER_SECRET_FILE=$CONF/worker-secret" \
  "AI_TUTOR_WORKER_TIMEOUT=$TIMEOUT" >"$CONF/worker.env"
# the app reads the secret once: a secret newer than the running process needs a restart too
pid="$(systemctl show -p MainPID --value ai-tutor)"
running_for="$(ps -o etimes= -p "$pid" | tr -d ' ')"
if merge_env || [ "$(($(date +%s) - $(stat -c %Y "$CONF/worker-secret")))" -lt "${running_for:-0}" ]; then
  restart_app
else
  echo "settings unchanged, no restart"
fi
EOF

installed="$(on_worker 'cat /opt/ai-tutor-worker/current/.sha256 2>/dev/null' || true)"
enabled="$(on_worker 'systemctl is-enabled ai-tutor-tts-worker ai-tutor-tts-tunnel 2>/dev/null' | grep -cx enabled || true)"
if [ "$installed" = "$payload_sha" ] && [ "$enabled" = 2 ]; then
  say "The worker has this code already"
  on_server <<'EOF'
for i in $(seq 1 40); do       # a port still held for an old, dead connection is freed within about 90 s
  if listening && reaches 2>/dev/null; then
    rm -f "$CONF/worker-secret.unsent"
    echo "the server reaches the worker through the tunnel"
    exit 0
  fi
  sleep 3
done
die "the server does not reach the worker: on the worker, journalctl -u ai-tutor-tts-tunnel"
EOF
  on_worker "rm -f $SETUP/secret $SETUP/tunnel_key"
else
  say "NEXT, for the owner of the worker machine (asks for the sudo password)"
  cat <<EOF
  ssh -t $WORKER 'sha256sum $SETUP/setup.sh'          must print $setup_sha
  ssh -t $WORKER 'sudo $SETUP/setup.sh $payload_sha'
Until then the server speaks by itself, or uses the worker that runs now.
EOF
fi
