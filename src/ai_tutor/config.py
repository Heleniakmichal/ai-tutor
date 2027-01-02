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


# ---- safe path parsing (ONE helper for every path-like setting) -----------------------------------
class ConfigError(Exception):
    """A setting has an unusable value. Message = one human-readable line (no traceback needed)."""


# env var name -> message. Filled while this module is imported (a bad value falls back to the default there, it never
# raises at import time, so tests and tools can import config freely). The entry points call ensure_valid() and stop
# with the message: a mistyped AI_TUTOR_CONTEXT_DIR must not silently switch the read-only boundary logic off.
CONFIG_PROBLEMS: dict[str, str] = {}


def _expand_user(name: str, raw: str) -> str:
    """`~` / `~/x` -> your home; `~name/x` -> the home of user `name` (an error when there is no such user)."""
    if not raw.startswith("~"):
        return raw
    head, sep, rest = raw.partition("/")
    user = head[1:]
    try:
        home = os.path.expanduser(head)
    except (RuntimeError, OSError, KeyError):
        home = head
    if not home.startswith("~"):
        return home + sep + rest
    if not user:
        raise ConfigError(f"{name} is not a usable path ({raw!r}): cannot determine your home folder "
                          "(HOME is not set); write the full path instead.")
    own = "~/" + user + (sep + rest if sep else "")
    why = f"{head!r} means the home of a user called {user!r}, and there is no such user."
    try:
        own_exists = Path(os.path.expanduser(own)).exists()
    except OSError:
        own_exists = False
    tip = (f"Did you mean {own!r}?" if own_exists
           else f"For a folder in your own home write it as {own!r} (or $HOME/...).")
    raise ConfigError(f"{name} is not a usable path ({raw!r}): {why} {tip}")


def parse_path(name: str, raw: str, *, is_dir: bool | None = None, must_exist: bool = False,
               resolve: bool = False) -> Path:
    """Validated path setting. `name` is the variable (or option) shown in the message.

    Expands $HOME / ${HOME} (existing environment variables only) and `~/`; `~name` is reported, not guessed.
    is_dir=True: a folder (an existing file is refused); is_dir=False: a file (an existing folder is refused);
    must_exist: it has to exist already. Raises ConfigError with ONE clear line."""
    def bad(why: str) -> ConfigError:
        return ConfigError(f"{name} is not a usable path ({raw!r}): {why}")

    text = os.path.expandvars(raw)
    if "$" in text:
        var = re.search(r"\$\{?[A-Za-z_][A-Za-z0-9_]*\}?", text)
        raise bad(f"{var.group(0) if var else '$'} is not a defined environment variable "
                  "(only existing ones such as $HOME can be used).")
    if "\x00" in text:
        raise bad("contains a NUL character.")
    text = _expand_user(name, text)
    try:
        p = Path(text)
        if resolve:
            p = p.resolve()
        exists = p.exists()
        folder = p.is_dir()
    except (RuntimeError, OSError) as e:
        raise bad(f"{e.strerror or e}.") from None
    if must_exist and not exists:
        raise bad(f"no such {'folder' if is_dir else 'file'}: {p}")
    if exists and is_dir is True and not folder:
        raise bad(f"{p} is a file, not a folder.")
    if exists and is_dir is False and folder:
        raise bad(f"{p} is a folder, not a file.")
    return p


def ensure_valid(ignore: tuple[str, ...] = ()) -> None:
    """Raise ConfigError (one line per bad setting) when any path setting could not be used."""
    msgs = [m for k, m in CONFIG_PROBLEMS.items() if k not in ignore]
    if msgs:
        raise ConfigError("\n".join(msgs))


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
    explicit = (os.environ.get("AI_TUTOR_HOME") or "").strip()
    if not explicit:
        return _GUESS_HOME
    try:
        return parse_path("AI_TUTOR_HOME", explicit, is_dir=True, resolve=True)
    except ConfigError as e:
        CONFIG_PROBLEMS["AI_TUTOR_HOME"] = str(e)
        return _GUESS_HOME


HOME_DIR = _home_dir()
_load_dotenv(Path(os.environ.get("AI_TUTOR_ENV_FILE") or HOME_DIR / ".env"))


def _first_set(*names: str) -> tuple[str, str] | None:
    for n in names:
        v = os.environ.get(n)
        if v is not None and v.strip() != "":
            return n, v.strip()
    return None


def env(*names: str, default: str | None = None) -> str | None:
    """First non-empty value among the given environment variable names."""
    hit = _first_set(*names)
    return hit[1] if hit else default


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


