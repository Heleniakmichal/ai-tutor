"""Selectable TTS voices for the voice-call app (Kokoro, Piper, Supertonic: local; Supertonic also on a worker).

Voice ids look like `engine:voice`:
    kokoro:af_heart              Kokoro-82M v1.0 (fp32 ONNX via kokoro-onnx), the default
    piper:en_US-lessac-medium    Piper voice, the fallback
    supertonic:F1                Supertonic 3 voice (optional: requirements-optional.txt + model set supertonic-3)

Selection: env `AI_TUTOR_TTS` (legacy `AL_VOICE_CALL_TTS`), e.g. `kokoro:bf_emma`, sets the default; the
call page can override per turn from the voices that are actually installed (`available_voices()`).
The fallback (used when the default is not installed) is `AI_TUTOR_FALLBACK_VOICE` (a Piper voice name such as
`en_GB-alba-medium`, or a full id; the older `AI_TUTOR_FALLBACK_TTS` still works), default `piper:en_US-lessac-medium`
(research-only licence, see THIRD_PARTY_NOTICES.md).

A second machine (AI_TUTOR_WORKER_URL, ai_tutor.tts_worker) adds capacity for the Supertonic voices: speak() gives a
sentence to whichever of the two is free (remote_tts.Machines). The listener cannot tell them apart.

Models live in `<models dir>/{kokoro,piper,supertonic3}` (not in git). Only with a worker does anything go over the
network (the reply text, to your own machine).
Synthesis is serialised through stt._tts_run_lock (CPU bound, one at a time, first come first served).
"""
from __future__ import annotations

import contextvars
import importlib.util
import io
import json
import os
import sys
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from . import config
from . import remote_tts
from . import stt
from . import telemetry

MODELS_DIR = config.MODELS_DIR
KOKORO_DIR = MODELS_DIR / "kokoro"
KOKORO_MODEL = config.KOKORO_MODEL  # fp32: int8 is SLOWER on a typical 4-core CPU
KOKORO_VOICES = "voices-v1.0.bin"
SUPERTONIC_DIR = MODELS_DIR / "supertonic3"
SUPERTONIC_STEPS = config.SUPERTONIC_STEPS
SUPERTONIC_FILES = ("onnx/duration_predictor.onnx", "onnx/text_encoder.onnx", "onnx/vector_estimator.onnx",
                    "onnx/vocoder.onnx", "onnx/tts.json", "onnx/unicode_indexer.json")
WORKER_URL = config.WORKER_URL
DEFAULT_ID = config.TTS_DEFAULT
FALLBACK_ID = config.FALLBACK_VOICE
# learners understand a touch slower speech better; 1.0 = model default (AI_TUTOR_SPEED)
SPEED = config.TTS_SPEED
THREADS = config.STT_THREADS
# Kokoro fp32 on a 4-core CPU synthesises ~0.37 s per second of audio (~0.025 s per character), so a first
# chunk of <= ~48 characters is audible in ~1.2 s (measured: 42 chars 0.82 s, 70 chars 1.55 s).
FIRST_CHUNK_CHARS = config.FIRST_CHUNK_CHARS


@dataclass(frozen=True)
class Voice:
    id: str
    engine: str          # "kokoro" | "piper" | "supertonic"
    name: str            # engine-internal voice name
    label: str           # shown in the dropdown
    lang: str            # espeak-style language for kokoro
    first_chunk_chars: int  # cap for the first spoken chunk (keeps time-to-first-audio < ~1.5 s)
    min_chunk_chars: int    # tiny sentences are merged (Kokoro is weak on <10-20 tokens)

    @property
    def installed(self) -> bool:
        if self.engine == "kokoro":
            return (importlib.util.find_spec("kokoro_onnx") is not None
                    and (KOKORO_DIR / KOKORO_MODEL).is_file() and (KOKORO_DIR / KOKORO_VOICES).is_file())
        if self.engine == "supertonic":
            return (importlib.util.find_spec("supertonic") is not None
                    and all((SUPERTONIC_DIR / f).is_file() for f in (*SUPERTONIC_FILES, f"voice_styles/{self.name}.json")))
        return (MODELS_DIR / "piper" / f"{self.name}.onnx").is_file()


def _k(name: str, label: str, lang: str = "en-us") -> Voice:
    return Voice(f"kokoro:{name}", "kokoro", name, label, lang, FIRST_CHUNK_CHARS, 22)


