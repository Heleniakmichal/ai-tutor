#!/usr/bin/env bash
# Deploy ai-tutor to a Linux server (Ubuntu 24.04, root over SSH) as the public server of docs/adr/0007.
#
#   scripts/deploy-vps.sh <ssh-host> <public-host>   deploy the working tree (also the first time)
#   scripts/deploy-vps.sh <ssh-host> --rollback      go back to the release that ran before the last deploy
#   scripts/deploy-vps.sh <ssh-host> --status        what is deployed and whether it answers
#
# The server listens on 127.0.0.1:8765 only. This script does not touch cloudflared, nginx, sshd, the firewall or the
# database. Installing the tunnel: docs/operations.md, "The public server".
#
# On the server:
#   /opt/ai-tutor/releases/<time>-<commit>/  code; `current` and `previous` are symlinks to releases (the last 3 are kept)
#   /opt/ai-tutor/venvs/<hash>/              one venv per version of the pinned requirements
#   /opt/ai-tutor/models/                    speech models, SHA-256 verified
#   /etc/ai-tutor/env                        settings and secrets (mode 600)
#   /var/lib/ai-tutor/                       state (token, password hash, usage, unsent database writes)
#
# Settings and secrets are copied from this computer's .env and state folder ONLY when the server has none yet, over the
# SSH connection (never on a command line, never printed). To change them later, edit /etc/ai-tutor/env on the server,
# or remove it there and deploy again. A rollback restores code, venv and unit file, not settings or state.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP=/opt/ai-tutor
CONF=/etc/ai-tutor
STATE=/var/lib/ai-tutor

die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
say() { printf '\n==> %s\n' "$*"; }
usage() { sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; }

[ $# -eq 2 ] || { usage >&2; exit 2; }
TARGET="$1"
case "$TARGET" in -*|"") die "bad ssh host" ;; esac
MODE=deploy
PUBLIC_HOST=""
case "$2" in
  --rollback) MODE=rollback ;;
  --status) MODE=status ;;
  -*) usage >&2; exit 2 ;;
  *) PUBLIC_HOST="$2"
     [[ "$PUBLIC_HOST" =~ ^[a-z0-9-]+(\.[a-z0-9-]+)+$ ]] || die "not a plain lower-case host name: $PUBLIC_HOST" ;;
esac

