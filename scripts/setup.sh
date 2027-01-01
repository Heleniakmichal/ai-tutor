#!/usr/bin/env bash
# One-shot setup for ai-tutor on a Linux box / WSL2 Ubuntu (systemd user session optional).
#
#   scripts/setup.sh                       # venv in ./.venv, models in ./models, agent installed, checks run
#   scripts/setup.sh --models-dir ~/tutor-models --from-models ~/old-models
#   scripts/setup.sh --context-dir ~/notes # enable the optional read-only context project (docs/configuration.md)
#   scripts/setup.sh --help
#
# What it does (idempotent - safe to re-run):
#   1. creates the venv (uv if installed, otherwise python -m venv) and installs the hash-pinned requirements.txt (--require-hashes)
#   2. downloads the speech models (server and in-browser) with SHA-256 verification (scripts/download_models.py)
#   3. writes .env (only if it does not exist yet) from the options you passed
#   4. renders + installs the READ-ONLY OpenCode agent from agents/ai-tutor-voice.md.template
#   5. runs `python -m ai_tutor --check`
# It never uses sudo and never touches anything outside the repo, the models folder and the OpenCode agents folder.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

VENV="${AI_TUTOR_VENV:-$ROOT/.venv}"
PYTHON_REQ="${AI_TUTOR_PYTHON_VERSION:-3.10}"
MODELS_DIR=""
FROM_MODELS=""
CONTEXT_DIR=""
PUBLIC_HOST=""
FALLBACK_VOICE="${AI_TUTOR_FALLBACK_VOICE:-}"
EXTRA_SETS=()
SKIP_MODELS=0
SKIP_AGENT=0
SKIP_CHECK=0
PYTHON_BIN=""

usage() { sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'; cat <<'EOF'

Options:
  --venv DIR            virtualenv location (default: ./.venv)
  --python PATH|VER     interpreter for the venv (default: 3.10 via uv, or python3.10 / python3 >= 3.10 via venv)
  --models-dir DIR      where the models go (default: ./models); written to .env as AI_TUTOR_MODELS_DIR
  --from-models DIR     reuse matching model files from an existing models folder (copied, checksum-verified)
  --with-voice SET      also download an extra voice set, e.g. piper:en_GB-alba-medium (repeatable; 'all')
  --fallback-voice NAME Piper fallback voice to install INSTEAD of en_US-lessac-medium (research-only licence), e.g.
                        en_GB-alba-medium (CC BY 4.0) or en_GB-cori-high (public domain); written to .env as
                        AI_TUTOR_FALLBACK_VOICE (env var of the same name is honoured too)
  --context-dir DIR     enable the optional READ-ONLY context project (AI_TUTOR_CONTEXT_DIR in .env)
  --public-host NAME    the name you open on the phone, e.g. my-pc.tail1234.ts.net (AI_TUTOR_PUBLIC_HOST in .env).
                        Without it the script asks the Tailscale CLI; if that fails nothing is written and you can
                        add the line to .env later. A wrong or placeholder value is refused, never written.
  --skip-models         do not download/verify models
  --skip-agent          do not install the OpenCode agent
  --skip-check          do not run the final preflight check
  -h, --help
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --venv) VENV="$2"; shift 2 ;;
    --python) PYTHON_BIN="$2"; shift 2 ;;
    --models-dir) MODELS_DIR="$2"; shift 2 ;;
    --from-models) FROM_MODELS="$2"; shift 2 ;;
    --with-voice) EXTRA_SETS+=("$2"); shift 2 ;;
    --fallback-voice) FALLBACK_VOICE="$2"; shift 2 ;;
    --context-dir) CONTEXT_DIR="$2"; shift 2 ;;
    --public-host) PUBLIC_HOST="$2"; shift 2 ;;
    --skip-models) SKIP_MODELS=1; shift ;;
    --skip-agent) SKIP_AGENT=1; shift ;;
    --skip-check) SKIP_CHECK=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

