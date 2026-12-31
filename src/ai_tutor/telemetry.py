"""What the server measures. Two things, both names and numbers only:
  * OpenTelemetry spans and metrics around STT, the agent call and TTS: optional and OFF by default (below);
  * one usage record per model API request (the end of this file, docs/adr/0008): always on, no extra package. It goes
    to Postgres when there is a database, else into the same private JSONL file.

The spans and metrics:

    AI_TUTOR_TELEMETRY=jsonl      one JSON object per line into AI_TUTOR_TELEMETRY_FILE (default <state>/telemetry.jsonl)
    AI_TUTOR_TELEMETRY=console    the same lines on stderr

Needs `opentelemetry-sdk` (requirements-optional.txt). When it is off, nothing from OpenTelemetry is imported.
Only names and numbers are recorded: never what was said, never audio, never an exception message (it could quote text).
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import queue
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import config

# attributes that are also metric dimensions (few distinct values), and numbers that get their own histogram
_DIMENSIONS = ("engine", "fallback", "model", "error", "location")
_HISTOGRAMS = ("queue_wait_s", "audio_s")

_lock = threading.Lock()
_otel = None          # None = not configured yet, False = off, else _Otel


class _NullSpan:
    def set(self, **attrs) -> None:
        pass

    def fail(self, kind: str) -> None:
        pass

    def end(self) -> None:
        pass


_NULL = _NullSpan()


class _Otel:
    def __init__(self, out, close: bool):
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import ConsoleMetricExporter, PeriodicExportingMetricReader
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter

        def line(item) -> str:
            return item.to_json(indent=None) + "\n"

        resource = Resource.create({"service.name": "ai-tutor"})
        self.out, self.close = out, close
        # private providers (not the global ones): nothing else in the process is affected
        self.traces = TracerProvider(resource=resource)
        self.traces.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter(out=out, formatter=line)))
        reader = PeriodicExportingMetricReader(ConsoleMetricExporter(out=out, formatter=line),
                                               export_interval_millis=60_000)
        self.metrics = MeterProvider(metric_readers=[reader], resource=resource)
        self.tracer = self.traces.get_tracer("ai_tutor")
        self.meter = self.metrics.get_meter("ai_tutor")
        self._instruments: dict[str, object] = {}
        self._ilock = threading.Lock()

    def instrument(self, name: str, kind: str):
        with self._ilock:
            if name not in self._instruments:
                make = self.meter.create_counter if kind == "counter" else self.meter.create_histogram
                self._instruments[name] = make(name, unit="1" if kind == "counter" else "s")
            return self._instruments[name]


class _Span:
    def __init__(self, otel: _Otel, name: str, attrs: dict):
        self.otel, self.name, self.attrs = otel, name, {}
        self.t0 = time.monotonic()
        self.span = otel.tracer.start_span(name, record_exception=False, set_status_on_exception=False)
        self.set(**attrs)

    def set(self, **attrs) -> None:
        for key, value in attrs.items():
            if value is None:
                continue
            self.attrs[key] = value
            self.span.set_attribute("ai_tutor." + key, value)

    def fail(self, kind: str) -> None:
        from opentelemetry.trace import Status, StatusCode

        self.set(error=kind)
        self.span.set_status(Status(StatusCode.ERROR))

    def end(self) -> None:
        duration = self.attrs.get("duration_s", time.monotonic() - self.t0)
        self.set(duration_s=round(duration, 4))
        self.span.end()
        dims = {k: self.attrs[k] for k in _DIMENSIONS if k in self.attrs}
        self.otel.instrument(f"{self.name}.duration", "histogram").record(duration, dims)
        for key in _HISTOGRAMS:
            if key in self.attrs:
                self.otel.instrument(f"{self.name}.{key[:-2]}", "histogram").record(self.attrs[key], dims)
        if self.attrs.get("fallback"):
            self.otel.instrument(f"{self.name}.fallbacks", "counter").add(1, dims)


def _open_private(target: Path) -> int:
    """The JSONL file, for appending; readable by its owner only."""
    target.parent.mkdir(parents=True, exist_ok=True)
    return os.open(target, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)


def configure(mode: str | None = None, path=None) -> bool:
    """(Re)configure; returns True when telemetry is on. Without arguments: the settings from the environment."""
    global _otel
    with _lock:
        _close()
        _otel = None
        return _configure(mode, path)


def _configure(mode: str | None = None, path=None) -> bool:
    """Caller holds _lock. _otel is assigned once, at the end: other threads must never see a half-made state."""
    global _otel
    mode = config.TELEMETRY if mode is None else mode
    if mode not in ("console", "jsonl"):
        if mode not in ("off", "", "0", "none"):
            print(f"warn AI_TUTOR_TELEMETRY={mode!r} is not one of off, console, jsonl: telemetry is off",
                  file=sys.stderr, flush=True)
        _otel = False
        return False
    out, close, otel = sys.stderr, False, False
    try:
        if mode == "jsonl":
            target = path or config.TELEMETRY_FILE
            out, close = os.fdopen(_open_private(target), "a", encoding="utf-8"), True
        otel = _Otel(out, close)
    except ImportError:
        if close:
            out.close()
        print("warn telemetry is off: opentelemetry-sdk is not installed (see requirements-optional.txt)",
              file=sys.stderr, flush=True)
    except OSError as e:
        print(f"warn telemetry is off: cannot write the telemetry file ({e.strerror})", file=sys.stderr, flush=True)
    _otel = otel
    return bool(otel)


def _close() -> None:
    if _otel:
        _otel.traces.shutdown()
        _otel.metrics.shutdown()
        if _otel.close:
            _otel.out.close()


def shutdown() -> None:
    """Flush and close (the SDK also flushes by itself when the process exits)."""
    global _otel
    with _lock:
        _close()
        _otel = None


def start(name: str, **attrs):
    """A span that the caller ends with .end(); does nothing when telemetry is off."""
    if _otel is None:
        with _lock:                  # first use: only one thread may set it up
            if _otel is None:
                _configure()
    otel = _otel
    return _Span(otel, name, attrs) if otel else _NULL


@contextlib.contextmanager
def span(name: str, **attrs):
    """`with span("ai_tutor.tts", engine=...) as sp: ... sp.set(audio_s=...)`. Spans opened inside become children."""
    sp = start(name, **attrs)
    if sp is _NULL:
        yield sp
        return
    from opentelemetry import trace

    try:
        with trace.use_span(sp.span, end_on_exit=False, record_exception=False, set_status_on_exception=False):
            yield sp
    except BaseException as e:
        sp.fail(type(e).__name__)
        raise
    finally:
        sp.end()


# --------------------------------------------------------------------------- usage of the model API (docs/adr/0008)

# The fields of one record, one record per API request. Where the OpenTelemetry GenAI semantic conventions have a name
# (github.com/open-telemetry/semantic-conventions-genai, status "Development", read 2026-12-31) it is used as it is;
# what they do not define is ai_tutor.*. The database column is the same name with "_" for ".".
USAGE_FIELDS = (
    "id",                                           # random; makes a repeated write harmless
    "started_at",                                   # ISO 8601, UTC
    "gen_ai.request.model",
    "gen_ai.request.reasoning.level",               # the effort
    "ai_tutor.mode",                                # tutor mode, or "news"
    "gen_ai.conversation.id",                       # None without one
    "gen_ai.usage.input_tokens",                    # ALL prompt tokens: the two cache numbers are parts of it
    "gen_ai.usage.cache_read.input_tokens",
    "gen_ai.usage.cache_write.input_tokens",
    "gen_ai.usage.output_tokens",
    "ai_tutor.web_searches",
    "ai_tutor.usage.estimated",                     # True: the API did not report final counts (see api_agent)
    "ai_tutor.cost_usd",
    "ai_tutor.time_to_first_text",                  # seconds; None when no text came
    "gen_ai.client.inference.duration",             # seconds
    "ai_tutor.outcome",                             # ok | error | aborted
    "error.type",                                   # a short class name, only with outcome "error"
)
USAGE_EVENT = "gen_ai.client.inference"             # "name" of a usage line in the JSONL file
USAGE_QUEUE = 1000                                  # records waiting to be written; beyond it they are dropped
CLOSE_WAIT_S = 3.0


def usage_file(state_dir: Path) -> Path:
    """AI_TUTOR_TELEMETRY_FILE when it is set, else telemetry.jsonl in the given state folder."""
    default = config.STATE_DIR / "telemetry.jsonl"
    return state_dir / default.name if config.TELEMETRY_FILE == default else config.TELEMETRY_FILE


def _stderr(msg: str) -> None:
    print(f"[ai-tutor] {msg}", file=sys.stderr, flush=True)


class UsageLog:
    """record() only queues: a background thread writes, so a reply never waits and a failure never reaches it."""

    def __init__(self, path: Path, database=None):
        """`database`: a db.Database of its own (or a stand-in with migrate / add_usage / close), or None."""
        self.path, self.db = path, database
        self._queue: queue.Queue = queue.Queue(USAGE_QUEUE)
        self._lock = threading.Lock()
        self._thread = None
        self._writing = None                        # the record the thread has in hand
        self._migrated = self._failing = self._closed = False

    def record(self, rec: dict) -> None:
        with self._lock:
            if not self._closed:
                if self._thread is None:
                    self._thread = threading.Thread(target=self._run, name="tutor-usage-writer", daemon=True)
                    self._thread.start()
                try:
                    self._queue.put_nowait(rec)
                except queue.Full:
                    _stderr("usage record dropped: too many are waiting to be written")
                return
        self._append(rec)                           # a reply that ended while the server was stopping

    def _run(self) -> None:
        while True:
            rec = self._queue.get()
            try:
                if rec is None:
                    return
                self._writing = rec
                self._store(rec)
            except Exception as e:  # noqa: BLE001 - the thread must survive anything
                _stderr(f"usage record dropped ({type(e).__name__})")
            finally:
                self._writing = None
                self._queue.task_done()

    def _store(self, rec: dict) -> None:
        if self.db is not None:
            try:
                if not self._migrated:
                    self.db.migrate()
                    self._migrated = True
                self.db.add_usage(rec)
                self._failing = False
                return
            except Exception as e:  # noqa: BLE001 - a DbError has .kind, which is safe to log
                if not self._failing:
                    _stderr(f"usage: database write failed ({getattr(e, 'kind', type(e).__name__)}), "
                            f"records go to {self.path.name}")
                self._failing = True
        self._append(rec)

    def _append(self, rec: dict) -> None:
        try:
            line = (json.dumps({"name": USAGE_EVENT, "attributes": rec}) + "\n").encode()
            fd = _open_private(self.path)
            try:
                os.write(fd, line)                  # one write: lines of different writers do not mix
            finally:
                os.close(fd)
        except (OSError, TypeError, ValueError) as e:
            _stderr(f"usage record dropped ({type(e).__name__})")

    def flush(self, timeout: float = 5.0) -> bool:
        """Wait until everything queued is written (tests, shutdown)."""
        deadline = time.monotonic() + timeout
        while self._queue.unfinished_tasks:
            if time.monotonic() > deadline:
                return False
            time.sleep(0.005)
        return True

    def close(self) -> None:
        """At shutdown. What the database does not take in time goes to the file."""
        with self._lock:
            self._closed = True
            thread = self._thread
        if thread is not None:
            self.flush(CLOSE_WAIT_S)
            left = [self._writing] if self._writing else []
            while True:
                try:
                    rec = self._queue.get_nowait()
                except queue.Empty:
                    break
                self._queue.task_done()
                if rec is not None:
                    left.append(rec)
            for rec in left:
                self._append(rec)                   # possibly also in the database: the report counts an id once
            self._queue.put(None)
            thread.join(timeout=1.0)
            if thread.is_alive():
                return                              # stuck in the database: closing would wait for it
        if self.db is not None:
            self.db.close()


def read_usage(path: Path, since: str) -> list[dict]:
    """The usage records of the JSONL file from `since` (ISO, UTC) on. Other and broken lines are skipped."""
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if USAGE_EVENT not in line:
                    continue
                try:
                    d = json.loads(line)
                    if d["name"] == USAGE_EVENT and str(d["attributes"]["started_at"]) >= since:
                        out.append({k: d["attributes"][k] for k in USAGE_FIELDS})
                except (ValueError, KeyError, TypeError):
                    continue
    except FileNotFoundError:
        pass
    return out


def percentile(values: list, share: float):
    """Nearest rank: always one of the measured values. None without any."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(share * len(ordered)) - 1)]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


