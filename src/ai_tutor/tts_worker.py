"""Voice worker: a second machine that adds capacity. It synthesises Supertonic for an ai-tutor server elsewhere.

    python -m ai_tutor.tts_worker          # listens on 127.0.0.1:8766 by default

Every request needs `Authorization: Bearer <shared secret>` (AI_TUTOR_WORKER_SECRET or AI_TUTOR_WORKER_SECRET_FILE).
    GET  /health  -> {"ok": true}
    POST /synth   {"text": ..., "voice": "F1", "steps": 8, "speed": 0.95} -> audio/wav, header X-Queue-Ms
It runs no agent and serves no files. The text is neither stored nor logged; the log holds numbers only.
"""
from __future__ import annotations

import hmac
import json
import select
import signal
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler

from . import config, stt, telemetry, tts
from .agent import log
from .server import ReusableServer

MAX_BODY = 4096
MAX_TEXT = 600        # characters; the app sends one sentence at a time


class Worker:
    def __init__(self, secret: str, queue: int = config.WORKER_QUEUE, synth=tts.synth_wav):
        if len(secret) < config.WORKER_SECRET_MIN:
            raise ValueError(f"the shared secret must have at least {config.WORKER_SECRET_MIN} characters")
        self.secret = secret
        self.synth = synth
        self.slots = threading.BoundedSemaphore(queue)     # synthesising + waiting


class WorkerHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "AiTutorVoice"
    sys_version = ""
    timeout = 30

    def log_message(self, fmt, *args):
        pass

    def _send(self, code: int, body: bytes, ctype: str = "application/json", extra: dict | None = None) -> None:
        self.close_connection = True
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _error(self, code: int, message: str) -> None:
        self._send(code, json.dumps({"error": message}).encode())

    def _authorized(self) -> bool:
        given = (self.headers.get("Authorization") or "").encode("utf-8", "replace")
        return hmac.compare_digest(given, f"Bearer {self.server.app.secret}".encode())  # type: ignore[attr-defined]

    def do_GET(self):
        if not self._authorized():
            return self._error(401, "unauthorized")
        if self.path == "/health":
            return self._send(200, b'{"ok": true}')
        return self._error(404, "not found")

    def do_POST(self):
        worker: Worker = self.server.app  # type: ignore[attr-defined]
        if not self._authorized():
            return self._error(401, "unauthorized")
        if self.path != "/synth":
            return self._error(404, "not found")
        try:
            n = int(self.headers.get("Content-Length") or "")
        except ValueError:
            return self._error(411, "Content-Length required")
        if not 0 < n <= MAX_BODY:
            return self._error(413, "bad body size")
        try:
            obj = json.loads(self.rfile.read(n))
            text, name = obj["text"].strip(), obj["voice"]
            steps, speed = int(obj["steps"]), float(obj["speed"])
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
            return self._error(400, 'expected {"text": ..., "voice": ..., "steps": ..., "speed": ...}')
        if not text or len(text) > MAX_TEXT or not 1 <= steps <= 32 or not 0.7 <= speed <= 1.3:
            return self._error(400, "empty or too long text, or steps / speed out of range")
        # the voice asked for or nothing: synth_wav() would replace a voice that is not installed by another one
        voice = next((v for v in tts.CATALOG if v.id == f"supertonic:{name}" and v.installed), None)
        if voice is None:
            return self._error(400, "unknown voice, or not installed here")
        if not worker.slots.acquire(blocking=False):
            return self._error(503, "busy")
        try:
            info: dict = {}
            t0 = time.monotonic()
            with telemetry.span("ai_tutor.tts", engine="supertonic", location="worker") as sp:
                try:
                    wav, seconds = worker.synth(text, voice.id, info, self._client_gone, steps=steps, speed=speed)
                except stt.VoiceError as e:
                    if str(e) == "cancelled":      # the app gave up while this waited in the queue
                        sp.fail("cancelled")
                        self.close_connection = True
                        return
                    sp.fail("VoiceError")
                    log(f"worker synth failed: {e}")
                    return self._error(500, "synthesis failed")
                queue_s = info.get("queue_wait_s", 0.0)
                sp.set(queue_wait_s=queue_s, audio_s=seconds)
            log(f"worker synth chars={len(text)} audio_s={seconds:.1f} queue_ms={queue_s * 1000:.0f} "
                f"total_ms={(time.monotonic() - t0) * 1000:.0f}")
            self._send(200, wav, "audio/wav", {"X-Queue-Ms": str(round(queue_s * 1000))})
        except OSError:
            self.close_connection = True           # the app stopped waiting
        finally:
            worker.slots.release()

    def _client_gone(self) -> bool:
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
            return bool(readable) and self.connection.recv(1, socket.MSG_PEEK) == b""
        except OSError:
            return True


def make_worker_server(worker: Worker, host: str, port: int) -> ReusableServer:
    return ReusableServer((host, port), WorkerHandler, worker)


def main() -> int:
    try:
        config.ensure_valid()
    except config.ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    secret = config.worker_secret()
    if not secret:
        print(f"error: set AI_TUTOR_WORKER_SECRET or AI_TUTOR_WORKER_SECRET_FILE (at least {config.WORKER_SECRET_MIN} "
              "characters). Make one with: python -c 'import secrets; print(secrets.token_urlsafe(32))'", file=sys.stderr)
        return 2
    voice = tts.resolve("supertonic:F1") if tts.available_voices() else None
    if voice is None or voice.engine != "supertonic":
        print(f"error: Supertonic is not installed (requirements-optional.txt and "
              f"`download_models.py --with supertonic-3` into {tts.SUPERTONIC_DIR})", file=sys.stderr)
        return 2
    try:
        srv = make_worker_server(Worker(secret), config.WORKER_HOST, config.WORKER_PORT)
    except OSError as e:
        print(f"cannot bind {config.WORKER_HOST}:{config.WORKER_PORT}: {e}", file=sys.stderr)
        return 1
    if not config.WORKER_HOST.startswith("127.") and config.WORKER_HOST != "localhost":
        print(f"warn listening on {config.WORKER_HOST}: this is plain HTTP, only use an address on an encrypted private "
              "network (see docs/security.md)", file=sys.stderr)
    tts.synth_wav("Hello there, I'm ready when you are.", voice.id)
    print(f"voice worker listening on http://{config.WORKER_HOST}:{config.WORKER_PORT} (shared secret required)",
          flush=True)
    # systemd stops with SIGTERM: leave serve_forever() so that buffered telemetry is flushed on the way out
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