say() { printf '\n==> %s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

# ---------------------------------------------------------------- 0. prerequisites
say "Checking prerequisites"
command -v git >/dev/null 2>&1 || echo "note: git not found (only needed to clone/update the repo and for the optional context project)"
if command -v uv >/dev/null 2>&1; then
  echo "uv: $(uv --version)"
  USE_UV=1
else
  echo "uv: not found -> falling back to python -m venv + pip (uv is faster: https://docs.astral.sh/uv/)"
  USE_UV=0
fi
free_kb=$(df -Pk "$ROOT" | awk 'NR==2{print $4}')
if [ "${free_kb:-0}" -lt 2500000 ]; then
  echo "WARNING: less than ~2.5 GB free in $ROOT (venv ~0.6 GB + models ~1.0 GB + download temp files)."
fi

# ---------------------------------------------------------------- 1. venv + dependencies
say "Creating the virtualenv in $VENV and installing pinned requirements"
if [ ! -x "$VENV/bin/python" ]; then
  if [ "$USE_UV" = 1 ]; then
    uv venv --python "${PYTHON_BIN:-$PYTHON_REQ}" "$VENV"
  else
    if [ -z "$PYTHON_BIN" ]; then
      for c in python3.10 python3.11 python3.12 python3; do
        if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
          PYTHON_BIN="$c"; break
        fi
      done
    fi
    [ -n "$PYTHON_BIN" ] || die "Python >= 3.10 not found (install python3.10 and python3.10-venv, or install uv)"
    if ! "$PYTHON_BIN" -m venv "$VENV"; then
      rm -rf "$VENV"   # do not leave a half-made venv behind (a re-run would mistake it for a working one)
      die "python -m venv failed (on Ubuntu/WSL: sudo apt install python3-venv, or install uv)"
    fi
  fi
fi
# Supply chain: requirements.txt is hash-pinned (scripts/compile-requirements.sh); --require-hashes refuses any file whose
# hash is not listed, and a requirement without a hash. The project itself is installed without dependencies and WITHOUT
# build isolation, so its build backend (setuptools) is the hashed one from requirements.txt, not a fresh download.
if [ "$USE_UV" = 1 ]; then
  uv pip install --python "$VENV/bin/python" --require-hashes -r requirements.txt
  uv pip install --python "$VENV/bin/python" --no-deps --no-build-isolation -e .
else
  # (no `pip install --upgrade pip`: that would fetch an unverified pip; the venv's own pip supports --require-hashes)
  "$VENV/bin/python" -m pip install --require-hashes -r requirements.txt
  "$VENV/bin/python" -m pip install --no-deps --no-build-isolation -e .
fi
PY="$VENV/bin/python"
"$PY" --version

# ---------------------------------------------------------------- 2. .env (never overwritten)
say "Configuration file .env"
set_env() {  # set_env KEY VALUE : append KEY=VALUE to .env unless KEY is already set there
  local key="$1" val="$2"
  grep -q "^${key}=" .env 2>/dev/null || printf '%s=%s\n' "$key" "$val" >> .env
}
if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env
  echo "created .env from .env.example"
else
  echo ".env already exists (kept)"
fi
# AI_TUTOR_PUBLIC_HOST: a leftover "<machine>.<tailnet>.ts.net" placeholder is worse than nothing (it is silently ignored,
# and a value with < > breaks `set -a; . ./.env` in a shell), so it is commented out here and replaced when we know the name.
valid_host() {  # a plain lowercase DNS name, no scheme, no port, no <...> placeholder, not an IP
  case "$1" in *[!a-z0-9.-]*|*..*|.*|*.) return 1 ;; esac
  case "$1" in *[0-9].[0-9]) case "$1" in *[!0-9.]*) return 0 ;; *) return 1 ;; esac ;; esac
  case "$1" in *.*) return 0 ;; *) return 1 ;; esac
}
if [ -f .env ] && grep -q '^AI_TUTOR_PUBLIC_HOST=.*<.*' .env 2>/dev/null; then
  sed -i 's|^AI_TUTOR_PUBLIC_HOST=.*$|# AI_TUTOR_PUBLIC_HOST=<machine>.<tailnet>.ts.net   # placeholder removed by setup.sh: put your tailnet name here|' .env
  echo "removed the AI_TUTOR_PUBLIC_HOST placeholder from .env"
fi
if [ -z "$PUBLIC_HOST" ] && ! grep -q '^AI_TUTOR_PUBLIC_HOST=' .env 2>/dev/null; then
  PUBLIC_HOST="$(bash "$ROOT/scripts/detect-public-host.sh" 2>/dev/null || true)"
  [ -n "$PUBLIC_HOST" ] && echo "tailnet name detected: $PUBLIC_HOST (from the Tailscale CLI)"
fi
if [ -n "$PUBLIC_HOST" ]; then
  PUBLIC_HOST="$(printf '%s' "$PUBLIC_HOST" | tr 'A-Z' 'a-z')"
  valid_host "$PUBLIC_HOST" || die "--public-host is not a plain host name: '$PUBLIC_HOST' (expected e.g. my-pc.tail1234.ts.net)"
  set_env AI_TUTOR_PUBLIC_HOST "$PUBLIC_HOST"
