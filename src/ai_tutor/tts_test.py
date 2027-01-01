"""A spike (AT-011): can the phone synthesise Supertonic 3 itself fast enough? The page /tts-test times it.

A call that speaks on the device (device_voice.py) reads the same files under the same URLs, so that a device downloads
them once; `wanted()` and `tag_of()` are shared for that. The server synthesises nothing: it hands the signed-in browser the pinned files that
`scripts/download_models.py` put under <models> (the Supertonic 3 model, the CPU build of ONNX Runtime Web that speech
recognition uses, and the set "tts-test": the WebGPU build of the same version) and writes the measured numbers to the
log. As in device_stt, the manifest is the allowlist: a request never names a file path.

URL layout: /tts-test/<tag>/lib/<file> and /tts-test/<tag>/model/<file>.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

from . import config, speech_text

RUNTIME_SET = "tts-test"
MODEL_SET = "supertonic-3"
CPU_RUNTIME = ("ort.wasm.min.mjs", "ort-wasm-simd-threaded.mjs", "ort-wasm-simd-threaded.wasm")   # set stt-browser
GPU_RUNTIME = ("ort.webgpu.min.mjs", "ort-wasm-simd-threaded.asyncify.mjs", "ort-wasm-simd-threaded.asyncify.wasm")
MODEL_FILES = ("onnx/duration_predictor.onnx", "onnx/text_encoder.onnx", "onnx/vector_estimator.onnx",
               "onnx/vocoder.onnx", "onnx/tts.json", "onnx/unicode_indexer.json", "voice_styles/F1.json", "LICENSE")
MANIFEST = config.HOME_DIR / "scripts" / "models.manifest.json"
DOWNLOAD_COMMAND = "scripts/download_models.py --only supertonic-3 --only stt-browser --only tts-test"

VOICE, LANG, STEPS, RUNS = "F1", "en", 8, 3
SENTENCES = (                                   # 42, 81 and 158 characters
    "What did you do last weekend with friends?",
    "That sounds like a lovely day. Which part of the city did you like most, and why?",
    "Well done, you used the past tense correctly. Next time, try saying that you have already visited the museum, "
    "because the experience still matters to you now.",
)

# -- the report: only listed words and clamped numbers reach the log
MAX_REPORT_BODY = 1024
_WORDS = {
    "ev": ("download", "deleted", "start", "load", "run", "memory", "done", "error"),
    "backend": ("wasm", "webgpu"),
    "stage": ("download", "load", "synth"),
    "code": ("download", "signin", "storage", "no_webgpu", "no_adapter", "runtime", "model_load", "synth", "memory",
             "timeout", "worker_crash", "page_died", "stopped"),
    "os": ("android", "ios", "windows", "linux", "mac", "other"),
    "browser": ("brave", "chrome", "edge", "firefox", "safari", "other"),
}
_INTS = {"chars": 1000, "run": 100, "threads": 64, "download_ms": 10 ** 7, "load_ms": 10 ** 7, "synth_ms": 10 ** 7,
         "used_mb": 10 ** 5, "major": 1000, "cores": 256, "mem_gb": 1024, "hidden": 1}
_ORDER = ("ev", "backend", "stage", "code", "chars", "run", "download_ms", "load_ms", "synth_ms", "audio_s", "threads",
          "used_mb", "hidden", "os", "browser", "major", "cores", "mem_gb")


class Unavailable(Exception):
    """The files are missing or not the pinned ones. Message = one human-readable line."""


class Assets:
    def __init__(self, files: dict[str, tuple[Path, int]], tag: str):
        self.files = files          # URL name -> (file, size)
        self.tag = tag
        self.prefix = f"/tts-test/{tag}/"

    def lookup(self, path: str) -> tuple[str, Path, int] | None:
        if not path.startswith(self.prefix):
            return None
        rel = path[len(self.prefix):]
        if rel not in self.files:
            return None
        return (rel, *self.files[rel])

    def info(self, speed: float) -> dict:
        """GET /api/tts-test. `files` are the big ones the page downloads into Cache Storage."""
        cached = [{"url": self.prefix + rel, "size": size} for rel, (_, size) in self.files.items()
                  if not rel.endswith((".mjs", "LICENSE"))]
        return {
            "tag": self.tag,
            "base": self.prefix,
            "files": cached,
            "total_bytes": sum(f["size"] for f in cached),
            "runtime": {name: dict(zip(("module", "mjs", "wasm"), ("lib/" + f for f in files)))
                        for name, files in (("wasm", CPU_RUNTIME), ("webgpu", GPU_RUNTIME))},
            "voice": VOICE, "lang": LANG, "steps": STEPS, "runs": RUNS, "speed": speed,
            # what the server's voice would be given for the same sentence
            "sentences": [{"chars": len(s), "text": speech_text.prepare_for_speech(s)} for s in SENTENCES],
        }


def wanted() -> dict[str, str]:
    """URL name -> name in the manifest, of every file of the speed test page."""
    return {**{"lib/" + f: "stt-browser/lib/" + f for f in CPU_RUNTIME},
            **{"lib/" + f: f"{RUNTIME_SET}/lib/{f}" for f in GPU_RUNTIME},
            **{"model/" + f: "supertonic3/" + f for f in MODEL_FILES}}


def tag_of(entries: dict) -> str:
    """The <tag> of the URLs and of the browser's cache. From the manifest alone: the same whether or not a server has the
    WebGPU files. A change here makes every device download the model again."""
    digest = hashlib.sha256()
    for dest in wanted().values():
        digest.update(f"{dest}={entries[dest]['sha256']};".encode())
    return digest.hexdigest()[:12]


def read_manifest(manifest: Path | None = None) -> dict:
    """dest -> entry of scripts/models.manifest.json."""
    try:
        return {f["dest"]: f for f in json.loads((manifest or MANIFEST).read_text(encoding="utf-8"))["files"]}
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise Unavailable(f"cannot read the model manifest ({type(e).__name__})") from None


def check_file(models_dir: Path, entry: dict, hashed: bool) -> Path:
    dest = entry["dest"]
    path = models_dir / dest
    try:
        if path.stat().st_size != entry["size"]:
            raise Unavailable(f"{dest} has the wrong size (run {DOWNLOAD_COMMAND})")
        if hashed and hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
            raise Unavailable(f"{dest} is not the pinned file (run {DOWNLOAD_COMMAND})")
    except OSError:
        raise Unavailable(f"{dest} is missing (run {DOWNLOAD_COMMAND})") from None
    return path


def load(models_dir: Path | None = None, manifest: Path | None = None) -> Assets:
    """Check the downloaded files against the manifest: the code that runs in the browser (lib/) is hashed, the model
    files were hashed by the downloader and only their size is checked here."""
    models_dir = models_dir or config.MODELS_DIR
    entries = read_manifest(manifest)
    files: dict[str, tuple[Path, int]] = {}
    for rel, dest in wanted().items():
        entry = entries.get(dest)
        if not entry:
            raise Unavailable(f"the model manifest does not list {dest}")
        files[rel] = (check_file(models_dir, entry, rel.startswith("lib/")), entry["size"])
    return Assets(files, tag_of(entries))


def report_line(body: bytes) -> str:
    """The log line for one POST /api/tts-test-result. Raises ValueError when it is not a report."""
    try:
        d = json.loads(body)
        if not isinstance(d, dict) or d.get("ev") not in _WORDS["ev"]:
            raise ValueError
        out = {k: (d[k] if d[k] in allowed else "?") for k, allowed in _WORDS.items() if d.get(k) is not None}
        for k, top in _INTS.items():
            if d.get(k) is not None:
                out[k] = max(0, min(top, int(d[k])))
        if d.get("audio_s") is not None:
            seconds = float(d["audio_s"])
            if not math.isfinite(seconds):
                raise ValueError
            out["audio_s"] = f"{max(0.0, min(600.0, seconds)):.2f}"
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise ValueError("not a speed test report") from None
    return "tts test " + " ".join(f"{k}={out[k]}" for k in _ORDER if k in out)
