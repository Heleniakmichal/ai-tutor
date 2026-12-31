"""The OpenCode agent behind the call: one dedicated, persisted session driven through `opencode run`.

Security-relevant facts (see docs/security.md):
  * the agent is the generated READ-ONLY agent (agents/ai-tutor-voice.md.template). If it is not installed the
    call fails closed with a clear message; it never silently falls back to a full-power agent;
  * the `--model` value comes ONLY from the MODELS allowlist, never from the client;
  * the command is built as an argv list (no shell), the prompt is a single argument.
"""
from __future__ import annotations

import base64
import json
import os
import queue
import secrets
import signal
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

from . import agent_policy, config, opencode_locator, prompts

AGENT_NAME = config.AGENT_NAME
MANAGED_AGENT = "ai-tutor-voice"            # the generated read-only agent; any other name is an operator override
AGENT_TIMEOUT = config.AGENT_TIMEOUT
AGENT_INSTALLED = agent_policy.installed_path  # callable: (name) -> Path
AGENT_SOURCE = config.AGENT_TEMPLATE
SESSION_TITLE = "Voice call - AI tutor"
OPENCODE_SERVICE = config.OPENCODE_SERVICE

FALLBACK_MODEL = config.MODEL_SONNET
# Models the page may pick (header X-Model). The value passed to `opencode run --model` comes ONLY from this
# allowlist. Defaults are the `claude-agent` provider; override the ids with AI_TUTOR_MODEL_SONNET / _HAIKU.
MODELS = {"sonnet": config.MODEL_SONNET, "haiku": config.MODEL_HAIKU}
MODEL_LABELS = {"sonnet": "Sonnet", "haiku": "Haiku"}
DEFAULT_MODEL = "sonnet"


def log(msg: str) -> None:
    import sys
    print(f"[ai-tutor] {msg}", file=sys.stderr, flush=True)


EFFORTS = config.EFFORTS                     # ("default", "low", "medium", "high")
DEFAULT_EFFORT = config.EFFORT               # server-wide default (AI_TUTOR_EFFORT), "default" = no variant


def parse_effort(value) -> str | None:
    """X-Effort header -> one of EFFORTS (case-insensitive). Missing / empty -> 'default'; anything else -> None,
    so the caller can refuse the request before an agent starts."""
    return config.normalize_effort(value)


def resolve_effort(effort: str | None) -> str:
    """What is really used: an explicit low/medium/high wins; 'default' (or nothing) means the server default
    (AI_TUTOR_EFFORT, which is itself 'default' = no variant unless set)."""
    return effort if effort in EFFORTS and effort != "default" else DEFAULT_EFFORT


def model_with_effort(model_id: str, effort: str | None) -> str:
    """Final `--model` value: the allowlisted id + `#<effort>`. An explicit effort REPLACES a variant that the id
    already carries (AI_TUTOR_MODEL_SONNET=claude-agent/sonnet#high + effort low -> claude-agent/sonnet#low); with
    effort 'default' the id is returned unchanged (a variant inside the id still applies)."""
    eff = effort if effort in EFFORTS else "default"
    if eff == "default":
        return model_id
    return model_id.split("#", 1)[0] + "#" + eff


def parse_model(value) -> str | None:
    """X-Model header -> allowlisted key ('sonnet' | 'haiku'). Missing / empty -> the default;
    anything else (unknown, other case is tolerated) -> None, so the caller can refuse the request."""
    if value is None or not str(value).strip():
        return DEFAULT_MODEL
    key = str(value).strip().lower()
    return key if key in MODELS else None


# --------------------------------------------------------------------------- state files

