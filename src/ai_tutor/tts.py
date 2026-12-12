"""Selectable local TTS voices for the voice-call app (Kokoro + Piper, all offline).

Voice ids look like `engine:voice`:
    kokoro:af_heart              Kokoro-82M v1.0 (fp32 ONNX via kokoro-onnx), the default
    piper:en_US-lessac-medium    Piper voice, the fallback

Selection: env `AI_TUTOR_TTS` (legacy `AL_VOICE_CALL_TTS`), e.g. `kokoro:bf_emma`, sets the default; the
call page can override per turn from the voices that are actually installed (`available_voices()`).
The fallback (used when the default is not installed) is `AI_TUTOR_FALLBACK_VOICE` (a Piper voice name such as
`en_GB-alba-medium`, or a full id; the older `AI_TUTOR_FALLBACK_TTS` still works), default `piper:en_US-lessac-medium`
(research-only licence, see THIRD_PARTY_NOTICES.md).

Models live in `<models dir>/{kokoro,piper}` (not in git). Nothing here uses the network.
Synthesis is serialised through stt._tts_run_lock (CPU bound, one at a time).
"""
from __future__ import annotations

import importlib.util
import io
import sys
import threading
import time
import wave
from dataclasses import dataclass

from . import config
from . import stt

MODELS_DIR = config.MODELS_DIR
KOKORO_DIR = MODELS_DIR / "kokoro"
KOKORO_MODEL = config.KOKORO_MODEL  # fp32: int8 is SLOWER on a typical 4-core CPU
KOKORO_VOICES = "voices-v1.0.bin"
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
    engine: str          # "kokoro" | "piper"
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
        return (MODELS_DIR / "piper" / f"{self.name}.onnx").is_file()


def _k(name: str, label: str, lang: str = "en-us") -> Voice:
    return Voice(f"kokoro:{name}", "kokoro", name, label, lang, FIRST_CHUNK_CHARS, 22)


def _p(name: str, label: str) -> Voice:
    return Voice(f"piper:{name}", "piper", name, label, "en-us", 0, 14)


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
            from piper import PiperVoice  # type: ignore

            t0 = time.time()
            v = _piper[name] = PiperVoice.load(MODELS_DIR / "piper" / f"{name}.onnx")
            print(f"[voice] piper {name} loaded in {time.time() - t0:.1f}s", file=sys.stderr, flush=True)
        return v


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


def synth_wav(text: str, voice_id: str | None = None) -> tuple[bytes, float]:
    """Speak `text` -> (16-bit mono WAV bytes, seconds). Raises stt.VoiceError."""
    text = (text or "").strip()
    if not text:
        raise stt.VoiceError("nothing to say")
    voice = resolve(voice_id)
    with stt._tts_run_lock:  # one synthesis at a time (CPU bound)
        try:
            if voice.engine == "kokoro":
                import numpy as np  # type: ignore

                audio, rate = _get_kokoro().create(text, voice=voice.name, speed=SPEED, lang=voice.lang)
                pcm = (np.clip(audio, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
                return _wav_bytes(pcm, int(rate), _tail_silence(text))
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
            raise stt.VoiceError(f"speech synthesis failed: {e}") from e


def available() -> tuple[bool, str]:
    """(ok, reason) for the call app: at least the resolved default voice must be usable."""
    try:
        v = default_voice()
    except stt.VoiceError as e:
        return False, str(e)
    try:
        if v.engine == "kokoro":
            import kokoro_onnx  # noqa: F401
        else:
            import piper  # noqa: F401
    except Exception as e:  # noqa: BLE001
        return False, f"{v.engine} library not importable ({e})"
    return True, v.id
