"""Central configuration: every path and tunable comes from the environment (or `.env`), never from a
hard-coded location.

New names are `AI_TUTOR_*`. The names used by the original prototype (`AL_VOICE_CALL_*`, `AL_VOICE_*`)
still work as fallbacks, so an existing unit file or shell profile keeps working. `AI_TUTOR_*` wins when both
are set.

Nothing here has side effects except loading an optional `.env` file (values already in the real
environment are never overridden).
"""
from __future__ import annotations

import os
import re
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
# <repo>/src/ai_tutor -> <repo>. In a plain `pip install` (no repo around) AI_TUTOR_HOME must be set.
_GUESS_HOME = PACKAGE_DIR.parents[1]


def _load_dotenv(path: Path) -> None:
    """Minimal KEY=VALUE parser (no export, no interpolation). Existing environment variables win."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        if re.fullmatch(r"[A-Z][A-Z0-9_]*", key) and key not in os.environ:
            os.environ[key] = value


def _home_dir() -> Path:
    explicit = os.environ.get("AI_TUTOR_HOME")
    return Path(explicit).expanduser().resolve() if explicit else _GUESS_HOME


HOME_DIR = _home_dir()
_load_dotenv(Path(os.environ.get("AI_TUTOR_ENV_FILE") or HOME_DIR / ".env"))


def env(*names: str, default: str | None = None) -> str | None:
    """First non-empty value among the given environment variable names."""
    for n in names:
        v = os.environ.get(n)
        if v is not None and v.strip() != "":
            return v.strip()
    return default


def env_int(*names: str, default: int) -> int:
    v = env(*names)
    try:
        return int(v) if v is not None else default
    except ValueError:
        return default


def env_float(*names: str, default: float) -> float:
    v = env(*names)
    try:
        return float(v) if v is not None else default
    except ValueError:
        return default


def _path(value: str | None, default: Path) -> Path:
    return Path(value).expanduser() if value else default


def xdg_config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def xdg_state_home() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")


# ---- directories ---------------------------------------------------------------------------------
# state: token, session id, server log. Default: <repo>/state (git-ignored).
STATE_DIR = _path(env("AI_TUTOR_STATE_DIR", "AL_VOICE_CALL_STATE"), HOME_DIR / "state")
# models: Whisper / Kokoro / Piper files. Default: <repo>/models (git-ignored).
MODELS_DIR = _path(env("AI_TUTOR_MODELS_DIR", "AL_VOICE_MODELS"), HOME_DIR / "models")
WEB_DIR = _path(env("AI_TUTOR_WEB_DIR"), HOME_DIR / "web")
# where OpenCode looks for global agent files
AGENT_DIR = _path(env("AI_TUTOR_AGENT_DIR"), xdg_config_home() / "opencode" / "agents")
AGENT_TEMPLATE = HOME_DIR / "agents" / "ai-tutor-voice.md.template"

# ---- server ---------------------------------------------------------------------------------------
DEFAULT_PORT = env_int("AI_TUTOR_PORT", "AL_VOICE_CALL_PORT", default=8765)
# Optional: the hostname `tailscale serve` publishes (e.g. <machine>.<tailnet>.ts.net). When set, a request whose Host header
# is neither this name nor localhost / 127.0.0.1 / [::1] is refused with 421 (also blunts DNS rebinding).
PUBLIC_HOST_RAW = env("AI_TUTOR_PUBLIC_HOST")


def normalize_public_host(value: str | None) -> str | None:
    """'Host.Example.NET' / 'host.example.net:443' -> 'host.example.net'; anything that is not a plain DNS
    name (spaces, slashes, a scheme, an IP literal ...) -> None."""
    v = (value or "").strip().lower().rstrip(".")
    v = re.sub(r":\d{1,5}$", "", v)
    ok = re.fullmatch(r"(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*", v)
    return v if ok and not re.fullmatch(r"[0-9.]+", v) else None


PUBLIC_HOST = normalize_public_host(PUBLIC_HOST_RAW)
AGENT_TIMEOUT = env_int("AI_TUTOR_AGENT_TIMEOUT", "AL_VOICE_CALL_AGENT_TIMEOUT", default=150)

# ---- agent ----------------------------------------------------------------------------------------
AGENT_NAME = env("AI_TUTOR_AGENT", "AL_VOICE_CALL_AGENT", default="ai-tutor-voice") or "ai-tutor-voice"
OPENCODE_BIN = env("AI_TUTOR_OPENCODE_BIN")
# 1/true/yes: run `opencode run --standalone` (a private OpenCode server per turn instead of the shared background
# service). Slower per turn, but isolated: useful for tests and for machines where the background service is unwanted.
OPENCODE_STANDALONE = (env("AI_TUTOR_OPENCODE_STANDALONE", default="") or "").lower() in ("1", "true", "yes", "on")
OPENCODE_SERVICE = _path(env("AI_TUTOR_OPENCODE_SERVICE"), xdg_state_home() / "opencode" / "service.json")
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*(?:#[A-Za-z0-9._-]+)?")


def _model_id(value: str | None, default: str) -> str:
    """Model ids end up on the `opencode run --model` command line: accept only plain provider/model names."""
    return value if value and _MODEL_ID.fullmatch(value) else default


MODEL_SONNET = _model_id(env("AI_TUTOR_MODEL_SONNET"), "claude-agent/sonnet")
MODEL_HAIKU = _model_id(env("AI_TUTOR_MODEL_HAIKU"), "claude-agent/haiku")

# ---- persona / optional context project --------------------------------------------------------
TUTOR_NAME = env("AI_TUTOR_NAME", default="Al") or "Al"
LEARNER_NAME = env("AI_TUTOR_LEARNER_NAME", default="the learner") or "the learner"
LEARNER_LANGUAGE = env("AI_TUTOR_LEARNER_LANGUAGE", default="Polish") or "Polish"
_ctx = env("AI_TUTOR_CONTEXT_DIR")
# None = feature off (default). When set it must be an existing directory; it is only ever READ.
CONTEXT_DIR: Path | None = Path(_ctx).expanduser().resolve() if _ctx else None

# ---- speech ----------------------------------------------------------------------------------------
STT_MODEL = env("AI_TUTOR_STT_MODEL", "AL_VOICE_STT_MODEL", default="small.en") or "small.en"
STT_THREADS = env_int("AI_TUTOR_THREADS", "AL_VOICE_THREADS", default=4)
STT_BEAM = env_int("AI_TUTOR_BEAM", "AL_VOICE_BEAM", default=5)
TTS_DEFAULT = env("AI_TUTOR_TTS", "AL_VOICE_CALL_TTS", default="kokoro:af_heart") or "kokoro:af_heart"
TTS_SPEED = min(1.3, max(0.7, env_float("AI_TUTOR_SPEED", "AL_VOICE_CALL_SPEED", default=0.95)))
# Fallback voice (used when the default voice is not installed). AI_TUTOR_FALLBACK_VOICE takes a Piper voice name
# (`en_GB-alba-medium`) or a full voice id (`piper:en_GB-alba-medium`); the older AI_TUTOR_FALLBACK_TTS (full id only)
# still works. Default unchanged: piper:en_US-lessac-medium.
FALLBACK_DEFAULT = "piper:en_US-lessac-medium"


def normalize_voice_id(value: str | None, default: str = FALLBACK_DEFAULT) -> str:
    """'en_GB-alba-medium' -> 'piper:en_GB-alba-medium'; 'kokoro:bf_emma' stays; junk -> default."""
    v = (value or "").strip()
    if not v:
        return default
    if ":" not in v:
        v = "piper:" + v
    return v if re.fullmatch(r"(piper|kokoro):[A-Za-z0-9_.-]{1,64}", v) else default


FALLBACK_VOICE = normalize_voice_id(env("AI_TUTOR_FALLBACK_VOICE", "AI_TUTOR_FALLBACK_TTS"))
KOKORO_MODEL = env("AI_TUTOR_KOKORO_MODEL", "AL_VOICE_KOKORO_MODEL", default="kokoro-v1.0.onnx") or "kokoro-v1.0.onnx"
FIRST_CHUNK_CHARS = env_int("AI_TUTOR_FIRST_CHUNK", "AL_VOICE_CALL_FIRST_CHUNK", default=48)

# ---- end-of-utterance phrase ---------------------------------------------------------------------
# The learner ends a turn by saying this phrase (a pause only closes a speech segment); after END_TIMEOUT_MS of silence
# with something understood the turn is sent anyway; the page also has a Send button.
END_PHRASE_DEFAULT = "that's over for now"
END_PHRASE = (env("AI_TUTOR_END_PHRASE", "AL_VOICE_END_PHRASE", default="") or "")[:80].strip() or END_PHRASE_DEFAULT
END_TIMEOUT_MS = max(1000, min(120000, env_int("AI_TUTOR_END_TIMEOUT_MS", "AL_VOICE_END_TIMEOUT_MS", default=10000)))