def _p(name: str, label: str) -> Voice:
    return Voice(f"piper:{name}", "piper", name, label, "en-us", 0, 14)


def _s(name: str, label: str) -> Voice:
    return Voice(f"supertonic:{name}", "supertonic", name, label, "en", FIRST_CHUNK_CHARS, 22)


# Grades are the model author's own data-quality grades (hexgrad/Kokoro-82M VOICES.md), not MOS.
CATALOG: list[Voice] = [
    _k("af_heart", "Heart - US woman, warm (Kokoro, best rated)"),
    _k("af_bella", "Bella - US woman, expressive (Kokoro)"),
    _k("af_nicole", "Nicole - US woman, soft (Kokoro)"),
    _k("bf_emma", "Emma - British woman (Kokoro)", "en-gb"),
    _k("am_michael", "Michael - US man (Kokoro)"),
    _k("am_fenrir", "Fenrir - US man (Kokoro)"),
    _k("bm_george", "George - British man (Kokoro)", "en-gb"),
    _p("en_US-lessac-medium", "Lessac - US (Piper, fast, robotic)"),
    _p("en_US-lessac-high", "Lessac high (Piper)"),
    _p("en_GB-cori-high", "Cori - British woman (Piper high)"),
    _p("en_GB-alba-medium", "Alba - Scottish woman (Piper)"),
    _s("F1", "Woman 1 (Supertonic)"),
    _s("F3", "Woman 3 (Supertonic)"),
    _s("M1", "Man 1 (Supertonic)"),
    _s("M3", "Man 3 (Supertonic)"),
]
_BY_ID = {v.id: v for v in CATALOG}


def available_voices() -> list[Voice]:
    return [v for v in CATALOG if v.installed]


def resolve(voice_id: str | None = None) -> Voice:
    """Voice for an id; unknown / not installed -> default; default not installed -> the fallback voice;
    fallback not installed either -> the first installed voice of the catalog."""
    for cand in (voice_id, DEFAULT_ID, FALLBACK_ID):
        v = _BY_ID.get((cand or "").strip())
        if v and v.installed:
            return v
    installed = available_voices()
    if installed:
        return installed[0]
    raise stt.VoiceError(f"no TTS voice is installed under {MODELS_DIR} (run scripts/setup.sh)")


def default_voice() -> Voice:
    return resolve(None)


# --------------------------------------------------------------------------- engines

_kokoro = None
_kokoro_lock = threading.Lock()
_piper: dict[str, object] = {}
_piper_lock = threading.Lock()
_supertonic = None
_supertonic_styles: dict[str, object] = {}
_supertonic_lock = threading.Lock()
_remote: remote_tts.RemoteTTS | None = None
_remote_lock = threading.Lock()
_machines = remote_tts.Machines()


def _threads() -> int:
    """AI_TUTOR_THREADS, but never more than the CPUs this process may use. ONNX Runtime left to itself counts the
    host's cores, oversubscribes a small container and logs thread affinity errors."""
    return max(1, min(THREADS, len(os.sched_getaffinity(0))))


def _get_kokoro():
    global _kokoro
    with _kokoro_lock:
        if _kokoro is None:
            try:
                import onnxruntime as rt  # type: ignore
                from kokoro_onnx import Kokoro  # type: ignore
            except ImportError as e:
                raise stt.VoiceError("kokoro-onnx is not installed in this interpreter") from e
            t0 = time.time()
            so = rt.SessionOptions()
            so.intra_op_num_threads = THREADS
            sess = rt.InferenceSession(str(KOKORO_DIR / KOKORO_MODEL), sess_options=so,
                                       providers=["CPUExecutionProvider"])
            _kokoro = Kokoro.from_session(sess, str(KOKORO_DIR / KOKORO_VOICES))
            print(f"[voice] kokoro {KOKORO_MODEL} loaded in {time.time() - t0:.1f}s", file=sys.stderr, flush=True)
        return _kokoro


def _get_piper(name: str):
    with _piper_lock:
        v = _piper.get(name)
        if v is None:
            import onnxruntime as rt  # type: ignore
            from piper import PiperVoice  # type: ignore
            from piper.config import PiperConfig  # type: ignore

            t0 = time.time()
            path = MODELS_DIR / "piper" / f"{name}.onnx"
            so = rt.SessionOptions()     # PiperVoice.load() has no way to pass these
            so.intra_op_num_threads = _threads()
            so.inter_op_num_threads = 1
            cfg = PiperConfig.from_dict(json.loads(Path(f"{path}.json").read_text(encoding="utf-8")))
            session = rt.InferenceSession(str(path), sess_options=so, providers=["CPUExecutionProvider"])
            v = _piper[name] = PiperVoice(config=cfg, session=session)
            print(f"[voice] piper {name} loaded in {time.time() - t0:.1f}s", file=sys.stderr, flush=True)
        return v