# Shell functions that run on the server (prepended to every remote script).
remote_lib() {
  cat <<EOF
set -euo pipefail
umask 022
APP=\$(readlink -f $APP) CONF=$CONF STATE=$STATE
EOF
  cat <<'EOF'
say() { printf '\n==> %s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
answers() {  # a working server: our service holds the port and shows the sign-in page (401) with the public-mode headers
  local i head
  for i in $(seq 1 60); do
    head="$(curl -s -D - -o /dev/null -H 'Accept: text/html' http://127.0.0.1:8765/ || true)"
    grep -q '^HTTP/1.1 401' <<<"$head" && grep -qi '^strict-transport-security:' <<<"$head" &&
      ss -lntpH 'sport = :8765' | grep -q "pid=$(systemctl show -p MainPID --value ai-tutor)," && return 0
    sleep 2
  done
  return 1
}
activate() {  # activate <release dir>: point `current` at it, install its unit, restart, check
  # (callers test the result, which switches `set -e` off in here: every step says `|| return 1` itself)
  grep -q AI_TUTOR_PUBLIC_MODE "$1/src/ai_tutor/config.py" ||
    die "$1 has no public mode: it would treat visitors from the internet with the private rules"
  ln -sfn "$1" "$APP/current.new" || return 1
  mv -T "$APP/current.new" "$APP/current" || return 1
  [ "$(readlink -f "$APP/current")" = "$1" ] || return 1
  install -m 644 "$1/systemd/ai-tutor-vps.service" /etc/systemd/system/ai-tutor.service || return 1
  systemctl daemon-reload || return 1
  systemctl enable --quiet ai-tutor || return 1
  systemctl restart ai-tutor || return 1
  answers
}
EOF
}

remote() {  # remote <args...>, the script on stdin. In braces: bash reads it whole, so no command in it can eat the rest
  { remote_lib; echo '{'; cat; echo '}'; } | ssh -o BatchMode=yes "$TARGET" bash -s -- "$@"
}

if [ "$MODE" = status ]; then
  remote <<'EOF'
echo "current:  $(readlink "$APP/current" || echo none)"
echo "previous: $(readlink "$APP/previous" || echo none)"
systemctl --no-pager --lines=0 status ai-tutor || true
answers && echo "answers on 127.0.0.1:8765" || echo "does NOT answer"
EOF
  exit 0
fi

if [ "$MODE" = rollback ]; then
  remote <<'EOF'
[ -L "$APP/previous" ] || die "there is no previous release"
old="$(readlink -f "$APP/current")" back="$(readlink -f "$APP/previous")"
[ -d "$back" ] && [ "$back" != "$old" ] || die "there is no other release to go back to"
say "Rolling back to $(basename "$back")"
activate "$back" || die "the previous release does not answer either: journalctl -u ai-tutor"
ln -sfn "$old" "$APP/previous"
echo "done; run --rollback again to return to $(basename "$old")"
EOF
  exit 0
fi

# ------------------------------------------------------------------------------------------------ deploy
cd "$ROOT"
commit="$(git rev-parse --short HEAD)"
[ -z "$(git status --porcelain)" ] || commit="$commit-dirty"
RELEASE="$(date -u +%Y%m%d-%H%M%S)-$commit"

say "Preparing the server"
remote <<'EOF'
if ! python3 -c 'import ensurepip' 2>/dev/null; then
  NEEDRESTART_SUSPEND=1 DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-upgrade python3-venv
fi
id ai-tutor >/dev/null 2>&1 || useradd --system --home-dir "$STATE" --no-create-home --shell /usr/sbin/nologin ai-tutor
install -d -m 755 "$APP" "$APP/releases" "$APP/venvs" "$APP/models"
install -d -m 750 -o root -g ai-tutor "$CONF"
install -d -m 700 -o ai-tutor -g ai-tutor "$STATE"
EOF

say "Uploading release $RELEASE"
# only what the server needs; tracked and new files, never ignored ones (.env, state/, models/)
git ls-files -z --cached --others --exclude-standard -- src web scripts systemd requirements.txt requirements-optional.txt \
    LICENSE THIRD_PARTY_NOTICES.md |
  tar --null -T - -cf - |
  ssh -o BatchMode=yes "$TARGET" "umask 022 && mkdir $APP/releases/$RELEASE && tar --no-same-owner -xf - -C $APP/releases/$RELEASE"

say "Installing the pinned requirements and the speech models"
remote "$RELEASE" <<'EOF'
rel="$APP/releases/$1"
key="$(cat "$rel/requirements.txt" "$rel/requirements-optional.txt" <(python3 --version) | sha256sum | cut -c1-16)"
venv="$APP/venvs/$key"
if [ ! -f "$venv/.complete" ]; then
  rm -rf "$venv"
  python3 -m venv "$venv"
  "$venv/bin/python" -m pip install -q --no-cache-dir --disable-pip-version-check --require-hashes -r "$rel/requirements.txt"
  "$venv/bin/python" -m pip install -q --no-cache-dir --disable-pip-version-check --require-hashes -r "$rel/requirements-optional.txt"
  touch "$venv/.complete"
fi
ln -sfn "$venv" "$rel/venv"
"$venv/bin/python" -m compileall -q "$rel/src"
AI_TUTOR_ENV_FILE=/dev/null "$venv/bin/python" "$rel/scripts/download_models.py" --models-dir "$APP/models" \
  --only whisper-small.en --only supertonic-3 --only stt-browser --only tts-test --only stt-test --only piper:en_GB-alba-medium
EOF

has() {  # has <file on the server>: "yes"/"no"; a failing connection stops the script instead of reading as "no"
  ssh -o BatchMode=yes "$TARGET" "if [ -f $1 ]; then echo yes; else echo no; fi"
}
found="$(has $CONF/env)"
if [ "$found" = no ]; then
  say "First deploy: copying the settings and secrets the server needs (not shown)"
  [ -f "$ROOT/.env" ] || die "no .env in $ROOT to copy the API key from"
  # built completely before anything is sent: a failure here leaves no half-written settings on the server
  settings="$(python3 - "$ROOT/.env" "$PUBLIC_HOST" <<'EOF'
import sys
from urllib.parse import urlsplit, urlunsplit

values = {}
for line in open(sys.argv[1], encoding="utf-8"):
    key, sep, value = line.strip().partition("=")
    if sep and not key.startswith("#"):
        value = value.strip()
        if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
if not values.get("AI_TUTOR_ANTHROPIC_API_KEY"):
    sys.exit("ERROR: AI_TUTOR_ANTHROPIC_API_KEY is not set in .env")
out = {
    "AI_TUTOR_AGENT": "api",
    "AI_TUTOR_PUBLIC_MODE": "cloudflare",
    "AI_TUTOR_PUBLIC_HOST": sys.argv[2],
    "AI_TUTOR_STATE_DIR": "/var/lib/ai-tutor",
    "AI_TUTOR_MODELS_DIR": "/opt/ai-tutor/models",
    "AI_TUTOR_TTS": "supertonic:F1",
    "AI_TUTOR_FALLBACK_VOICE": "en_GB-alba-medium",
    "AI_TUTOR_DEVICE_STT": "1",
    "AI_TUTOR_THREADS": "2",
    "AI_TUTOR_ANTHROPIC_API_KEY": values["AI_TUTOR_ANTHROPIC_API_KEY"],
}
url = values.get("AI_TUTOR_DATABASE_URL")
if url:      # here the database is behind an SSH tunnel on a local port; on the server it is on its own port 5432
    u = urlsplit(url)
    credentials, _, address = u.netloc.rpartition("@")
    if address.rsplit(":", 1)[0] not in ("127.0.0.1", "localhost"):
        sys.exit("ERROR: AI_TUTOR_DATABASE_URL does not point at 127.0.0.1: set it on the server by hand")
    netloc = (credentials + "@" if credentials else "") + address.rsplit(":", 1)[0] + ":5432"
    out["AI_TUTOR_DATABASE_URL"] = urlunsplit(u._replace(netloc=netloc))
print("".join(f"{k}={v}\n" for k, v in out.items()) + "# end")
EOF
)"
  printf '%s\n' "$settings" | ssh -o BatchMode=yes "$TARGET" "umask 077 && cat > $CONF/env.new &&
    [ \"\$(tail -n 1 $CONF/env.new)\" = '# end' ] && chown ai-tutor:ai-tutor $CONF/env.new && mv $CONF/env.new $CONF/env"
fi

# sign-in: the same token and password as on this computer, unless the server already has its own
files=()
for f in voice-call-token voice-call-password voice-call-cookie-epoch; do
  [ -f "$ROOT/state/$f" ] && files+=("$f")
done
found="$(has $STATE/voice-call-token)"
if [ "${#files[@]}" -gt 0 ] && [ "$found" = no ]; then
  say "Copying the sign-in token and password hash (not shown)"
  tar -C "$ROOT/state" -cf - "${files[@]}" |
    ssh -o BatchMode=yes "$TARGET" "umask 077 && d=\$(mktemp -d $STATE/incoming.XXXXXX) && tar --no-same-owner -xf - -C \$d &&
      chown ai-tutor:ai-tutor \$d/* && chmod 600 \$d/* &&
      for f in voice-call-cookie-epoch voice-call-password voice-call-token; do [ ! -f \$d/\$f ] || mv \$d/\$f $STATE/ || exit 1; done &&
      rmdir \$d"     # the token last: while it is missing, the next deploy copies all of them again
fi

say "Checking and starting"
remote "$RELEASE" "$PUBLIC_HOST" <<'EOF'
# a voice worker set up by scripts/deploy-worker.sh stays configured, also when the settings file was made anew
if [ -f "$CONF/worker.env" ] && ! grep -q '^AI_TUTOR_WORKER_URL=' "$CONF/env"; then
  cat "$CONF/worker.env" >>"$CONF/env"
fi
rel="$APP/releases/$1"
grep -qx "AI_TUTOR_PUBLIC_HOST=$2" "$CONF/env" || die "$CONF/env names another public host than $2: edit it there first"
grep -qx "AI_TUTOR_PUBLIC_MODE=cloudflare" "$CONF/env" || die "$CONF/env does not set AI_TUTOR_PUBLIC_MODE=cloudflare"
(cd "$rel" && runuser -u ai-tutor -- env AI_TUTOR_ENV_FILE="$CONF/env" PYTHONPATH="$rel/src" PYTHONDONTWRITEBYTECODE=1 \
  "$rel/venv/bin/python" -m ai_tutor --check) || die "the check failed; nothing was switched"
old=""     # (readlink -f names a path that does not exist yet, so ask for the link first)
if [ -L "$APP/current" ]; then old="$(readlink -f "$APP/current")"; fi
if ! activate "$rel"; then
  journalctl -u ai-tutor --no-pager -n 30 >&2
  if [ -n "$old" ] && [ -d "$old" ]; then
    activate "$old" && die "the new release did not answer: went back to $(basename "$old")"
  fi
  systemctl stop ai-tutor
  die "the new release did not answer and there is nothing to go back to: the service is stopped"
fi
if [ -n "$old" ] && [ -d "$old" ] && [ "$old" != "$rel" ]; then
  ln -sfn "$old" "$APP/previous"
fi
# keep the last three releases (and what `current` / `previous` point at), and only the venvs they use
keep="$(ls -1d "$APP"/releases/* | sort | tail -3; readlink -f "$APP/current"; readlink -f "$APP/previous" || true)"
for r in "$APP"/releases/*; do grep -qxF "$r" <<<"$keep" || rm -rf -- "$r"; done
used="$(for r in "$APP"/releases/*; do readlink -f "$r/venv" || true; done)"
for v in "$APP"/venvs/*; do grep -qxF "$v" <<<"$used" || rm -rf -- "$v"; done
echo "running: $(basename "$rel")"
EOF
