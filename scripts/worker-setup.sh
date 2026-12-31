#!/usr/bin/env bash
# Install or update the voice worker under its own account (docs/adr/0004). Runs AS ROOT on the worker machine.
# scripts/deploy-worker.sh puts this file there, next to the code, and prints the command:
#
#   ssh -t <worker-host> 'sudo ai-tutor-worker-setup/setup.sh <sha256 of payload.tar>'
#   ssh -t <worker-host> 'sudo ai-tutor-worker-setup/setup.sh --off'          stop and disable the two services
#
# Safe to run again. No account gets passwordless root. The code comes from payload.tar, accepted only with the given
# checksum; uv is a pinned download with a pinned checksum. This file itself lies in a folder of the user who runs sudo:
# compare its checksum with the repository's before running it.
# The new services replace the running ones only after they work; otherwise the old ones are started again.
#
#   account ai-tutor-worker            no password, no shell, no extra groups
#   /opt/ai-tutor-worker/              code, venvs, Python, models; all owned by root
#   /etc/ai-tutor-worker/              settings; secret and tunnel key: root, mode 600
#   /etc/systemd/system/ai-tutor-tts-{worker,tunnel}.service
#
# If it finds the earlier setup (user services of the person who runs sudo), it takes over their tunnel key and secret,
# then removes those services and their files.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C.UTF-8
umask 022

ACCOUNT=ai-tutor-worker
PORT=8766
APP=/opt/ai-tutor-worker
ETC=/etc/ai-tutor-worker
SYSTEMD=/etc/systemd/system
WORKER=ai-tutor-tts-worker.service
TUNNEL=ai-tutor-tts-tunnel.service
UV_VERSION=0.14.0
UV_SHA256=5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9      # uv-x86_64-unknown-linux-gnu.tar.gz

STAGE="" STAGE_OWNER="" WORK="" LEGACY="" LEGACY_HOME="" LEGACY_UID="" SWITCHING=0 DONE=0 FAILED=0

say() { printf '\n==> %s\n' "$*"; }
die() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
not() { ! "$@"; }
check() {  # check "<what>" <command...>: one OK / FAIL line, the command's output is not shown
  local what="$1"
  shift
  if "$@" >/dev/null 2>&1; then echo "OK    $what"; else echo "FAIL  $what"; FAILED=$((FAILED + 1)); fi
}

# ------------------------------------------------------------------------------------------- the earlier user services
as_stage() { runuser -u "$STAGE_OWNER" -- "$@"; }        # what lies in a user's folder is read and removed as that user
as_legacy() { runuser -u "$LEGACY" -- env HOME="$LEGACY_HOME" XDG_RUNTIME_DIR="/run/user/$LEGACY_UID" "$@"; }
legacy_units() {
  [ -n "$LEGACY_HOME" ] &&
    { [ -e "$LEGACY_HOME/.config/systemd/user/$WORKER" ] || [ -e "$LEGACY_HOME/.config/systemd/user/$TUNNEL" ]; }
}
legacy_files() {
  [ -n "$LEGACY_HOME" ] &&
    { legacy_units || [ -e "$LEGACY_HOME/.config/ai-tutor-worker" ] || [ -e "$LEGACY_HOME/.local/share/ai-tutor-worker" ]; }
}
remove_legacy() {  # everything is done AS that user: root never follows a path they control
  if legacy_units; then as_legacy systemctl --user disable --now --quiet "$TUNNEL" "$WORKER" || true; fi
  as_legacy rm -f "$LEGACY_HOME/.config/systemd/user/$TUNNEL" "$LEGACY_HOME/.config/systemd/user/$WORKER"
  as_legacy systemctl --user daemon-reload || true
  as_legacy rm -rf "$LEGACY_HOME/.config/ai-tutor-worker" "$LEGACY_HOME/.local/share/ai-tutor-worker"
}

