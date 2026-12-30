"""OpenTelemetry spans and metrics around STT, the agent call and TTS. Optional and OFF by default.

    AI_TUTOR_TELEMETRY=jsonl      one JSON object per line into AI_TUTOR_TELEMETRY_FILE (default <state>/telemetry.jsonl)
    AI_TUTOR_TELEMETRY=console    the same lines on stderr

Needs `opentelemetry-sdk` (requirements-optional.txt). When it is off, nothing from OpenTelemetry is imported.
Only names and numbers are recorded: never what was said, never audio, never an exception message (it could quote text).
"""
from __future__ import annotations

import contextlib
import os
import sys
import threading
import time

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
            target.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(target, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            out, close = os.fdopen(fd, "a", encoding="utf-8"), True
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
