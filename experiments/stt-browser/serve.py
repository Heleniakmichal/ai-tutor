#!/usr/bin/env python3
"""Static server + result collector for the browser STT benchmark. Standard library only.

Binds 127.0.0.1 only; publish it to the tailnet with `tailscale serve`. Serves a fixed list of files, never
a path taken from the request.

    python3 experiments/stt-browser/serve.py [--port 8799]
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"

STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/worker.js": ("worker.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
MAX_JSON = 512 * 1024
MAX_WAV = 1_000_000          # 30 s of 16 kHz mono 16-bit = 960 044 bytes
MAX_CLIPS = 6
MAX_RUNS = 200               # stop filling the disk
RUN_ID = r"\d{8}-\d{6}(?:-\d{1,3})?"
CLIP_RE = re.compile(rf"/api/run/({RUN_ID})/clip/([1-{MAX_CLIPS}])")
RESULTS_RE = re.compile(rf"/api/run/({RUN_ID})/results")


def new_run() -> str:
    RESULTS.mkdir(mode=0o700, exist_ok=True)
    if sum(1 for _ in RESULTS.iterdir()) >= MAX_RUNS:
        raise OverflowError("too many result folders, delete some")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for n in range(1, 1000):
        name = stamp if n == 1 else f"{stamp}-{n}"
        try:
            (RESULTS / name).mkdir(mode=0o700)
            return name
        except FileExistsError:
            continue
    raise OverflowError("too many runs in one second")


def write(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".part")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def valid_wav(data: bytes) -> bool:
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            return (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2) and w.getnframes() > 0
    except (wave.Error, EOFError):
        return False


class Handler(BaseHTTPRequestHandler):
    server_version = "stt-bench"
    sys_version = ""
    timeout = 30

    def end_headers(self) -> None:
        # cross-origin isolation -> SharedArrayBuffer -> multi-threaded WASM
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        super().end_headers()

    def reply(self, status: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def fail(self, status: int, why: str) -> None:
        self.close_connection = True
        self.reply(status, json.dumps({"error": why}).encode())

    def host_ok(self) -> bool:
        """Refuse foreign Host names (DNS rebinding). `tailscale serve` forwards the *.ts.net name."""
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].lower()
        return host in ("127.0.0.1", "localhost") or host.endswith(".ts.net")

    def do_GET(self) -> None:  # noqa: N802
        if not self.host_ok():
            return self.fail(421, "unexpected Host")
        entry = STATIC.get(self.path.split("?", 1)[0])
        if not entry:
            return self.fail(404, "not found")
        self.reply(200, (HERE / entry[0]).read_bytes(), entry[1])

    do_HEAD = do_GET

    def do_POST(self) -> None:  # noqa: N802
        if not self.host_ok():
            return self.fail(421, "unexpected Host")
        # A custom header cannot be sent cross-origin without a preflight, which we never approve.
        if self.headers.get("X-Bench") != "1":
            return self.fail(403, "missing X-Bench header")
        clip = CLIP_RE.fullmatch(self.path)
        results = RESULTS_RE.fullmatch(self.path)
        if not (clip or results or self.path == "/api/run"):
            return self.fail(404, "not found")
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self.fail(411, "Content-Length required")
        if length < 0 or length > (MAX_WAV if clip else MAX_JSON):
            return self.fail(413, "too large")
        body = self.rfile.read(length)
        if len(body) != length:
            return self.fail(400, "short body")
        try:
            if self.path == "/api/run":
                return self.reply(200, json.dumps({"run": new_run()}).encode())
            match = clip or results
            folder = RESULTS / match.group(1)
            if not folder.is_dir():
                return self.fail(404, "unknown run")
            if clip:
                if not valid_wav(body):
                    return self.fail(400, "expected a 16 kHz mono 16-bit WAV")
                write(folder / f"clip{clip.group(2)}.wav", body)
            else:
                try:
                    data = json.loads(body)
                    if not isinstance(data, dict):
                        raise ValueError
                except (ValueError, RecursionError):
                    return self.fail(400, "expected a JSON object")
                write(folder / "results.json", json.dumps(data, indent=1).encode())
        except OverflowError as e:
            return self.fail(507, str(e))
        except OSError as e:
            print(f"write failed: {e}", file=sys.stderr)
            return self.fail(500, "could not save")
        self.reply(200, b'{"ok": true}')


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8799)
    args = ap.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"http://127.0.0.1:{args.port}/  (results in {RESULTS})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
