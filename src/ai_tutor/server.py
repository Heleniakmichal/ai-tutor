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
reply) goes to the model provider through OpenCode. By default (docs/adr/0001; AI_TUTOR_DEVICE_STT=0 turns it off) the
page recognises speech itself when the device can, and sends the TEXT of a segment to POST /api/segment-text instead of
its audio. With AI_TUTOR_WORKER_URL
(docs/adr/0003) reply sentences also go to your own second machine, which synthesises some of them.
Run:  python -m ai_tutor            (with the project venv; see README.md)

SECURITY MODEL (this controls an agent that can read files on this machine):
  * binds 127.0.0.1 ONLY (there is no option to change that);
  * EVERY route needs the access token (cookie or `Authorization: Bearer`); otherwise 401.
    The only unauthenticated endpoints are POST /auth/exchange (alias POST /api/login), which itself needs the token OR
    the owner's password, and GET /api/auth-info, which says only {"password_enabled": bool};
  * the token is 256-bit random, generated once into <state>/voice-call-token (chmod 600),
    never logged, never in a query string. It travels in the URL *fragment* (not sent to
    any server) and is exchanged once for an HttpOnly / SameSite=Lax cookie;
  * optional PASSWORD (python -m ai_tutor --set-password; see auth.py): only a salted scrypt hash is stored
    (<state>/voice-call-password, chmod 600), never plaintext and never from .env/the environment. Password attempts
    have their own, stricter throttle (exponential lockout per client hint + a global ceiling, at most 2 KDFs at a
    time, 429 when busy); a valid TOKEN still signs in during a password lockout (it is 256-bit random);
    changing/clearing the password or rotating the token signs every browser out;
  * a request through a tunnel or proxy looks like loopback with a visitor-chosen Host, so
    "is it local?" is never used as a trust signal; with AI_TUTOR_PUBLIC_HOST set, any other Host gets 421;
  * a transcript from the browser (/api/segment-text) is untrusted input like any typed text: same auth, same-origin,
    rate and size limits, same cleaning and hallucination guard as server recognition;
  * every signed-in request belongs to one user (users.py), and history, consent, notes, daily count, turn lock and rate
    limits are that user's; today the owner is the only one (docs/adr/0010, step 1);
  * body size cap, utterance length cap, one turn at a time per user and a few over all, turn + auth-failure rate limits;
  * POST /api/mic-report logs listed words and clamped numbers about the opened microphone, never a device's name or id;
  * POST /api/call-visibility takes a few numbers and two state words from a list, for one log line about a call while
    the page was hidden (same auth, same-origin, small body, rate limited; nothing else from it reaches the log);
  * the speed test page /tts-test (tts_test.py): same sign-in, its files are named by the model manifest only, and
    POST /api/tts-test-result logs listed words and clamped numbers only;
  * the recognition comparison page /stt-test (stt_test.py): same sign-in and file allowlist; POST /api/stt-test-result
    logs listed words, clamped numbers and, for the owner only, the text recognised in the page's own fixed sentences; a
    report names the account it was measured under and is refused for any other; the two workers of its library, and only
    they, may use 'unsafe-eval'. POST /api/stt-test-reference (owner only) transcribes one of that page's recordings
    with the server's recognition, one at a time, size and rate limited, and keeps no audio;
  * speech synthesis on the device (device_voice.py): the files are a subset of the speed test's; header
    X-Device-Voice: 1 only leaves the synthesis of a turn to the page; POST /api/speak synthesises at most 800 characters
    of given text (same auth, same-origin, rate limited) for a device that cannot after all;
    POST /api/device-voice-report logs listed words and clamped numbers only;
  * the model (header X-Model) is picked from an allowlist (agent.MODELS); anything else is a 400; so is the reasoning
    effort (header X-Effort: default|low|medium|high, appended to the model id as an OpenCode variant `#low` ...);
  * PUBLIC MODE (AI_TUTOR_PUBLIC_MODE=cloudflare, docs/adr/0007; api backend only): the loopback peer is cloudflared, so
    CF-Connecting-IP is the client address and Tailscale-User-Login / X-Forwarded-For are ignored; "Secure" `__Host-`
    cookies and HSTS; POSTs need an https Origin; one request per connection and deadlines for reading it; the only
    unauthenticated routes are the sign-in page and POST /auth/exchange; no restart from the page; browsers that have
    signed in before are not held by the lockout that strangers' guesses cause;
  * POST /api/admin/restart (same auth + same-origin rules as every POST, rate limited, no body) makes the process exit
    cleanly so systemd restarts it; outside systemd (no INVOCATION_ID) it is refused with 409. There is NO stop endpoint:
    a stopped server cannot be started again from the phone page;
  * /api/text-turn takes TEXT that becomes the user message and nothing else: it cannot choose the agent, model, mode,
    voice or any permission (the agent's permissions live in its generated file, never in a request).
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import functools
import getpass
import hashlib
import hmac
import html
import inspect
import ipaddress
import json
import math
import os
import re
import secrets
import select
import shutil
import signal
import socket
import sys
import tempfile
import threading
import time
from collections import deque
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from . import agent as agentmod
from . import (agent_policy, api_agent, auth, claude_api, config, db, device_stt, device_voice, prompts, saved, speech_text,
               stt, stt_test, telemetry, tts, tts_test, users)
from .agent import (AgentError, DEFAULT_EFFORT, DEFAULT_MODEL, EFFORTS, MODEL_LABELS, MODELS, SessionStore,  # noqa: F401
                    log, parse_effort, parse_model, resolve_effort, run_agent_stream, voice_agent_problem)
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
RESTARTS_PER_MINUTE = 3                 # POST /api/admin/restart
RESTART_DELAY_S = 0.5                   # the 202 reply is flushed before the process exits
RESTART_FAILSAFE_S = 10.0               # hard exit if a clean shutdown hangs (systemd then restarts us anyway)
AUTH_FAIL_LIMIT = 10                    # failures per minute per client HINT (see Handler._client_hint)
AUTH_FAIL_GLOBAL_LIMIT = 60             # failures per minute over all hints: the real ceiling (hints are spoofable)
AUTH_HINT_BUCKETS = 256                 # at most this many hint buckets are tracked
PUBLIC_HOST = config.PUBLIC_HOST        # optional AI_TUTOR_PUBLIC_HOST: only this name (and loopback names) is served
PUBLIC_MODE = config.PUBLIC_MODE        # "" = private; "cloudflare" = on the public internet (docs/adr/0007)
PUBLIC_MAX_CONNECTIONS = 64             # one per request there, and strangers' requests use them too
PUBLIC_PW_GLOBAL_FREE = 30              # failed passwords of unknown browsers before the lockout over all of them
HEAD_DEADLINE_S = 15.0                  # public mode: the request line and headers must be here by then,
ANON_BODY_DEADLINE_S = 5.0              # a sign-in body by then,
BODY_DEADLINE_S = 120.0                 # and an upload of a signed-in browser by then
ANON_BODIES_MAX = 16                    # public mode: sign-in bodies being read at once, so that slow ones cannot take
ANON_BODIES_PER_CLIENT = 4              # all the connections; and how many of them one address may hold
PING_EVERY = 10.0
COOKIE_NAME = "vc_session"
COOKIE_MAX_AGE = 90 * 24 * 3600
PUBLIC_COOKIE_NAME = "__Host-vc_session"     # the prefix: browsers accept it only Secure, for this host, path "/"
DEVICE_COOKIE_NAME = "__Host-vc_device"      # public mode: "this browser has signed in before"; gives no access
DEVICE_COOKIE_MAX_AGE = 365 * 24 * 3600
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
VISIBILITY_PER_MINUTE = 60              # per switch of a running call away / back, and every 15 s while hidden
MAX_VISIBILITY_BODY = 1024
MIC_REPORTS_PER_MINUTE = 60             # POST /api/mic-report: one per opening of the microphone
MAX_MIC_BODY = 512
TTS_TEST_REPORTS_PER_MINUTE = 120      # POST /api/tts-test-result: one line per measurement of the speed test page
MAX_SEGMENTS_INFLIGHT = 4               # queued + running segment STT jobs of one user (one shared Whisper thread)
MAX_SEGMENTS_INFLIGHT_ALL = 8           # ... and of all users together
# The per-minute limits are per user. Over everybody each is this many times higher: a bound for the machine that one
# user cannot reach alone.
ALL_USERS_FACTOR = 3
# why the page sent a segment's audio although it can recognise speech itself (web/stt-client.js, app.js); log only.
# "no_text" is also on the line of a short segment that the page dropped itself instead of sending its audio
STT_FALLBACK_REASONS = frozenset(("not_ready", "broken", "hidden_slow", "decode", "no_speech", "no_text", "timeout",
                                  "worker", "queue_full", "text_rejected"))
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
# Throat noises as Whisper writes them. A segment of nothing else is dropped, but ONLY when the device had already made
# nothing of it (fallback, why=no_text). Words that mean something ("yes", "no", "okay") do not belong here.
FILLER_SOUNDS = frozenset(("ah", "ahem", "er", "erm", "hm", "hmm", "hmmm", "huh", "mhm", "mm", "mmm", "mmhm", "mmhmm",
                           "uh", "uhh", "uhm", "um", "umm"))
FILLER_BUT_MEANS_NO = re.compile(r"\b(uh-uh|mm-mm)\b", re.IGNORECASE)   # hyphenated like this they are an answer


def _norm_words(text: str) -> list[str]:
    return re.sub(r"[^a-z0-9' ]+", " ", (text or "").lower().replace("’", "'")).split()


def segment_junk_reason(text: str, voiced_ms: float | None = None, rms: float | None = None,
                        no_speech_prob: float | None = None, after_no_text: bool = False) -> str | None:
    """None = keep the segment text; otherwise a short reason ('empty' | 'filler' | 'hallucination') to drop it.
    Empty / punctuation-only text is always dropped. With `after_no_text` (the device recognised nothing and sent the
    audio here) text made of FILLER_SOUNDS only is dropped too. Known hallucination phrases ("Thank you.", "you", "Bye.",
    "Thanks for watching") and one word repeated 4+ times are dropped when the segment was short (< 600 ms of
    voiced audio, measured by the page's VAD), near-silent (RMS) or Whisper itself says it is not speech."""
    words = _norm_words(text)
    if len(re.sub(r"[^a-z0-9]", "", "".join(words))) < 2:
        return "empty"
    if after_no_text and FILLER_SOUNDS.issuperset(words) and not FILLER_BUT_MEANS_NO.search(text):
        return "filler"
    phrase = " ".join(words)
    suspicious = (phrase in HALLUCINATIONS or phrase.startswith(HALLUCINATION_PREFIXES)
                  or (len(words) >= 4 and len(set(words)) == 1))
    if not suspicious:
        return None
    weak = ((voiced_ms is not None and voiced_ms < JUNK_MAX_VOICED_MS)
            or (rms is not None and rms < JUNK_MAX_RMS)
            or (no_speech_prob is not None and no_speech_prob > JUNK_NO_SPEECH_PROB))
    return "hallucination" if weak else None


def running_under_systemd() -> bool:
    """True when systemd started this process as a service (it sets INVOCATION_ID); only then does a clean exit
    lead to an automatic restart (`Restart=always` in the unit that scripts/install-service.sh writes)."""
    return bool((os.environ.get("INVOCATION_ID") or "").strip())


class TextTurnError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _clamp_int(v, lo: int, hi: int) -> int | None:
    v = _clamp_float(v, lo, hi)
    return None if v is None else int(v)


def _clamp_float(v, lo: float, hi: float) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or (isinstance(v, float) and not math.isfinite(v)):
        return None
    return max(lo, min(hi, v))


def clean_text(raw: str) -> str:
    """Text from a browser: no control characters or lone surrogates, single spaces."""
    text = raw.encode("utf-8", "ignore").decode("utf-8")
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", text)          # control chars -> space (newlines too)
    return re.sub(r"\s+", " ", text).strip()


def visibility_line(body: bytes) -> str:
    """The log line for one /api/call-visibility report. Only clamped numbers and listed words get into it."""
    try:
        d = json.loads(body)
        nums = {k: max(0, min(10 ** 7, int(d.get(k) or 0)))
                for k in ("hidden", "ended", "hidden_s", "span_s", "ticks", "gap_ms", "segs", "muted", "mutes", "frames",
                          "zero_pct", "near_pct", "listen_ms", "voiced_ms", "rec_bytes", "audio_clock")}
        # loudness of the microphone, 0..1; an older page sends none
        levels = {k: _clamp_float(d.get(k, 0), 0.0, 1.0) for k in ("rms_max", "rms_mean")}
        if None in levels.values():
            raise ValueError
    except (ValueError, TypeError, AttributeError, OverflowError, RecursionError):
        raise TextTurnError(400, "not a visibility report") from None
    words = {"ev": ("hidden", "beat", "mute", "warn", "visible", "end"),
             "ctx": ("running", "suspended", "interrupted", "closed"), "mic": ("live", "muted", "ended")}
    states = {k: d.get(k) if d.get(k) in allowed else "?" for k, allowed in words.items()}
    return ("call visibility ev={ev} hidden={hidden} hidden_s={hidden_s} span_s={span_s} ticks={ticks} gap_ms={gap_ms} "
            "segs={segs} ctx={ctx} mic={mic} muted={muted} mutes={mutes} frames={frames} rms_max={rms_max:.5f} "
            "rms_mean={rms_mean:.5f} zero_pct={zero_pct} near_pct={near_pct} listen_ms={listen_ms} voiced_ms={voiced_ms} "
            "rec_bytes={rec_bytes} audio_clock={audio_clock} ended={ended}").format(**nums, **levels, **states)


def mic_line(body: bytes) -> str:
    """The log line for one POST /api/mic-report: which kind of microphone was opened and what the browser says about its
    track. Only listed words and clamped numbers get into it, never a device's name or id."""
    words = {"where": ("call", "test"), "why": ("open", "change", "lost"),
             "input": ("phone", "bluetooth", "wired", "other")}
    tops = {"chosen": 1, "missing": 1, "rate": 10 ** 6, "echo": 1, "noise": 1, "gain": 1}
    try:
        d = json.loads(body)
        out = {k: d.get(k) if d.get(k) in allowed else "?" for k, allowed in words.items()}
        out.update({k: max(0, min(top, int(d[k]))) for k, top in tops.items() if d.get(k) is not None})
    except (ValueError, TypeError, AttributeError, OverflowError, RecursionError):
        raise ValueError("not a microphone report") from None
    return "mic " + " ".join(f"{k}={v}" for k, v in out.items())


def parse_segment_text(body: bytes) -> tuple[str, dict]:
    """Body of POST /api/segment-text -> (text, numbers). Everything comes from the browser and is untrusted: the text
    is cleaned and capped like server recognition output, the numbers only feed the junk guard, log and telemetry."""
    try:
        obj = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        raise TextTurnError(400, "body must be JSON") from None
    if not isinstance(obj, dict) or not isinstance(obj.get("text"), str):
        raise TextTurnError(400, "missing text")
    text = clean_text(obj["text"])
    if len(text) > MAX_TEXT_CHARS:
        raise TextTurnError(413, f"text too long (limit {MAX_TEXT_CHARS} characters)")
    return text, {"stt_ms": _clamp_int(obj.get("stt_ms"), 0, 600000) or 0,
                  "audio_s": _clamp_float(obj.get("audio_s"), 0, MAX_UTTERANCE_SECONDS) or 0,
                  "rms": _clamp_float(obj.get("rms"), 0, 1)}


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
    text = clean_text(raw)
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


def url_parts(value: str):
    """urlsplit() that answers a broken address ("//[") with an empty one instead of raising."""
    try:
        return urlsplit(value)
    except ValueError:
        return urlsplit("")


def session_cookie_name() -> str:
    return PUBLIC_COOKIE_NAME if PUBLIC_MODE else COOKIE_NAME


def cookie_value_for(token: str, epoch: str = "", scope: str = "") -> str:
    """Cookie = HMAC(token, label [+ epoch]): the raw token never sits in a cookie, a rotated token invalidates every
    old cookie, and so does a new `epoch` (rewritten by --set-password / --clear-password, see auth.py). Without an
    epoch file (no password was ever set) the value is exactly what earlier versions issued."""
    msg = b"ai-tutor-cookie-v2|" + epoch.encode() if epoch else b"ai-tutor-cookie-v1"
    if scope:       # public mode: a cookie of the private setup (same token) is no good there, and the other way round
        msg += b"|" + scope.encode()
    return hmac.new(token.encode(), msg, hashlib.sha256).hexdigest()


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

def tts_wav(text: str, voice: str | None = None, info: dict | None = None) -> tuple[bytes, float]:
    """TTS -> WAV bytes (16-bit mono PCM; plays everywhere incl. iOS Safari).
    `voice` is an id from tts.CATALOG (`kokoro:af_heart`, `piper:...`); None = configured default.
    `info` receives how it was made (engine, fallback ...), see tts.speak."""
    return tts.speak(text, voice, info)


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
        tts.synth_wav("Hello there, I'm ready when you are.")     # this machine; the worker warms itself
        log(f"models warm in {time.time() - t0:.1f}s")
    except Exception as e:  # noqa: BLE001
        log(f"warm-up failed: {e}")


# --------------------------------------------------------------------------- app + http

class App:
    """Holds config, auth state and the (injectable) speech/agent engines."""

    def __init__(self, token: str, state_dir: Path, stt=stt_file, tts=tts_wav, agent=None, token_path: Path | None = None,
                 password_path: Path | None = None, epoch_path: Path | None = None,
                 stt_assets: device_stt.Assets | None = None, session_alive=None, api=None,
                 tts_assets: device_voice.Assets | None = None):
        self.token = token
        self.stt_assets = stt_assets          # not None = the page may recognise speech on the device (docs/adr/0001)
        self.tts_assets = tts_assets          # not None = the page may speak the replies on the device (docs/adr/0009)
        self._tts_test: tts_test.Assets | None = None      # checked when the speed test page first asks
        self._tts_test_lock = threading.Lock()
        self._stt_test: stt_test.Assets | None = None      # likewise, for the recognition comparison page
        self.token_path = token_path          # when given, a rotated token file is picked up without a restart
        # Password files live next to the token file; without a token_path (unit tests) there is no password support,
        # so a stray file in a shared temp dir can never switch it on.
        base = token_path.parent if token_path else None
        self.password_path = password_path or (base / auth.PASSWORD_FILE if base else None)
        self.epoch_path = epoch_path or (base / auth.EPOCH_FILE if base else None)
        self.pw_record: auth.Record | None = None
        self._anon_bodies: dict[str, int] = {}   # public mode: sign-in bodies being read now, per client
        self.pw_problem: str | None = None    # the password file exists but is unusable -> password sign-in is OFF
        self.epoch = ""
        self.cookie = cookie_value_for(token, scope=PUBLIC_MODE)          # the owner's
        self._others: dict[str, users.User] = {}          # token -> user, besides the owner (see add_user)
        self._auth_stamp: tuple | None = None
        self.pw_throttle = (auth.AttemptThrottle(global_free=PUBLIC_PW_GLOBAL_FREE) if PUBLIC_MODE
                            else auth.AttemptThrottle())
        # public mode: browsers with a device cookie, each on its own; no ceiling over all of them (ids cannot be made up)
        self.device_throttle = auth.AttemptThrottle(global_free=sys.maxsize)
        self.kdf_slots = threading.BoundedSemaphore(auth.MAX_CONCURRENT_KDF)
        self._reload_auth_files(initial=True)
        self.state_dir = state_dir
        # the second backend (docs/adr/0005): the server keeps the conversation itself. Its history is also there with the
        # OpenCode backend, so that "New conversation" / sign-out remove what an earlier run has stored.
        history = api.history if api else api_agent.HistoryStore(state_dir / "conversations")
        if api is None and agent is None and config.BACKEND == "api":
            if config.DATABASE_URL:             # saved conversations and notes (docs/adr/0006)
                history = saved.SavedStore(history, db.Database(config.DATABASE_URL), state_dir)
            # usage records (docs/adr/0008): a connection of their own, so they never make a deletion or a save wait
            usage = telemetry.UsageLog(telemetry.usage_file(state_dir),
                                       db.Database(config.DATABASE_URL) if config.DATABASE_URL else None)
            api = api_agent.ApiAgent(state_dir, history=history, usage=usage)
        self.api = api
        self.default_model = claude_api.DEFAULT_MODEL if api else DEFAULT_MODEL
        # (with the api backend or an injected agent there is no OpenCode to ask)
        self.session_alive = session_alive or (agentmod.session_alive if agent is None and api is None
                                               else lambda sid, cwd: True)
        self.stt = stt
        self.tts = tts
        try:  # test doubles / old engines may take just (text)
            self._tts_params = frozenset(inspect.signature(tts).parameters)
        except (TypeError, ValueError):
            self._tts_params = frozenset()
        self.agent = agent              # an injected agent for every user; None = the backend's own, per user
        self._spaces_lock = threading.Lock()
        self._spaces: dict[str, users.Space] = {}
        self.owner_space = self._new_space(users.owner(), history)
        self._spaces[users.OWNER_KEY] = self.owner_space
        self._recover_spaces()
        self.turn_slots = threading.BoundedSemaphore(config.TURNS_AT_ONCE)            # over all users
        self.segment_slots = threading.BoundedSemaphore(MAX_SEGMENTS_INFLIGHT_ALL)
        self._all_turns, self._all_segments, self._all_speaks = users.Window(), users.Window(), users.Window()
        self._restarts: deque[float] = deque()
        self.restarting = False
        self._restart_timer: threading.Timer | None = None
        self.restart_delay = RESTART_DELAY_S
        self.on_restart = None                # set by main(): stops the HTTP server so the process exits (tests: a recorder)
        self._rl_lock = threading.Lock()
        self._auth_fails: deque[float] = deque()                 # all failures (global ceiling)
        self._auth_fails_by_hint: dict[str, deque[float]] = {}   # failures per client hint
        self.end_phrase = END_PHRASE
        self.end_timeout_ms = END_TIMEOUT_MS

    # -- users (docs/adr/0010): everything about a person hangs on their Space
    def add_user(self, key: str, token: str) -> users.User:
        """A second person, signed in with a token of their own. Nothing in the running program calls this: accounts are
        the next step, and until then the owner is the only user. The tests use it to hold two users against each other."""
        if self.api is None:
            raise ValueError("more than one user needs the api backend: the OpenCode agent reads files of this computer")
        if len(token) < 32 or self.user_for_token(token) is not None:
            raise ValueError("a user's token must be long and their own")
        user = users.other(key)
        if user in self._others.values():
            raise ValueError("that user is already there")
        self._others[token] = user
        return user

    def space(self, user: users.User) -> users.Space:
        with self._spaces_lock:
            space = self._spaces.get(user.key)
            if space is None:
                space = self._spaces[user.key] = self._new_space(user, None)
            return space

    def _new_space(self, user: users.User, history) -> users.Space:
        """`history`: given for the owner (built with the app), else made in the user's own folder."""
        space = users.Space(user, MAX_SEGMENTS_INFLIGHT)
        folder = users.history_dir(self.state_dir, user)
        if history is None:
            users.make_private_dir(folder)
            owners = self.owner_space.history
            history = api_agent.HistoryStore(folder / "conversations")
            if isinstance(owners, saved.SavedStore):
                history.max_chars = owners.files.max_chars
                history = saved.SavedStore(history, owners.db, folder, handle=user.key, learner=user.learner,
                                           owns_db=False)
        space.sessions = SessionStore(folder / "voice-call-session.json")
        space.history = history
        space.store = history if isinstance(history, saved.SavedStore) else None
        if self.api:
            # api.budget is the ceiling over everybody (<state>/api-usage.json); the owner's own limit equals it
            ceiling = self.api.budget
            counts = users.user_dir(self.state_dir, user.key)
            users.make_private_dir(counts)
            limits = ((ceiling.max_turns, ceiling.max_usd) if user.is_owner
                      else (config.API_USER_DAILY_TURNS, config.API_USER_DAILY_USD))
            own = api_agent.Budget(counts / "api-usage.json", *limits)
            space.api = self.api.for_user(history, api_agent.UserBudget(ceiling, own, show_ceiling=user.is_owner),
                                          user.learner)
        return space

    def _recover_spaces(self) -> None:
        """Messages of other users that were still waiting for the database when the server stopped: their store is
        opened now, so that the writer takes them without waiting for that user to come back."""
        if self.owner_space.store is None:
            return
        for outbox in sorted((self.state_dir / users.USERS_DIR).glob("*/db-outbox.json")):
            key = outbox.parent.name
            if users.valid_key(key) and key != users.OWNER_KEY:
                self.space(users.other(key))

    def run_agent(self, space: users.Space, text: str, mode: str, ping, model: str, info: dict, effort: str = "default"):
        """Call this user's agent (or the injected one). Test doubles and old engines may take just (text, mode, ping):
        `model` / `info` / `effort` are passed only to agents that declare them."""
        agent = self.agent or (space.api.run if space.api else
                               lambda text, mode, ping=None, model=DEFAULT_MODEL, info=None, effort="default":
                               run_agent_stream(text, mode, space.sessions, ping, model, info, effort))
        try:
            params = inspect.signature(agent).parameters
        except (TypeError, ValueError):
            params = {}
        kw = {}
        if "model" in params:
            kw["model"] = model
        if "info" in params:
            kw["info"] = info
        if "effort" in params:
            kw["effort"] = effort
        return agent(text, mode, ping, **kw)

    # -- the conversation (the page keeps the transcript, the backend keeps what the tutor remembers)
    def transcript_owner(self, caller: users.Caller) -> str:
        """Who the transcript stored in a browser belongs to: changes with the credential and with the tailnet login."""
        return caller.tag("transcript-owner|" + caller.login)

    def remembered_conversation(self, caller: users.Caller) -> str:
        """Id of the conversation the tutor really still remembers for this user, "" = none."""
        space = self.space(caller.user)
        cwd = str(agent_policy.workdir_for(CONTEXT_DIR))
        conv, sid = space.conversations.remembered(caller.tag("session-owner"), caller.login, cwd)
        if sid and not self.session_alive(sid, cwd):
            log("the stored voice session no longer exists in OpenCode: starting a new one")
            space.conversations.forget(sid)
            return ""
        return conv

    def claim_conversation(self, caller: users.Caller, wanted: str = "") -> str:
        """`wanted`: the conversation the page shows (saved conversations only; see saved.SavedStore.claim)."""
        space = self.space(caller.user)
        cwd = str(agent_policy.workdir_for(CONTEXT_DIR))
        if space.api:
            return space.history.claim(caller.tag("session-owner"), caller.login, cwd, wanted)
        self.remembered_conversation(caller)                # drops a session that OpenCode no longer has
        return space.sessions.claim(caller.tag("session-owner"), caller.login, cwd)

    def forget_conversation(self, space: users.Space) -> None:
        """"New conversation" and sign-out: whatever either backend keeps about this user's talk goes. Saved
        conversations (in the database) stay; deleting those is a separate, explicit request."""
        space.sessions.clear()
        space.history.clear()

    def agent_problem(self) -> str | None:
        return self.api.problem() if self.api else voice_agent_problem()

    # -- restart (POST /api/admin/restart)
    def restart_allowed(self) -> bool:
        now = time.time()
        with self._rl_lock:
            while self._restarts and now - self._restarts[0] > 60:
                self._restarts.popleft()
            if len(self._restarts) >= RESTARTS_PER_MINUTE:
                return False
            self._restarts.append(now)
            return True

    def schedule_restart(self) -> None:
        """After `restart_delay` (the 202 reply has been flushed by then): refuse new turns, abort agent runs that are in
        flight and ask the HTTP server to stop; main() then returns 0 and systemd (Restart=always) starts us again."""
        self.restarting = True
        timer = self._restart_timer = threading.Timer(self.restart_delay, self._do_restart)
        timer.daemon = True
        timer.start()

    def _do_restart(self) -> None:
        log("restart requested from the page: stopping agent runs and exiting cleanly (systemd restarts the service)")
        try:
            n = self.api.abort_all() if self.api else agentmod.abort_all_runs(self.owner_space.sessions)
            if n:
                log(f"aborted {n} agent run(s)")
        except Exception as e:  # noqa: BLE001 - never block the exit
            log(f"abort of agent runs failed: {type(e).__name__}")
        if self.on_restart:
            self.on_restart()

    def speak(self, text: str, voice: str | None, info: dict | None = None):
        kw = {}
        if "voice" in self._tts_params:
            kw["voice"] = voice
        if "info" in self._tts_params:
            kw["info"] = info
        return self.tts(text, **kw)

    # -- credential files (`--rotate-token`, `--set-password`, `--clear-password` rewrite them atomically; a running
    #    server notices by (inode, mtime, size) on the next request, no restart needed)
    def _file_stamp(self, path: Path | None):
        try:
            st = path.stat() if path else None
        except OSError:
            return None
        return (st.st_ino, st.st_mtime_ns, st.st_size) if st else None

    def _all_stamps(self) -> tuple:
        return tuple(self._file_stamp(p) for p in (self.token_path, self.password_path, self.epoch_path))

    def _reload_auth_files(self, initial: bool = False) -> None:
        """Re-read token, password verifier and cookie epoch. Caller holds no lock (initial) or _rl_lock."""
        self._auth_stamp = self._all_stamps()
        if self.token_path is not None and not initial:      # at start the caller's token is the truth
            try:
                tok = self.token_path.read_text(encoding="utf-8").strip()
            except OSError:
                tok = ""
            if len(tok) >= 32 and tok != self.token:
                self.token = tok
                log("access token was rotated: old links and cookies no longer work")
        if self.password_path is not None:
            had = self.pw_record
            try:
                self.pw_record, self.pw_problem = auth.read_record(self.password_path), None
            except ValueError as e:
                self.pw_record, self.pw_problem = None, str(e)
                log(f"password file unusable ({e}): password sign-in is OFF, the token still works")
            if self.pw_record is not None and auth.file_mode_warning(self.password_path):
                try:
                    os.chmod(self.password_path, 0o600)       # same courtesy as load_or_create_token gives the token file
                    log("password file permissions were too open: tightened to 0600")
                except OSError:
                    log("warn: password file is readable by other users and could not be chmod'ed")
            if not initial and (had is None) != (self.pw_record is None):
                log("password sign-in " + ("enabled" if self.pw_record else "disabled"))
            elif not initial and had != self.pw_record:
                log("password was changed")
        if self.epoch_path is not None:
            self.epoch = auth.read_epoch(self.epoch_path)
        self.cookie = cookie_value_for(self.token, self.epoch, PUBLIC_MODE)

    def refresh_token(self) -> None:
        """Pick up a rotated token / changed or cleared password (name kept: it has always been called on every request)."""
        if self.token_path is None or self._all_stamps() == self._auth_stamp:
            return
        with self._rl_lock:
            if self._all_stamps() != self._auth_stamp:
                self._reload_auth_files()

    @property
    def password_enabled(self) -> bool:
        return self.pw_record is not None

    def _device_mac(self, device: str) -> str:
        msg = f"ai-tutor-device-v1|{self.epoch}|{device}".encode()
        return hmac.new(self.token.encode(), msg, hashlib.sha256).hexdigest()

    def device_cookie(self, device: str = "") -> str:
        """Value of the device cookie (a new id when none is given). A password change or token rotation voids it."""
        device = device or secrets.token_hex(16)
        return f"{device}.{self._device_mac(device)}"

    def known_device(self, cookie_header: str | None) -> str:
        """The id in a valid device cookie, else "". It only picks the throttle for a password attempt."""
        for part in (cookie_header or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == DEVICE_COOKIE_NAME:
                device, _, mac = v.partition(".")
                if re.fullmatch(r"[0-9a-f]{32}", device) and hmac.compare_digest(mac.encode(), self._device_mac(device).encode()):
                    return device
        return ""

    def _tokens(self):
        """(token, user) of everybody who can sign in with one."""
        return [(self.token, self.owner_space.user), *self._others.items()]

    def user_for_token(self, candidate: str) -> users.User | None:
        found = None
        for token, user in self._tokens():
            if candidate and hmac.compare_digest(candidate.encode(), token.encode()):
                found = user
        return found

    def cookie_for(self, user: users.User) -> str:
        """The session cookie of a user. (One value for all their browsers: sessions of their own come with accounts.)"""
        if user.is_owner:
            return self.cookie
        token = next(t for t, u in self._others.items() if u == user)
        return cookie_value_for(token, self.epoch, PUBLIC_MODE)

    # -- rate limits
    def anon_body_start(self, hint: str) -> bool:
        with self._rl_lock:
            if sum(self._anon_bodies.values()) >= ANON_BODIES_MAX or self._anon_bodies.get(hint, 0) >= ANON_BODIES_PER_CLIENT:
                return False
            self._anon_bodies[hint] = self._anon_bodies.get(hint, 0) + 1
            return True

    def anon_body_done(self, hint: str) -> None:
        with self._rl_lock:
            self._anon_bodies[hint] -= 1
            if not self._anon_bodies[hint]:
                del self._anon_bodies[hint]

    def auth_locked(self, hint: str = "") -> float:
        """Seconds until the auth-failure lockout ends (0 = not locked). Two limits: AUTH_FAIL_LIMIT per client `hint`
        and AUTH_FAIL_GLOBAL_LIMIT overall. Behind `tailscale serve` every peer connects from 127.0.0.1, so the hint
        (Tailscale-User-Login / X-Forwarded-For) only separates well-behaved clients from each other. It is NOT
        authentication: a client can send any hint, which is why the global ceiling stays.

        Public mode: the hint is the client's address and there is NO global ceiling here. It would let any stranger
        lock everybody out, and it protects nothing: what is guessed here is a 256-bit token or cookie."""
        now = time.time()
        with self._rl_lock:
            self._prune_fails(now)
            wait = 0.0
            overall = () if PUBLIC_MODE else self._auth_fails
            for dq, limit in ((overall, AUTH_FAIL_GLOBAL_LIMIT), (self._auth_fails_by_hint.get(hint), AUTH_FAIL_LIMIT)):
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
            if not PUBLIC_MODE:                  # (nothing reads it there, and strangers could make it long)
                self._auth_fails.append(now)
            if hint in self._auth_fails_by_hint or len(self._auth_fails_by_hint) < AUTH_HINT_BUCKETS:
                self._auth_fails_by_hint.setdefault(hint, deque()).append(now)
            else:   # bucket table full (hint spraying): count it under the shared "" bucket, never grow
                self._auth_fails_by_hint.setdefault("", deque()).append(now)

    def turn_allowed(self, space: users.Space) -> bool:
        return (space.turns.allow(TURNS_PER_MINUTE)
                and self._all_turns.allow(TURNS_PER_MINUTE * ALL_USERS_FACTOR))

    def segment_allowed(self, space: users.Space) -> bool:
        return (space.segments.allow(SEGMENTS_PER_MINUTE)
                and self._all_segments.allow(SEGMENTS_PER_MINUTE * ALL_USERS_FACTOR))

    def speak_allowed(self, space: users.Space) -> bool:
        return (space.speaks.allow(device_voice.SPEAK_PER_MINUTE)
                and self._all_speaks.allow(device_voice.SPEAK_PER_MINUTE * ALL_USERS_FACTOR))

    # (the three below only write log lines)
    def visibility_allowed(self, space: users.Space) -> bool:
        return space.visibility.allow(VISIBILITY_PER_MINUTE)

    def mic_report_allowed(self, space: users.Space) -> bool:
        return space.mic_reports.allow(MIC_REPORTS_PER_MINUTE)

    def voice_report_allowed(self, space: users.Space) -> bool:
        return space.voice_reports.allow(device_voice.REPORTS_PER_MINUTE)

    def tts_test_report_allowed(self, space: users.Space) -> bool:
        return space.tts_test_reports.allow(TTS_TEST_REPORTS_PER_MINUTE)

    def stt_test_report_allowed(self, space: users.Space) -> bool:
        return space.stt_test_reports.allow(stt_test.REPORTS_PER_MINUTE)

    def stt_test_reference_allowed(self, space: users.Space) -> bool:
        return space.stt_test_references.allow(stt_test.REFERENCES_PER_MINUTE)

    def tts_test_assets(self) -> tts_test.Assets:
        """Raises tts_test.Unavailable; a failure is not remembered, so that a later download is enough."""
        with self._tts_test_lock:
            if self._tts_test is None:
                self._tts_test = tts_test.load()
            return self._tts_test

    def stt_test_assets(self) -> stt_test.Assets:
        """Raises stt_test.Unavailable; a failure is not remembered, so that a later download is enough."""
        with self._tts_test_lock:
            if self._stt_test is None:
                self._stt_test = stt_test.load()
            return self._stt_test

    # -- auth
    def identify(self, authorization: str | None, cookie_header: str | None) -> tuple[str, users.Caller | None]:
        """('ok', who) | ('bad', None): credentials presented but wrong | ('none', None)."""
        self.refresh_token()
        if authorization:
            m = re.match(r"^Bearer\s+(\S+)\s*$", authorization)
            user = self.user_for_token(m.group(1)) if m else None
            return ("ok", users.Caller(user, self.cookie_for(user))) if user else ("bad", None)
        if cookie_header:
            for part in cookie_header.split(";"):
                k, _, v = part.strip().partition("=")
                if k != session_cookie_name():
                    continue
                found = None
                for _token, user in self._tokens():
                    cookie = self.cookie_for(user)
                    if hmac.compare_digest(v.encode(), cookie.encode()):
                        found = users.Caller(user, cookie)
                return ("ok", found) if found else ("bad", None)
        return "none", None

    def check_credentials(self, authorization: str | None, cookie_header: str | None) -> str:
        """'ok' | 'bad' | 'none', without saying who."""
        return self.identify(authorization, cookie_header)[0]


CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".png": "image/png",
    ".woff2": "font/woff2",
    ".svg": "image/svg+xml",
    ".mp3": "audio/mpeg",
}
STATIC_ROUTES = {
    "/": "index.html",
    "/index.html": "index.html",
    "/app.js": "app.js",
    "/vad.js": "vad.js",
    "/turn.js": "turn.js",
    "/gate.js": "gate.js",                    # when a call may start (pure)
    "/chat-store.js": "chat-store.js",
    "/mic.js": "mic.js",                       # which microphone to record with (the call and /stt-test)
    "/saved.js": "saved.js",                   # asked for only when this server has a database
    "/call-clock.js": "call-clock.js",
    "/mic-warning.mp3": "mic-warning.mp3",     # spoken by the page when the system silences the microphone
    "/device-voice.js": "device-voice.js",     # asked for only when the server offers synthesis on the device
    "/sw.js": "sw.js",
    "/style.css": "style.css",
    "/icon-192.png": "icon-192.png",
    "/icon-512.png": "icon-512.png",
    # the speech synthesis speed test (tts_test.py)
    "/tts-test": "tts-test.html",
    "/tts-test.js": "tts-test.js",
    "/tts-test.css": "tts-test.css",
    "/tts-test-worker.js": "tts-test-worker.js",
    "/tts-test-pipeline.js": "tts-test-pipeline.js",
    **stt_test.STATIC_ROUTES,                  # the recognition comparison page (stt_test.py)
    # self-hosted Courier Prime (SIL OFL 1.1, the licence text is web/fonts/OFL.txt)
    **{f"/fonts/courier-prime-{subset}-{weight}.woff2": f"fonts/courier-prime-{subset}-{weight}.woff2"
       for subset in ("latin", "latin-ext") for weight in (400, 700)},
}
# served only when on-device speech recognition is on (the page does not ask for them otherwise)
DEVICE_STT_ROUTES = {"/stt-client.js": "stt-client.js", "/stt-worker.js": "stt-worker.js"}
# The recognition worker and the code it loads compile WebAssembly, which needs 'wasm-unsafe-eval'. A worker is governed
# by the policy of its own script, so the page keeps the stricter one.
STT_WORKER_CSP = ("default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; connect-src 'self'; base-uri 'none'; "
                  "form-action 'none'; frame-ancestors 'none'")
STT_CACHE_CONTROL = "private, max-age=31536000, immutable"     # versioned URLs, see device_stt

# public mode: no restart button (the server refuses it there)
PUBLIC_PAGE = (b'<button id="restartBtn" class="link"', b'<button id="restartBtn" class="link" hidden')

# What differs on the page with the api backend: Haiku is the default model, and the news button asks about the news
# (it cannot read a project folder). Replaced literally, so web/ stays valid for a server that does not do this.
API_PAGE = (
    (b'<option value="sonnet" selected>Sonnet (default)</option>', b'<option value="sonnet">Sonnet</option>'),
    (b'<option value="haiku">Haiku (faster, lighter)</option>', b'<option value="haiku" selected>Haiku (default)</option>'),
    (b">What's new in my project?</button>", b">What's in the news?</button>"),
)

LOGIN_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>AI tutor</title>
<style nonce="%(n)s">body{font-family:"Courier Prime","Courier New",Courier,monospace;background:#090b10;color:#eaeef4;display:flex;
min-height:100vh;align-items:center;justify-content:center;margin:0}main{width:100%%;max-width:22rem;padding:1.5rem}
input,button{font:inherit;width:100%%;box-sizing:border-box;padding:.7rem;border-radius:.5rem;border:1px solid #445;
background:#141922;color:inherit;margin-top:.6rem}button{background:#2563c9;border:0}button:disabled{opacity:.5}
p{color:#9aa4b2}#m{min-height:2.8em}#m.err{color:#ff8a8f}.row{display:flex;gap:.5rem}.row input{flex:1;min-width:0}
.row button{width:auto;background:#2b3442;padding:.7rem .9rem}details{margin-top:1.4rem;color:#9aa4b2}
summary{cursor:pointer;padding:.4rem 0}[hidden]{display:none!important}</style></head>
<body data-pw="%(pw)s" data-voice="%(voice)s"><main><h1>AI tutor</h1>%(stt)s<p id="m"></p>
<form id="pf" hidden><div class="row">
<input id="p" type="password" name="password" autocomplete="current-password" inputmode="text" autocapitalize="off"
autocorrect="off" spellcheck="false" enterkeyhint="go" maxlength="256" placeholder="password" aria-label="Password">
<button type="button" id="show" aria-pressed="false">Show</button></div>
<button id="pb" type="submit">Sign in</button></form>
<details id="alt"><summary id="sum">Use access token / link instead</summary>
<form id="tf"><input id="t" type="password" autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false"
placeholder="paste link or access token" aria-label="Access token or link">
<button id="b" type="submit">Sign in with token</button></form></details></main>
<script nonce="%(n)s">
(function(){try{localStorage.removeItem('alcall.chat')}catch(e){}   // signed out: no conversation stays on the device
var d=document,m=d.getElementById('m'),pw=d.body.getAttribute('data-pw')==='1',p=d.getElementById('p'),
t=d.getElementById('t'),pb=d.getElementById('pb'),tb=d.getElementById('b'),alt=d.getElementById('alt'),timer=null;
function say(s,err){m.textContent=s;m.className=err?'err':''}
function tokenFrom(s){s=(s||'').trim();var i=s.indexOf('#t=');if(i>=0)s=s.slice(i+3);
 else if(s.slice(0,3)==='t=')s=s.slice(2);return s}
function fmt(n){return Math.floor(n/60)+':'+('0'+(n%%60)).slice(-2)}
function lock(secs,viaPw){clearInterval(timer);var end=Date.now()+secs*1000;
 function tick(){var left=Math.ceil((end-Date.now())/1000);
  if(left<=0){clearInterval(timer);pb.disabled=tb.disabled=false;say('You can try again now.');return}
  pb.disabled=tb.disabled=true;
  say('Too many attempts. Try again in '+fmt(left)+'.'+(viaPw?' The access token link still works.':''),true)}
 tick();timer=setInterval(tick,500)}
async function go(body,viaPw){if(!viaPw)alt.open=true;say('Signing in...');
 try{var r=await fetch('/auth/exchange',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify(body),credentials:'same-origin'});
  if(r.ok){var v=d.body.getAttribute('data-voice');   // the voice download was announced here: it may start by itself
   try{if(v)localStorage.setItem('alcall.dvSeen',v)}catch(e){}
   history.replaceState(null,'',location.pathname);location.reload();return}
  if(r.status===429){var j={};try{j=await r.json()}catch(e){}
   if(j.error==='busy')say('The server is busy. Try again in a moment.',true);
   else{var s=parseInt(r.headers.get('Retry-After')||'60',10);lock(isNaN(s)?60:s,viaPw)}}
  else say(viaPw?'Wrong password.':'Wrong or expired link.',true)}catch(e){say('Network error.',true)}}
if(pw){d.getElementById('pf').hidden=false;say('Sign in with your password.')}
else{alt.open=true;d.getElementById('sum').hidden=true;say('Not signed in. Open the private link again, or paste it here.')}
d.getElementById('pf').onsubmit=function(e){e.preventDefault();if(p.value)go({password:p.value},true)};
d.getElementById('tf').onsubmit=function(e){e.preventDefault();var v=tokenFrom(t.value);if(v)go({token:v},false)};
d.getElementById('show').onclick=function(){var h=p.type==='password';p.type=h?'text':'password';
 this.textContent=h?'Hide':'Show';this.setAttribute('aria-pressed',h?'true':'false')};
function fromHash(){var h=location.hash;if(h.indexOf('#t=')!==0)return;var v=tokenFrom(h),c=d.getElementById('go'),
 pf=d.getElementById('pf');history.replaceState(null,'',location.pathname);
 if(!c){go({token:v},false);return}
 c.hidden=false;pf.hidden=alt.hidden=true;say('Your private link is ready.');
 c.onclick=function(){c.hidden=true;alt.hidden=false;pf.hidden=!pw;go({token:v},false)}}
window.addEventListener('hashchange',fromHash);fromHash();if(pw&&!location.hash)p.focus();
})();
</script></body></html>"""


# Shown on the sign-in page while recognition or synthesis in the browser is on: whoever does not want the downloads learns
# of them before entering. The private link then waits for a tap instead of signing in at once.
LOGIN_STT_NOTICE = (
    "<p>This app downloads about %d MB of speech recognition once and runs it on your device (better on Wi-Fi). "
    "When it runs there, your audio stays on your device. You can talk when it is downloaded and loaded. "
    "If your device cannot run it, the server listens.</p>")
LOGIN_VOICE_NOTICE = (
    "<p>It also downloads about %d MB once for the tutor's voice, so that your device speaks the replies itself: "
    "Supertonic 3 by Supertone Inc., under the BigScience Open RAIL-M <a href=\"%s\" target=\"_blank\" "
    "rel=\"noopener noreferrer\">licence</a>, whose use restrictions apply to you. You can talk when both downloads "
    "are done and loaded. If your device cannot run it, the server speaks.</p>")
LOGIN_CONTINUE = '<button id="go" type="button" hidden>Continue</button>'


def login_page(app: "App", nonce: str) -> str:
    notice = ""
    if app.stt_assets:
        notice = LOGIN_STT_NOTICE % round(app.stt_assets.info()["total_bytes"] / 1e6)
    # announced only when the device can speak the default voice: else nothing is downloaded until one it can speak is
    # chosen, and the call page shows size and licence then
    assets = app.tts_assets if app.tts_assets and tts.default_voice().engine == "supertonic" else None
    if assets:
        notice += LOGIN_VOICE_NOTICE % (round(assets.download_bytes() / 1e6), html.escape(assets.licence_url, quote=True))
    return LOGIN_HTML % {"n": nonce, "pw": "1" if app.password_enabled else "0",
                         "voice": assets.tag if assets else "",
                         "stt": notice + LOGIN_CONTINUE if notice else ""}


class ReusableServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 16

    def __init__(self, addr, handler, app: App):
        self.app = app
        self._conn_sem = threading.BoundedSemaphore(PUBLIC_MAX_CONNECTIONS if PUBLIC_MODE else MAX_CONNECTIONS)
        super().__init__(addr, handler)

    def process_request(self, request, client_address):
        if not self._conn_sem.acquire(blocking=False):
            try:
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:      # no thread could be started: the slot must not be lost
            self._conn_sem.release()
            raise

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

    # -- public mode: one request per connection (cloudflared shares its connections between visitors, so bytes left
    #    over from one request must never be read as the next one) and a deadline for receiving it (the socket timeout
    #    above restarts with every byte)
    _head_watch: threading.Timer | None = None

    @contextlib.contextmanager
    def _deadline(self, seconds: float):
        watch = self._cut_off_after(seconds)
        try:
            yield
        finally:
            if watch:
                watch.cancel()

    def _cut_off_after(self, seconds: float) -> threading.Timer | None:
        if not PUBLIC_MODE:
            return None

        def stop_reading() -> None:
            with contextlib.suppress(OSError):
                self.connection.shutdown(socket.SHUT_RD)

        timer = threading.Timer(seconds, stop_reading)
        timer.daemon = True
        timer.start()
        return timer

    def handle_one_request(self):
        self._head_watch = self._cut_off_after(HEAD_DEADLINE_S)
        try:
            super().handle_one_request()
        finally:
            if self._head_watch:
                self._head_watch.cancel()

    def parse_request(self):
        ok = super().parse_request()
        if self._head_watch:
            self._head_watch.cancel()
        if PUBLIC_MODE:
            self.close_connection = True
        return ok

    # -- logging: never the query string, never headers
    def log_request(self, code="-", size="-"):
        path = "".join(c if c.isprintable() else "?" for c in url_parts(self.path).path[:80])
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

    def _client_address_hint(self) -> str:
        """Public mode: CF-Connecting-IP, believed only from a loopback peer (cloudflared). Cloudflare sets it itself, so
        a visitor cannot choose it. IPv6 counts by /64, which is what one subscriber usually has."""
        if self.client_address[0] not in ("127.0.0.1", "::1"):
            return ""
        try:
            ip = ipaddress.ip_address((self.headers.get("CF-Connecting-IP") or "").strip())
            if ip.version == 6:
                return str(ip.ipv4_mapped or ipaddress.ip_network((int(ip), 64), strict=False))
            return str(ip)
        except ValueError:
            return ""

    def _client_hint(self) -> str:
        """Lockout bucket hint ONLY (never authentication, never logged): the tailnet login or the first
        X-Forwarded-For address, as sent by the proxy in front of us (or by a client: assume it can be forged).
        Public mode: the client's address as Cloudflare saw it."""
        if PUBLIC_MODE:
            return self._client_address_hint()
        v = self.headers.get("Tailscale-User-Login") or (self.headers.get("X-Forwarded-For") or "").split(",")[0]
        v = "".join(c for c in v.strip().lower()[:80] if c.isprintable())
        return v

    def _login_tag(self) -> str:
        """Pseudonym of the tailnet user ("" without the header): only tells users apart, it is not authentication."""
        if PUBLIC_MODE:      # there is no tailnet in front: whatever this header says, a visitor wrote it
            return ""
        v = (self.headers.get("Tailscale-User-Login") or "").strip().lower()[:80]
        return hashlib.sha256(("ai-tutor-login|" + v).encode()).hexdigest()[:16] if v else ""

    def _security_headers(self, csp_extra: str = "", cache: str = "no-store") -> None:
        if PUBLIC_MODE:
            cache += ", no-transform"            # Cloudflare must not rewrite pages (the CSP would block what it adds)
            self.send_header("Strict-Transport-Security", "max-age=31536000")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("X-Robots-Tag", "noindex, nofollow")
            self.send_header("Connection", "close")
        self.send_header("Cache-Control", cache)
        # cross-origin isolation -> SharedArrayBuffer -> multi-threaded WASM
        if (self.app.stt_assets or self.app.tts_assets
                or url_parts(getattr(self, "path", "")).path.startswith(("/tts-test", "/stt-test"))):
            self.send_header("Cross-Origin-Opener-Policy", "same-origin")
            self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Permissions-Policy", "microphone=(self), camera=(), geolocation=()")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; "
            "media-src blob:; "       # the silent audio that gives a call its Android notification (app.js)
            "connect-src 'self'; manifest-src 'self'; base-uri 'none'; form-action 'none'; "
            "frame-ancestors 'none'" if not csp_extra else csp_extra,
        )

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None, csp: str = "") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self._security_headers(csp)
        for k, v in (extra or {}).items():
            for one in v if isinstance(v, list) else [v]:
                self.send_header(k, one)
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
        if PUBLIC_MODE:
            # Browsers send Origin with every POST. Without one only a request with an Authorization header passes: it
            # does not use the cookie, and another site cannot make a browser send that header.
            if origin is None:
                return bool((self.headers.get("Authorization") or "").strip())
            url = url_parts(origin)
            return (url.netloc.lower() == (self.headers.get("Host") or "").lower()
                    and (url.scheme == "https" or self._is_local_host()))
        if not origin or origin == "null":
            return origin is None
        return url_parts(origin).netloc.lower() == (self.headers.get("Host") or "").lower()

    # -- dispatch: auth first for EVERY method and path
    def _dispatch(self) -> None:
        app = self.app
        path = url_parts(self.path).path
        self.caller = self.space = None      # a handler object lives as long as its connection: nothing carries over

        if not self._host_allowed():   # before anything else, auth included: a rebinding page must not even reach the login
            return self._reject_and_close(421, "misdirected request: unknown host")
        # Cloudflare says how the visitor came. Over plain http no sign-in page is shown and nothing is accepted, also when
        # "Always Use HTTPS" is off there. (A made-up header only hurts its sender.)
        if PUBLIC_MODE and (self.headers.get("X-Forwarded-Proto") or "").strip().lower() == "http":
            if self.command in ("GET", "HEAD"):
                return self._send(308, b"", "text/plain", {"Location": f"https://{PUBLIC_HOST}/"})
            return self._reject_and_close(403, "use https")

        # (public mode serves no alias and no auth-info: nothing uses them, and strangers can reach what is served)
        if self.command == "POST" and (path == "/auth/exchange" or (path == "/api/login" and not PUBLIC_MODE)):
            return self._exchange()
        if self.command in ("GET", "HEAD") and path == "/api/auth-info" and not PUBLIC_MODE:
            app.refresh_token()           # unauthenticated on purpose (the login page needs it): ONE boolean, nothing else
            return self._json(200, {"password_enabled": app.password_enabled})

        state, caller = app.identify(self.headers.get("Authorization"), self.headers.get("Cookie"))
        if state != "ok":
            # Lockout only throttles guessing; a valid token always works, so an attacker
            # cannot lock the owner out by spamming wrong tokens.
            hint = self._client_hint()
            locked = app.auth_locked(hint)
            page = self.command in ("GET", "HEAD") and path == "/" and "text/html" in (self.headers.get("Accept") or "")
            # public mode: the sign-in page is always shown, else one noisy neighbour on the same address hides it
            if locked and not (PUBLIC_MODE and page):
                return self._json(429, {"error": "too many failed attempts"}, {"Retry-After": str(int(locked) + 1)})
            if state == "bad" and not locked:
                app.note_auth_failure(hint)
            self.close_connection = True if self.command == "POST" else self.close_connection
            if page:
                site = self.headers.get("Sec-Fetch-Site") or ""
                log(f"sign-in page shown: cookie={'stale' if state == 'bad' else 'none'} "
                    f"fetch_site={site if site in ('none', 'same-origin', 'same-site', 'cross-site') else '-'}")
                nonce = secrets.token_urlsafe(12)
                csp = (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                       "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
                return self._send(401, login_page(app, nonce).encode(), "text/html; charset=utf-8", csp=csp)
            return self._json(401, {"error": "unauthorized"})

        # from here on the request belongs to one user, and everything it touches is theirs
        self.caller = replace(caller, login=self._login_tag())
        space = self.space = app.space(caller.user)

        if self.command in ("GET", "HEAD"):
            if path in STATIC_ROUTES:
                # workers compile WebAssembly (see STT_WORKER_CSP)
                csp = (stt_test.WORKER_CSP if path == stt_test.WORKER_ROUTE
                       else STT_WORKER_CSP if path in ("/tts-test-worker.js", *stt_test.WRAPPER_ROUTES) else "")
                return self._static(STATIC_ROUTES[path], csp=csp)
            if app.tts_assets:
                if path == "/api/device-voice":
                    return self._json(200, app.tts_assets.info(config.TTS_SPEED))
                found = app.tts_assets.lookup(path)       # the same URLs as the speed test's, so one download
                if found:
                    return self._asset(found)
            if path == "/api/tts-test" or path.startswith("/tts-test/"):
                return self._tts_test(path)
            if path == "/api/stt-test" or path.startswith("/stt-test/"):
                return self._stt_test(path)
            if app.stt_assets:
                if path in DEVICE_STT_ROUTES:
                    return self._static(DEVICE_STT_ROUTES[path], csp=STT_WORKER_CSP if path == "/stt-worker.js" else "")
                if path == "/api/stt":
                    return self._json(200, app.stt_assets.info())
                if path.startswith("/stt/"):
                    return self._stt_asset(path)
            if path == "/manifest.webmanifest":
                return self._manifest()
            if path == "/api/status":
                return self._json(200, {
                    "ok": True,
                    "session": bool(space.conversations.get()), "backend": "api" if app.api else "opencode",
                    "agent": "api" if app.api else AGENT_NAME, "agent_problem": app.agent_problem(),
                    "context": CONTEXT_DIR is not None, "tutor": TUTOR_NAME,
                    "models": list(MODELS), "default_model": app.default_model,
                    "efforts": list(EFFORTS), "default_effort": DEFAULT_EFFORT,
                    "max_utterance_s": MAX_UTTERANCE_SECONDS,
                    "end_phrase": app.end_phrase, "end_timeout_ms": app.end_timeout_ms,
                })
            if path == "/api/conversation":
                if space.store:
                    space.store.wait_ready()
                conversation = app.remembered_conversation(self.caller)
                extra = {"store": space.store.status()} if space.store else {}
                # "user" changes with the sign-in (a stored transcript of another one is not shown); "account" only with
                # the person (everything the page keeps of another one is removed, see web/chat-store.js)
                return self._json(200, {"user": app.transcript_owner(self.caller), "account": space.user.key,
                                        "conversation": conversation, **extra})
            if space.store and path == "/api/store":
                return self._json(200, space.store.status())
            if space.store and (path == "/api/conversations" or path.startswith("/api/conversations/")):
                return self._conversations(path)
            if path == "/api/voices":
                return self._json(200, {
                    "default": tts.default_voice().id,
                    "voices": [{"id": v.id, "label": v.label} for v in tts.available_voices()],
                    "modes": list(MODES), "default_mode": DEFAULT_MODE,
                    "models": [{"id": k, "label": MODEL_LABELS[k]} for k in MODELS], "default_model": app.default_model,
                    "efforts": list(EFFORTS), "default_effort": DEFAULT_EFFORT,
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
            if path == "/api/segment-text" and app.stt_assets:
                return self._segment_text()
            if path == "/api/speak" and app.tts_assets:
                return self._speak()
            if path == "/api/device-voice-report" and app.tts_assets:
                return self._device_voice_report()
            if path == "/api/tts-test-result":
                return self._tts_test_result()
            if path == "/api/stt-test-result":
                return self._stt_test_result()
            if path == "/api/stt-test-reference":
                return self._stt_test_reference()
            if path == "/api/call-visibility":
                return self._call_visibility()
            if path == "/api/mic-report":
                return self._mic_report()
            if path == "/api/context-news":
                if CONTEXT_DIR is None and not app.api:      # feature off: nothing to ask about
                    return self._reject_and_close(404, "no context project configured (AI_TUTOR_CONTEXT_DIR)")
                return self._turn(news=True)
            if space.store and path in ("/api/saving", "/api/conversations/delete", "/api/conversations/delete-all"):
                return self._store_post(path)
            if path == "/api/reset":
                app.forget_conversation(space)
                self._drain_small_body()
                return self._json(200, {"ok": True})
            if path == "/api/logout":           # this browser forgets its cookie; the tutor forgets the conversation
                app.forget_conversation(space)
                self._drain_small_body()
                return self._json(200, {"ok": True}, {"Set-Cookie": self._session_cookie("", 0)})
            if path == "/api/admin/restart":
                return self._restart()
            return self._reject_and_close(404, "not found")
        return self._reject_and_close(405, "method not allowed")

    do_GET = do_POST = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _dispatch

    def _drain_small_body(self) -> None:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if 0 < n <= MAX_LOGIN_BODY:
            with self._deadline(BODY_DEADLINE_S):
                self.rfile.read(n)
        elif n > MAX_LOGIN_BODY:
            self.close_connection = True

    # -- saved conversations (only with a database; signed in like everything else, POSTs same-origin)
    def _conversations(self, path: str) -> None:
        """GET /api/conversations (the list) and /api/conversations/<id> (one, with its messages)."""
        store = self.space.store
        try:
            if path == "/api/conversations":
                rows = store.list()
                return self._json(200, {"conversations": rows, "store": store.status()})
            conv = saved.parse_id(path.rsplit("/", 1)[1])
            found = store.open(conv) if conv else None
        except saved.Unavailable as e:
            return self._json(503, {"error": str(e)})
        if found is None:
            return self._json(404, {"error": "no such conversation", "gone": True})
        return self._json(200, {**found, "store": store.status()})

    def _store_post(self, path: str) -> None:
        """POST /api/saving {"on": bool} (the answer to "save my conversations?"), /api/conversations/delete {"id"}
        and /api/conversations/delete-all {"all": true}."""
        store = self.space.store
        try:
            n = int(self.headers.get("Content-Length") or "")
        except ValueError:
            return self._reject_and_close(411, "Content-Length required")
        if n <= 0 or n > MAX_LOGIN_BODY:
            return self._reject_and_close(413, "bad body size")
        try:
            with self._deadline(BODY_DEADLINE_S):
                raw = self.rfile.read(n)
            obj = json.loads(raw)
        except (ValueError, RecursionError):
            obj = None
        obj = obj if isinstance(obj, dict) else {}
        out: dict = {"ok": True}
        try:
            if path == "/api/saving" and isinstance(obj.get("on"), bool):
                out["conversation"] = store.set_saving(obj["on"], self.caller.tag("session-owner"), self.caller.login)
                log("saving conversations turned " + ("on" if obj["on"] else "off"))
            elif path == "/api/conversations/delete" and saved.parse_id(obj.get("id")):
                store.delete(saved.parse_id(obj["id"]))
                log("one saved conversation deleted")
            elif path == "/api/conversations/delete-all" and obj.get("all") is True:
                store.delete_all()
                log("all saved conversations deleted")
            else:
                return self._json(400, {"error": "bad request"})
        except saved.Unavailable as e:
            return self._json(503, {"error": str(e)})
        return self._json(200, {**out, "store": store.status()})

    # -- routes
    def _restart(self) -> None:
        """POST /api/admin/restart (no body): 202 {"ok": true}, then the process exits cleanly ~0.5 s later so systemd
        restarts it. 409 when not running as a systemd service (a plain foreground process would just disappear).
        Auth + same-origin were checked by _dispatch. There is deliberately no stop endpoint."""
        app = self.app
        self._drain_small_body()
        if not self.caller.user.is_owner:   # the server is the operator's, not every user's
            return self._reject_and_close(403, "only the owner of the server can restart it")
        if PUBLIC_MODE:     # a leaked password must not be enough to keep the server down
            return self._reject_and_close(409, "Restart is switched off on the public server.")
        if not running_under_systemd():
            return self._reject_and_close(409, "restart works only when the server runs as a systemd service "
                                               "(see README: Operations). Running in a terminal? Stop it with Ctrl+C and start it again.")
        if app.restarting:
            return self._json(202, {"ok": True, "restarting": True})
        if not app.restart_allowed():
            return self._reject_and_close(429, "too many restart requests, wait a minute")
        log("POST /api/admin/restart accepted")
        self.close_connection = True
        self._json(202, {"ok": True}, {"Connection": "close"})   # _send writes + the handler flushes before the timer fires
        try:
            self.wfile.flush()
        except OSError:
            pass
        app.schedule_restart()

    def _tts_test(self, path: str) -> None:
        """GET /api/tts-test and /tts-test/<tag>/...: what the speed test page needs."""
        try:
            assets = self.app.tts_test_assets()
        except tts_test.Unavailable as e:
            log(f"tts test not available: {e}")
            return self._json(503 if path == "/api/tts-test" else 404, {"error": "the files are not on the server"})
        if path == "/api/tts-test":
            return self._json(200, assets.info(config.TTS_SPEED))
        return self._asset(assets.lookup(path))

    def _stt_test(self, path: str) -> None:
        """GET /api/stt-test and /stt-test/<tag>/...: what the recognition comparison page needs."""
        try:
            assets = self.app.stt_test_assets()
        except stt_test.Unavailable as e:
            log(f"stt test not available: {e}")
            return self._json(503 if path == "/api/stt-test" else 404, {"error": "the files are not on the server"})
        if path == "/api/stt-test":
            # whose recordings the page may show: it removes those another account left on this browser
            return self._json(200, {**assets.info(), "account": self.space.user.key,
                                    "reference": self.space.user.is_owner})
        found = assets.lookup(path)
        self._asset(found, stt_test.WORKER_CSP if found and found[0] in stt_test.EVAL_SCRIPTS else "")

    def _stt_asset(self, path: str) -> None:
        self._asset(self.app.stt_assets.lookup(path))

    def _asset(self, found: tuple[str, Path | bytes, int] | None, script_csp: str = "") -> None:
        if not found:
            return self._json(404, {"error": "not found"})
        rel, source, length = found
        script = rel.endswith((".js", ".mjs"))
        try:
            f = None if isinstance(source, bytes) else source.open("rb")
        except OSError:
            return self._json(404, {"error": "not found"})
        try:
            self.send_response(200)
            ctype = ("text/plain; charset=utf-8" if rel.endswith("LICENSE")
                     else device_stt.CONTENT_TYPES.get(Path(rel).suffix, "application/octet-stream"))
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(length))
            # the big files are kept by the page in Cache Storage: no second copy in the HTTP cache
            self._security_headers((script_csp or STT_WORKER_CSP) if script else "",
                                   STT_CACHE_CONTROL if script else "no-store")
            self.end_headers()
            if self.command == "HEAD":
                return
            if f is None:
                self.wfile.write(source)
            else:
                shutil.copyfileobj(f, self.wfile, 64 * 1024)
        finally:
            if f:
                f.close()

    def _static(self, name: str, csp: str = "") -> None:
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
            if self.app.api:
                for old, new in API_PAGE:
                    data = data.replace(old, new)
            data = data.replace(b"__CONTEXT__", b"1" if CONTEXT_DIR is not None or self.app.api else b"0")
            data = data.replace(b"__STT__", b"1" if self.app.stt_assets else b"0")
            data = data.replace(b"__TTS__", b"1" if self.app.tts_assets else b"0")
            if PUBLIC_MODE or not self.caller.user.is_owner:
                data = data.replace(*PUBLIC_PAGE)
        self._send(200, data, CONTENT_TYPES.get(f.suffix, "application/octet-stream"), csp=csp)

    def _manifest(self) -> None:
        icons = []
        for name, size in (("icon-192.png", "192x192"), ("icon-512.png", "512x512")):
            f = STATIC_DIR / name
            if f.is_file():
                uri = "data:image/png;base64," + base64.b64encode(f.read_bytes()).decode()
                icons.append({"src": uri, "sizes": size, "type": "image/png", "purpose": "any maskable"})
        manifest = {
            "name": f"{TUTOR_NAME} - AI tutor", "short_name": TUTOR_NAME[:12], "start_url": "/", "scope": "/",
            "display": "standalone", "background_color": "#090b10", "theme_color": "#090b10",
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
        hint = self._client_hint()
        if PUBLIC_MODE and not app.anon_body_start(hint):
            return self._reject_and_close(429, "busy")
        try:
            with self._deadline(ANON_BODY_DEADLINE_S):
                raw = self.rfile.read(n)
        finally:
            if PUBLIC_MODE:
                app.anon_body_done(hint)
        try:
            obj = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            obj = None
        obj = obj if isinstance(obj, dict) else {}
        token = obj.get("token") if isinstance(obj.get("token"), str) else ""
        password = obj.get("password") if isinstance(obj.get("password"), str) else ""
        # (JSON can spell half a surrogate pair, which no hash function takes)
        token, password = (v.encode("utf-8", "replace").decode("utf-8") for v in (token, password))

        # 1. the token (either one is enough). It is 256-bit random, so it is checked first and never throttled away:
        #    a valid token signs in even during a PASSWORD lockout, and this cannot unlock password guessing because the
        #    password is only looked at below, after its own throttle.
        user = app.user_for_token(token)
        if user:
            return self._login_ok("token", user)
        # 2. the password: its own, stricter throttle; the KDF runs only for admitted attempts.
        if password and app.password_enabled:
            return self._login_password(password, hint)
        # 3. a wrong/missing token (or a password when none is set): the established token throttle
        locked = app.auth_locked(hint)
        if locked:
            return self._json(429, {"error": "too many failed attempts"}, {"Retry-After": str(int(locked) + 1)})
        app.note_auth_failure(hint)
        self._json(401, {"error": "unauthorized"})

    def _session_cookie(self, value: str, max_age: int) -> str:
        cookie = f"{session_cookie_name()}={value}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Lax"
        return cookie + "; Secure" if PUBLIC_MODE or not self._is_local_host() else cookie

    def _login_ok(self, how: str, user: users.User) -> None:
        log(f"sign-in ok via {how}")
        cookie = self._session_cookie(self.app.cookie_for(user), COOKIE_MAX_AGE)
        if PUBLIC_MODE:
            device = self.app.known_device(self.headers.get("Cookie"))
            cookie = [cookie, f"{DEVICE_COOKIE_NAME}={self.app.device_cookie(device)}; Path=/; "
                              f"Max-Age={DEVICE_COOKIE_MAX_AGE}; HttpOnly; SameSite=Strict; Secure"]
        self._json(200, {"ok": True}, {"Set-Cookie": cookie})

    def _login_password(self, password: str, hint: str) -> None:
        """Password attempt. Decisions (see docs/security.md):
        * a KDF slot first (max auth.MAX_CONCURRENT_KDF at a time, else 429 {"error": "busy"}, nothing charged): the
          expensive hash can never be used to exhaust the machine;
        * then the throttle: a locked client/global bucket gets 429 + Retry-After WITHOUT any KDF (so a locked
          response is independent of whether the password was right: no oracle, no work for the server);
        * an admitted attempt is charged up front and ALWAYS runs the complete KDF (constant work, right or wrong);
        * every failure is the same 401 {"error": "unauthorized"}: nothing says how close the attempt was."""
        app = self.app
        throttle, key = app.pw_throttle, hint
        device = app.known_device(self.headers.get("Cookie")) if PUBLIC_MODE else ""
        if device:      # a browser that signed in before: strangers' guesses cannot lock it out
            throttle, key = app.device_throttle, device
        if not app.kdf_slots.acquire(blocking=False):
            return self._json(429, {"error": "busy"}, {"Retry-After": "1"})
        try:
            wait = throttle.begin(key)
            if wait > 0:
                return self._json(429, {"error": "too many failed attempts"}, {"Retry-After": auth.retry_after(wait)})
            record = app.pw_record
            ok = record is not None and auth.verify(record, password)
        finally:
            app.kdf_slots.release()
        if ok:
            throttle.success(key)
            return self._login_ok("password", app.owner_space.user)      # the password is the owner's
        n = throttle.failures(key)
        log(f"password sign-in failed (client {auth.hint_tag(hint)}, {n} in a row"
            + (", locked out now)" if n >= auth.BUCKET_FREE_FAILS else ")"))
        self._json(401, {"error": "unauthorized"})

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
        model = parse_model(self.headers.get("X-Model") or app.default_model)
        if model is None:   # the allowlist is the only way a model name reaches the command line
            return self._reject_and_close(400, "unknown model (allowed: " + ", ".join(MODELS) + ")")
        effort = parse_effort(self.headers.get("X-Effort"))
        if effort is None:  # same rule for the effort: only allowlisted words ever become part of the --model value
            return self._reject_and_close(400, "unknown effort (allowed: " + ", ".join(EFFORTS) + ")")
        if app.restarting:
            return self._reject_and_close(503, "the server is restarting, try again in a moment")
        space = self.space
        if not app.turn_allowed(space):
            return self._reject_and_close(429, "too many turns, slow down")
        if not space.turn_lock.acquire(blocking=False):
            return self._reject_and_close(429, "another turn is still running")
        if not app.turn_slots.acquire(blocking=False):
            space.turn_lock.release()
            return self._reject_and_close(429, "the server is busy, try again in a moment")
        held = True

        def release() -> None:     # BEFORE the last bytes of an answer: the client may send its next turn at once
            nonlocal held
            if held:
                held = False
                app.turn_slots.release()
                space.turn_lock.release()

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
                    release()
                    return self._reject_and_close(e.code, e.message)
            # the news summary is a plain recap: always "chat" mode (no tips, no interview question)
            mode = "chat" if news else normalize_mode(self.headers.get("X-Mode"), self.headers.get("X-Practice"))
            voice_id = self.headers.get("X-Voice") or None
            # the page speaks this reply itself
            on_device = app.tts_assets is not None and self.headers.get("X-Device-Voice") == "1"
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            self._security_headers()
            self.end_headers()
            self.close_connection = True
            try:
                with telemetry.span("ai_tutor.turn"):
                    question = api_agent.NEWS_QUESTION if app.api else CONTEXT_NEWS_TEXT
                    self._run_turn(body, mode, t_in, voice_id, fixed_text=question if news else user_text,
                                   model=model, meta=meta, effort=effort, news=news,
                                   wanted=(self.headers.get("X-Conversation") or "")[:40], on_device=on_device)
                release()
                self.wfile.write(b"0\r\n\r\n")
            except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
                log("client went away mid-turn")
        finally:
            release()

    def _segment(self) -> None:
        """POST /api/segment: ONE finished audio segment of an utterance that is still going on -> JSON
        {"text", "dropped", "stt_ms", "audio_s"}. Runs on the shared single STT thread while the learner keeps talking, does
        not touch the agent and does not take the turn lock. Same body formats as /api/turn (ffmpeg decodes anything).
        Header X-Seg-Voiced-Ms (how long the page's VAD heard voice in this segment) only feeds the hallucination guard.
        Header X-Stt-Fallback: 1 (on-device recognition tried and gave up) only labels the log and telemetry; with it,
        X-Stt-Why (one of STT_FALLBACK_REASONS) and X-Stt-Hidden (the page was hidden then) go into the log line."""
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
        space = self.space
        if not app.segment_allowed(space):
            return self._reject_and_close(429, "too many segments, slow down")
        if not space.segment_slots.acquire(blocking=False):
            return self._reject_and_close(429, "speech recognition is busy")
        if not app.segment_slots.acquire(blocking=False):
            space.segment_slots.release()
            return self._reject_and_close(429, "speech recognition is busy")
        try:
            body = self._read_exact(n)
            if body is None:
                self.close_connection = True
                return
            if self._client_gone():       # the learner hung up / cleared while the upload was running: skip the STT work
                self.close_connection = True
                return
            voiced_ms = self._voiced_ms()
            location = "fallback" if app.stt_assets and self.headers.get("X-Stt-Fallback") == "1" else "server"
            t0 = time.time()
            with tempfile.TemporaryDirectory(prefix="ai-tutor-seg-") as td:
                src = Path(td) / "segment.bin"
                src.write_bytes(body)
                try:
                    with telemetry.span("ai_tutor.segment", location=location) as sp:
                        st = app.stt(src)
                        sp.set(audio_s=st.get("seconds"))
                except stt.VoiceError as e:
                    return self._json(422, {"error": str(e)})
                except Exception as e:  # noqa: BLE001
                    log(f"segment stt crashed: {type(e).__name__}: {e}")
                    return self._json(500, {"error": "speech recognition failed"})
            stt_ms = round((time.time() - t0) * 1000)
            text = (st.get("text") or "").strip()
            after_no_text = location == "fallback" and self.headers.get("X-Stt-Why") == "no_text"
            reason = segment_junk_reason(text, voiced_ms, st.get("rms"), st.get("no_speech_prob"), after_no_text)
            self._segment_reply(text, reason, stt_ms, st.get("seconds", 0), location if app.stt_assets else None,
                                self._fallback_why() if location == "fallback" else "")
        finally:
            app.segment_slots.release()
            space.segment_slots.release()

    def _voiced_ms(self) -> float | None:
        try:
            return float(self.headers.get("X-Seg-Voiced-Ms") or "")
        except ValueError:
            return None

    def _fallback_why(self) -> str:
        """The page's reason for a fallback and the voice it heard, for the log. The headers are untrusted: only fixed
        words and a clamped number get through."""
        why = self.headers.get("X-Stt-Why")
        hidden = self.headers.get("X-Stt-Hidden")
        voiced = self._voiced_ms()
        return " why={} hidden={} voiced_ms={}".format(
            why if why in STT_FALLBACK_REASONS else "unknown", hidden if hidden in ("0", "1") else "-",
            "-" if voiced is None or not math.isfinite(voiced) else round(min(max(voiced, 0), 600000)))

    def _segment_reply(self, text: str, reason: str | None, stt_ms: int, audio_s: float, location: str | None,
                       why: str = "") -> None:
        # numbers only: never the transcript
        log("segment idx={} audio_s={} stt_ms={} chars={} dropped={}{}{}".format(
            (self.headers.get("X-Seg") or "-")[:6], round(audio_s, 1), stt_ms, len(text), reason or "-",
            f" stt={location}" if location else "", why))
        self._json(200, {"text": "" if reason else text, "dropped": reason or "", "stt_ms": stt_ms,
                         "audio_s": round(audio_s, 2)})

    def _segment_text(self) -> None:
        """POST /api/segment-text: the transcript of ONE segment that the browser recognised itself (only with on-device
        recognition on). Same reply as /api/segment. It shares that route's rate limit; no STT slot (there is no STT).
        An empty text with X-Stt-Why: no_text is a short segment the page has dropped: it is here for the log."""
        app = self.app
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            return self._reject_and_close(411, "Content-Length required")
        try:
            n = int(self.headers.get("Content-Length") or "")
        except ValueError:
            return self._reject_and_close(411, "Content-Length required")
        if n <= 0:
            return self._reject_and_close(400, "empty body")
        if n > MAX_TEXT_BODY:
            return self._reject_and_close(413, f"body too large (limit {MAX_TEXT_BODY} bytes)")
        if not app.segment_allowed(self.space):
            return self._reject_and_close(429, "too many segments, slow down")
        body = self._read_exact(n)
        if body is None:
            self.close_connection = True
            return
        try:
            text, num = parse_segment_text(body)
        except TextTurnError as e:
            return self._reject_and_close(e.code, e.message)
        reason = segment_junk_reason(text, self._voiced_ms(), num["rms"])
        with telemetry.span("ai_tutor.segment", location="device") as sp:      # duration as measured by the browser
            sp.set(duration_s=num["stt_ms"] / 1000, audio_s=num["audio_s"])
        dropped_by_page = not text and self.headers.get("X-Stt-Why") == "no_text"
        self._segment_reply(text, reason, num["stt_ms"], num["audio_s"], "device",
                            self._fallback_why() if dropped_by_page else "")

    def _small_body(self, limit: int) -> bytes | None:
        """The body of a small JSON POST; None = it was refused here (or never arrived)."""
        try:
            n = int(self.headers.get("Content-Length") or "")
        except ValueError:
            return self._reject_and_close(411, "Content-Length required")
        if n <= 0 or "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            return self._reject_and_close(400, "empty body")
        if n > limit:
            return self._reject_and_close(413, f"body too large (limit {limit} bytes)")
        body = self._read_exact(n)
        if body is None:
            self.close_connection = True
        return body

    def _speak(self) -> None:
        """POST /api/speak {"text"}: one sentence in the server's voice (X-Voice) -> audio/wav. For a page that speaks a
        reply itself (X-Device-Voice) and fails part of the way: the rest of the reply is still heard."""
        body = self._small_body(device_voice.MAX_SPEAK_BODY)
        if body is None:
            return
        try:
            d = json.loads(body.decode("utf-8"))
            text = clean_text(d["text"]) if isinstance(d.get("text"), str) else ""
        except (ValueError, AttributeError, KeyError, RecursionError):
            text = ""
        if len(re.sub(r"[^A-Za-z0-9]", "", text)) < 1:
            return self._reject_and_close(400, "missing text")
        if len(text) > device_voice.MAX_SPEAK_CHARS:
            return self._reject_and_close(413, f"text too long (limit {device_voice.MAX_SPEAK_CHARS} characters)")
        if not self.app.speak_allowed(self.space):
            return self._reject_and_close(429, "too many sentences")
        try:
            wav, _ = self.app.speak(text, self.headers.get("X-Voice") or None, {"first": True})
        except VoiceError as e:
            log(f"tts failed: {e}")
            return self._json(503, {"error": "speech synthesis failed"})
        self._send(200, wav, "audio/wav")

    def _device_voice_report(self) -> None:
        """POST /api/device-voice-report: what the device measured for one reply, a load or a failure, and which voice a
        call used -> one log line."""
        body = self._small_body(device_voice.MAX_REPORT_BODY)
        if body is None:
            return
        if not self.app.voice_report_allowed(self.space):
            return self._reject_and_close(429, "too many reports")
        try:
            line = device_voice.report_line(body)
        except ValueError as e:
            return self._reject_and_close(400, str(e))
        log(line)
        self._json(200, {"ok": True})

    def _tts_test_result(self) -> None:
        """POST /api/tts-test-result: one measurement of the speed test page -> one log line."""
        try:
            n = int(self.headers.get("Content-Length") or "")
        except ValueError:
            return self._reject_and_close(411, "Content-Length required")
        if n <= 0 or "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            return self._reject_and_close(400, "empty body")
        if n > tts_test.MAX_REPORT_BODY:
            return self._reject_and_close(413, f"body too large (limit {tts_test.MAX_REPORT_BODY} bytes)")
        if not self.app.tts_test_report_allowed(self.space):
            return self._reject_and_close(429, "too many reports")
        body = self._read_exact(n)
        if body is None:
            self.close_connection = True
            return
        try:
            line = tts_test.report_line(body)
        except ValueError as e:
            return self._reject_and_close(400, str(e))
        log(line)
        self._json(200, {"ok": True})

    def _stt_test_result(self) -> None:
        """POST /api/stt-test-result: one result of the recognition comparison page -> one log line."""
        try:
            n = int(self.headers.get("Content-Length") or "")
        except ValueError:
            return self._reject_and_close(411, "Content-Length required")
        if n <= 0 or "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            return self._reject_and_close(400, "empty body")
        if n > stt_test.MAX_REPORT_BODY:
            return self._reject_and_close(413, f"body too large (limit {stt_test.MAX_REPORT_BODY} bytes)")
        if not self.app.stt_test_report_allowed(self.space):
            return self._reject_and_close(429, "too many reports")
        body = self._read_exact(n)
        if body is None:
            self.close_connection = True
            return
        try:
            line = stt_test.report_line(body, self.space.user.key, self.space.user.is_owner)
        except stt_test.OtherAccount as e:
            return self._reject_and_close(409, str(e))
        except ValueError as e:
            return self._reject_and_close(400, str(e))
        log(line)
        self._json(200, {"ok": True})

    def _stt_test_reference(self) -> None:
        """POST /api/stt-test-reference: ONE recording of the recognition comparison page -> {"text", "audio_s", "stt_ms"}
        from the recognition a call uses on the server (same model and settings). Owner only. Headers: X-Take (number of
        the sentence), X-Mic (what it was recorded with), X-Account (whose recordings the page holds). Nothing of the audio
        is kept. The log gets numbers here; the recognised text comes with the page's report, which also has the score.

        One at a time: recognition has one thread that serves in order, so a call waits behind one recording at most."""
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            return self._reject_and_close(411, "Content-Length required")
        try:
            n = int(self.headers.get("Content-Length") or "")
        except ValueError:
            return self._reject_and_close(411, "Content-Length required")
        if n <= 0:
            return self._reject_and_close(400, "empty body")
        if n > stt_test.MAX_TAKE_BYTES:
            return self._reject_and_close(413, f"recording too large (limit {stt_test.MAX_TAKE_BYTES} bytes)")
        space = self.space
        if not space.user.is_owner:
            return self._reject_and_close(403, "only the owner can send recordings")
        if self.headers.get("X-Account") != space.user.key:
            return self._reject_and_close(409, "this page belongs to another sign-in")
        take, mic = self.headers.get("X-Take") or "", self.headers.get("X-Mic")
        if take not in {str(i) for i in range(1, len(stt_test.SENTENCES) + 1)} or mic not in stt_test.MICS:
            return self._reject_and_close(400, "not a recording of the comparison page")
        if not self.app.stt_test_reference_allowed(space):
            return self._reject_and_close(429, "too many recordings, slow down")
        if not space.stt_test_reference_lock.acquire(blocking=False):
            return self._reject_and_close(429, "speech recognition is busy")
        try:
            body = self._read_exact(n)
            if body is None or self._client_gone():
                self.close_connection = True
                return
            t0 = time.time()
            failed = None
            # the audio is gone when this block ends: before any reply
            with tempfile.TemporaryDirectory(prefix="ai-tutor-stttest-") as td:
                src = Path(td) / "take.bin"
                src.write_bytes(body)
                try:
                    st = self.app.stt(src)
                except Exception as e:  # noqa: BLE001 - the message may quote the converter: its type only
                    failed = e
            if failed:
                log(f"stt test reference failed n={take} mic={mic} bytes={n}: {type(failed).__name__}")
                return self._json(422 if isinstance(failed, stt.VoiceError) else 500,
                                  {"error": "speech recognition failed"})
            text = (st.get("text") or "").strip()
            stt_ms, audio_s = round((time.time() - t0) * 1000), round(st.get("seconds") or 0.0, 2)
            log(f"stt test reference n={take} mic={mic} bytes={n} audio_s={audio_s} stt_ms={stt_ms} chars={len(text)}")
            self._json(200, {"text": text, "audio_s": audio_s, "stt_ms": stt_ms})
        finally:
            space.stt_test_reference_lock.release()

    def _call_visibility(self) -> None:
        """POST /api/call-visibility: what happened to a running call while the page was hidden -> one log line."""
        try:
            n = int(self.headers.get("Content-Length") or "")
        except ValueError:
            return self._reject_and_close(411, "Content-Length required")
        if n <= 0 or "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            return self._reject_and_close(400, "empty body")
        if n > MAX_VISIBILITY_BODY:
            return self._reject_and_close(413, f"body too large (limit {MAX_VISIBILITY_BODY} bytes)")
        if not self.app.visibility_allowed(self.space):
            return self._reject_and_close(429, "too many reports")
        body = self._read_exact(n)
        if body is None:
            self.close_connection = True
            return
        try:
            line = visibility_line(body)
        except TextTurnError as e:
            return self._reject_and_close(e.code, e.message)
        log(line)
        self._json(200, {"ok": True})

    def _mic_report(self) -> None:
        """POST /api/mic-report: a page opened the microphone -> one log line."""
        body = self._small_body(MAX_MIC_BODY)
        if body is None:
            return
        if not self.app.mic_report_allowed(self.space):
            return self._reject_and_close(429, "too many reports")
        try:
            line = mic_line(body)
        except ValueError as e:
            return self._reject_and_close(400, str(e))
        log(line)
        self._json(200, {"ok": True})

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
            with self._deadline(BODY_DEADLINE_S):
                while len(buf) < n:
                    chunk = self.rfile.read(min(65536, n - len(buf)))
                    if not chunk:
                        return None
                    buf += chunk
        except (TimeoutError, OSError):
            return None
        return bytes(buf)

    def _run_turn(self, body: bytes, mode: str, t_in: float, voice_id: str | None = None,
                  fixed_text: str | None = None, model: str = DEFAULT_MODEL, meta: dict | None = None,
                  effort: str = "default", news: bool = False, wanted: str = "", on_device: bool = False) -> None:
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
        space = self.space
        conv = app.claim_conversation(self.caller, wanted)
        kept: dict = {}
        if space.store:
            timings["store_wait_ms"] = round(1000 * space.store.store_wait_s)    # added before the request to the model
            kept = {"store": space.store.status(), "memory": space.store.memory_ok(conv)}
        self._emit({"type": "transcript", "text": text, "model": model, "effort": resolve_effort(effort),
                    "conversation": conv, **kept, **({"voice": "device"} if on_device else {})})
        self._emit({"type": "state", "state": "thinking"})

        t_agent = time.time()
        seq = 0
        spoken_chars = 0
        first_audio: float | None = None
        first_text: float | None = None
        reply_chars = 0
        tts_first_s: float | None = None
        agent_wait = 0.0
        info: dict = {"news": True} if news else {}
        chunks = None
        last_ping = [time.time()]
        voice_fallback: str | None = None    # why the voice worker could not speak a sentence (log only)

        def ping() -> None:
            if self._client_gone():
                raise BrokenPipeError("client disconnected")
            if time.time() - last_ping[0] >= PING_EVERY:
                last_ping[0] = time.time()
                self._emit({"type": "ping"})

        agent_span = telemetry.start("ai_tutor.agent", model=model, effort=resolve_effort(effort), mode=mode)
        try:
            chunks = iter(app.run_agent(space, text, mode, ping, model, info, effort))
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
                planned: list[tuple[str, dict | None]] = []        # (sentence, None = shown but not spoken)
                for sentence in speakable_sentences(chunk, device_voice.SPLIT if on_device else voice, first=is_first_chunk):
                    reply_chars += len(sentence)
                    can_speak = spoken_chars < MAX_SPOKEN_CHARS and not speech_text.looks_non_english(sentence)
                    if can_speak:
                        spoken_chars += len(sentence)
                    # "first": nothing of this reply is playing yet, so it goes first in the queue for a machine
                    first = first_audio is None and not any(i is not None for _, i in planned)
                    planned.append((sentence, {"first": first} if can_speak else None))
                if on_device:                       # text only: "spoken" says which sentences the page is to speak
                    for sentence, tts_info in planned:
                        self._emit({"type": "reply", "seq": seq, "text": sentence, "spoken": tts_info is not None})
                        seq += 1
                    continue
                # with a voice worker, two sentences are synthesised at a time; they are always sent in order
                calls = [functools.partial(app.speak, sentence, voice.id if voice else None, tts_info)
                         for sentence, tts_info in planned if tts_info is not None]
                t_tts = time.time()
                with contextlib.closing(tts.run_in_order(calls, tts.lanes(voice) if voice else 1)) as spoken:
                    for sentence, tts_info in planned:
                        result = None
                        if tts_info is not None:
                            try:
                                result = next(spoken).result()
                            except VoiceError as e:
                                log(f"tts failed: {e}")
                        if result is None:
                            self._emit({"type": "reply", "seq": seq, "text": sentence, "spoken": False})
                            seq += 1
                            continue
                        wav, dur = result
                        voice_fallback = voice_fallback or tts_info.get("fallback")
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
            agent_span.fail(type(e).__name__)
            return self._emit({"type": "error", "message": str(e), **({"chat": True} if getattr(e, "chat", False) else {})})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            raise
        except Exception as e:  # noqa: BLE001
            agent_span.fail(type(e).__name__)
            log(f"agent crashed: {type(e).__name__}: {e}")
            return self._emit({"type": "error", "message": "the agent failed"})
        finally:
            close = getattr(chunks, "close", None)      # a reply that was cut off is cancelled now, not at some later time
            if close:
                close()
            usage = info.get("usage")                   # api backend: token counts and estimated cost, numbers only
            if usage:
                agent_span.set(cost_usd=info.get("cost_usd"), **usage)
            # duration = time spent waiting for the agent (the synthesis in between is not counted)
            agent_span.set(duration_s=round(agent_wait, 4), first_text_s=first_text)
            agent_span.end()
        links = api_agent.sources_line(info)         # where a news reply comes from: shown, not spoken
        if links:
            self._emit({"type": "reply", "seq": seq, "spoken": False, "text": links})
            seq += 1
        timings["agent_first_text_s"] = round(first_text, 2) if first_text is not None else None
        timings["first_audio_s"] = round(first_audio, 2) if first_audio is not None else None
        timings["total_s"] = round(time.time() - t_in, 2)
        timings["sentences"] = seq
        timings["mode"] = mode
        timings["voice"] = "device" if on_device else voice.id if voice else None
        used = info.get("model", model)                  # differs from the request only after a provider fallback
        timings["model"] = used
        timings["model_requested"] = model
        timings["effort"] = info.get("effort", resolve_effort(effort))   # "default" = no variant added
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
        api_log = ""
        if info.get("usage"):
            timings.update(info["usage"], cost_usd=info.get("cost_usd"))
            api_log = " backend=api " + api_agent.usage_log(info)
        if space.store:
            api_log += f" store_wait_ms={timings['store_wait_ms']}"
        self._emit({"type": "done", "timings": timings, **({"store": space.store.status()} if space.store else {})})
        # one line per turn, numbers and names only: never the transcript, the reply, the token or audio
        log("turn model={} effort={} mode={} stt_ms={} agent_first_text_ms={} agent_total_ms={} tts_first_ms={} "
            "first_audio_ms={} total_ms={} sentences={} reply_chars={}{}{}{}".format(
                used, timings["effort"], mode, timings.get("stt_ms", "-"), timings["agent_first_text_ms"], timings["agent_total_ms"],
                timings["tts_first_ms"], timings["first_audio_ms"], round(1000 * timings["total_s"]), seq, reply_chars,
                (" fallback=1" if info.get("fallback") else "")
                + (" voice=device" if on_device else "")
                + (f" voice_fallback={voice_fallback}" if voice_fallback else ""), phrase_log, api_log))


def make_server(app: App, port: int) -> ReusableServer:
    return ReusableServer((BIND_HOST, port), Handler, app)


# --------------------------------------------------------------------------- CLI

def load_device_stt() -> tuple[device_stt.Assets | None, str]:
    """(files for recognition in the browser, or None = the server recognises everything; the `--check` line)."""
    if not config.DEVICE_STT:
        return None, "info on-device speech recognition: off (AI_TUTOR_DEVICE_STT=0), the server recognises speech"
    try:
        assets = device_stt.load()
    except device_stt.Unavailable as e:
        # nothing downloaded is a normal setup; a folder with missing or altered files is worth a warning
        level = "warn" if (config.MODELS_DIR / device_stt.SET).exists() else "info"
        return None, f"{level} on-device speech recognition: not available, the server recognises speech ({e})"
    return assets, (f"ok   on-device speech recognition: on ({assets.info()['total_bytes'] / 1e6:.0f} MB first "
                    "download per browser)")

def load_device_voice() -> tuple[device_voice.Assets | None, str]:
    """(files for synthesis in the browser, or None = the server speaks everything; the `--check` line)."""
    if not config.DEVICE_TTS:
        return None, "info on-device speech synthesis: off (AI_TUTOR_DEVICE_TTS=0), the server speaks"
    try:
        assets = device_voice.load()
    except device_voice.Unavailable as e:
        # nothing downloaded is a normal setup; a model folder with missing or altered files is worth a warning
        level = "warn" if (config.MODELS_DIR / "supertonic3").exists() and (config.MODELS_DIR / "stt-browser").exists() else "info"
        return None, f"{level} on-device speech synthesis: not available, the server speaks ({e})"
    return assets, (f"ok   on-device speech synthesis: on ({assets.download_bytes() / 1e6:.0f} MB first download per "
                    "browser)")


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

    # unusable path settings (e.g. AI_TUTOR_CONTEXT_DIR=~Projects/cv): one FAIL row each, the other checks still run
    for msg in config.CONFIG_PROBLEMS.values():
        row(False, msg)

    ok, why = stt.stt_available()
    row(ok, f"speech recognition (faster-whisper {stt.STT_MODEL}): {why}")
    ok, why = tts.available()
    row(ok, f"speech synthesis, default voice: {why}")
    if config.WORKER_URL:
        try:
            lines.append("info voice worker: reachable, Supertonic sentences are shared with it" if tts.remote().health()
                         else "warn voice worker is not reachable right now: this machine speaks everything")
        except VoiceError as e:
            row(False, f"voice worker: {e}")
        if ok and not why.startswith("supertonic:"):
            lines.append("warn AI_TUTOR_WORKER_URL is set but the default voice is not Supertonic, the only engine the "
                         "worker speaks (AI_TUTOR_TTS=supertonic:F1)")
    lines.append(load_device_stt()[1])
    lines.append(load_device_voice()[1])
    if config.TELEMETRY != "off":
        lines.append(f"info telemetry: {config.TELEMETRY}" + (
            f" -> {config.TELEMETRY_FILE}" if config.TELEMETRY == "jsonl" else ""))
    row(bool(tts.available_voices()), "installed voices: " + (", ".join(v.id for v in tts.available_voices()) or "none"))
    fb = tts.FALLBACK_ID
    if fb not in {v.id for v in tts.CATALOG}:
        lines.append(f"warn fallback voice {fb} is not in the voice catalog and will be ignored "
                     "(AI_TUTOR_FALLBACK_VOICE, e.g. en_GB-alba-medium; see THIRD_PARTY_NOTICES.md)")
    else:
        lines.append(f"info fallback voice: {fb} ({'installed' if any(v.id == fb for v in tts.available_voices()) else 'not installed'})")
    lines.append(f"info end phrase: \"{END_PHRASE}\", silence timeout {END_TIMEOUT_MS} ms")
    if config.EFFORT_PROBLEM:
        lines.append("warn " + config.EFFORT_PROBLEM)
    lines.append(f"info reasoning effort default: {DEFAULT_EFFORT} (AI_TUTOR_EFFORT; the page can choose "
                 f"{'/'.join(EFFORTS[1:])} per turn)")
    lines.append("info restart from the page: " + ("available (running under systemd)" if running_under_systemd()
                                                     else "only when started as a systemd service (scripts/install-service.sh)"))
    if config.BACKEND == "api":
        problem = api_agent.ApiAgent(state_dir_default()).problem()
        row(problem is None, f"Claude API backend: {problem or 'API key set, anthropic package installed'}")
        if config.DATABASE_URL:
            database = db.Database(config.DATABASE_URL)
            try:
                version = database.schema_version()     # reads only
                row(True, f"database: reachable, schema version {version} of {db.MIGRATIONS[-1][0]}")
            except db.DbError as e:
                lines.append(f"warn database not reachable ({e.kind}): conversations are not saved until it is")
            finally:
                database.close()
        else:
            lines.append("info database: not configured (AI_TUTOR_DATABASE_URL), no saved conversations or notes")
        lines.append(f"info daily limit: {config.API_DAILY_TURNS} replies, ${config.API_DAILY_USD:.2f} "
                     "(AI_TUTOR_API_DAILY_TURNS / _USD)")
    else:
        lookup = agentmod.opencode_lookup()
        row(lookup.found, "opencode binary: " + lookup.message())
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
    if config.BACKEND == "api" and CONTEXT_DIR is not None:
        lines.append("info context project: not used by the api backend (it has no file tools)")
    elif CONTEXT_DIR is None:
        if "AI_TUTOR_CONTEXT_DIR" not in config.CONFIG_PROBLEMS:     # (else the FAIL row above says why)
            lines.append("info context project: off (AI_TUTOR_CONTEXT_DIR not set)")
    else:
        row(CONTEXT_DIR.is_dir(), f"context project (read-only): {CONTEXT_DIR}")
    lines.extend(security_notes())
    ok_auth, auth_lines = auth_rows(state_dir_default())
    good = good and ok_auth
    lines.extend(auth_lines)
    return good, lines


def auth_rows(state_dir: Path) -> tuple[bool, list[str]]:
    """`--check` rows about sign-in: token present, password configured (+ KDF parameters), file permissions.
    Read-only: nothing is created or fixed here, and nothing secret is printed."""
    lines: list[str] = []
    good = True
    tok = state_dir / "voice-call-token"
    if tok.is_file():
        lines.append(f"ok   access token: present ({tok})")
        w = auth.file_mode_warning(tok)
        if w:
            lines.append("warn " + w)
    else:
        lines.append(f"info access token: not created yet (it is generated when the server first starts; {tok})")
    pwf = state_dir / auth.PASSWORD_FILE
    try:
        rec = auth.read_record(pwf)
    except ValueError as e:
        good = False
        lines.append(f"FAIL password file {pwf} is unusable ({e}); password sign-in is OFF until you run "
                     "`python -m ai_tutor --set-password` again (or --clear-password)")
    else:
        if rec is None:
            lines.append("info password sign-in: not set (token link only); set one with `python -m ai_tutor --set-password`")
        else:
            lines.append(f"ok   password sign-in: configured ({rec.describe()}); the token link stays as fallback")
            w = auth.file_mode_warning(pwf)
            if w:
                lines.append("warn " + w)
    return good, lines


def security_notes() -> list[str]:
    """`warn ...` / `info ...` lines about the safety of the setup; also printed at server start."""
    from . import agent_policy
    out: list[str] = []
    if PUBLIC_MODE:
        out.append("info public mode (cloudflare): reachable by anyone once a tunnel points here; client addresses "
                   "come from CF-Connecting-IP (docs/security.md)")
    if config.PUBLIC_HOST_RAW and PUBLIC_HOST is None:
        out.append(f"warn AI_TUTOR_PUBLIC_HOST is not a plain host name and is ignored: {config.PUBLIC_HOST_RAW!r}")
    elif PUBLIC_HOST:
        out.append(f"info public host: only {PUBLIC_HOST} and localhost are served (other Host headers get 421)")
    else:
        out.append("info AI_TUTOR_PUBLIC_HOST not set: any Host header is served and Secure cookies depend on it "
                   "(set it to your tailnet name, see docs/security.md)")
    if config.BACKEND == "api":
        out.append("info api backend: the text of your conversation is sent to Anthropic (docs/security.md)")
        if config.DATABASE_URL:
            out.append("info database: saved notes (also sent to Anthropic) and, once you agree on the page, your "
                       "conversations are stored there")
        return out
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


def cmd_set_password(state_dir: Path, token_path: Path, from_stdin: bool) -> int:
    """`--set-password`: ask twice on the terminal (no echo) or, for scripts, read ONE line from stdin
    (`--password-stdin`). Never prints the password; refuses a non-terminal stdin unless --password-stdin is given."""
    token = load_or_create_token(token_path)
    if from_stdin:
        line = sys.stdin.readline(auth.MAX_LEN * 4 + 2)
        pw = line.rstrip("\r\n")
        try:
            auth.check_policy(pw, token)
        except auth.PasswordError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
    else:
        if not sys.stdin.isatty():
            print("error: stdin is not a terminal, so I cannot ask for the password without echo. Run this in a terminal, "
                  "or pipe it with --password-stdin (never put the password on the command line).", file=sys.stderr)
            return 2
        print(f"Choose a password for signing in on your phone ({auth.MIN_LEN}-{auth.MAX_LEN} characters; a passphrase "
              "of 3-4 unrelated words works well and is easy to type). Nothing is echoed.")
        pw = ""
        for attempt in range(3):
            first = getpass.getpass("New password: ")
            try:
                auth.check_policy(first, token)
            except auth.PasswordError as e:
                print(f"  {e}", file=sys.stderr)
                continue
            if getpass.getpass("Repeat it: ") != first:
                print("  The two entries differ; try again.", file=sys.stderr)
                continue
            pw = first
            break
        if not pw:
            print("error: no password was set.", file=sys.stderr)
            return 2
    try:
        rec = auth.set_password(state_dir, pw, token)
    except auth.PasswordError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(f"Password set ({rec.describe()}), stored hashed in {state_dir / auth.PASSWORD_FILE} (chmod 600).")
    print("Every browser is signed out; a running server picks the change up at once (no restart). "
          "The token link keeps working as a fallback.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ai-tutor", description="AI English tutor voice call server "
                                 "(127.0.0.1 only, token or password protected)")
    ap.add_argument("--set-password", action="store_true",
                    help="choose the password you sign in with on the phone (hashed, never stored in plain text) and exit; "
                         "signs every browser out")
    ap.add_argument("--password-stdin", action="store_true",
                    help="with --set-password: read the password from ONE line of stdin instead of asking (for scripts)")
    ap.add_argument("--clear-password", action="store_true",
                    help="remove the password (sign in with the token link only again) and exit; signs every browser out")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--show-link", action="store_true",
                    help="print the private access link (contains the token!) and exit")
    ap.add_argument("--base-url", default=None,
                    help="with --show-link: https base URL of the Tailscale name instead of http://127.0.0.1:PORT")
    ap.add_argument("--rotate-token", action="store_true", help="generate a new token (invalidates old links) and exit")
    ap.add_argument("--no-warmup", action="store_true", help="do not preload Whisper/TTS at start")
    ap.add_argument("--check", action="store_true", help="check models, voices, OpenCode and the agent, then exit")
    args = ap.parse_args(argv)
    if args.password_stdin and not args.set_password:
        ap.error("--password-stdin only makes sense together with --set-password")
    if args.set_password and args.clear_password:
        ap.error("--set-password and --clear-password cannot be combined")

    state_dir = state_dir_default()
    token_path = state_dir / "voice-call-token"

    if args.check:       # shows an unusable setting as a FAIL row and still runs the other checks
        good, lines = preflight()
        print("\n".join(lines))
        return 0 if good else 1
    try:                 # everything else (also --rotate-token / --show-link, which write under STATE_DIR) refuses to run
        config.ensure_valid()
    except config.ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if args.set_password:
        return cmd_set_password(state_dir, token_path, args.password_stdin)
    if args.clear_password:
        if auth.clear_password(state_dir):
            print("Password removed; every browser is signed out. Sign in with the token link "
                  "(a running server picks this up at once).")
        else:
            print("No password was set; nothing changed.")
        return 0
    if args.rotate_token:
        load_or_create_token(token_path, rotate=True)
        print(f"New token written to {token_path} (chmod 600). Old links and cookies are now invalid "
              "(a running server picks the new token up immediately). The password, if any, is unchanged.")
        return 0
    token = load_or_create_token(token_path)
    if args.show_link:
        base = (args.base_url or f"http://127.0.0.1:{args.port}").rstrip("/")
        print(f"{base}/#t={token}")
        if (state_dir / auth.PASSWORD_FILE).is_file():      # stderr: stdout stays exactly the link for scripts
            print("(or sign in with your password: open the address without #t=... and type it)", file=sys.stderr)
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
    if config.EFFORT_PROBLEM:
        print("warn " + config.EFFORT_PROBLEM, file=sys.stderr)
    stt_assets, stt_line = load_device_stt()
    if stt_line.startswith("warn"):
        print(stt_line, file=sys.stderr)
    tts_assets, tts_line = load_device_voice()
    if tts_line.startswith("warn"):
        print(tts_line, file=sys.stderr)
    app = App(token, state_dir, token_path=token_path, stt_assets=stt_assets, tts_assets=tts_assets)
    if app.api and app.api.problem():
        print("warn " + app.api.problem(), file=sys.stderr)
    try:
        srv = make_server(app, args.port)
    except OSError as e:
        print(f"cannot bind {BIND_HOST}:{args.port}: {e}", file=sys.stderr)
        return 1
    print(f"AI tutor listening on http://{BIND_HOST}:{args.port} (loopback only, "
          + ("password or token required)" if app.password_enabled else "token required; set a password with --set-password)"))
    if PUBLIC_MODE:
        print(f"Public mode: for a Cloudflare Tunnel to this port, serving {PUBLIC_HOST} (docs/operations.md).")
    else:
        print(f"Private link (the token stays out of this log): scripts/show-link.sh --base-url https://<machine>.<tailnet>.ts.net")
        print("Stop with Ctrl+C. Nothing is exposed to the network until you start `tailscale serve` yourself.")
    sys.stdout.flush()
    if not args.no_warmup:
        threading.Thread(target=warm_models, name="tutor-warm", daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=srv.shutdown, daemon=True).start())

    def stop_for_restart() -> None:     # POST /api/admin/restart: leave serve_forever() -> return 0 -> systemd restarts us
        failsafe = threading.Timer(RESTART_FAILSAFE_S, os._exit, (0,))
        failsafe.daemon = True
        failsafe.start()                # a stuck worker thread must not keep the old process alive
        srv.shutdown()

    app.on_restart = stop_for_restart
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        if app.api:
            app.api.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
