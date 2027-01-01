"""Speech synthesis on the device (docs/adr/0009): the browser speaks the reply itself with Supertonic 3
(web/device-voice.js); the server voice is the fallback. Off with AI_TUTOR_DEVICE_TTS=0.

The server's part: it hands the signed-in browser the pinned files (`load`: the CPU build of ONNX Runtime Web, the model
and the voice styles, no WebGPU); a turn sent with `X-Device-Voice: 1` is answered with text only, cut so that the first
piece is short; `POST /api/speak` synthesises one sentence when the device cannot after all; and
`POST /api/device-voice-report` writes what the device measured and why it used the server to the log.

The URLs and the browser's cache are those of the speed test page (tts_test.py), so a device that has the files from
there does not download them again.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from . import config, tts, tts_test

Unavailable = tts_test.Unavailable
DEFAULT_VOICE_STYLE = tts_test.VOICE            # F1: part of the tag and of the speed test's download

# How the reply is cut for the device (server.split_sentences). It synthesises about as fast as it speaks, or slower, so
# the first piece is shorter than for the server voice (48 characters); later pieces stay whole sentences.
SPLIT = SimpleNamespace(min_chunk_chars=22, first_chunk_chars=30)

MAX_SPEAK_CHARS = 800               # as much as one whole reply is ever spoken (server.MAX_SPOKEN_CHARS)
MAX_SPEAK_BODY = 4096
SPEAK_PER_MINUTE = 60
MAX_REPORT_BODY = 2048
REPORTS_PER_MINUTE = 60
MAX_PIECES = 40


class Assets:
    def __init__(self, files: dict[str, tuple[Path, int]], tag: str, voices: dict[str, str], licence_url: str):
        self.files = files              # URL name -> (file, size)
        self.tag = tag
        self.prefix = f"/tts-test/{tag}/"
        self.voices = voices            # Supertonic voice name -> URL of its style, relative to the prefix
        self.licence_url = licence_url  # the publisher's copy: the sign-in page cannot link ours (it needs the sign-in)

    def lookup(self, path: str) -> tuple[str, Path, int] | None:
        if not path.startswith(self.prefix):
            return None
        rel = path[len(self.prefix):]
        if rel not in self.files:
            return None
        return (rel, *self.files[rel])

    def download_bytes(self) -> int:
        """What a device without anything fetches for a call: the big files and one voice style."""
        return (sum(size for rel, (_, size) in self.files.items() if _big(rel))
                + self.files[f"model/voice_styles/{DEFAULT_VOICE_STYLE}.json"][1])

    def info(self, speed: float) -> dict:
        """GET /api/device-voice. `files` are the big ones the page downloads into Cache Storage; a voice style comes on
        top, the one that is chosen."""
        return {
            "tag": self.tag,
            "base": self.prefix,
            "files": [{"url": self.prefix + rel, "size": size} for rel, (_, size) in self.files.items() if _big(rel)],
            "voices": {name: {"url": self.prefix + url, "size": self.files[url.split("?")[0]][1]}
                       for name, url in self.voices.items()},
            "runtime": dict(zip(("module", "mjs", "wasm"), ("lib/" + f for f in tts_test.CPU_RUNTIME))),
            "lang": tts_test.LANG, "speed": speed,
        }


def _big(rel: str) -> bool:
    return not (rel.endswith((".mjs", "LICENSE")) or rel.startswith("model/voice_styles/"))


def load(models_dir: Path | None = None, manifest: Path | None = None) -> Assets:
    """Check the downloaded files against the manifest (code that runs in the browser is hashed, the model files were
    hashed by the downloader: size only). The WebGPU files of the speed test are not needed."""
    models_dir = models_dir or config.MODELS_DIR
    entries = tts_test.read_manifest(manifest)
    every = tts_test.wanted()
    styles = [v.name for v in tts.CATALOG if v.engine == "supertonic"]
    needed = {rel: dest for rel, dest in every.items() if not rel.startswith("lib/") or rel[4:] in tts_test.CPU_RUNTIME}
    needed.update({f"model/voice_styles/{n}.json": f"supertonic3/voice_styles/{n}.json" for n in styles})
    files: dict[str, tuple[Path, int]] = {}
    try:
        tag = tts_test.tag_of(entries)
        for rel, dest in needed.items():
            entry = entries[dest]
            files[rel] = (tts_test.check_file(models_dir, entry, rel.startswith("lib/")), entry["size"])
        voices = {}
        for name in styles:
            rel = f"model/voice_styles/{name}.json"
            # F1 keeps the speed test's URL (already in many caches); the others carry their own hash, as the tag has none
            voices[name] = rel if name == DEFAULT_VOICE_STYLE else f"{rel}?v={entries[needed[rel]]['sha256'][:8]}"
        licence = entries["supertonic3/LICENSE"].get("url", "")
    except KeyError as e:
        raise Unavailable(f"the model manifest does not list {e.args[0]}") from None
    return Assets(files, tag, voices, licence)


# -- the report: only listed words and clamped whole numbers reach the log
# why the server voice speaks; the page sends one code, or for a call a comma-separated list
WHY = ("consent", "waiting", "weak", "downloading", "loading", "download", "storage", "signin", "unsupported",
       "unavailable", "voice", "other_tab", "memory", "model_load", "runtime", "synth", "worker_crash", "timeout",
       "page_died", "slow", "unreachable")
_WORDS = {
    "ev": ("call", "reply", "load", "download", "error", "off"),
    "path": ("device", "server", "mixed", "none"),
    "stage": ("download", "load", "synth"),
    "code": WHY,
}
_INTS = {"steps": 32, "pieces": MAX_PIECES, "first_sound_ms": 10 ** 7, "gap_ms": 10 ** 7, "load_ms": 10 ** 7,
         "download_ms": 10 ** 7, "threads": 64, "cold": 1, "fallback": 1, "interrupted": 1, "hidden": 1,
         "device_replies": 10 ** 4, "server_replies": 10 ** 4, "mixed_replies": 10 ** 4}
_LISTS = ("synth_ms", "audio_ms")   # one number per piece the device synthesised
_ORDER = ("ev", "path", "why", "stage", "code", "steps", "device_replies", "server_replies", "mixed_replies", "pieces",
          "first_sound_ms", "gap_ms", "synth_ms", "audio_ms", "load_ms", "download_ms", "threads", "cold", "fallback",
          "interrupted", "hidden")


def report_line(body: bytes) -> str:
    """The log line for one POST /api/device-voice-report. Raises ValueError when it is not a report."""
    try:
        d = json.loads(body)
        if not isinstance(d, dict) or d.get("ev") not in _WORDS["ev"]:
            raise ValueError
        out: dict = {k: (d[k] if d[k] in allowed else "?") for k, allowed in _WORDS.items() if d.get(k) is not None}
        if d.get("why") is not None:
            if not isinstance(d["why"], str):
                raise ValueError
            words = [w if w in WHY else "?" for w in d["why"].split(",")[:len(WHY)] if w]
            out["why"] = ",".join(words) or "-"
        for k, top in _INTS.items():
            if d.get(k) is not None:
                out[k] = max(0, min(top, int(d[k])))
        for k in _LISTS:
            if d.get(k) is not None:
                if not isinstance(d[k], list):
                    raise ValueError
                out[k] = ",".join(str(max(0, min(10 ** 7, int(v)))) for v in d[k][:MAX_PIECES]) or "-"
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise ValueError("not a device voice report") from None
    return "device voice " + " ".join(f"{k}={out[k]}" for k in _ORDER if k in out)
