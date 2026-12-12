#!/usr/bin/env python3
"""Manual end-to-end check against a RUNNING ai-tutor server (real STT, real OpenCode agent session, real
TTS). Not a unittest: it talks to the real agent (costs a model turn).

    .venv/bin/python -m ai_tutor --port 8766 &               # start a server (own AI_TUTOR_STATE_DIR is wise)
    .venv/bin/python tests/e2e_voice_call.py "What is the capital of France?" 8766 [webm|mp4]

It plays the browser: a local Piper/Kokoro voice speaks the question, ffmpeg wraps it as WebM/Opus (what
Chrome's MediaRecorder sends), POST /api/turn, then the NDJSON stream is read with timings,
and the returned audio is re-transcribed with Whisper and compared with the reply text.
The token is read from <state dir>/voice-call-token and never printed.
Env: AI_TUTOR_STATE_DIR (state dir of the server under test), AL_E2E_MODE=chat|tutor|strict|interview,
     AL_E2E_VOICE=<voice id the tutor answers with>, AL_E2E_MODEL=sonnet|haiku.
"""
from __future__ import annotations

import base64
import http.client
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from ai_tutor import server as vcs  # noqa: E402
from ai_tutor import stt as voice_io  # noqa: E402
from ai_tutor import tts  # noqa: E402


def learner_voice() -> str:
    """The "learner" speaks with a fast Piper voice if one is installed (else any installed voice)."""
    vs = tts.available_voices()
    piper = [v.id for v in vs if v.engine == "piper"]
    return (piper or [v.id for v in vs] or [""])[0]


def words(s: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", s.lower())


def main() -> int:
    question = sys.argv[1] if len(sys.argv) > 1 else "Hi. What is the capital of France?"
    port = int(sys.argv[2]) if len(sys.argv) > 2 else vcs.DEFAULT_PORT
    fmt = sys.argv[3] if len(sys.argv) > 3 else "webm"
    token = (vcs.state_dir_default() / "voice-call-token").read_text().strip()
    with tempfile.TemporaryDirectory(prefix="ai-tutor-e2e-") as td:
        td = Path(td)
        # the "learner" always speaks with a Piper voice, whatever voice the tutor answers with
        wav, _ = vcs.tts_wav(question, learner_voice())
        (td / "q.wav").write_bytes(wav)
        out = td / ("q.webm" if fmt == "webm" else "q.mp4")
        extra = ["-c:a", "libopus", "-b:a", "32k", "-f", "webm"] if fmt == "webm" else \
            ["-c:a", "aac", "-b:a", "64k", "-f", "mp4", "-movflags", "frag_keyframe+empty_moov"]
        subprocess.run([voice_io.ffmpeg_exe(), "-nostdin", "-loglevel", "error", "-y", "-i", str(td / "q.wav"),
                        "-ar", "48000", *extra, str(out)], check=True)
        body = out.read_bytes()
        ctype = "audio/webm;codecs=opus" if fmt == "webm" else "audio/mp4"
        print(f"question: {question!r}  ({len(body)} bytes {ctype})")

        c = http.client.HTTPConnection("127.0.0.1", port, timeout=200)
        t0 = time.time()
        c.request("POST", "/api/turn", body=body, headers={
            "Authorization": f"Bearer {token}", "Content-Type": ctype,
            "X-Mode": os.environ.get("AL_E2E_MODE", "tutor"), "X-Voice": os.environ.get("AL_E2E_VOICE", ""),
            "X-Model": os.environ.get("AL_E2E_MODEL", "sonnet")})
        r = c.getresponse()
        print("http status", r.status, "| transfer-encoding:", r.getheader("Transfer-Encoding"))
        t_headers = time.time() - t0
        events = []
        first_byte = first_audio = None
        buf = b""
        while True:
            chunk = r.read1(65536)
            if not chunk:
                break
            if first_byte is None:
                first_byte = time.time() - t0
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                if not line.strip():
                    continue
                # chunked framing is handled by http.client; lines are NDJSON
                ev = json.loads(line)
                ev["_t"] = round(time.time() - t0, 2)
                if ev["type"] == "audio" and first_audio is None:
                    first_audio = ev["_t"]
                events.append(ev)
        total = time.time() - t0
        c.close()

    print("\n--- events (audio payloads elided) ---")
    for e in events:
        show = {k: ("<%d b64 chars>" % len(v) if k == "data" else v) for k, v in e.items()}
        print(show)
    transcript = next((e["text"] for e in events if e["type"] == "transcript"), "")
    replies = [e["text"] for e in events if e["type"] == "reply"]
    audio = [e for e in events if e["type"] == "audio"]
    done = next((e for e in events if e["type"] == "done"), None)
    err = next((e for e in events if e["type"] == "error"), None)
    print("\nTRANSCRIPT :", transcript)
    print("TUTOR REPLY:", " ".join(replies))
    print(f"TIMINGS    : headers {t_headers:.2f}s | first NDJSON byte {first_byte:.2f}s | "
          f"first audio chunk {first_audio}s | total {total:.2f}s | server {done['timings'] if done else None}")
    if err or not audio:
        print("FAIL: error or no audio:", err)
        return 1

    # Re-transcribe what the browser would play.
    pcm = b""
    params = None
    for e in audio:
        with wave.open(io.BytesIO(base64.b64decode(e["data"])), "rb") as wf:
            params = params or wf.getparams()
            pcm += wf.readframes(wf.getnframes())
    with tempfile.TemporaryDirectory(prefix="ai-tutor-e2e-") as td:
        p = Path(td) / "reply.wav"
        with wave.open(str(p), "wb") as wf:
            wf.setparams(params)
            wf.writeframes(pcm)
        heard = voice_io.transcribe(p)["text"]
    ref = words(" ".join(e["text"] for e in audio_replies(events)))
    got = words(heard)
    overlap = len(set(ref) & set(got)) / max(1, len(set(ref)))
    print("RE-TRANSCRIBED AUDIO:", heard)
    print(f"word overlap with spoken reply text: {overlap:.0%} ({len(audio)} audio chunks, {len(pcm) / (params.framerate * 2):.1f}s of speech)")
    return 0 if overlap >= 0.8 else 1


def audio_replies(events):
    spoken = {e["seq"] for e in events if e["type"] == "audio"}
    return [e for e in events if e["type"] == "reply" and e["seq"] in spoken]


if __name__ == "__main__":
    raise SystemExit(main())
