#!/usr/bin/env python3
"""Local "phone call" web app: speak English from a phone browser, an AI tutor answers by voice.

Pipeline per turn (hands-free, turn based). The learner's turn ends when they say the END PHRASE ("that's over for
now", env AI_TUTOR_END_PHRASE; silence timeout AI_TUTOR_END_TIMEOUT_MS) - a pause only closes a segment:
    browser mic + client-side VAD -> POST /api/segment per segment (transcribed in the background, JSON text back)
    -> page accumulates the texts, strips the end phrase -> POST /api/text-turn (the whole text; POST /api/turn with
    one audio upload still works)
    -> faster-whisper STT (stt.py) -> OpenCode agent (READ-ONLY, see agents/ai-tutor-voice.md.template)
       in ONE dedicated voice session (English-tutor hint, modes chat/tutor/strict/interview, optional
       read-only context project) -> reply cleaned for speech (speech_text), split into sentences
       -> local TTS per sentence (tts.py: Kokoro default, Piper fallback)
       -> streamed back as NDJSON, so the browser starts speaking after the first sentence.

Audio never leaves this machine: STT and TTS are local. Only the TEXT transcript (and the agent's
reply) goes to the model provider through OpenCode.
Run:  python -m ai_tutor            (with the project venv; see README.md)

SECURITY MODEL (this controls an agent that can read files on this machine):
  * binds 127.0.0.1 ONLY (there is no option to change that);
  * EVERY route needs the access token (cookie or `Authorization: Bearer`); otherwise 401.
    The only unauthenticated endpoint is POST /auth/exchange, which itself needs the token;
  * the token is 256-bit random, generated once into <state>/voice-call-token (chmod 600),
    never logged, never in a query string. It travels in the URL *fragment* (not sent to
    any server) and is exchanged once for an HttpOnly / SameSite=Strict cookie;
  * a request through a tunnel or proxy looks like loopback with a visitor-chosen Host, so
    "is it local?" is never used as a trust signal; with AI_TUTOR_PUBLIC_HOST set, any other Host gets 421;
  * body size cap, utterance length cap, one turn at a time, turn + auth-failure rate limits;
  * the model (header X-Model) is picked from an allowlist (agent.MODELS); anything else is a 400;
  * /api/text-turn takes TEXT that becomes the user message and nothing else: it cannot choose the agent, model, mode,
    voice or any permission (the agent's permissions live in its generated file, never in a request).
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import html
import inspect
import json
import os
import re
import secrets
import select
import signal
import socket
import sys
import tempfile
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from . import agent as agentmod
from . import config, prompts, speech_text, stt, tts
from .agent import (AgentError, DEFAULT_MODEL, MODEL_LABELS, MODELS, SessionStore, log, parse_model,  # noqa: F401
                    run_agent_stream, voice_agent_problem)
from .prompts import MODES, DEFAULT_MODE, build_prompt, normalize_mode  # noqa: F401
from .stt import VoiceError

STATIC_DIR = config.WEB_DIR
BIND_HOST = "127.0.0.1"  # not configurable on purpose
DEFAULT_PORT = config.DEFAULT_PORT

MAX_BODY_BYTES = 4 * 1024 * 1024        # one utterance (~60 s of opus/aac is well below this)
MAX_UTTERANCE_SECONDS = 60
MAX_LOGIN_BODY = 2048
MAX_SPOKEN_CHARS = 800                  # per reply; the rest stays text-only
MAX_CONNECTIONS = 16
TURNS_PER_MINUTE = 20
AUTH_FAIL_LIMIT = 10                    # failures per minute per client HINT (see Handler._client_hint)
AUTH_FAIL_GLOBAL_LIMIT = 60             # failures per minute over all hints: the real ceiling (hints are spoofable)
AUTH_HINT_BUCKETS = 256                 # at most this many hint buckets are tracked
PUBLIC_HOST = config.PUBLIC_HOST        # optional AI_TUTOR_PUBLIC_HOST: only this name (and loopback names) is served
PING_EVERY = 10.0
COOKIE_NAME = "vc_session"
COOKIE_MAX_AGE = 90 * 24 * 3600
AGENT_NAME = agentmod.AGENT_NAME
CONTEXT_DIR = config.CONTEXT_DIR
CONTEXT_NEWS_TEXT = prompts.CONTEXT_NEWS_TEXT
TUTOR_NAME = config.TUTOR_NAME

stt.MAX_INPUT_SECONDS = MAX_UTTERANCE_SECONDS  # enforced inside stt.transcribe

# --- end-of-utterance PHRASE mode: the page cuts the learner's speech into SEGMENTS at short pauses, each segment is
# transcribed in the background (POST /api/segment) and the accumulated text is sent as ONE turn when it ends with
# the end phrase (POST /api/text-turn), after a silence timeout, or via the Send button.
MAX_SEGMENT_BYTES = 2 * 1024 * 1024     # one segment (the page cuts at 30 s; ~60 s of opus/aac is well below this)
SEGMENTS_PER_MINUTE = 90                # a person cannot produce more than ~40 real segments a minute
MAX_SEGMENTS_INFLIGHT = 4               # queued + running segment STT jobs (one shared Whisper thread)
MAX_TEXT_CHARS = 4000                   # accumulated text of one turn
MAX_TEXT_BODY = 32 * 1024               # JSON body of /api/text-turn (text + a few numbers)
END_PHRASE_DEFAULT = config.END_PHRASE_DEFAULT
END_REASONS = ("phrase", "timeout", "button", "limit")
END_PHRASE = config.END_PHRASE
END_TIMEOUT_MS = config.END_TIMEOUT_MS


# --------------------------------------------------------------------------- segments: hallucination guard

# What Whisper typically "hears" in near-silence / noise (YouTube-subtitle artefacts). Matched on the whole
# normalised segment text, and only dropped when the segment was also short or quiet (see segment_junk_reason):
# a real, clearly spoken "Thank you." is kept. "yes" / "okay" / "no" are NOT here: they are real answers.
HALLUCINATIONS = frozenset({
    "thank you", "thanks", "thank you very much", "thanks for watching", "thank you for watching",
    "thank you so much", "thank you for listening", "you", "bye", "bye bye", "goodbye", "the end",
    "see you next time", "see you in the next video", "i'm sorry", "so", "oh", "uh", "um", "hmm", "mm", "mhm",
    "huh", "ah", "the", "and", "subscribe", "please subscribe",
})
HALLUCINATION_PREFIXES = ("subtitles by", "subtitled by", "captions by", "transcribed by", "translated by")
JUNK_MAX_VOICED_MS = 600     # a "voiced" stretch shorter than this + a hallucination phrase = junk
JUNK_MAX_RMS = 0.004         # whole-segment RMS (16 kHz float, speech is ~0.02-0.1) below this = near silence
JUNK_NO_SPEECH_PROB = 0.6    # Whisper's own "this is not speech" estimate


def _norm_words(text: str) -> list[str]:
    return re.sub(r"[^a-z0-9' ]+", " ", (text or "").lower().replace("’", "'")).split()


def segment_junk_reason(text: str, voiced_ms: float | None = None, rms: float | None = None,
                        no_speech_prob: float | None = None) -> str | None:
    """None = keep the segment text; otherwise a short reason ('empty' | 'hallucination') to drop it.
    Empty / punctuation-only text is always dropped. Known hallucination phrases ("Thank you.", "you", "Bye.",
    "Thanks for watching") and one word repeated 4+ times are dropped when the segment was short (< 600 ms of
    voiced audio, measured by the page's VAD), near-silent (RMS) or Whisper itself says it is not speech."""
    words = _norm_words(text)
    if len(re.sub(r"[^a-z0-9]", "", "".join(words))) < 2:
        return "empty"
    phrase = " ".join(words)
    suspicious = (phrase in HALLUCINATIONS or phrase.startswith(HALLUCINATION_PREFIXES)
                  or (len(words) >= 4 and len(set(words)) == 1))
    if not suspicious:
        return None
    weak = ((voiced_ms is not None and voiced_ms < JUNK_MAX_VOICED_MS)
            or (rms is not None and rms < JUNK_MAX_RMS)
            or (no_speech_prob is not None and no_speech_prob > JUNK_NO_SPEECH_PROB))
    return "hallucination" if weak else None


class TextTurnError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _clamp_int(v, lo: int, hi: int) -> int | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return max(lo, min(hi, int(v)))


def parse_text_turn(body: bytes) -> tuple[str, dict]:
    """Body of POST /api/text-turn -> (text, meta). The text becomes the user message ONLY: it can neither choose
    the agent, the model, the mode, the voice nor any permission (those come from allowlisted headers / server
    config). `meta` carries a few validated numbers for the per-turn log line, never content."""
    try:
        obj = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise TextTurnError(400, "body must be JSON") from None
    if not isinstance(obj, dict) or not isinstance(obj.get("text"), str):
        raise TextTurnError(400, "missing text")
    raw = obj["text"]
    if len(raw) > MAX_TEXT_CHARS * 2:
        raise TextTurnError(413, f"text too long (limit {MAX_TEXT_CHARS} characters)")
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", raw)          # control chars -> space (newlines too)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > MAX_TEXT_CHARS:
        raise TextTurnError(413, f"text too long (limit {MAX_TEXT_CHARS} characters)")
    if len(re.sub(r"[^A-Za-z0-9]", "", text)) < 2:
        raise TextTurnError(400, "empty text")
    end = obj.get("end")
    meta: dict = {"end": end if end in END_REASONS else "-"}
    for key, hi in (("segments", 500), ("phrase_edits", 99), ("since_speech_end_ms", 600000), ("dropped", 500)):
        v = _clamp_int(obj.get(key), 0, hi)
        if v is not None:
            meta[key] = v
    lst = obj.get("seg_stt_ms")
    if isinstance(lst, list):
        vals = [x for x in (_clamp_int(v, 0, 600000) for v in lst[:200]) if x is not None]
        if vals:
            meta["seg_stt_ms_sum"] = sum(vals)
            meta["seg_stt_ms_max"] = max(vals)
    return text, meta


# --------------------------------------------------------------------------- token

def load_or_create_token(path: Path, rotate: bool = False) -> str:
    """256-bit URL-safe token kept in a 0600 file. Created once, reused until rotated."""
    if path.is_file() and not rotate:
        token = path.read_text(encoding="utf-8").strip()
        if len(token) >= 32:
            if (path.stat().st_mode & 0o077) != 0:
                os.chmod(path, 0o600)
            return token
    token = secrets.token_urlsafe(32)
    agentmod.write_private(path, token + "\n")
    return token


def cookie_value_for(token: str) -> str:
    """Cookie = HMAC(token, label): the raw token never sits in a cookie and a rotated
    token invalidates every old cookie."""
    return hmac.new(token.encode(), b"ai-tutor-cookie-v1", hashlib.sha256).hexdigest()


# --------------------------------------------------------------------------- text helpers

_ABBREV = re.compile(r"\b(?:Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|vs|etc|e\.g|i\.e)\.$", re.I)


def _cap_first_chunk(chunks: list[str], first_max: int) -> list[str]:
    """Keep time-to-first-audio low: if the FIRST chunk is long, cut it at a clause boundary
    (comma / semicolon / colon) near `first_max` chars; no clause boundary nearby -> unchanged."""
    if not chunks or first_max <= 0 or len(chunks[0]) <= first_max + 10:
        return chunks
    first = chunks[0]
    cuts = [m.end() for m in re.finditer(r"[,;:](?=\s)", first)]
    before = [c for c in cuts if 20 <= c <= first_max + 5]
    after = [c for c in cuts if first_max + 5 < c <= first_max + 35 and len(first) - c >= 12]
    cut = before[-1] if before else (after[0] if after else 0)
    if not cut:
        return chunks
    return [first[:cut].strip(), first[cut:].strip(), *chunks[1:]]


def split_sentences(text: str, max_len: int = 220, min_len: int = 14, first_max: int = 0) -> list[str]:
    """Split speakable text into sentences for per-sentence TTS. Tiny fragments are merged
    into the next sentence and over-long ones are cut at a comma/semicolon. With `first_max`
    the first chunk is additionally capped at a clause boundary (low first-audio latency)."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return []
    raw: list[str] = []
    buf = ""
    for piece in re.split(r"(?<=[.!?])\s+", text):
        buf = f"{buf} {piece}".strip() if buf else piece
        if _ABBREV.search(buf):
            continue
        raw.append(buf)
        buf = ""
    if buf:
        raw.append(buf)
    out: list[str] = []
    for s in raw:
        while len(s) > max_len:
            cut = max(s.rfind(", ", 0, max_len), s.rfind("; ", 0, max_len), s.rfind(": ", 0, max_len))
            if cut < max_len * 0.4:
                cut = s.rfind(" ", 0, max_len)
            if cut <= 0:
                break
            out.append(s[: cut + 1].strip())
            s = s[cut + 1:].strip()
        if s:
            out.append(s)
    merged: list[str] = []
    carry = ""
    for s in out:
        if carry and first_max and not merged and len(carry) >= 8 and len(carry) + len(s) + 1 > first_max + 10:
            merged.append(carry)  # short opener ("Oh nice!") would make the first chunk too slow: say it alone
            carry = ""
        s = f"{carry} {s}".strip() if carry else s
        if len(s) < min_len:
            carry = s
            continue
        merged.append(s)
        carry = ""
    if carry:
        # a short tail joins the previous chunk, but never bloats the FIRST chunk past the latency cap
        if merged and not (first_max and len(merged) == 1 and len(merged[0]) + len(carry) > first_max + 10):
            merged[-1] = f"{merged[-1]} {carry}"
        else:
            merged.append(carry)
    return _cap_first_chunk(merged, first_max)


def speakable_sentences(text: str, voice: "tts.Voice | None" = None, first: bool = True) -> list[str]:
    """Agent text -> list of chunks to speak: markdown stripped (speech_text.spoken_summary), numbers/abbreviations/
    symbols normalised (speech_text.prepare_for_speech), split into sentences. `first` = this is the first text of the
    turn, so its first chunk is capped for low latency."""
    spoken = speech_text.spoken_summary(text or "", limit=6000)
    spoken = spoken.replace(" The full answer is in the text message.", "")
    spoken = speech_text.prepare_for_speech(spoken)
    if voice is None:
        return split_sentences(spoken)
    return split_sentences(spoken, min_len=voice.min_chunk_chars, first_max=voice.first_chunk_chars if first else 0)


# --------------------------------------------------------------------------- speech engines

def tts_wav(text: str, voice: str | None = None) -> tuple[bytes, float]:
    """Local TTS -> WAV bytes (16-bit mono PCM; plays everywhere incl. iOS Safari).
    `voice` is an id from tts.CATALOG (`kokoro:af_heart`, `piper:...`); None = configured default."""
    return tts.synth_wav(text, voice)


def call_engines_available() -> tuple[bool, str]:
    """STT libs + whisper model + ffmpeg + at least one usable TTS voice (Kokoro or Piper)."""
    ok, why = stt.stt_available()
    if not ok:
        return False, why
    return tts.available()


def stt_file(path: Path) -> dict:
    return stt.transcribe(path)


def warm_models() -> None:
    try:
        t0 = time.time()
        stt._stt_executor.submit(stt._get_whisper).result()
        tts_wav("Hello there, I'm ready when you are.")
        log(f"models warm in {time.time() - t0:.1f}s")
    except Exception as e:  # noqa: BLE001
        log(f"warm-up failed: {e}")


# --------------------------------------------------------------------------- app + http

class App:
    """Holds config, auth state and the (injectable) speech/agent engines."""

    def __init__(self, token: str, state_dir: Path, stt=stt_file, tts=tts_wav, agent=None, token_path: Path | None = None):
        self.token = token
        self.cookie = cookie_value_for(token)
        self.token_path = token_path          # when given, a rotated token file is picked up without a restart
        self._token_mtime = self._token_file_mtime()
        self.state_dir = state_dir
        self.sessions = SessionStore(state_dir / "voice-call-session.json")
        self.stt = stt
        self.tts = tts
        try:  # test doubles / old engines may take just (text)
            self._tts_takes_voice = "voice" in inspect.signature(tts).parameters
        except (TypeError, ValueError):
            self._tts_takes_voice = False
        self.agent = agent or (lambda text, mode, ping=None, model=DEFAULT_MODEL, info=None:
                               run_agent_stream(text, mode, self.sessions, ping, model, info))
        self.turn_lock = threading.Lock()
        self._rl_lock = threading.Lock()
        self._auth_fails: deque[float] = deque()                 # all failures (global ceiling)
        self._auth_fails_by_hint: dict[str, deque[float]] = {}   # failures per client hint
        self._turns: deque[float] = deque()
        self._segments: deque[float] = deque()
        self.segment_slots = threading.BoundedSemaphore(MAX_SEGMENTS_INFLIGHT)
        self.end_phrase = END_PHRASE
        self.end_timeout_ms = END_TIMEOUT_MS

    def run_agent(self, text: str, mode: str, ping, model: str, info: dict):
        """Call the (injectable) agent. Test doubles and old engines may take just (text, mode, ping):
        `model` / `info` are passed only to agents that declare them."""
        try:
            params = inspect.signature(self.agent).parameters
        except (TypeError, ValueError):
            params = {}
        kw = {}
        if "model" in params:
            kw["model"] = model
        if "info" in params:
            kw["info"] = info
        return self.agent(text, mode, ping, **kw)

    def speak(self, text: str, voice: str | None):
        return self.tts(text, voice=voice) if self._tts_takes_voice else self.tts(text)

    # -- token rotation (`--rotate-token` rewrites the file; the running server must stop accepting the old token)
    def _token_file_mtime(self) -> int | None:
        try:
            return self.token_path.stat().st_mtime_ns if self.token_path else None
        except OSError:
            return None

    def refresh_token(self) -> None:
        m = self._token_file_mtime()
        if m is None or m == self._token_mtime:
            return
        with self._rl_lock:
            try:
                tok = self.token_path.read_text(encoding="utf-8").strip()  # type: ignore[union-attr]
            except OSError:
                return
            self._token_mtime = m
            if len(tok) >= 32 and tok != self.token:
                self.token = tok
                self.cookie = cookie_value_for(tok)
                log("access token was rotated: old links and cookies no longer work")

    # -- rate limits
    def auth_locked(self, hint: str = "") -> float:
        """Seconds until the auth-failure lockout ends (0 = not locked). Two limits: AUTH_FAIL_LIMIT per client `hint`
        and AUTH_FAIL_GLOBAL_LIMIT overall. Behind `tailscale serve` every peer connects from 127.0.0.1, so the hint
        (Tailscale-User-Login / X-Forwarded-For) only separates well-behaved clients from each other. It is NOT
        authentication: a client can send any hint, which is why the global ceiling stays."""
        now = time.time()
        with self._rl_lock:
            self._prune_fails(now)
            wait = 0.0
            for dq, limit in ((self._auth_fails, AUTH_FAIL_GLOBAL_LIMIT), (self._auth_fails_by_hint.get(hint), AUTH_FAIL_LIMIT)):
                if dq is not None and len(dq) >= limit:
                    wait = max(wait, 60 - (now - dq[0]))
            return max(1.0, wait) if wait else 0.0

    def _prune_fails(self, now: float) -> None:
        for dq in [self._auth_fails, *self._auth_fails_by_hint.values()]:
            while dq and now - dq[0] > 60:
                dq.popleft()
        for k in [k for k, dq in self._auth_fails_by_hint.items() if not dq]:
            del self._auth_fails_by_hint[k]

    def note_auth_failure(self, hint: str = "") -> None:
        now = time.time()
        with self._rl_lock:
            self._prune_fails(now)
            self._auth_fails.append(now)
            if hint in self._auth_fails_by_hint or len(self._auth_fails_by_hint) < AUTH_HINT_BUCKETS:
                self._auth_fails_by_hint.setdefault(hint, deque()).append(now)
            else:   # bucket table full (hint spraying): count it under the shared "" bucket, never grow
                self._auth_fails_by_hint.setdefault("", deque()).append(now)

    def turn_allowed(self) -> bool:
        now = time.time()
        with self._rl_lock:
            while self._turns and now - self._turns[0] > 60:
                self._turns.popleft()
            if len(self._turns) >= TURNS_PER_MINUTE:
                return False
            self._turns.append(now)
            return True

    def segment_allowed(self) -> bool:
        now = time.time()
        with self._rl_lock:
            while self._segments and now - self._segments[0] > 60:
                self._segments.popleft()
            if len(self._segments) >= SEGMENTS_PER_MINUTE:
                return False
            self._segments.append(now)
            return True

    # -- auth
    def check_credentials(self, authorization: str | None, cookie_header: str | None) -> str:
        """'ok' | 'bad' (credentials presented but wrong) | 'none'."""
        self.refresh_token()
        if authorization:
            m = re.match(r"^Bearer\s+(\S+)\s*$", authorization)
            if m:
                return "ok" if hmac.compare_digest(m.group(1).encode(), self.token.encode()) else "bad"
            return "bad"
        if cookie_header:
            for part in cookie_header.split(";"):
                k, _, v = part.strip().partition("=")
                if k == COOKIE_NAME:
                    return "ok" if hmac.compare_digest(v.encode(), self.cookie.encode()) else "bad"
        return "none"


CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
}
STATIC_ROUTES = {
    "/": "index.html",
    "/index.html": "index.html",
    "/app.js": "app.js",
    "/vad.js": "vad.js",
    "/turn.js": "turn.js",
    "/style.css": "style.css",
    "/icon-192.png": "icon-192.png",
    "/icon-512.png": "icon-512.png",
}

LOGIN_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>AI tutor</title>
<style nonce="%(n)s">body{font-family:system-ui,sans-serif;background:#10141a;color:#e8eaed;display:flex;
min-height:100vh;align-items:center;justify-content:center;margin:0}main{max-width:22rem;padding:1.5rem}
input,button{font:inherit;width:100%%;box-sizing:border-box;padding:.7rem;border-radius:.5rem;border:1px solid #445;
background:#1a212b;color:inherit;margin-top:.6rem}button{background:#2d7ff9;border:0}p{color:#9aa4b2}</style></head>
<body><main><h1>AI tutor</h1><p id="m">Not signed in. Open the private link again, or paste it here.</p>
<input id="t" type="password" autocomplete="off" placeholder="paste link or access token">
<button id="b">Sign in</button></main>
<script nonce="%(n)s">
(function(){var m=document.getElementById('m');
function tokenFrom(s){s=(s||'').trim();var i=s.indexOf('#t=');if(i>=0)s=s.slice(i+3);
 else if(s.slice(0,3)==='t=')s=s.slice(2);return s}
async function go(tok){if(!tok)return;m.textContent='Signing in...';
 try{var r=await fetch('/auth/exchange',{method:'POST',headers:{'Content-Type':'application/json'},
 body:JSON.stringify({token:tok}),credentials:'same-origin'});
 if(r.ok){history.replaceState(null,'',location.pathname);location.reload()}
 else if(r.status===429)m.textContent='Too many attempts. Wait a minute.';
 else m.textContent='Wrong or expired link.'}catch(e){m.textContent='Network error.'}}
document.getElementById('b').onclick=function(){go(tokenFrom(document.getElementById('t').value))};
function fromHash(){var h=location.hash;if(h.indexOf('#t=')===0){var t=tokenFrom(h);history.replaceState(null,'',location.pathname);go(t)}}
window.addEventListener('hashchange',fromHash);fromHash();
})();
</script></body></html>"""


class ReusableServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 16

    def __init__(self, addr, handler, app: App):
        self.app = app
        self._conn_sem = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(addr, handler)

    def process_request(self, request, client_address):
        if not self._conn_sem.acquire(blocking=False):
            try:
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError)):
            return  # phones drop connections all the time; not worth a traceback
        super().handle_error(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._conn_sem.release()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "AiTutor"
    sys_version = ""
    timeout = 30  # per socket operation: stalled/slowloris clients get dropped

    # -- logging: never the query string, never headers
    def log_request(self, code="-", size="-"):
        path = urlsplit(self.path).path[:80]
        log(f"{self.command} {path} -> {code}")

    def log_message(self, fmt, *args):
        log("http: " + (fmt % args)[:160])

    # -- helpers
    @property
    def app(self) -> App:
        return self.server.app  # type: ignore[attr-defined]

    def _host_name(self) -> str:
        """Host header without port and brackets, lower case ('' when missing)."""
        h = (self.headers.get("Host") or "").strip().lower()
        if h.startswith("["):
            return h[1:].split("]", 1)[0]
        name, sep, port = h.rpartition(":")
        return name if sep and port.isdigit() else h

    def _is_local_host(self) -> bool:
        return self._host_name() in ("127.0.0.1", "localhost", "::1")

    def _host_allowed(self) -> bool:
        """Without AI_TUTOR_PUBLIC_HOST every Host is served (behaviour unchanged); with it only that name and loopback."""
        return PUBLIC_HOST is None or self._is_local_host() or self._host_name() == PUBLIC_HOST

    def _client_hint(self) -> str:
        """Lockout bucket hint ONLY (never authentication, never logged): the tailnet login or the first
        X-Forwarded-For address, as sent by the proxy in front of us (or by a client: assume it can be forged)."""
        v = self.headers.get("Tailscale-User-Login") or (self.headers.get("X-Forwarded-For") or "").split(",")[0]
        v = "".join(c for c in v.strip().lower()[:80] if c.isprintable())
        return v

    def _security_headers(self, csp_extra: str = "") -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Permissions-Policy", "microphone=(self), camera=(), geolocation=()")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "connect-src 'self'; manifest-src 'self'; base-uri 'none'; form-action 'none'; "
            "frame-ancestors 'none'" if not csp_extra else csp_extra,
        )

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None, csp: str = "") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self._security_headers(csp)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        if self.command == "HEAD":
            self.end_headers()
            return
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj: dict, extra: dict | None = None) -> None:
        self._send(code, json.dumps(obj).encode(), "application/json", extra)

    def _reject_and_close(self, code: int, msg: str) -> None:
        self.close_connection = True
        self._json(code, {"error": msg}, {"Connection": "close"})

    def _same_origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin or origin == "null":
            return origin is None
        return urlsplit(origin).netloc.lower() == (self.headers.get("Host") or "").lower()

    # -- dispatch: auth first for EVERY method and path
    def _dispatch(self) -> None:
        app = self.app
        path = urlsplit(self.path).path

        if not self._host_allowed():   # before anything else, auth included: a rebinding page must not even reach the login
            return self._reject_and_close(421, "misdirected request: unknown host")

        if self.command == "POST" and path == "/auth/exchange":
            return self._exchange()

        state = app.check_credentials(self.headers.get("Authorization"), self.headers.get("Cookie"))
        if state != "ok":
            # Lockout only throttles guessing; a valid token always works, so an attacker
            # cannot lock the owner out by spamming wrong tokens.
            hint = self._client_hint()
            locked = app.auth_locked(hint)
            if locked:
                return self._json(429, {"error": "too many failed attempts"}, {"Retry-After": str(int(locked) + 1)})
            if state == "bad":
                app.note_auth_failure(hint)
            self.close_connection = True if self.command == "POST" else self.close_connection
            if self.command in ("GET", "HEAD") and path == "/" and "text/html" in (self.headers.get("Accept") or ""):
                nonce = secrets.token_urlsafe(12)
                csp = (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                       "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
                return self._send(401, (LOGIN_HTML % {"n": nonce}).encode(), "text/html; charset=utf-8", csp=csp)
            return self._json(401, {"error": "unauthorized"})

        if self.command in ("GET", "HEAD"):
            if path in STATIC_ROUTES:
                return self._static(STATIC_ROUTES[path])
            if path == "/manifest.webmanifest":
                return self._manifest()
            if path == "/api/status":
                return self._json(200, {
                    "ok": True,
                    "session": bool(app.sessions.get()),
                    "agent": AGENT_NAME, "agent_problem": voice_agent_problem(),
                    "context": CONTEXT_DIR is not None, "tutor": TUTOR_NAME,
                    "models": list(MODELS), "default_model": DEFAULT_MODEL,
                    "max_utterance_s": MAX_UTTERANCE_SECONDS,
                    "end_phrase": app.end_phrase, "end_timeout_ms": app.end_timeout_ms,
                })
            if path == "/api/voices":
                return self._json(200, {
                    "default": tts.default_voice().id,
                    "voices": [{"id": v.id, "label": v.label} for v in tts.available_voices()],
                    "modes": list(MODES), "default_mode": DEFAULT_MODE,
                    "models": [{"id": k, "label": MODEL_LABELS[k]} for k in MODELS], "default_model": DEFAULT_MODEL,
                    "end_phrase": app.end_phrase, "end_timeout_ms": app.end_timeout_ms,
                })
            return self._json(404, {"error": "not found"})
        if self.command == "POST":
            if not self._same_origin_ok():
                return self._reject_and_close(403, "cross-origin request refused")
            if path == "/api/turn":
                return self._turn()
            if path == "/api/segment":
                return self._segment()
            if path == "/api/text-turn":
                return self._turn(text=True)
            if path == "/api/context-news":
                if CONTEXT_DIR is None:      # feature off: nothing to ask about
                    return self._reject_and_close(404, "no context project configured (AI_TUTOR_CONTEXT_DIR)")
                return self._turn(news=True)
            if path == "/api/reset":
                app.sessions.clear()
                self._drain_small_body()
                return self._json(200, {"ok": True})
            return self._reject_and_close(404, "not found")
        return self._reject_and_close(405, "method not allowed")

    do_GET = do_POST = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _dispatch

    def _drain_small_body(self) -> None:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if 0 < n <= MAX_LOGIN_BODY:
            self.rfile.read(n)
        elif n > MAX_LOGIN_BODY:
            self.close_connection = True

    # -- routes
    def _static(self, name: str) -> None:
        f = STATIC_DIR / name
        try:
            data = f.read_bytes()
        except OSError:
            return self._json(404, {"error": "not found"})
        if name == "index.html":
            icon = STATIC_DIR / "icon-192.png"
            b64 = base64.b64encode(icon.read_bytes()).decode() if icon.is_file() else ""
            data = data.replace(b"__ICON__", b64.encode())
            data = data.replace(b"__TUTOR__", html.escape(TUTOR_NAME, quote=True).encode())
            data = data.replace(b"__CONTEXT__", b"1" if CONTEXT_DIR is not None else b"0")
        self._send(200, data, CONTENT_TYPES.get(f.suffix, "application/octet-stream"))

    def _manifest(self) -> None:
        icons = []
        for name, size in (("icon-192.png", "192x192"), ("icon-512.png", "512x512")):
            f = STATIC_DIR / name
            if f.is_file():
                uri = "data:image/png;base64," + base64.b64encode(f.read_bytes()).decode()
                icons.append({"src": uri, "sizes": size, "type": "image/png", "purpose": "any"})
        manifest = {
            "name": f"{TUTOR_NAME} - AI tutor", "short_name": TUTOR_NAME[:12], "start_url": "/", "scope": "/",
            "display": "standalone", "background_color": "#10141a", "theme_color": "#10141a",
            "icons": icons,
        }
        self._send(200, json.dumps(manifest).encode(), "application/manifest+json")

    def _exchange(self) -> None:
        app = self.app
        app.refresh_token()
        if not self._same_origin_ok():
            return self._reject_and_close(403, "cross-origin request refused")
        try:
            n = int(self.headers.get("Content-Length") or "")
        except ValueError:
            return self._reject_and_close(411, "Content-Length required")
        if n <= 0 or n > MAX_LOGIN_BODY:
            return self._reject_and_close(413, "bad body size")
        raw = self.rfile.read(n)
        try:
            token = str(json.loads(raw).get("token", ""))
        except (json.JSONDecodeError, AttributeError):
            token = ""
        if not token or not hmac.compare_digest(token.encode(), app.token.encode()):
            hint = self._client_hint()
            locked = app.auth_locked(hint)
            if locked:
                return self._json(429, {"error": "too many failed attempts"}, {"Retry-After": str(int(locked) + 1)})
            app.note_auth_failure(hint)
            return self._json(401, {"error": "unauthorized"})
        cookie = f"{COOKIE_NAME}={app.cookie}; Path=/; Max-Age={COOKIE_MAX_AGE}; HttpOnly; SameSite=Strict"
        if not self._is_local_host():
            cookie += "; Secure"
        self._json(200, {"ok": True}, {"Set-Cookie": cookie})

    def _emit(self, obj: dict) -> None:
        data = (json.dumps(obj, separators=(",", ":")) + "\n").encode()
        self.wfile.write(b"%x\r\n" % len(data) + data + b"\r\n")
        self.wfile.flush()

    def _turn(self, news: bool = False, text: bool = False) -> None:
        """POST /api/turn (one audio utterance), POST /api/context-news (news=True: a fixed text question "what is going
        on in my project?", no audio, no client-chosen text; only with a context project) or POST /api/text-turn
        (text=True: the text that the page accumulated from /api/segment replies; JSON {"text", + a few numbers for the
        log}; the text becomes the user message and nothing else: agent, model, mode and voice come from the same
        allowlisted headers / server config)."""
        app = self.app
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            return self._reject_and_close(411, "Content-Length required")
        try:
            n = int(self.headers.get("Content-Length") or ("0" if news else ""))
        except ValueError:
            return self._reject_and_close(411, "Content-Length required")
        if news:
            if n > MAX_LOGIN_BODY:
                return self._reject_and_close(413, "bad body size")
        elif n <= 0:
            return self._reject_and_close(400, "empty body")
        elif text and n > MAX_TEXT_BODY:
            return self._reject_and_close(413, f"body too large (limit {MAX_TEXT_BODY} bytes)")
        if n > MAX_BODY_BYTES:
            return self._reject_and_close(413, f"body too large (limit {MAX_BODY_BYTES} bytes)")
        model = parse_model(self.headers.get("X-Model"))
        if model is None:   # the allowlist is the only way a model name reaches the command line
            return self._reject_and_close(400, "unknown model (allowed: " + ", ".join(MODELS) + ")")
        if not app.turn_allowed():
            return self._reject_and_close(429, "too many turns, slow down")
        if not app.turn_lock.acquire(blocking=False):
            return self._reject_and_close(429, "another turn is still running")
        try:
            body = self._read_exact(n)
            if body is None:
                self.close_connection = True
                return
            t_in = time.time()
            user_text: str | None = None
            meta: dict = {}
            if text:
                try:
                    user_text, meta = parse_text_turn(body)
                except TextTurnError as e:
                    return self._reject_and_close(e.code, e.message)
            # the news summary is a plain recap: always "chat" mode (no tips, no interview question)
            mode = "chat" if news else normalize_mode(self.headers.get("X-Mode"), self.headers.get("X-Practice"))
            voice_id = self.headers.get("X-Voice") or None
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            self._security_headers()
            self.end_headers()
            self.close_connection = True
            try:
                self._run_turn(body, mode, t_in, voice_id, fixed_text=CONTEXT_NEWS_TEXT if news else user_text, model=model,
                               meta=meta)
                self.wfile.write(b"0\r\n\r\n")
            except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
                log("client went away mid-turn")
        finally:
            app.turn_lock.release()

    def _segment(self) -> None:
        """POST /api/segment: ONE finished audio segment of an utterance that is still going on -> JSON
        {"text", "dropped", "stt_ms", "audio_s"}. Runs on the shared single STT thread while the learner keeps talking, does
        not touch the agent and does not take the turn lock. Same body formats as /api/turn (ffmpeg decodes anything).
        Header X-Seg-Voiced-Ms (how long the page's VAD heard voice in this segment) only feeds the hallucination guard."""
        app = self.app
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            return self._reject_and_close(411, "Content-Length required")
        try:
            n = int(self.headers.get("Content-Length") or "")
        except ValueError:
            return self._reject_and_close(411, "Content-Length required")
        if n <= 0:
            return self._reject_and_close(400, "empty body")
        if n > MAX_SEGMENT_BYTES:
            return self._reject_and_close(413, f"segment too large (limit {MAX_SEGMENT_BYTES} bytes)")
        if not app.segment_allowed():
            return self._reject_and_close(429, "too many segments, slow down")
        if not app.segment_slots.acquire(blocking=False):
            return self._reject_and_close(429, "speech recognition is busy")
        try:
            body = self._read_exact(n)
            if body is None:
                self.close_connection = True
                return
            if self._client_gone():       # the learner hung up / cleared while the upload was running: skip the STT work
                self.close_connection = True
                return
            try:
                voiced_ms = float(self.headers.get("X-Seg-Voiced-Ms") or "")
            except ValueError:
                voiced_ms = None
            t0 = time.time()
            with tempfile.TemporaryDirectory(prefix="ai-tutor-seg-") as td:
                src = Path(td) / "segment.bin"
                src.write_bytes(body)
                try:
                    st = app.stt(src)
                except stt.VoiceError as e:
                    return self._json(422, {"error": str(e)})
                except Exception as e:  # noqa: BLE001
                    log(f"segment stt crashed: {type(e).__name__}: {e}")
                    return self._json(500, {"error": "speech recognition failed"})
            stt_ms = round((time.time() - t0) * 1000)
            text = (st.get("text") or "").strip()
            reason = segment_junk_reason(text, voiced_ms, st.get("rms"), st.get("no_speech_prob"))
            # numbers only: never the transcript
            log("segment idx={} audio_s={} stt_ms={} chars={} dropped={}".format(
                (self.headers.get("X-Seg") or "-")[:6], round(st.get("seconds", 0), 1), stt_ms, len(text), reason or "-"))
            self._json(200, {"text": "" if reason else text, "dropped": reason or "", "stt_ms": stt_ms,
                             "audio_s": round(st.get("seconds", 0), 2)})
        finally:
            app.segment_slots.release()

    def _client_gone(self) -> bool:
        """True when the browser closed the connection (hang-up / barge-in abort)."""
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
            return bool(readable) and self.connection.recv(1, socket.MSG_PEEK) == b""
        except OSError:
            return True

    def _read_exact(self, n: int) -> bytes | None:
        buf = bytearray()
        try:
            while len(buf) < n:
                chunk = self.rfile.read(min(65536, n - len(buf)))
                if not chunk:
                    return None
                buf += chunk
        except (TimeoutError, OSError):
            return None
        return bytes(buf)

    def _run_turn(self, body: bytes, mode: str, t_in: float, voice_id: str | None = None,
                  fixed_text: str | None = None, model: str = DEFAULT_MODEL, meta: dict | None = None) -> None:
        app = self.app
        try:
            voice = tts.resolve(voice_id)   # unknown / uninstalled ids fall back to the default
        except VoiceError:
            voice = None
        timings: dict = {}
        if fixed_text is not None:                # text turn / server-side text (context news): no speech recognition
            text = fixed_text
        else:
            self._emit({"type": "state", "state": "transcribing"})
            with tempfile.TemporaryDirectory(prefix="ai-tutor-turn-") as td:
                src = Path(td) / "utterance.bin"
                src.write_bytes(body)
                t_stt = time.time()
                try:
                    st = app.stt(src)
                except VoiceError as e:
                    return self._emit({"type": "error", "message": str(e)})
                except Exception as e:  # noqa: BLE001
                    log(f"stt crashed: {type(e).__name__}: {e}")
                    return self._emit({"type": "error", "message": "speech recognition failed"})
            timings["convert_s"] = round(st.get("convert_s", 0), 2)
            timings["stt_s"] = round(st.get("stt_s", 0), 2)
            timings["audio_s"] = round(st.get("seconds", 0), 2)
            timings["stt_ms"] = round((time.time() - t_stt) * 1000)   # wall time of convert + transcribe
            text = (st.get("text") or "").strip()
            if len(re.sub(r"[^A-Za-z0-9]", "", text)) < 2:
                return self._emit({"type": "empty"})
        self._emit({"type": "transcript", "text": text, "model": model})
        self._emit({"type": "state", "state": "thinking"})

        t_agent = time.time()
        seq = 0
        spoken_chars = 0
        first_audio: float | None = None
        first_text: float | None = None
        reply_chars = 0
        tts_first_s: float | None = None
        agent_wait = 0.0
        info: dict = {}
        last_ping = [time.time()]

        def ping() -> None:
            if self._client_gone():
                raise BrokenPipeError("client disconnected")
            if time.time() - last_ping[0] >= PING_EVERY:
                last_ping[0] = time.time()
                self._emit({"type": "ping"})

        try:
            chunks = iter(app.run_agent(text, mode, ping, model, info))
            while True:
                t_wait = time.time()
                try:
                    chunk = next(chunks)
                except StopIteration:
                    agent_wait += time.time() - t_wait
                    break
                agent_wait += time.time() - t_wait      # time blocked on the agent (TTS time excluded)
                is_first_chunk = first_text is None
                if first_text is None:
                    first_text = time.time() - t_agent
                for sentence in speakable_sentences(chunk, voice, first=is_first_chunk):
                    reply_chars += len(sentence)
                    can_speak = spoken_chars < MAX_SPOKEN_CHARS and not speech_text.looks_non_english(sentence)
                    if not can_speak:
                        self._emit({"type": "reply", "seq": seq, "text": sentence, "spoken": False})
                        seq += 1
                        continue
                    t_tts = time.time()
                    try:
                        wav, dur = app.speak(sentence, voice.id if voice else None)
                    except VoiceError as e:
                        self._emit({"type": "reply", "seq": seq, "text": sentence, "spoken": False})
                        log(f"tts failed: {e}")
                        seq += 1
                        continue
                    spoken_chars += len(sentence)
                    self._emit({"type": "reply", "seq": seq, "text": sentence, "spoken": True})
                    self._emit({
                        "type": "audio", "seq": seq, "mime": "audio/wav",
                        "duration": round(dur, 2), "data": base64.b64encode(wav).decode(),
                    })
                    if first_audio is None:
                        first_audio = time.time() - t_in
                        tts_first_s = time.time() - t_tts
                    seq += 1
        except AgentError as e:
            return self._emit({"type": "error", "message": str(e)})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            raise
        except Exception as e:  # noqa: BLE001
            log(f"agent crashed: {type(e).__name__}: {e}")
            return self._emit({"type": "error", "message": "the agent failed"})
        timings["agent_first_text_s"] = round(first_text, 2) if first_text is not None else None
        timings["first_audio_s"] = round(first_audio, 2) if first_audio is not None else None
        timings["total_s"] = round(time.time() - t_in, 2)
        timings["sentences"] = seq
        timings["mode"] = mode
        timings["voice"] = voice.id if voice else None
        used = info.get("model", model)                  # differs from the request only after a provider fallback
        timings["model"] = used
        timings["model_requested"] = model
        # instrumentation (milliseconds): agent_first_text_ms = from starting `opencode run` to its first text;
        # agent_total_ms = until its output ended (real agent) or, for engines that do not report it, the time
        # spent waiting for the agent; tts_first_ms = synthesis time of the first spoken sentence.
        timings["agent_first_text_ms"] = round(1000 * info.get("first_text_s", first_text)) if first_text is not None else None
        timings["agent_total_ms"] = round(1000 * info.get("total_s", agent_wait))
        timings["tts_first_ms"] = round(1000 * tts_first_s) if tts_first_s is not None else None
        timings["first_audio_ms"] = round(1000 * first_audio) if first_audio is not None else None
        timings["reply_chars"] = reply_chars
        # phrase mode (text turns): how the turn ended and how long it took from the last word to the first sound
        phrase_log = ""
        if meta:
            for k in ("end", "segments", "dropped", "seg_stt_ms_sum", "seg_stt_ms_max", "phrase_edits", "since_speech_end_ms"):
                if k in meta:
                    timings[k] = meta[k]
            if "since_speech_end_ms" in meta and timings["first_audio_ms"] is not None:
                # client: last voiced frame -> request sent (silence + last segment STT + wait) + server: request -> first audio
                timings["speech_end_to_first_audio_ms"] = meta["since_speech_end_ms"] + timings["first_audio_ms"]
            phrase_log = " " + " ".join(f"{k}={timings[k]}" for k in (
                "end", "segments", "dropped", "seg_stt_ms_sum", "seg_stt_ms_max", "phrase_edits", "since_speech_end_ms",
                "speech_end_to_first_audio_ms") if k in timings)
        self._emit({"type": "done", "timings": timings})
        # one line per turn, numbers and names only: never the transcript, the reply, the token or audio
        log("turn model={} mode={} stt_ms={} agent_first_text_ms={} agent_total_ms={} tts_first_ms={} "
            "first_audio_ms={} total_ms={} sentences={} reply_chars={}{}{}".format(
                used, mode, timings.get("stt_ms", "-"), timings["agent_first_text_ms"], timings["agent_total_ms"],
                timings["tts_first_ms"], timings["first_audio_ms"], round(1000 * timings["total_s"]), seq, reply_chars,
                " fallback=1" if info.get("fallback") else "", phrase_log))


def make_server(app: App, port: int) -> ReusableServer:
    return ReusableServer((BIND_HOST, port), Handler, app)


# --------------------------------------------------------------------------- CLI

def state_dir_default() -> Path:
    return config.STATE_DIR


def preflight() -> tuple[bool, list[str]]:
    """Everything the call needs, one line each ("ok ..." / "FAIL ..."). Used by `--check` and the setup script."""
    lines: list[str] = []
    good = True

    def row(ok: bool, msg: str) -> None:
        nonlocal good
        good = good and ok
        lines.append(("ok   " if ok else "FAIL ") + msg)

    ok, why = stt.stt_available()
    row(ok, f"speech recognition (faster-whisper {stt.STT_MODEL}): {why}")
    ok, why = tts.available()
    row(ok, f"speech synthesis, default voice: {why}")
    row(bool(tts.available_voices()), "installed voices: " + (", ".join(v.id for v in tts.available_voices()) or "none"))
    fb = tts.FALLBACK_ID
    if fb not in {v.id for v in tts.CATALOG}:
        lines.append(f"warn fallback voice {fb} is not in the voice catalog and will be ignored "
                     "(AI_TUTOR_FALLBACK_VOICE, e.g. en_GB-alba-medium; see THIRD_PARTY_NOTICES.md)")
    else:
        lines.append(f"info fallback voice: {fb} ({'installed' if any(v.id == fb for v in tts.available_voices()) else 'not installed'})")
    lines.append(f"info end phrase: \"{END_PHRASE}\", silence timeout {END_TIMEOUT_MS} ms")
    binary = agentmod.opencode_bin()
    row(binary is not None, f"opencode binary: {binary or 'not found (install OpenCode, see README)'}")
    problem = voice_agent_problem()
    row(problem is None, f"agent '{AGENT_NAME}': {problem or 'installed'}")
    if AGENT_NAME == agentmod.MANAGED_AGENT:
        try:
            from . import agent_policy
            fresh, msg = agent_policy.status(CONTEXT_DIR)
            if not fresh and problem is None:
                lines.append("warn " + msg)
        except Exception as e:  # noqa: BLE001
            lines.append(f"warn could not compare the agent file with the template: {e}")
    if CONTEXT_DIR is None:
        lines.append("info context project: off (AI_TUTOR_CONTEXT_DIR not set)")
    else:
        row(CONTEXT_DIR.is_dir(), f"context project (read-only): {CONTEXT_DIR}")
    lines.extend(security_notes())
    return good, lines


def security_notes() -> list[str]:
    """`warn ...` / `info ...` lines about the safety of the setup; also printed at server start."""
    from . import agent_policy
    out: list[str] = []
    if config.PUBLIC_HOST_RAW and PUBLIC_HOST is None:
        out.append(f"warn AI_TUTOR_PUBLIC_HOST is not a plain host name and is ignored: {config.PUBLIC_HOST_RAW!r}")
    elif PUBLIC_HOST:
        out.append(f"info public host: only {PUBLIC_HOST} and localhost are served (other Host headers get 421)")
    else:
        out.append("info AI_TUTOR_PUBLIC_HOST not set: any Host header is served and Secure cookies depend on it "
                   "(set it to your tailnet name, see docs/security.md)")
    w = agentmod.service_file_warning()
    if w:
        out.append("warn " + w)
    if CONTEXT_DIR is not None:
        if not agent_policy.git_env_supported():
            out.append("warn git is older than 2.32 (or missing): GIT_CONFIG_COUNT/GIT_CONFIG_GLOBAL are ignored, only the "
                       "-c options inside the allowed git command apply")
        risky = agent_policy.repo_config_warnings(CONTEXT_DIR)
        if risky:
            out.append("warn the context repo's .git/config sets keys that make git run programs and that the hardening "
                       "cannot override (the agent runs git status/log/diff/show/grep there): " + ", ".join(risky))
        if not config.OPENCODE_STANDALONE:
            out.append("info git hardening env is passed to `opencode run`, but the shared OpenCode service runs the agent's "
                       "tools itself: give the service the same variables (python -m ai_tutor.agent_policy git-env); the "
                       "allowed git commands carry the essential -c options anyway")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ai-tutor", description="AI English tutor voice call server "
                                 "(127.0.0.1 only, token protected)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--show-link", action="store_true",
                    help="print the private access link (contains the token!) and exit")
    ap.add_argument("--base-url", default=None,
                    help="with --show-link: https base URL of the Tailscale name instead of http://127.0.0.1:PORT")
    ap.add_argument("--rotate-token", action="store_true", help="generate a new token (invalidates old links) and exit")
    ap.add_argument("--no-warmup", action="store_true", help="do not preload Whisper/TTS at start")
    ap.add_argument("--check", action="store_true", help="check models, voices, OpenCode and the agent, then exit")
    args = ap.parse_args(argv)

    state_dir = state_dir_default()
    token_path = state_dir / "voice-call-token"

    if args.check:
        good, lines = preflight()
        print("\n".join(lines))
        return 0 if good else 1
    if args.rotate_token:
        load_or_create_token(token_path, rotate=True)
        print(f"New token written to {token_path} (chmod 600). Old links and cookies are now invalid "
              "(a running server picks the new token up immediately).")
        return 0
    token = load_or_create_token(token_path)
    if args.show_link:
        base = (args.base_url or f"http://127.0.0.1:{args.port}").rstrip("/")
        print(f"{base}/#t={token}")
        return 0

    ok, why = call_engines_available()
    if not ok:
        print(f"voice engines unavailable: {why}", file=sys.stderr)
        return 2
    if CONTEXT_DIR is not None and not CONTEXT_DIR.is_dir():
        print(f"AI_TUTOR_CONTEXT_DIR is not a directory: {CONTEXT_DIR}", file=sys.stderr)
        return 2
    for note in security_notes():
        if note.startswith("warn"):
            print(note, file=sys.stderr)
    app = App(token, state_dir, token_path=token_path)
    try:
        srv = make_server(app, args.port)
    except OSError as e:
        print(f"cannot bind {BIND_HOST}:{args.port}: {e}", file=sys.stderr)
        return 1
    print(f"AI tutor listening on http://{BIND_HOST}:{args.port} (loopback only, token required)")
    print(f"Private link (the token stays out of this log): scripts/show-link.sh --base-url https://<machine>.<tailnet>.ts.net")
    print("Stop with Ctrl+C. Nothing is exposed to the network until you start `tailscale serve` yourself.")
    sys.stdout.flush()
    if not args.no_warmup:
        threading.Thread(target=warm_models, name="tutor-warm", daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=srv.shutdown, daemon=True).start())
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