def write_private(path: Path, data: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


class SessionStore:
    """Persists the id of the dedicated OpenCode voice session (<state>/voice-call-session.json). No conversation text.

    Next to the session id the file keeps `conv`, a random id of the conversation that the page compares with the one its
    stored transcript belongs to, and whose conversation it is (`cred`: tag of the sign-in credential, `user`: tag of the
    tailnet login, when the proxy sends one). Somebody else's conversation is never continued."""

    def __init__(self, path: Path):
        self.path = path
        self.generation = 0                     # +1 whenever the conversation is dropped
        self._lock = threading.Lock()

    def _read(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return d if isinstance(d, dict) else {}

    @staticmethod
    def _sid(d: dict) -> str | None:
        sid = d.get("session_id")
        return sid if isinstance(sid, str) and sid.startswith("ses_") else None

    def _continues(self, d: dict, cred: str, user: str, cwd: str) -> bool:
        if d.get("cred") not in (None, cred):
            return False                        # rotated token / changed password: everybody was signed out
        if user and d.get("user") not in (None, user):
            return False                        # another tailnet user
        return not self._sid(d) or d.get("cwd") == cwd

    def _drop(self) -> None:
        self.path.unlink(missing_ok=True)
        self.generation += 1

    def get(self, cwd: str | None = None) -> str | None:
        """Stored session id. A session is bound to the folder `opencode run` was started in (its permission
        scope), so an id recorded for another folder is NOT reused (changing AI_TUTOR_CONTEXT_DIR starts a fresh
        session). A file without a recorded folder (written by the original prototype) is therefore not reused either."""
        with self._lock:
            d = self._read()
            if cwd is not None and d.get("cwd") != cwd:
                return None
            return self._sid(d)

    def set(self, sid: str, cwd: str | None = None, generation: int | None = None) -> None:
        with self._lock:
            if generation is not None and generation != self.generation:
                return              # "New conversation" / sign-out arrived while this turn was creating its session
            old = self._read()
            data = {k: old[k] for k in ("conv", "cred", "user") if k in old}
            data.update(session_id=sid, updated=int(time.time()))
            if cwd is not None:
                data["cwd"] = cwd
            write_private(self.path, json.dumps(data))

    def claim(self, cred: str, user: str, cwd: str) -> str:
        """At the start of a turn: -> the id of the conversation this turn belongs to (a new one when the stored one
        cannot or must not be continued)."""
        with self._lock:
            d = self._read()
            if d and not self._continues(d, cred, user, cwd):
                self._drop()
                d = {}
            new = dict(d, cred=cred, conv=d.get("conv") or secrets.token_hex(8))
            if user:
                new["user"] = user
            if new != d:
                write_private(self.path, json.dumps(new))
            return new["conv"]

    def remembered(self, cred: str, user: str, cwd: str) -> tuple[str, str | None]:
        """(conversation id, session id) of what the next turn of this user would continue; ("", None) = nothing."""
        with self._lock:
            d = self._read()
            sid = self._sid(d)
            if not sid or not self._continues(d, cred, user, cwd):
                return "", None
            return d.get("conv") or "", sid

    def forget(self, sid: str) -> None:
        """Drop the conversation, but only if it is still the one of session `sid`."""
        with self._lock:
            if self._sid(self._read()) == sid:
                self._drop()

    def clear(self) -> None:
        with self._lock:
            self._drop()


# --------------------------------------------------------------------------- OpenCode CLI

def opencode_lookup() -> opencode_locator.Lookup:
    """Where `opencode` is (and how it was found): AI_TUTOR_OPENCODE_BIN, PATH, the usual install folders, nvm/fnm
    version folders (see opencode_locator). A wrong AI_TUTOR_OPENCODE_BIN is reported, not silently skipped."""
    return opencode_locator.locate(config.OPENCODE_BIN)


def opencode_bin() -> str | None:
    return opencode_lookup().path


def parse_agent_line(line: str) -> tuple[str | None, str | None]:
    """One line of `opencode run --format json` -> (session_id, text) (either may be None)."""
    line = line.strip()
    if not line.startswith("{"):
        return None, None
    try:
        ev = json.loads(line)
    except json.JSONDecodeError:
        return None, None
    sid = ev.get("sessionID")
    sid = sid if isinstance(sid, str) and sid.startswith("ses_") else None
    txt = None
    if ev.get("type") == "text":
        t = (ev.get("part") or {}).get("text")
        if isinstance(t, str) and t.strip():
            txt = t.strip()
    return sid, txt


def service_file_warning(path: Path | None = None) -> str | None:
    """service.json holds the OpenCode service URL + password (read by the interrupt helper): it must not be readable by
    other users. Returns a warning text, or None when the file is missing or private (mode 600/400-like)."""
    path = path or OPENCODE_SERVICE
    try:
        mode = path.stat().st_mode & 0o777
    except OSError:
        return None
    if mode & 0o077:
        return (f"{path.name} (OpenCode service password) is readable by group/others (mode {mode:03o}): "
                f"run chmod 600 {path}")
    return None


def interrupt_opencode_session(session_id: str) -> None:
    """Best effort: abort a running turn so the voice session cannot stay busy. Only possible when an
    `opencode serve --service` instance is running (its service.json holds url + password); otherwise
    this logs 'interrupt failed' and the run is simply killed."""
    try:
        d = json.loads(OPENCODE_SERVICE.read_text(encoding="utf-8"))
        url = str(d["url"]).rstrip("/").replace("//0.0.0.0", "//127.0.0.1")
        cred = base64.b64encode(f"opencode:{d['password']}".encode()).decode()
        req = urllib.request.Request(f"{url}/api/session/{session_id}/interrupt", data=b"{}", method="POST")
        req.add_header("Authorization", f"Basic {cred}")
        req.add_header("Content-Type", "application/json")
        urllib.request.urlopen(req, timeout=10).read()
        log(f"interrupted agent session {session_id}")
    except Exception as e:  # noqa: BLE001 - best effort only
        log(f"interrupt failed ({type(e).__name__})")


def session_alive(session_id: str, cwd: str) -> bool:
    """False only when OpenCode says that the session does not exist. Needed because `opencode run -s <gone id>` does not
    fail: it answers from an empty session, i.e. the tutor would have forgotten everything without a word. If the question
    cannot be asked (no binary, service down, timeout) the answer is True: a good session is never dropped on a guess.
    (The export goes to /dev/null: the conversation is not read, only whether there is one.)"""
    binary = opencode_bin()
    if not binary:
        return True
    cmd = [binary, "session", "export", session_id]
    if config.OPENCODE_STANDALONE:
        cmd.append("--standalone")
    env = agent_policy.hardened_env()
    env.pop("AI_TUTOR_WORKER_SECRET", None)
    try:
        r = subprocess.run(cmd, cwd=cwd if os.path.isdir(cwd) else None, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, errors="replace", timeout=10, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return True
    return not (r.returncode != 0 and "Session not found" in r.stderr)


class AgentError(RuntimeError):
    pass


def voice_agent_problem() -> str | None:
    """None when the configured voice agent can be used. The generated read-only agent must be installed
    (fail closed: we never silently fall back to a full-power agent)."""
    if AGENT_NAME != MANAGED_AGENT:
        return None  # explicit override (AI_TUTOR_AGENT), the operator chose it
    if AGENT_INSTALLED(AGENT_NAME).is_file():
        return None
    return "the read-only voice agent is not installed: run scripts/setup.sh (or: python -m ai_tutor.agent_policy install)"


def _kill_group(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass


def agent_cwd() -> Path:
    cwd = agent_policy.workdir_for(config.CONTEXT_DIR)
    if config.CONTEXT_DIR is None:
        cwd.mkdir(parents=True, exist_ok=True)
    return cwd


_LIVE_RUNS: set = set()                 # `opencode run` processes that are running right now
_LIVE_LOCK = threading.Lock()


def abort_all_runs(sessions: "SessionStore | None" = None) -> int:
    """Stop every `opencode run` that is in flight (used before a requested restart). Best effort: interrupts the
    voice session in the OpenCode service when there is one, then kills the process groups. Returns how many ran."""
    with _LIVE_LOCK:
        procs = list(_LIVE_RUNS)
    if procs and sessions is not None:
        sid = sessions.get()
        if sid:
            interrupt_opencode_session(sid)
    for p in procs:
        _kill_group(p)
    return len(procs)


def run_agent_stream(text: str, mode: str, sessions: SessionStore, ping=None,
                     model_key: str = DEFAULT_MODEL, info: dict | None = None, effort: str = "default"):
    """Yield the agent's reply text, one `text` event at a time, as the events arrive.

    Reuses the voice session (created on the first turn and persisted): `opencode run -s <id> --agent <agent>
    --model <allowlisted id>[#effort] --format json`, one retry with FALLBACK_MODEL on provider.no-route. ONE session
    serves every model: OpenCode keeps the history and records the model per message, so switching
    Sonnet <-> Haiku mid-conversation works; `--model` is always passed explicitly, so a turn never silently
    inherits the previous turn's model.

    `effort` (default|low|medium|high) is the reasoning effort = an OpenCode model variant appended as `#<effort>`
    (see model_with_effort; 'default' falls back to AI_TUTOR_EFFORT, itself 'default' = no variant).

    `info` (optional dict) is filled for instrumentation: model (key actually used), effort (what was used),
    first_text_s and total_s (seconds from spawning `opencode run` to the first text event / to the end of its output).
    """
    binary = opencode_bin()
    if not binary:
        raise AgentError("opencode binary: " + opencode_lookup().message())
    problem = voice_agent_problem()
    if problem:
        raise AgentError(problem)
    if model_key not in MODELS:
        raise AgentError(f"unknown model {model_key!r}")
    prompt = prompts.build_prompt(text, mode)
    cwd = agent_cwd()
    generation = sessions.generation
    session_id = sessions.get(str(cwd))
    if effort not in EFFORTS:
        raise AgentError(f"unknown effort {effort!r}")
    effort = resolve_effort(effort)
    model = model_with_effort(MODELS[model_key], effort)
    fallback = model_with_effort(FALLBACK_MODEL, effort)
    if info is None:
        info = {}
    info["model"] = model_key
    info["effort"] = effort
    for attempt in range(2):
        cmd = [binary, "run", "--agent", AGENT_NAME, "--format", "json"]
        if config.OPENCODE_STANDALONE:
            cmd.insert(2, "--standalone")
        if session_id:
            cmd += ["-s", session_id]
        else:
            cmd += ["--title", SESSION_TITLE]
        cmd += ["--model", model]
        cmd.append(prompt)
        t_spawn = time.time()
        info.pop("first_text_s", None)
        child_env = agent_policy.hardened_env()      # git: no pager/fsmonitor/hooks from repo config, no global config
        child_env.pop("AI_TUTOR_WORKER_SECRET", None)   # the agent has no business with the voice worker
        proc = subprocess.Popen(
            cmd, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, start_new_session=True,
            env=child_env,
        )
        with _LIVE_LOCK:
            _LIVE_RUNS.add(proc)
        lines: queue.Queue = queue.Queue()

        def reader() -> None:
            for ln in proc.stdout:  # type: ignore[union-attr]
                lines.put(ln)
            lines.put(None)

        threading.Thread(target=reader, name="tutor-agent-reader", daemon=True).start()
        deadline = time.time() + AGENT_TIMEOUT
        yielded = False
        no_route = False
        tail: list[str] = []
        finished = False
        try:
            while True:
                remaining = deadline - time.time()
                if remaining <= 0:
                    if session_id:
                        interrupt_opencode_session(session_id)
                    raise AgentError(f"the agent did not answer within {AGENT_TIMEOUT}s")
                try:
                    ln = lines.get(timeout=min(1.0, remaining))
                except queue.Empty:
                    if ping:
                        ping()  # also raises when the client hung up, which aborts the agent run
                    continue
                if ln is None:
                    finished = True
                    info["total_s"] = time.time() - t_spawn
                    break
                if '"provider.no-route"' in ln:
                    no_route = True
                sid, txt = parse_agent_line(ln)
                if sid and not session_id:
                    session_id = sid
                    sessions.set(sid, str(cwd), generation)
                    log(f"voice session {sid}")
                if txt:
                    if not yielded:
                        info["first_text_s"] = time.time() - t_spawn
                    yielded = True
                    yield txt
                elif not ln.lstrip().startswith("{"):
                    tail.append(ln.strip())
                    tail = tail[-5:]
            rc = proc.wait(timeout=10)
        finally:
            if not finished and session_id:
                # client went away / timeout mid-turn
                interrupt_opencode_session(session_id)
            _kill_group(proc)
            with _LIVE_LOCK:
                _LIVE_RUNS.discard(proc)
        if no_route and not yielded and attempt == 0 and model != fallback:
            log(f"model {model} unavailable; retry with {fallback}")
            model = fallback
            info["model"] = next((k for k, v in MODELS.items() if model_with_effort(v, effort) == model), model_key)
            info["fallback"] = True
            continue
        if not yielded:
            raise AgentError(f"agent returned no text (exit {rc}): {' | '.join(tail)[:300]}")
        return
