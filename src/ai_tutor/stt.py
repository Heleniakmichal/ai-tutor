"""Local (offline) speech-to-text: faster-whisper (CTranslate2, int8, CPU), English only.

Audio conversion uses the static ffmpeg binary shipped by the `imageio-ffmpeg` wheel (a system
`ffmpeg` on PATH is the fallback). Nothing here talks to the network: models are resolved from the
models directory only (HF_HUB_OFFLINE is forced).

Heavy imports (faster_whisper, numpy) are lazy, so importing this module is cheap.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import config
from . import telemetry

# CTranslate2/OpenMP spin-waits after inference. Combined with a new Python thread per request (each gets its
# own OpenMP team) that starved the CPU more with every message. Passive waiting + one long-lived
# inference thread fixes both.
os.environ.setdefault("OMP_WAIT_POLICY", "PASSIVE")

MODELS_DIR = config.MODELS_DIR
STT_MODEL = config.STT_MODEL
STT_THREADS = config.STT_THREADS
STT_BEAM = config.STT_BEAM
MAX_INPUT_SECONDS = 300  # standalone default; the server lowers it to its own 60 s utterance limit
FFMPEG_TIMEOUT = 90

_whisper = None
_whisper_lock = threading.Lock()


class FifoLock:
    """A lock that serves waiters in arrival order. threading.Lock does not: a thread that releases and re-acquires at
    once (one reply, sentence after sentence) can starve everybody else who is waiting."""

    def __init__(self):
        self._guard = threading.Lock()
        self._waiters: deque[threading.Event] = deque()
        self._held = False

    def __enter__(self):
        with self._guard:
            if not self._held:
                self._held = True
                return self
            turn = threading.Event()
            self._waiters.append(turn)
        turn.wait()                       # __exit__ hands the lock over: it stays held
        return self

    def __exit__(self, *exc):
        with self._guard:
            if self._waiters:
                self._waiters.popleft().set()
            else:
                self._held = False


_tts_run_lock = FifoLock()  # one TTS synthesis at a time (CPU bound); used by ai_tutor.tts
# All Whisper loading + inference happens on this ONE thread (see note above).
_stt_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tutor-stt")


class VoiceError(RuntimeError):
    """Voice pipeline failure with a message safe to show to the user."""


# --------------------------------------------------------------------------- ffmpeg

def ffmpeg_exe() -> str:
    try:
        import imageio_ffmpeg  # type: ignore

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            return exe
    except Exception:  # noqa: BLE001 - fall through to PATH
        pass
    found = shutil.which("ffmpeg")
    if found:
        return found
    raise VoiceError("ffmpeg is not available (the venv is missing imageio-ffmpeg and there is no ffmpeg on PATH)")


def _run_ffmpeg(args: list[str]) -> None:
    cmd = [ffmpeg_exe(), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *args]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=FFMPEG_TIMEOUT)
    except subprocess.TimeoutExpired as e:
        raise VoiceError("audio conversion timed out") from e
    if r.returncode != 0:
        raise VoiceError(f"audio conversion failed: {(r.stderr or '').strip()[-300:]}")


def to_wav16k(src: Path, dst: Path) -> None:
    """Any audio (WebM/Opus, MP4/AAC, OGG, MP3, WAV ...) -> 16 kHz mono 16-bit PCM WAV."""
    _run_ffmpeg(["-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-f", "wav", str(dst)])


# --------------------------------------------------------------------------- model location

def whisper_dir() -> str | None:
    """Local directory of the faster-whisper model (no network).

    Two layouts are understood: `<models>/whisper/<name>/model.bin` (what scripts/download_models.py
    writes) and the Hugging Face cache layout `<models>/whisper/models--Systran--faster-whisper-<name>/
    snapshots/<rev>/model.bin` (what faster-whisper's own downloader writes)."""
    base = MODELS_DIR / "whisper"
    flat = base / STT_MODEL
    if (flat / "model.bin").is_file():
        return str(flat)
    snaps = base / f"models--Systran--faster-whisper-{STT_MODEL}" / "snapshots"
    if snaps.is_dir():
        for d in sorted(snaps.iterdir()):
            if (d / "model.bin").is_file():
                return str(d)
    return None


def _get_whisper():
    global _whisper
    with _whisper_lock:
        if _whisper is None:
            os.environ.setdefault("HF_HUB_OFFLINE", "1")
            path = whisper_dir()
            if not path:
                raise VoiceError(f"speech model {STT_MODEL} is not installed (run scripts/setup.sh)")
            try:
                from faster_whisper import WhisperModel  # type: ignore
            except ImportError as e:
                raise VoiceError("faster-whisper is not installed for this interpreter (use the project venv)") from e

            t0 = time.time()
            _whisper = WhisperModel(path, device="cpu", compute_type="int8", cpu_threads=STT_THREADS)
            print(f"[voice] whisper {STT_MODEL} loaded in {time.time() - t0:.1f}s", file=sys.stderr, flush=True)
        return _whisper


def _read_wav_float32(path: Path):
    import numpy as np  # type: ignore

    with wave.open(str(path), "rb") as wf:
        if wf.getframerate() != 16000 or wf.getnchannels() != 1 or wf.getsampwidth() != 2:
            raise VoiceError("unexpected wav format after conversion")
        frames = wf.readframes(wf.getnframes())
    return np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0


def transcribe(src: Path) -> dict:
    """Transcribe an audio file (English). Returns text, audio seconds, timings.

    Raises VoiceError with a user-safe message on failure."""
    with telemetry.span("ai_tutor.stt", engine="faster-whisper", model=STT_MODEL) as sp:
        out = _transcribe(src)
        sp.set(audio_s=out["seconds"], queue_wait_s=out.get("queue_s"))
        return out


def _transcribe(src: Path) -> dict:
    with tempfile.TemporaryDirectory(prefix="ai-tutor-stt-") as td:
        wav = Path(td) / "in.wav"
        t0 = time.time()
        to_wav16k(src, wav)
        t_conv = time.time() - t0
        audio = _read_wav_float32(wav)
        seconds = len(audio) / 16000.0
        if seconds > MAX_INPUT_SECONDS:
            raise VoiceError(f"voice message is too long ({seconds:.0f}s, limit {MAX_INPUT_SECONDS}s)")
        if seconds < 0.3:
            return {"text": "", "seconds": seconds, "convert_s": t_conv, "stt_s": 0.0}
        t1 = time.time()

        queued: list[float] = []

        def infer() -> tuple[str, dict]:
            queued.append(time.time() - t1)          # time spent waiting for the one inference thread
            model = _get_whisper()
            segments, _info = model.transcribe(
                audio,
                language="en",
                beam_size=STT_BEAM,
                vad_filter=True,
                condition_on_previous_text=False,
                temperature=0.0,
            )
            segs = list(segments)
            # extra signals (additive): the voice call uses them to drop Whisper's hallucinations on near-silence
            # ("Thank you.", "you", "Bye.")
            extra = {
                "no_speech_prob": max((float(getattr(s, "no_speech_prob", 0.0) or 0.0) for s in segs), default=None),
                "avg_logprob": (sum(float(getattr(s, "avg_logprob", 0.0) or 0.0) for s in segs) / len(segs)) if segs else None,
            }
            return " ".join(s.text.strip() for s in segs).strip(), extra

        try:
            text, extra = _stt_executor.submit(infer).result()
        except VoiceError:
            raise
        except Exception as e:  # noqa: BLE001
            raise VoiceError(f"speech recognition failed: {e}") from e
        rms = float((audio.astype("float64") ** 2).mean() ** 0.5) if len(audio) else 0.0
        return {"text": text, "seconds": seconds, "convert_s": t_conv, "stt_s": time.time() - t1,
                "rms": rms, "queue_s": queued[0], **extra}


def stt_available() -> tuple[bool, str]:
    """(ok, reason). Cheap check: imports + model files, no model loading."""
    try:
        import faster_whisper  # noqa: F401
        import numpy  # noqa: F401
    except Exception as e:  # noqa: BLE001
        return False, f"voice libraries not importable ({e}); start with the project venv (.venv/bin/python)"
    try:
        ffmpeg_exe()
    except VoiceError as e:
        return False, str(e)
    if not whisper_dir():
        return False, f"whisper model {STT_MODEL} not found under {MODELS_DIR / 'whisper'} (run scripts/setup.sh)"
    return True, "ok"