def env_path(*names: str, default, is_dir: bool | None = None, must_exist: bool = False, resolve: bool = False):
    """Path-like setting from the first of `names` that is set, through parse_path(). A bad value is recorded in
    CONFIG_PROBLEMS (reported by the entry points) and the default is used meanwhile; nothing is raised here."""
    hit = _first_set(*names)
    if hit is None:
        return default
    try:
        return parse_path(hit[0], hit[1], is_dir=is_dir, must_exist=must_exist, resolve=resolve)
    except ConfigError as e:
        CONFIG_PROBLEMS[hit[0]] = str(e)
        return default


def _user_home() -> Path:
    try:
        return Path.home()
    except RuntimeError:        # no HOME and no passwd entry
        return Path("/nonexistent-home")


def xdg_config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or _user_home() / ".config")


def xdg_state_home() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or _user_home() / ".local" / "state")


# ---- directories ---------------------------------------------------------------------------------
# state: token, session id, server log. Default: <repo>/state (git-ignored).
STATE_DIR = env_path("AI_TUTOR_STATE_DIR", "AL_VOICE_CALL_STATE", default=HOME_DIR / "state", is_dir=True)
# models: Whisper / Kokoro / Piper files. Default: <repo>/models (git-ignored).
MODELS_DIR = env_path("AI_TUTOR_MODELS_DIR", "AL_VOICE_MODELS", default=HOME_DIR / "models", is_dir=True)
WEB_DIR = env_path("AI_TUTOR_WEB_DIR", default=HOME_DIR / "web", is_dir=True)
# where OpenCode looks for global agent files
AGENT_DIR = env_path("AI_TUTOR_AGENT_DIR", default=xdg_config_home() / "opencode" / "agents", is_dir=True)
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
# How the server is reached. "" (default) = privately, behind `tailscale serve`. "cloudflare" = from the public internet
# through a Cloudflare Tunnel (docs/adr/0007): stricter rules, see docs/security.md. Set it only there: it makes the
# server believe the CF-Connecting-IP header of loopback requests. A value that cannot be used is a config problem, so
# the server does not start with weaker rules than the operator asked for.
_PUBLIC_MODE = (env("AI_TUTOR_PUBLIC_MODE", default="") or "").lower()
PUBLIC_MODE = _PUBLIC_MODE if _PUBLIC_MODE == "cloudflare" else ""
AGENT_TIMEOUT = env_int("AI_TUTOR_AGENT_TIMEOUT", "AL_VOICE_CALL_AGENT_TIMEOUT", default=150)

# ---- agent ----------------------------------------------------------------------------------------
# AI_TUTOR_AGENT picks the backend: "api" = the tutor calls the Claude API itself (docs/adr/0005), "opencode" (default)
# = through OpenCode. Any other value is the name of an OpenCode agent to use instead of the generated read-only one.
_AGENT = env("AI_TUTOR_AGENT", "AL_VOICE_CALL_AGENT", default="ai-tutor-voice") or "ai-tutor-voice"
BACKEND = "api" if _AGENT.lower() == "api" else "opencode"
AGENT_NAME = "ai-tutor-voice" if _AGENT.lower() in ("api", "opencode") else _AGENT
if _PUBLIC_MODE not in ("", "off", "cloudflare"):
    CONFIG_PROBLEMS["AI_TUTOR_PUBLIC_MODE"] = f"AI_TUTOR_PUBLIC_MODE={_PUBLIC_MODE!r} is unknown (use: cloudflare)"
elif PUBLIC_MODE and PUBLIC_HOST is None:
    CONFIG_PROBLEMS["AI_TUTOR_PUBLIC_MODE"] = "AI_TUTOR_PUBLIC_MODE needs AI_TUTOR_PUBLIC_HOST (the public host name)"
elif PUBLIC_MODE and BACKEND != "api":
    CONFIG_PROBLEMS["AI_TUTOR_PUBLIC_MODE"] = ("AI_TUTOR_PUBLIC_MODE needs AI_TUTOR_AGENT=api: an agent that can read "
                                               "files must not be reachable from the internet")