_REPORT_COLUMNS = ("day (UTC)", "model", "replies", "not ok", "input", "cache read", "cache write", "output",
                   "searches", "cost $", "$/reply", "cache hit", "p50 s", "p95 s")


def usage_report(records: list[dict]) -> str:
    """A table per day and model."""
    groups: dict = {}
    for r in {r["id"]: r for r in records}.values():
        groups.setdefault((r["started_at"][:10], r["gen_ai.request.model"]), []).append(r)
    if not groups:
        return "no usage records in this period"

    def total(rows: list, key: str):
        return sum(r[key] or 0 for r in rows)

    table = [_REPORT_COLUMNS]
    for (day, model), rows in sorted(groups.items()):
        fresh = total(rows, "gen_ai.usage.input_tokens")
        read = total(rows, "gen_ai.usage.cache_read.input_tokens")
        cost = total(rows, "ai_tutor.cost_usd")
        waits = [r["ai_tutor.time_to_first_text"] for r in rows if r["ai_tutor.time_to_first_text"] is not None]
        p50, p95 = (percentile(waits, q) for q in (0.5, 0.95))
        table.append((day, model, len(rows), sum(r["ai_tutor.outcome"] != "ok" for r in rows), fresh, read,
                      total(rows, "gen_ai.usage.cache_write.input_tokens"), total(rows, "gen_ai.usage.output_tokens"),
                      total(rows, "ai_tutor.web_searches"), f"{cost:.4f}", f"{cost / len(rows):.5f}",
                      f"{read / fresh:.0%}" if fresh else "-",
                      "-" if p50 is None else f"{p50:.2f}", "-" if p95 is None else f"{p95:.2f}"))
    widths = [max(len(str(row[i])) for row in table) for i in range(len(_REPORT_COLUMNS))]
    lines = ["  ".join(str(v).ljust(w) if i < 2 else str(v).rjust(w) for i, (v, w) in enumerate(zip(row, widths)))
             for row in table]
    everything = [r for rows in groups.values() for r in rows]
    estimated = sum(bool(r["ai_tutor.usage.estimated"]) for r in everything)
    lines.append(f"total: {len(everything)} API requests, ${total(everything, 'ai_tutor.cost_usd'):.4f}; "
                 f"{estimated} with estimated token counts")
    lines.append("input = all prompt tokens, cached ones included; cache hit = cache read / input; "
                 "p50, p95 = time to first text")
    return "\n".join(lines)