fi
[ -n "$MODELS_DIR" ] && { MODELS_DIR="$(mkdir -p "$MODELS_DIR" && cd "$MODELS_DIR" && pwd)"; set_env AI_TUTOR_MODELS_DIR "$MODELS_DIR"; }
if [ -n "$FALLBACK_VOICE" ]; then
  case "$FALLBACK_VOICE" in *[!A-Za-z0-9_.:-]*) die "--fallback-voice: only letters, digits and _ . : - are allowed";; esac
  set_env AI_TUTOR_FALLBACK_VOICE "$FALLBACK_VOICE"
fi
if [ -n "$CONTEXT_DIR" ]; then
  case "$CONTEXT_DIR" in
    \~[!/]*)  # ~name/... = the home of ANOTHER user (a typo for ~/name/...)
      tilde_head="${CONTEXT_DIR%%/*}"; tilde_tip="~/${CONTEXT_DIR#\~}"
      if [ -d "$HOME/${CONTEXT_DIR#\~}" ]; then tilde_tip="Did you mean '$tilde_tip'?"; else tilde_tip="For a folder in your own home write '$tilde_tip'."; fi
      die "--context-dir is not a usable path ('$CONTEXT_DIR'): '$tilde_head' means the home of a user called '${tilde_head#\~}'. $tilde_tip" ;;
  esac
  [ -d "$CONTEXT_DIR" ] || die "--context-dir is not a directory: $CONTEXT_DIR"
  CONTEXT_DIR="$(cd "$CONTEXT_DIR" && pwd)"
  set_env AI_TUTOR_CONTEXT_DIR "$CONTEXT_DIR"
fi

# Validate every path setting (also the ones already in .env or the environment) BEFORE the long downloads.
"$PY" -m ai_tutor.config || die "fix the setting named above (in $ROOT/.env or the environment) and re-run scripts/setup.sh"

# OpenCode: found the same way the app finds it (AI_TUTOR_OPENCODE_BIN, PATH, ~/.local/bin, nvm folders ...)
if "$PY" -m ai_tutor.opencode_locator; then
  :
else
  echo "WARNING: the tutor's brain needs OpenCode (docs/local-setup.md). Setup continues; the final check fails until it is found."
fi

# ---------------------------------------------------------------- 3. models
if [ "$SKIP_MODELS" = 0 ]; then
  say "Speech models (Whisper small.en, Kokoro v1.0, Piper fallback voice ${FALLBACK_VOICE:-en_US-lessac-medium}), checksum-verified"
  args=()
  [ -n "$FALLBACK_VOICE" ] && args+=(--fallback-voice "$FALLBACK_VOICE")
  [ -n "$MODELS_DIR" ] && args+=(--models-dir "$MODELS_DIR")
  [ -n "$FROM_MODELS" ] && args+=(--from "$FROM_MODELS")
  for s in "${EXTRA_SETS[@]+"${EXTRA_SETS[@]}"}"; do args+=(--with "$s"); done
  "$PY" scripts/download_models.py "${args[@]+"${args[@]}"}"

  say "Speech recognition in the browser (Moonshine base + runtime, ~143 MB), checksum-verified"
  dev=(--only stt-browser)
  [ -n "$MODELS_DIR" ] && dev+=(--models-dir "$MODELS_DIR")
  [ -n "$FROM_MODELS" ] && dev+=(--from "$FROM_MODELS")
  "$PY" scripts/download_models.py "${dev[@]}" ||
    echo "note: not downloaded, so the server recognises all speech. Re-run scripts/setup.sh to try again."
fi

# ---------------------------------------------------------------- 4. read-only OpenCode agent
if [ "$SKIP_AGENT" = 0 ]; then
  say "Installing the READ-ONLY OpenCode agent"
  "$PY" -m ai_tutor.agent_policy install
fi

# ---------------------------------------------------------------- 5. preflight
if [ "$SKIP_CHECK" = 0 ]; then
  say "Preflight check"
  if "$PY" -m ai_tutor --check; then
    echo "all checks passed"
  else
    echo "Some checks failed (see FAIL lines above). Fix them and re-run: $PY -m ai_tutor --check"
  fi
fi

cat <<EOF

Done. Next steps:
  start it:       $PY -m ai_tutor          (listens on 127.0.0.1:8765 only; Ctrl+C stops it)
  always-on:      scripts/install-service.sh
  phone link:     scripts/show-link.sh --base-url https://<machine>.<tailnet>.ts.net
  expose (tailnet only):  tailscale serve --bg 8765        (docs/tailscale-serve.md; never 'tailscale funnel')
EOF