# The key spends money. It is taken OUT of the process environment here, so no child process (OpenCode, ffmpeg, git ...)
# inherits it; only this module holds it.
ANTHROPIC_API_KEY = (os.environ.pop("AI_TUTOR_ANTHROPIC_API_KEY", "") or "").strip()
# Saved conversations and notes (docs/adr/0006; api backend only). Holds a password: treated like the key above.
# Empty = no database, the conversation lives in files as before.
DATABASE_URL = (os.environ.pop("AI_TUTOR_DATABASE_URL", "") or "").strip()
# Only the SYNTAX is checked here (~name, $UNDEFINED); whether the file exists / is executable is reported by
# ai_tutor.opencode_locator ("AI_TUTOR_OPENCODE_BIN points to a missing/non-executable file: ...").
_bin = env_path("AI_TUTOR_OPENCODE_BIN", default=None, is_dir=False)
OPENCODE_BIN: str | None = str(_bin) if _bin is not None else None
# 1/true/yes: run `opencode run --standalone` (a private OpenCode server per turn instead of the shared background
# service). Slower per turn, but isolated: useful for tests and for machines where the background service is unwanted.
OPENCODE_STANDALONE = (env("AI_TUTOR_OPENCODE_STANDALONE", default="") or "").lower() in ("1", "true", "yes", "on")
OPENCODE_SERVICE = env_path("AI_TUTOR_OPENCODE_SERVICE", default=xdg_state_home() / "opencode" / "service.json",
                            is_dir=False)
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*(?:#[A-Za-z0-9._-]+)?")


def _model_id(value: str | None, default: str) -> str:
    """Model ids end up on the `opencode run --model` command line: accept only plain provider/model names."""
    return value if value and _MODEL_ID.fullmatch(value) else default


MODEL_SONNET = _model_id(env("AI_TUTOR_MODEL_SONNET"), "claude-agent/sonnet")
MODEL_HAIKU = _model_id(env("AI_TUTOR_MODEL_HAIKU"), "claude-agent/haiku")

# Reasoning effort = an OpenCode model VARIANT (`--model provider/model#variant`). The page offers only these values
# (xhigh / max exist for the claude-agent models but are intentionally not offered: much slower, little use in a
# spoken conversation). "default" = no variant added (a variant written into AI_TUTOR_MODEL_* itself still applies).
EFFORTS = ("default", "low", "medium", "high")


def normalize_effort(value) -> str | None:
    """'Low' / ' high ' -> 'low' / 'high'; empty or missing -> 'default'; anything not in EFFORTS -> None."""
    v = str(value).strip().lower() if value is not None else ""
    if not v:
        return "default"
    return v if v in EFFORTS else None


EFFORT_RAW = env("AI_TUTOR_EFFORT", "AL_VOICE_EFFORT")
# Server-wide default effort (used when the page sends "default" or nothing). A typo falls back to "default" and is
# reported as a warning by `--check` / at start.
EFFORT = normalize_effort(EFFORT_RAW) or "default"
EFFORT_PROBLEM: str | None = (
    None if EFFORT_RAW is None or normalize_effort(EFFORT_RAW) is not None
    else f"AI_TUTOR_EFFORT={EFFORT_RAW!r} is not allowed (use one of: {', '.join(EFFORTS)}); using 'default'")

def _limit(name: str, default: float) -> float:
    v = env_float(name, default=default)
    return v if 0 <= v < float("inf") else default


# hard daily limits of the api backend (0 = send nothing), and how much conversation is sent along with a turn
API_DAILY_TURNS = int(_limit("AI_TUTOR_API_DAILY_TURNS", 200))
API_DAILY_USD = _limit("AI_TUTOR_API_DAILY_USD", 0.50)
# The two above are the ceiling over everybody and the owner's limit. These are the limit of each OTHER user, so that one
# of them cannot use up the day.
API_USER_DAILY_TURNS = int(_limit("AI_TUTOR_API_USER_DAILY_TURNS", 30))
API_USER_DAILY_USD = _limit("AI_TUTOR_API_USER_DAILY_USD", 0.10)
TURNS_AT_ONCE = max(1, min(16, env_int("AI_TUTOR_TURNS_AT_ONCE", default=3)))       # turns of all users that run together
API_HISTORY_CHARS = max(2000, min(200_000, env_int("AI_TUTOR_API_HISTORY_CHARS", default=24_000)))
# how many characters of the saved notes go into the system prompt (0 = none)
NOTES_CHARS = max(0, min(100_000, env_int("AI_TUTOR_NOTES_CHARS", default=8000)))

# ---- persona / optional context project --------------------------------------------------------
TUTOR_NAME = env("AI_TUTOR_NAME", default="Al") or "Al"
LEARNER_NAME = env("AI_TUTOR_LEARNER_NAME", default="the learner") or "the learner"
LEARNER_LANGUAGE = env("AI_TUTOR_LEARNER_LANGUAGE", default="Polish") or "Polish"
# None = feature off (default). When set it must be an existing directory; it is only ever READ. A bad value is NOT
# silently treated as "off": it lands in CONFIG_PROBLEMS and the server / `agent_policy install` refuse to run.
CONTEXT_DIR: Path | None = env_path("AI_TUTOR_CONTEXT_DIR", default=None, is_dir=True, must_exist=True, resolve=True)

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

# ---- Supertonic + optional voice worker (a second machine for more capacity, docs/adr/0003) -----------
SUPERTONIC_STEPS = max(1, min(32, env_int("AI_TUTOR_SUPERTONIC_STEPS", default=8)))
WORKER_URL = (env("AI_TUTOR_WORKER_URL", default="") or "").rstrip("/")
WORKER_SECRET_FILE = env_path("AI_TUTOR_WORKER_SECRET_FILE", default=None, is_dir=False)
WORKER_SECRET_MIN = 32
WORKER_TIMEOUT = max(0.5, env_float("AI_TUTOR_WORKER_TIMEOUT", default=8.0))      # seconds per sentence, client side
WORKER_COOLDOWN = max(1.0, env_float("AI_TUTOR_WORKER_COOLDOWN", default=30.0))   # no calls to a failed worker for this long
WORKER_HOST = env("AI_TUTOR_WORKER_HOST", default="127.0.0.1") or "127.0.0.1"     # the worker's bind address
WORKER_PORT = env_int("AI_TUTOR_WORKER_PORT", default=8766)
WORKER_QUEUE = max(1, env_int("AI_TUTOR_WORKER_QUEUE", default=4))                # requests held at once, more get 503


def worker_secret() -> str:
    """Shared secret of the app and the voice worker: AI_TUTOR_WORKER_SECRET, else the content of
    AI_TUTOR_WORKER_SECRET_FILE. "" when missing or shorter than WORKER_SECRET_MIN characters."""
    value = env("AI_TUTOR_WORKER_SECRET", default="") or ""
    if not value and WORKER_SECRET_FILE is not None:
        try:
            value = WORKER_SECRET_FILE.read_text(encoding="utf-8").strip()
        except OSError:
            value = ""
    ok = len(value) >= WORKER_SECRET_MIN and value.isascii() and value.isprintable()
    return value if ok else ""


# ---- telemetry (OpenTelemetry, optional) -------------------------------------------------------------
TELEMETRY = (env("AI_TUTOR_TELEMETRY", default="off") or "off").lower()           # off | console | jsonl
TELEMETRY_FILE = env_path("AI_TUTOR_TELEMETRY_FILE", default=STATE_DIR / "telemetry.jsonl", is_dir=False)

# ---- speech recognition in the browser (docs/adr/0001) ------------------------------------------------
# The default: the page runs Moonshine base on the user's device and the server only takes what the device cannot do.
# Needs the files of `scripts/download_models.py --with stt-browser` (scripts/setup.sh fetches them); without them, or
# with AI_TUTOR_DEVICE_STT=0, the server recognises everything.
DEVICE_STT = (env("AI_TUTOR_DEVICE_STT", default="") or "").lower() not in ("0", "false", "no", "off")
# Speech synthesis in the browser (docs/adr/0009). On by default, once the files are downloaded (scripts/download_models.py
# --with supertonic-3 --with stt-browser); without them, or with AI_TUTOR_DEVICE_TTS=0, the server speaks everything.
DEVICE_TTS = (env("AI_TUTOR_DEVICE_TTS", default="") or "").lower() not in ("0", "false", "no", "off")

# ---- end-of-utterance phrase ---------------------------------------------------------------------
# The learner ends a turn by saying this phrase (a pause only closes a speech segment); after END_TIMEOUT_MS of silence
# with something understood the turn is sent anyway; the page also has a Send button.
END_PHRASE_DEFAULT = "that's over for now"
END_PHRASE = (env("AI_TUTOR_END_PHRASE", "AL_VOICE_END_PHRASE", default="") or "")[:80].strip() or END_PHRASE_DEFAULT
END_TIMEOUT_MS = max(1000, min(120000, env_int("AI_TUTOR_END_TIMEOUT_MS", "AL_VOICE_END_TIMEOUT_MS", default=10000)))


def main() -> int:
    """`python -m ai_tutor.config`: validate the path settings (used by scripts/setup.sh). Prints one line per problem."""
    import sys
    try:
        ensure_valid()
    except ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print("configuration paths OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