def _get_supertonic(name: str):
    """(engine, voice style) - loaded once."""
    global _supertonic
    with _supertonic_lock:
        if _supertonic is None:
            try:
                from supertonic import TTS  # type: ignore
            except ImportError as e:
                raise stt.VoiceError("supertonic is not installed in this interpreter") from e
            t0 = time.time()
            _supertonic = TTS(model="supertonic-3", model_dir=SUPERTONIC_DIR, auto_download=False,
                              intra_op_num_threads=_threads(), inter_op_num_threads=1)
            print(f"[voice] supertonic 3 loaded in {time.time() - t0:.1f}s ({_threads()} threads)",
                  file=sys.stderr, flush=True)
        style = _supertonic_styles.get(name)
        if style is None:
            style = _supertonic_styles[name] = _supertonic.get_voice_style(name)
        return _supertonic, style


def _wav_bytes(pcm16: bytes, rate: int, tail_s: float) -> tuple[bytes, float]:
    tail = b"\x00\x00" * int(rate * tail_s)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm16 + tail)
    return buf.getvalue(), (len(pcm16) + len(tail)) / 2 / rate


def _tail_silence(text: str) -> float:
    """Natural gap after a spoken chunk (the browser plays chunks back to back)."""
    t = text.rstrip()
    if t.endswith(("?", "!", ".")):
        return 0.22
    return 0.08  # clause-level split


