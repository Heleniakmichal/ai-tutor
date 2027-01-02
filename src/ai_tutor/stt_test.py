"""AT-017: which speech recognition suits the owner's phone? The page /stt-test records fixed sentences on the phone and
runs the same recordings through the call's Moonshine base (device_stt.py) and the Moonshine Voice streaming models.
Not part of the call.

The server hands the signed-in browser the pinned files of the set "stt-test" (the Moonshine Voice WebAssembly library
and the streaming models) that `scripts/download_models.py` put under <models>/stt-test/, and writes the measured numbers
to the log, and for the owner what was recognised in these fixed sentences. The recordings stay on the phone unless the
owner presses the button for a reference: then POST /api/stt-test-reference takes one recording at a time, the call's
server recognition transcribes it, and the audio is not kept (server.py). As in device_stt, the manifest is the allowlist:
a request never names a file path.

URL layout: /stt-test/<tag>/lib/<file> and /stt-test/<tag>/<model>/<file>.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path

from . import config

SET = "stt-test"
MANIFEST = config.HOME_DIR / "scripts" / "models.manifest.json"
DOWNLOAD_COMMAND = "scripts/download_models.py --only stt-test"

# the scripts of transcriber.js and what it imports; the rest of the package (speech synthesis, dialogs) is not served
LIB = ("transcriber.js", "asset-downloader.js", "enums.js", "errors.js", "module.js", "stream.js", "events.js",
       "types.js", "moonshine.mjs", "moonshine.wasm")
MODEL_FILES = ("adapter.ort", "cross_kv.ort", "decoder_kv.ort", "encoder.ort", "frontend.ort", "streaming_config.json",
               "tokenizer.bin")
# id -> (shown name, the library's model architecture number)
STREAMING = {"tiny": ("Tiny Streaming", 2), "small": ("Small Streaming", 4), "medium": ("Medium Streaming", 5)}

STATIC_ROUTES = {
    "/stt-test": "stt-test.html",
    "/stt-test.js": "stt-test.js",
    "/stt-test.css": "stt-test.css",
    "/stt-test-score.js": "stt-test-score.js",
    "/stt-test-worker.js": "stt-test-worker.js",
    "/stt-test-heap.js": "stt-test-heap.js",
    "/stt-test-base-worker.js": "stt-test-base-worker.js",
    "/stt-test-voice-worker.js": "stt-test-voice-worker.js",
}
# the app's own recognition and voice workers behind a memory counter: they compile WebAssembly, no more than that
WRAPPER_ROUTES = ("/stt-test-base-worker.js", "/stt-test-voice-worker.js")
WORKER_ROUTE = "/stt-test-worker.js"
# The library's glue code (Emscripten's embind) builds its call wrappers with `new Function`, so its two workers, and
# nothing else of the app, also need 'unsafe-eval'. Neither worker handles anything but this page's own messages.
WORKER_CSP = ("default-src 'none'; script-src 'self' 'wasm-unsafe-eval' 'unsafe-eval'; connect-src 'self'; "
              "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
EVAL_SCRIPTS = ("lib/moonshine.mjs",)

# Read aloud by the owner: everyday speech and interview vocabulary, short answers, long sentences, hesitations ("...").
SENTENCES = (
    "Yes, I think so.",
    "No, not really.",
    "Could you repeat the last question, please?",
    "I had a very busy week, but the weekend was relaxing.",
    "I usually drink two cups of coffee before I start working.",
    "Sounds good, let's do it.",
    "I have been working as a web developer for more than ten years.",
    "I would like to move into a role as an AI architect.",
    "As an AI architect, I decide which model to use and how to measure its quality.",
    "We turned the online shop into a PWA, so it also works on a weak connection.",
    "Our Core Web Vitals improved after we moved the storefront to Next.js.",
    "I have worked with Magento for several years, mostly on the checkout and the product catalogue.",
    "We use OpenTelemetry to trace every request from the browser to the database.",
    "Latency matters more than throughput when a person is waiting for an answer.",
    "Observability is more than logging: you need metrics and traces as well.",
    "Before we change a prompt, we run an evaluation on a fixed set of examples.",
    "Well... let me think. I would say the biggest challenge was... probably the deadline.",
    "So, um, what I did was... I measured the latency first, and then, you know, I removed the slowest step.",
    "If the evaluation score drops, we don't release the new version, even if the whole team is in a hurry.",
    "It depends on the project, but I normally start with the simplest solution that works, and I only add more parts "
    "when the numbers show that we really need them.",
)

# what the recordings of a set were made with, as the person says on the page (the browser is not asked for device names)
MICS = ("bluetooth", "wired", "phone", "split")       # split: the phone records, the headphones stay connected

# -- POST /api/stt-test-reference: one recording -> the server's own recognition of it
MAX_TAKE_BYTES = 2 * 1024 * 1024        # a take is at most 59 s of opus/aac, about half of this
REFERENCES_PER_MINUTE = 80              # four sets of the 20 sentences

# -- the report: listed words, clamped numbers, and the text recognised in one of the fixed sentences
MAX_REPORT_BODY = 2048
MAX_TEXT = 300
REPORTS_PER_MINUTE = 240
_WORDS = {
    "ev": ("download", "deleted", "record", "start", "load", "take", "memory", "done", "error"),
    "model": ("base", "tiny", "small", "medium", "server"),
    "mic": MICS,
    "stage": ("download", "voice", "load", "run", "send"),
    "code": ("download", "signin", "storage", "runtime", "model_load", "recognise", "decode", "synth", "memory",
             "timeout", "worker_crash", "page_died", "stopped", "server", "busy"),
    "os": ("android", "ios", "windows", "linux", "mac", "other"),
    "browser": ("brave", "chrome", "edge", "firefox", "safari", "other"),
}
_INTS = {"voice": 1, "n": len(SENTENCES), "errors": 1000, "words": 1000, "segments": 100, "wait_ms": 10 ** 7,
         "settled_ms": 10 ** 7, "proc_ms": 10 ** 7, "behind_ms": 10 ** 7, "load_ms": 10 ** 7, "download_ms": 10 ** 7,
         "heap_mb": 10 ** 5, "voice_heap_mb": 10 ** 5, "threads": 64, "hidden": 1, "major": 1000, "cores": 256, "mem_gb": 1024,
         # the microphone track as the browser reports it (MediaStreamTrack.getSettings)
         "rate": 10 ** 6, "echo": 1, "noise": 1, "gain": 1}
_ORDER = ("ev", "model", "voice", "mic", "n", "stage", "code", "errors", "words", "wait_ms", "settled_ms", "proc_ms",
          "audio_s", "behind_ms", "segments", "load_ms", "download_ms", "heap_mb", "voice_heap_mb", "threads", "hidden",
          "rate", "echo", "noise", "gain", "mime", "os", "browser", "major", "cores", "mem_gb")
# the recorder's type, e.g. audio/webm;codecs=opus
_MIME = re.compile(r"(audio|video)/[a-z0-9.+-]{1,20}(; ?codecs=\"?[A-Za-z0-9.,-]{1,30}\"?)?")


class Unavailable(Exception):
    """The files are missing or not the pinned ones. Message = one human-readable line."""


class OtherAccount(Exception):
    """The report was measured under another sign-in than the one that sends it: nothing of it is logged."""


class Assets:
    def __init__(self, files: dict[str, tuple[Path, int]], tag: str):
        self.files = files          # URL name -> (file, size)
        self.tag = tag
        self.prefix = f"/stt-test/{tag}/"

    def lookup(self, path: str) -> tuple[str, Path, int] | None:
        if not path.startswith(self.prefix):
            return None
        rel = path[len(self.prefix):]
        if rel not in self.files:
            return None
        return (rel, *self.files[rel])

    def info(self) -> dict:
        """GET /api/stt-test. `files` are the big ones the page downloads into Cache Storage."""
        cached = [{"url": self.prefix + rel, "size": size} for rel, (_, size) in self.files.items()
                  if not rel.endswith((".js", ".mjs"))]
        return {
            "tag": self.tag,
            "base": self.prefix,
            "files": cached,
            "model_files": list(MODEL_FILES),
            "models": [{"id": m, "name": name, "arch": arch,
                        "bytes": sum(self.files[f"{m}/{f}"][1] for f in MODEL_FILES)}
                       for m, (name, arch) in STREAMING.items()],
            "lib_bytes": sum(size for rel, (_, size) in self.files.items() if rel.startswith("lib/")),
            "sentences": list(SENTENCES),
        }


def wanted() -> dict[str, str]:
    """URL name -> name in the manifest, of every file of the page."""
    names = ["lib/" + f for f in LIB] + [f"{m}/{f}" for m in STREAMING for f in MODEL_FILES]
    return {name: f"{SET}/{name}" for name in names}


def load(models_dir: Path | None = None, manifest: Path | None = None) -> Assets:
    """Check the downloaded files against the manifest: the code that runs in the browser (lib/) is hashed, the model
    files were hashed by the downloader and only their size is checked here."""
    models_dir = models_dir or config.MODELS_DIR
    try:
        entries = {f["dest"]: f for f in json.loads((manifest or MANIFEST).read_text(encoding="utf-8"))["files"]}
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise Unavailable(f"cannot read the model manifest ({type(e).__name__})") from None
    files: dict[str, tuple[Path, int]] = {}
    digest = hashlib.sha256()
    for rel, dest in wanted().items():
        entry = entries.get(dest)
        if not entry:
            raise Unavailable(f"the model manifest does not list {dest}")
        path = models_dir / dest
        try:
            if path.stat().st_size != entry["size"]:
                raise Unavailable(f"{dest} has the wrong size (run {DOWNLOAD_COMMAND})")
            if rel.startswith("lib/") and hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
                raise Unavailable(f"{dest} is not the pinned file (run {DOWNLOAD_COMMAND})")
        except OSError:
            raise Unavailable(f"{dest} is missing (run {DOWNLOAD_COMMAND})") from None
        files[rel] = (path, entry["size"])
        digest.update(f"{dest}={entry['sha256']};".encode())
    return Assets(files, digest.hexdigest()[:12])


def _clean_text(value) -> str:
    """Recognised text for a log line: plain characters only, no quotes or control characters, capped."""
    if not isinstance(value, str):
        raise ValueError
    text = re.sub(r"\s+", " ", value[:MAX_TEXT * 2]).strip()
    return re.sub(r"[^A-Za-z0-9 .,'?!:;%$&+/-]", "?", text)[:MAX_TEXT]


def report_line(body: bytes, account: str, owner: bool) -> str:
    """The log line for one POST /api/stt-test-result of the signed-in user `account`. The owner's line carries the
    recognised text; another user's carries numbers only, marked user=other (no name). Raises ValueError when it is not
    a report, OtherAccount when the page measured it for somebody else (signed in anew in another tab)."""
    try:
        d = json.loads(body)
        if not isinstance(d, dict) or d.get("ev") not in _WORDS["ev"]:
            raise ValueError
        if d.get("account") != account:
            raise OtherAccount("this page belongs to another sign-in")
        out = {k: (d[k] if d[k] in allowed else "?") for k, allowed in _WORDS.items() if d.get(k) is not None}
        for k, top in _INTS.items():
            if d.get(k) is not None:
                out[k] = max(0, min(top, int(d[k])))
        if d.get("audio_s") is not None:
            seconds = float(d["audio_s"])
            if not math.isfinite(seconds):
                raise ValueError
            out["audio_s"] = f"{max(0.0, min(600.0, seconds)):.2f}"
        if d.get("mime") is not None:
            mime = d["mime"]
            ok = isinstance(mime, str) and _MIME.fullmatch(mime)
            out["mime"] = re.sub(r'[ "]', "", mime) if ok else "?"
        # text only as the result of one numbered sentence
        text = (_clean_text(d["text"])
                if owner and d["ev"] == "take" and d.get("text") is not None and out.get("n") else None)
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise ValueError("not a recognition test report") from None
    line = "stt test " + ("" if owner else "user=other ") + " ".join(f"{k}={out[k]}" for k in _ORDER if k in out)
    return line if text is None else f'{line} text="{text}"'