# ---------------------------------------------------------------------------------------------------------- the checks
main_pid() { systemctl show -p MainPID --value "$1"; }
healthy() {  # the worker answers with the secret (read from the file: never on a command line)
  for _ in $(seq 1 "$1"); do
    python3 -I - "$ETC/secret" "$PORT" <<'PY' && return 0
import sys, urllib.request
secret = open(sys.argv[1]).read().strip()
req = urllib.request.Request(f"http://127.0.0.1:{sys.argv[2]}/health", headers={"Authorization": f"Bearer {secret}"})
try:
    urllib.request.urlopen(req, timeout=3).read()
except Exception:
    sys.exit(1)
PY
    sleep 1
  done
  return 1
}
listens_as_worker() { grep -qF "pid=$(main_pid "$WORKER")," <<<"$(ss -lntpH "sport = :$PORT")"; }
connected() {  # the tunnel's ssh holds a connection to somewhere else than this machine
  local pid mine
  pid="$(main_pid "$TUNNEL")"
  mine="$(grep -F "pid=$pid," <<<"$(ss -tnpH state established)" || true)"
  [ "$pid" != 0 ] && [ -n "$mine" ] && grep -qv '127\.0\.0\.1:' <<<"$mine"
}
tunnel_up() {  # the same ssh stays connected: it exits at once when the key or the port is refused
  local pid
  for _ in $(seq 1 24); do      # a port the server still holds for a dead connection is freed within about 90 s
    pid="$(main_pid "$TUNNEL")"
    sleep 8
    [ "$pid" != 0 ] && [ "$(main_pid "$TUNNEL")" = "$pid" ] && connected && return 0
  done
  return 1
}