def synth_wav(text: str, voice_id: str | None = None, info: dict | None = None, cancelled=None,
              steps: int | None = None, speed: float | None = None) -> tuple[bytes, float]:
    """Speak `text` locally -> (16-bit mono WAV bytes, seconds). Raises stt.VoiceError.
    `info` receives engine and queue_wait_s. `cancelled()` is asked after the queue wait: True = do not synthesise.
    `steps` (Supertonic only) and `speed` default to this machine's settings; the worker gets the app's."""
    text = (text or "").strip()
    if not text:
        raise stt.VoiceError("nothing to say")
    voice = resolve(voice_id)
    speed = SPEED if speed is None else speed
    info = {} if info is None else info
    info["engine"] = voice.engine
    queued = time.monotonic()
    with stt._tts_run_lock:  # one synthesis at a time (CPU bound)
        info["queue_wait_s"] = time.monotonic() - queued
        if cancelled and cancelled():
            raise stt.VoiceError("cancelled")
        try:
            if voice.engine == "kokoro":
                import numpy as np  # type: ignore

                audio, rate = _get_kokoro().create(text, voice=voice.name, speed=speed, lang=voice.lang)
                pcm = (np.clip(audio, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
                return _wav_bytes(pcm, int(rate), _tail_silence(text))
            if voice.engine == "supertonic":
                import numpy as np  # type: ignore

                engine, style = _get_supertonic(voice.name)
                audio, seconds = engine.synthesize(text, voice_style=style, total_steps=steps or SUPERTONIC_STEPS,
                                                   speed=speed, lang=voice.lang)
                rate = int(engine.sample_rate)
                audio = audio[0, : int(rate * float(seconds[0]))]      # drop the padding after the speech
                pcm = (np.clip(audio, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
                return _wav_bytes(pcm, rate, _tail_silence(text))
            piper = _get_piper(voice.name)
            buf = io.BytesIO()
            with wave.open(buf, "wb") as wf:
                piper.synthesize_wav(text, wf)  # type: ignore[attr-defined]
            buf.seek(0)
            with wave.open(buf, "rb") as wf:
                rate, frames = wf.getframerate(), wf.readframes(wf.getnframes())
            return _wav_bytes(frames, rate, _tail_silence(text))
        except stt.VoiceError:
            raise
        except Exception as e:  # noqa: BLE001
            # (supertonic quotes the characters it cannot read: keep reply text out of the log)
            why = type(e).__name__ if voice.engine == "supertonic" else e
            raise stt.VoiceError(f"speech synthesis failed: {why}") from e


def remote() -> remote_tts.RemoteTTS:
    """The worker client (one per process: it holds the circuit breaker)."""
    global _remote
    with _remote_lock:
        if _remote is None:
            secret = config.worker_secret()
            if not WORKER_URL or not secret:
                raise stt.VoiceError("the voice worker needs AI_TUTOR_WORKER_URL and a secret of at least "
                                     f"{config.WORKER_SECRET_MIN} characters (AI_TUTOR_WORKER_SECRET or _SECRET_FILE)")
            try:
                _remote = remote_tts.RemoteTTS(WORKER_URL, secret, config.WORKER_TIMEOUT, config.WORKER_COOLDOWN)
            except ValueError as e:
                raise stt.VoiceError(f"AI_TUTOR_WORKER_URL: {e}") from e
        return _remote


def lanes(voice: Voice) -> int:
    """How many sentences are worth synthesising at the same time: one per machine that can speak this voice."""
    return 2 if WORKER_URL and voice.engine == "supertonic" else 1


def run_in_order(calls: list, parallel: int):
    """Run zero-argument calls, at most `parallel` at once, started in list order; yield their futures in list order
    (so playback order does not depend on which machine finishes first). Closing the generator drops the calls that
    have not started."""
    pool = ThreadPoolExecutor(max_workers=max(1, parallel), thread_name_prefix="tutor-speak")
    try:
        # each call keeps the caller's context, so its telemetry span stays a child of the turn's
        yield from [pool.submit(contextvars.copy_context().run, call) for call in calls]
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _speak_shared(text: str, voice: Voice, info: dict) -> tuple[bytes, float]:
    """A Supertonic sentence on the worker or here, whichever is free first. Whatever goes wrong with the worker, it is
    spoken here; info["fallback"] says why (for the log and telemetry only)."""
    asked = time.monotonic()
    chars = max(1, len(text))
    try:
        client = remote()
    except stt.VoiceError:
        client, info["fallback"] = None, "config"
    machine = _machines.take(client.usable if client else lambda: False, urgent=bool(info.get("first")))
    if machine == "remote":
        started, pace = time.monotonic(), None
        try:
            wav, seconds, queue_s = client.synth(text, voice.name, SUPERTONIC_STEPS, SPEED)
            pace = (time.monotonic() - started - queue_s) / chars
            info.update(engine="supertonic", location="remote", queue_wait_s=started - asked + queue_s)
            return wav, seconds
        except remote_tts.RemoteUnavailable as e:
            info["fallback"] = e.reason
        finally:
            _machines.give("remote", pace)
        _machines.take(lambda: False, urgent=True)      # it has waited for the worker already
    elif client and not client.usable():
        info["fallback"] = "down"
    started, pace = time.monotonic(), None
    try:
        wav, seconds = synth_wav(text, voice.id, info)
        pace = (time.monotonic() - started - info.get("queue_wait_s", 0.0)) / chars
    finally:
        _machines.give("local", pace)
    info.update(location="local", queue_wait_s=started - asked + info.get("queue_wait_s", 0.0))
    return wav, seconds


def speak(text: str, voice_id: str | None = None, info: dict | None = None) -> tuple[bytes, float]:
    """One sentence of a reply -> (WAV bytes, seconds). `info` receives engine, queue_wait_s, location ("local" or
    "remote") and, when the worker could not be used, fallback = why. Set info["first"] for the first sentence of a
    reply: with a worker it is synthesised before other replies' later sentences."""
    info = {} if info is None else info
    voice = resolve(voice_id)
    with telemetry.span("ai_tutor.tts") as sp:
        if WORKER_URL and voice.engine == "supertonic":
            wav, seconds = _speak_shared(text, voice, info)
        else:
            wav, seconds = synth_wav(text, voice.id, info)
            info["location"] = "local"
        sp.set(engine=info.get("engine"), location=info.get("location"), queue_wait_s=info.get("queue_wait_s"),
               audio_s=seconds, fallback=bool(info.get("fallback")), fallback_reason=info.get("fallback"))
        return wav, seconds


def available() -> tuple[bool, str]:
    """(ok, reason) for the call app: at least the resolved default voice must be usable."""
    try:
        v = default_voice()
    except stt.VoiceError as e:
        return False, str(e)
    try:
        if v.engine == "kokoro":
            import kokoro_onnx  # noqa: F401
        elif v.engine == "supertonic":
            import supertonic  # noqa: F401
        else:
            import piper  # noqa: F401
    except Exception as e:  # noqa: BLE001
        return False, f"{v.engine} library not importable ({e})"
    return True, v.id
