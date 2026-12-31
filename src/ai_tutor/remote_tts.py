"""The second machine: client of the voice worker (ai_tutor.tts_worker) with a circuit breaker, and the sharing of
sentences between it and this machine (Machines).

A worker that is unreachable, slow or failing is left alone for `cooldown` seconds; after that ONE request tries it
again while everybody else keeps using the local voice. So a dead worker costs one sentence's timeout per cooldown,
not one per sentence.
"""
from __future__ import annotations

import http.client
import io
import json
import sys
import threading
import time
import wave
from collections import deque
from urllib.parse import urlsplit

MAX_WAV_BYTES = 8 * 1024 * 1024
CONNECT_TIMEOUT = 3.0


class RemoteUnavailable(Exception):
    """reason: unreachable | timeout | error | auth | busy | rejected | down (breaker open)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _log(msg: str) -> None:
    print(f"[voice] {msg}", file=sys.stderr, flush=True)


class RemoteTTS:
    def __init__(self, url: str, secret: str, timeout: float, cooldown: float, clock=time.monotonic):
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("the worker URL must look like http://host:port or https://host")
        self._cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        self.host, self.port, self.path = parts.hostname, parts.port, parts.path.rstrip("/")
        self.secret, self.timeout, self.cooldown, self.clock = secret, timeout, cooldown, clock
        self._lock = threading.Lock()
        self._down_until: float | None = None   # None = healthy
        self._probing = False

    def _request(self, method: str, path: str, body: bytes | None = None):
        """(status, headers, body); the whole exchange has to finish within `timeout` seconds."""
        deadline = time.monotonic() + self.timeout
        conn = self._cls(self.host, self.port, timeout=min(CONNECT_TIMEOUT, self.timeout))
        try:
            try:
                conn.connect()
            except OSError as e:
                raise RemoteUnavailable("unreachable") from e
            conn.sock.settimeout(max(0.1, deadline - time.monotonic()))
            headers = {"Authorization": f"Bearer {self.secret}"}
            if body is not None:
                headers["Content-Type"] = "application/json"
            conn.request(method, self.path + path, body=body, headers=headers)
            sock = conn.sock                       # getresponse() may drop conn.sock ("Connection: close")
            res = conn.getresponse()
            data = bytearray()
            while not res.isclosed():               # closed = all read; its socket must not be touched any more
                left = deadline - time.monotonic()
                if left <= 0:
                    raise RemoteUnavailable("timeout")
                sock.settimeout(left)
                chunk = res.read1(65536)
                if not chunk:
                    break
                data += chunk
                if len(data) > MAX_WAV_BYTES:
                    raise RemoteUnavailable("error")
            if res.length:                          # the connection ended before Content-Length bytes arrived
                raise RemoteUnavailable("error")
            return res.status, res.headers, bytes(data)
        except TimeoutError as e:
            raise RemoteUnavailable("timeout") from e
        except (OSError, http.client.HTTPException, ValueError) as e:
            raise RemoteUnavailable("error") from e
        finally:
            conn.close()

    def usable(self) -> bool:
        """False while the breaker keeps requests away from the worker."""
        with self._lock:
            return self._down_until is None or (self.clock() >= self._down_until and not self._probing)

    def health(self) -> bool:
        try:
            return self._request("GET", "/health")[0] == 200
        except RemoteUnavailable:
            return False

    def synth(self, text: str, voice: str, steps: int, speed: float) -> tuple[bytes, float, float]:
        """(WAV bytes, seconds, queue wait on the worker in seconds). Raises RemoteUnavailable."""
        with self._lock:
            probe = False
            if self._down_until is not None:
                if self.clock() < self._down_until or self._probing:
                    raise RemoteUnavailable("down")
                probe = self._probing = True
        try:
            body = json.dumps({"text": text, "voice": voice, "steps": steps, "speed": speed}).encode()
            status, headers, data = self._request("POST", "/synth", body)
            if status == 503:
                raise RemoteUnavailable("busy")
            if status in (400, 413):
                raise RemoteUnavailable("rejected")
            if status != 200:
                raise RemoteUnavailable("auth" if status == 401 else "error")
            try:
                with wave.open(io.BytesIO(data), "rb") as wf:
                    seconds = wf.getnframes() / wf.getframerate()
                queue_s = max(0.0, float(headers.get("X-Queue-Ms") or 0) / 1000)
            except (wave.Error, EOFError, ValueError, ZeroDivisionError) as e:
                raise RemoteUnavailable("error") from e
        except RemoteUnavailable as e:
            if e.reason not in ("busy", "rejected"):        # those two answers come from a worker that is alive
                with self._lock:
                    was_up, self._down_until = self._down_until is None, self.clock() + self.cooldown
                if was_up:
                    _log(f"remote voice worker unavailable ({e.reason}): speaking here only, next try in {self.cooldown:.0f}s")
            raise
        else:
            with self._lock:
                was_down, self._down_until = self._down_until is not None, None
            if was_down:
                _log("remote voice worker is back")
            return data, seconds, queue_s
        finally:
            if probe:
                with self._lock:
                    self._probing = False


class Machines:
    """This machine ("local") and the worker ("remote"), each speaking one sentence at a time. A waiting sentence is
    taken by whichever machine is free first; when both are, by the one that has been quicker. So the two capacities
    add up, and no sentence waits while a machine that can speak it is idle.

    Urgent sentences (a listener is waiting in silence: the first of a reply) go before the others, which still have
    earlier audio to play. Within each kind: first come, first served."""

    def __init__(self):
        self._cond = threading.Condition()
        self._waiting: deque[tuple[bool, object]] = deque()
        self._busy: set[str] = set()
        self._pace: dict[str, float] = {}       # seconds per character, moving average; none yet = try it

    def take(self, worker_usable, urgent: bool = False) -> str:
        """Wait for a machine -> "remote" or "local". worker_usable() False = only "local" will do."""
        ticket = (urgent, object())
        with self._cond:
            at = next((n for n, (u, _) in enumerate(self._waiting) if urgent and not u), len(self._waiting))
            self._waiting.insert(at, ticket)
            try:
                while True:
                    if self._waiting[0] is ticket:
                        free = [m for m in ("remote", "local")
                                if m not in self._busy and (m == "local" or worker_usable())]
                        if free:
                            machine = min(free, key=lambda m: self._pace.get(m, 0.0))
                            self._busy.add(machine)
                            return machine
                    self._cond.wait()
            finally:
                self._waiting.remove(ticket)
                self._cond.notify_all()

    def give(self, machine: str, pace: float | None = None) -> None:
        """The machine is free again. `pace`: seconds per character of the sentence it just spoke, None if it failed."""
        with self._cond:
            self._busy.discard(machine)
            if pace is not None:
                old = self._pace.get(machine)
                self._pace[machine] = pace if old is None else 0.7 * old + 0.3 * pace
            self._cond.notify_all()