# ---------------------------------------------------------------------------------------------------- switching, going back
rollback() {
  set +e
  say "Going back to what ran before (the public server speaks by itself in the meantime)"
  systemctl disable --now --quiet "$TUNNEL" "$WORKER" 2>/dev/null
  if legacy_units; then
    as_legacy systemctl --user start "$WORKER" "$TUNNEL" && echo "$LEGACY's services were started again"
  elif [ -f "$WORK/previous/release" ]; then
    cp -p "$WORK/previous/$WORKER" "$WORK/previous/$TUNNEL" "$SYSTEMD/"
    ln -sfn "$(cat "$WORK/previous/release")" "$APP/current"
    systemctl daemon-reload
    systemctl enable --quiet "$WORKER" "$TUNNEL"
    systemctl restart "$WORKER" "$TUNNEL"
    if healthy 60; then echo "the previous release answers again"; else echo "the previous release does NOT answer"; fi
  fi
}
cleanup() {
  local rc=$? f
  trap '' INT TERM HUP
  trap - EXIT
  if [ "$DONE" != 1 ] && [ -d "$WORK/previous/etc" ]; then       # settings as they were (secret and key are kept)
    for f in "$WORK/previous/etc"/*; do [ ! -f "$f" ] || cp -p "$f" "$ETC/"; done
  fi
  [ "$SWITCHING" != 1 ] || rollback || true
  [ -z "$WORK" ] || rm -rf -- "$WORK"
  exit "$rc"
}

turn_off() {
  say "Stopping and disabling the worker and the tunnel"
  systemctl disable --now --quiet "$TUNNEL" "$WORKER" 2>/dev/null || true
  if legacy_units; then as_legacy systemctl --user disable --now --quiet "$TUNNEL" "$WORKER" || true; fi
  check "worker stopped" not systemctl is-active --quiet "$WORKER"
  check "tunnel stopped" not systemctl is-active --quiet "$TUNNEL"
  if legacy_units; then
    check "no earlier user service is running" not as_legacy systemctl --user is-active --quiet "$TUNNEL" "$WORKER"
  fi
  [ "$FAILED" = 0 ] || exit 1
}

# ------------------------------------------------------------------------------------------------------------- install
install_all() {
  local want="$1" got rel venv key host ssh_port user host_key name keep used r v
  [ "$(uname -m)" = x86_64 ] || die "only x86_64"
  local c
  for c in curl ssh ssh-keygen ss nsenter setpriv runuser python3 sha256sum systemd-run; do
    command -v "$c" >/dev/null || die "missing command: $c"
  done

  say "Checking the code"
  [ -f "$STAGE/payload.tar" ] || die "no payload.tar next to this script: run scripts/deploy-worker.sh again"
  as_stage cat -- "$STAGE/payload.tar" >"$WORK/payload.tar"   # a root-only copy: what is checked is what is used
  got="$(sha256sum "$WORK/payload.tar" | cut -d' ' -f1)"
  [ "$got" = "$want" ] || die "payload.tar does not have the expected checksum: nothing was changed"
  mkdir "$WORK/payload"
  tar -xf "$WORK/payload.tar" -C "$WORK/payload" --no-same-owner
  conf() { sed -n "s/^$1=//p" "$WORK/payload/server.conf" | head -1; }
  host="$(conf HOST)" ssh_port="$(conf PORT)" user="$(conf USER)" host_key="$(conf HOSTKEY)"
  [[ "$host" =~ ^[A-Za-z0-9][A-Za-z0-9.-]*$ && "$ssh_port" =~ ^[0-9]+$ && "$user" =~ ^[a-z][a-z0-9-]*$ &&
     "$host_key" =~ ^ssh-ed25519\ [A-Za-z0-9+/=]+$ ]] || die "bad server.conf"

  say "Account $ACCOUNT"
  id "$ACCOUNT" >/dev/null 2>&1 ||
    useradd --system --user-group --home-dir "/var/lib/$ACCOUNT" --no-create-home --shell /usr/sbin/nologin "$ACCOUNT"
  usermod --lock --shell /usr/sbin/nologin --groups '' "$ACCOUNT"
  install -d -m 755 -o root -g root "$APP" "$APP/releases" "$APP/venvs" "$APP/bin" "$APP/python" "$APP/models" "$ETC"
  APP="$(readlink -f "$APP")"                 # the clean-up below compares resolved paths

  say "Code, Python and the pinned requirements (the first time takes a few minutes)"
  if [ "$("$APP/bin/uv" --version 2>/dev/null | cut -d' ' -f2)" != "$UV_VERSION" ]; then
    curl -sSfL -o "$WORK/uv.tar.gz" \
      "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-x86_64-unknown-linux-gnu.tar.gz"
    echo "$UV_SHA256  $WORK/uv.tar.gz" | sha256sum -c --quiet - || die "uv: wrong checksum"
    tar -xzf "$WORK/uv.tar.gz" -C "$WORK" --no-same-owner
    install -m 755 "$WORK/uv-x86_64-unknown-linux-gnu/uv" "$APP/bin/uv"
  fi
  rel="$APP/releases/${want:0:16}"
  if [ ! -f "$rel/.sha256" ]; then
    rm -rf -- "$rel"
    mkdir "$rel"
    cp -R "$WORK/payload/." "$rel/"
    chmod -R u=rwX,go=rX "$rel"
  fi
  key="$(cat "$rel/requirements.txt" "$rel/requirements-optional.txt" <(echo python-3.12) | sha256sum | cut -c1-16)"
  venv="$APP/venvs/$key"
  if [ ! -f "$venv/.complete" ]; then
    rm -rf -- "$venv"
    local uv_env=(env -i PATH="$PATH" HOME="$WORK" UV_NO_CONFIG=1 UV_CACHE_DIR="$WORK/uv-cache"
                  UV_PYTHON_INSTALL_DIR="$APP/python")
    "${uv_env[@]}" "$APP/bin/uv" venv -q --python 3.12 --python-preference only-managed "$venv"
    for r in requirements.txt requirements-optional.txt; do      # wheels only: no package code runs while installing
      "${uv_env[@]}" "$APP/bin/uv" pip install -q --python "$venv/bin/python" --require-hashes --only-binary :all: \
        --link-mode copy --compile-bytecode -r "$rel/$r"
    done
    touch "$venv/.complete"
  fi
  ln -sfn "$venv" "$rel/venv"
  "$venv/bin/python" -I -S -m compileall -q "$rel/src"

  say "Voice model"
  chown -R "$ACCOUNT:$ACCOUNT" "$APP/models"                    # downloaded as the worker's account, not as root
  runuser -u "$ACCOUNT" -- env -i PATH="$PATH" HOME=/nonexistent AI_TUTOR_ENV_FILE=/dev/null \
    PYTHONDONTWRITEBYTECODE=1 "$venv/bin/python" "$rel/scripts/download_models.py" \
    --models-dir "$APP/models" --only supertonic-3 | { grep -v '%\|^ok \|^download' || true; }
  chown -R root:root "$APP/models"
  chmod -R u=rwX,go=rX "$APP/models"
  echo "$want" >"$rel/.sha256"

  say "Settings, secret and tunnel key"
  mkdir -p "$WORK/previous/etc"
  for r in env known_hosts ssh_config; do [ ! -f "$ETC/$r" ] || cp -p "$ETC/$r" "$WORK/previous/etc/"; done
  printf '%s\n' "AI_TUTOR_MODELS_DIR=$APP/models" "AI_TUTOR_STATE_DIR=/var/lib/$ACCOUNT" \
    "AI_TUTOR_TTS=supertonic:F1" "AI_TUTOR_THREADS=2" "AI_TUTOR_WORKER_HOST=127.0.0.1" \
    "AI_TUTOR_WORKER_PORT=$PORT" >"$ETC/env"
  name="$host"
  [ "$ssh_port" = 22 ] || name="[$host]:$ssh_port"
  echo "$name $host_key" >"$ETC/known_hosts"
  cat >"$ETC/ssh_config" <<CFG
Host server
    HostName $host
    Port $ssh_port
    User $user
    IdentitiesOnly yes
    IdentityAgent none
    UserKnownHostsFile $ETC/known_hosts
    GlobalKnownHostsFile /dev/null
    StrictHostKeyChecking yes
    HostKeyAlgorithms ssh-ed25519
    UpdateHostKeys no
    BatchMode yes
    ConnectTimeout 15
    ExitOnForwardFailure yes
    ServerAliveInterval 15
    ServerAliveCountMax 3
    RemoteForward 127.0.0.1:$PORT 127.0.0.1:$PORT
CFG
  chmod 644 "$ETC/env" "$ETC/known_hosts" "$ETC/ssh_config"
  take secret secret
  take tunnel_ed25519 tunnel_key
  [ -s "$ETC/secret" ] && [ -s "$ETC/tunnel_ed25519" ] ||
    die "no secret or tunnel key to use: run scripts/deploy-worker.sh again, then this script"
  ssh-keygen -y -P '' -f "$ETC/tunnel_ed25519" >"$ETC/tunnel_ed25519.pub" || die "the tunnel key is not usable"
  chmod 644 "$ETC/tunnel_ed25519.pub"

  say "Starting the services"
  if [ -L "$APP/current" ] && [ -f "$SYSTEMD/$WORKER" ] && [ -f "$SYSTEMD/$TUNNEL" ]; then
    cp -p "$SYSTEMD/$WORKER" "$SYSTEMD/$TUNNEL" "$WORK/previous/"
    readlink -f "$APP/current" >"$WORK/previous/release"
  fi
  SWITCHING=1
  install -m 644 "$rel/systemd/$WORKER" "$rel/systemd/$TUNNEL" "$SYSTEMD/"
  ln -sfn "$rel" "$APP/current"
  systemctl daemon-reload
  if legacy_units; then
    echo "stopping $LEGACY's user services"
    as_legacy systemctl --user stop "$TUNNEL" "$WORKER"
  fi
  systemctl stop "$TUNNEL" 2>/dev/null || true
  systemctl restart "$WORKER"
  if ! { healthy 90 && listens_as_worker; }; then
    journalctl -u "$WORKER" --no-pager -n 30 >&2
    die "the worker does not answer"
  fi
  echo "the worker answers"
  systemctl restart "$TUNNEL"
  if ! tunnel_up; then
    journalctl -u "$TUNNEL" --no-pager -n 15 >&2
    die "the tunnel does not stay connected"
  fi
  echo "the tunnel is connected"
  systemctl enable --quiet "$WORKER" "$TUNNEL"
  SWITCHING=0 DONE=1

  if legacy_files; then
    say "Removing $LEGACY's services, key and secret"
    remove_legacy
  fi
  # the last three releases and the venvs they use
  keep="$(ls -1dt "$APP"/releases/* | head -3; readlink -f "$APP/current")"
  for r in "$APP"/releases/*; do grep -qxF "$r" <<<"$keep" || rm -rf -- "$r"; done
  used="$(for r in "$APP"/releases/*; do readlink -f "$r/venv" || true; done)"
  for v in "$APP"/venvs/*; do grep -qxF "$v" <<<"$used" || rm -rf -- "$v"; done

  self_check
}

take() {  # take <name in $ETC> <name of the staged file>: staged, else the one installed, else the earlier setup's
  local dest="$ETC/$1" staged="$STAGE/$2" old="$LEGACY_HOME/.config/ai-tutor-worker/$1" from="" reader=as_stage
  if [ -f "$staged" ] && [ ! -L "$staged" ]; then
    from="$staged"
  elif [ ! -s "$dest" ] && [ -n "$LEGACY_HOME" ] && [ -f "$old" ] && [ ! -L "$old" ]; then
    from="$old" reader=as_legacy
  fi
  if [ -n "$from" ]; then
    (umask 077 && "$reader" cat -- "$from" >"$WORK/$1")
    if [ "$1" = secret ]; then     # nothing but a secret may become one
      [ "$(grep -cxE '[A-Za-z0-9_-]{32,128}' "$WORK/$1")" = 1 ] && [ "$(grep -c '' "$WORK/$1")" = 1 ] ||
        die "that is not a secret: $from"
    else
      ssh-keygen -y -P '' -f "$WORK/$1" >/dev/null 2>&1 || die "that is not a key without a passphrase: $from"
    fi
    install -m 600 -o root -g root "$WORK/$1" "$dest"
    as_stage rm -f -- "$staged"
  fi
  [ ! -e "$dest" ] || { chown root:root "$dest" && chmod 600 "$dest"; }
}

# ---------------------------------------------------------------------------------------------------------- self-check
ns() { local pid="$1"; shift; nsenter --target "$pid" --mount --pid -- "$@"; }      # root, seeing what the service sees
ns_user() { local pid="$1"; shift; ns "$pid" setpriv --reuid="$ACCOUNT" --regid="$ACCOUNT" --clear-groups -- "$@"; }
hidden() {  # <pid> <folder>: empty for the service, even for root
  local out
  [ -d "$2" ] || return 0
  out="$(ns "$1" ls -A "$2")" && [ -z "$out" ]
}
replaced() {  # the service sees something else at that path
  local inside
  [ -e "$2" ] || return 0
  inside="$(ns "$1" stat -c %d:%i "$2")" && [ -n "$inside" ] && [ "$inside" != "$(stat -c %d:%i "$2")" ]
}
kept_apart() {  # <pid> <other unit>: that unit's credential is not reachable, directly or through /proc
  ns_user "$1" sh -c '! cat /run/credentials/"$1"/* /proc/[0-9]*/root/run/credentials/"$1"/* 2>/dev/null | grep -q .' - "$2"
}
has_address_filter() { [ -n "$(systemctl show -p IPAddressDeny --value "$1")" ]; }
network_filter_works() {  # a service limited to loopback cannot send to an outside (documentation) address
  systemd-run --quiet --wait --collect -p DynamicUser=yes -p IPAddressDeny=any -p IPAddressAllow=localhost \
    /usr/bin/python3 -I -c '
import socket, sys
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.sendto(b"x", ("127.0.0.1", 9))
try:
    s.sendto(b"x", ("192.0.2.1", 9))
except PermissionError:
    sys.exit(0)
sys.exit(1)'
}
runs_as_account() { [ "$(stat -c %u "/proc/$(main_pid "$1")")" = "$(id -u "$ACCOUNT")" ]; }

self_check() {
  say "Self-check"
  local u pid
  check "account has no password" test "$(passwd -S "$ACCOUNT" | cut -d' ' -f2)" = L
  check "account has no shell" test "$(getent passwd "$ACCOUNT" | cut -d: -f7)" = /usr/sbin/nologin
  check "account is in no other group (no sudo, no docker)" test "$(id -nG "$ACCOUNT")" = "$ACCOUNT"
  for u in "$WORKER" "$TUNNEL"; do
    pid="$(main_pid "$u")"
    check "$u: active" systemctl is-active --quiet "$u"
    check "$u: starts at boot" systemctl is-enabled --quiet "$u"
    check "$u: runs as $ACCOUNT" runs_as_account "$u"
    check "$u: sandbox can be inspected" ns_user "$pid" test -r "$ETC/ssh_config"
    check "$u: no home folders" hidden "$pid" /home
    check "$u: no Plane data" hidden "$pid" /opt/plane
    check "$u: no Docker data" hidden "$pid" /var/lib/docker
    check "$u: no Docker socket" replaced "$pid" /run/docker.sock
    check "$u: cannot read the secret or key file" \
      ns_user "$pid" sh -c '! test -r "$1" && ! test -r "$2"' - "$ETC/secret" "$ETC/tunnel_ed25519"
    check "$u: cannot change the code" ns_user "$pid" sh -c 'test -d "$1" && ! test -w "$1"' - "$APP/current/src"
    check "$u: has a network filter" has_address_filter "$u"
    check "$u: cannot reach the other service's secret or key" \
      kept_apart "$pid" "$([ "$u" = "$WORKER" ] && echo "$TUNNEL" || echo "$WORKER")"
  done
  check "secret and tunnel key are root's, mode 600" \
    test "$(stat -c '%U:%a' "$ETC/secret" "$ETC/tunnel_ed25519" | sort -u)" = root:600
  check "worker answers with the secret" healthy 3
  check "worker refuses a request without it" \
    test "$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "http://127.0.0.1:$PORT/health")" = 401
  check "port $PORT listens on loopback only" \
    test "$(ss -lntH "sport = :$PORT" | awk '{ print $4 }')" = "127.0.0.1:$PORT"
  check "tunnel connected to the server" connected
  check "network filter is enforced on this machine" network_filter_works
  check "memory limit 2 GB" test "$(systemctl show -p MemoryMax --value "$WORKER")" = 2147483648
  check "CPU limit 4 threads" test "$(systemctl show -p CPUQuotaPerSecUSec --value "$WORKER")" = 4s
  check "no earlier user services or files left" not legacy_files
  if [ "$FAILED" != 0 ]; then
    printf '\nSELF-CHECK: FAIL (%s)\n' "$FAILED"
    exit 1
  fi
  printf '\nSELF-CHECK: OK\n'
  echo "Now check from the server's side: scripts/deploy-worker.sh <worker-host> <server-host> --status"
}

main() {
  [ "$(id -u)" = 0 ] || die "run it with sudo"
  [ $# = 1 ] && [[ "$1" = --off || "$1" =~ ^[0-9a-f]{64}$ ]] || die "usage: setup.sh <sha256 of payload.tar> | --off"
  STAGE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  cd /
  LEGACY="${SUDO_USER:-}"
  if [ -n "$LEGACY" ] && [ "$LEGACY" != root ] && [ "$LEGACY" != "$ACCOUNT" ]; then
    LEGACY_HOME="$(getent passwd "$LEGACY" | cut -d: -f6)"
    LEGACY_UID="$(id -u "$LEGACY")"
    [[ "$LEGACY_HOME" = /?* ]] || die "no home folder for $LEGACY"
  fi
  STAGE_OWNER="$(stat -c %U "$STAGE")"
  exec 9>/run/ai-tutor-worker-setup.lock
  flock -n 9 || die "another run is in progress"
  if [ "$1" = --off ]; then
    turn_off
    return
  fi
  WORK="$(mktemp -d /var/tmp/ai-tutor-setup.XXXXXX)"
  trap cleanup EXIT
  trap 'exit 130' INT TERM HUP
  trap '' PIPE
  install_all "$1"
}

main "$@"; exit
