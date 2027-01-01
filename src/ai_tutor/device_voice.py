"""Voice on this device (experimental): the phone speaks the reply itself with Supertonic 3 (web/device-voice.js).

The server's part: a turn sent with `X-Device-Voice: 1` is answered with text only, cut so that the first piece is
short; `POST /api/speak` synthesises one sentence when the phone cannot after all; and `POST /api/device-voice-report`
writes what the phone measured to the log. The model files are those of the speed test (tts_test.py).
"""
from __future__ import annotations

import json
from types import SimpleNamespace

# How the reply is cut for the phone (server.split_sentences). It synthesises about as fast as it speaks, or slower, so
# the first piece is shorter than for the server voice (48 characters); later pieces stay whole sentences.
SPLIT = SimpleNamespace(min_chunk_chars=22, first_chunk_chars=30)

MAX_SPEAK_CHARS = 800               # as much as one whole reply is ever spoken (server.MAX_SPOKEN_CHARS)
MAX_SPEAK_BODY = 4096
SPEAK_PER_MINUTE = 60
MAX_REPORT_BODY = 2048
REPORTS_PER_MINUTE = 60
MAX_PIECES = 40

# -- the report: only listed words and clamped whole numbers reach the log
_WORDS = {
    "ev": ("reply", "load", "download", "error"),
    "stage": ("download", "load", "synth"),
    "code": ("download", "signin", "storage", "runtime", "model_load", "synth", "memory", "timeout", "worker_crash",
             "page_died", "unavailable"),
}
_INTS = {"steps": 32, "pieces": MAX_PIECES, "first_sound_ms": 10 ** 7, "gap_ms": 10 ** 7, "load_ms": 10 ** 7,
         "download_ms": 10 ** 7, "threads": 64, "cold": 1, "fallback": 1, "interrupted": 1, "hidden": 1}
_LISTS = ("synth_ms", "audio_ms")   # one number per piece the phone synthesised
_ORDER = ("ev", "stage", "code", "steps", "pieces", "first_sound_ms", "gap_ms", "synth_ms", "audio_ms", "load_ms",
          "download_ms", "threads", "cold", "fallback", "interrupted", "hidden")


def report_line(body: bytes) -> str:
    """The log line for one POST /api/device-voice-report. Raises ValueError when it is not a report."""
    try:
        d = json.loads(body)
        if not isinstance(d, dict) or d.get("ev") not in _WORDS["ev"]:
            raise ValueError
        out: dict = {k: (d[k] if d[k] in allowed else "?") for k, allowed in _WORDS.items() if d.get(k) is not None}
        for k, top in _INTS.items():
            if d.get(k) is not None:
                out[k] = max(0, min(top, int(d[k])))
        for k in _LISTS:
            if d.get(k) is not None:
                if not isinstance(d[k], list):
                    raise ValueError
                out[k] = ",".join(str(max(0, min(10 ** 7, int(v)))) for v in d[k][:MAX_PIECES]) or "-"
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise ValueError("not a device voice report") from None
    return "device voice " + " ".join(f"{k}={out[k]}" for k in _ORDER if k in out)
