"""Files for speech recognition in the browser (docs/adr/0001). Off unless AI_TUTOR_DEVICE_STT=1.

The server recognises nothing here: it only hands the phone the pinned Transformers.js, ONNX Runtime Web and Moonshine
files that `scripts/download_models.py --with stt-browser` put under <models>/stt-browser/. Nothing comes from a CDN at
run time. The set "stt-browser" of scripts/models.manifest.json is the allowlist: a request never names a file path.

URL layout: /stt/<tag>/<file>, where <tag> changes whenever any file changes, so browsers may cache them for good.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import config

SET = "stt-browser"
MODEL_ID = "onnx-community/moonshine-base-ONNX"
MANIFEST = config.HOME_DIR / "scripts" / "models.manifest.json"

# Transformers.js imports the WebGPU build of ONNX Runtime by package name, which a browser cannot resolve. It is
# pointed at the CPU-only build next to it (CPU only by decision, and half the runtime download).
_TRANSFORMERS = "lib/transformers.web.min.js"
_IMPORT_FROM = b'from"onnxruntime-web/webgpu"'
_IMPORT_TO = b'from"./ort.wasm.min.mjs"'

CONTENT_TYPES = {".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8",
                 ".wasm": "application/wasm", ".json": "application/json", ".onnx": "application/octet-stream"}


class Unavailable(Exception):
    """The files are missing or not the pinned ones. Message = one human-readable line."""


class Assets:
    def __init__(self, root: Path, files: dict[str, int], patched: dict[str, bytes], tag: str):
        self.root = root
        self.files = files          # relative name -> size on disk
        self.patched = patched      # relative name -> bytes served instead of the file
        self.tag = tag
        self.prefix = f"/stt/{tag}/"

    def lookup(self, path: str) -> tuple[str, Path | bytes, int] | None:
        """(relative name, file or bytes, length) for a URL path below /stt/<tag>/; None = not one of ours."""
        if not path.startswith(self.prefix):
            return None
        rel = path[len(self.prefix):]
        if rel not in self.files:
            return None
        if rel in self.patched:
            return rel, self.patched[rel], len(self.patched[rel])
        return rel, self.root / rel, self.files[rel]

    def info(self) -> dict:
        """GET /api/stt: what the page needs. `files` are the big ones it downloads itself (with a progress bar)."""
        sizes = {rel: len(self.patched.get(rel, b"")) or size for rel, size in self.files.items()}
        return {
            "tag": self.tag,
            "base": self.prefix,
            "model": MODEL_ID,
            "files": [{"url": self.prefix + rel, "size": size} for rel, size in sizes.items()
                      if not rel.endswith((".js", ".mjs"))],
            "total_bytes": sum(sizes.values()),
            "model_bytes": sum(s for rel, s in sizes.items() if rel.startswith("models/")),
        }


def load(models_dir: Path | None = None, manifest: Path | None = None) -> Assets:
    """Check the downloaded files against the manifest. Code that will run in the browser (lib/) is hashed; the model
    files were hashed by the downloader and only their size is checked here."""
    models_dir = models_dir or config.MODELS_DIR
    try:
        entries = [f for f in json.loads((manifest or MANIFEST).read_text(encoding="utf-8"))["files"] if f["set"] == SET]
    except (OSError, ValueError, KeyError) as e:
        raise Unavailable(f"cannot read the model manifest ({type(e).__name__})") from None
    if not entries:
        raise Unavailable(f"the model manifest has no '{SET}' set")
    root = models_dir / SET
    files: dict[str, int] = {}
    patched: dict[str, bytes] = {}
    for entry in entries:
        rel = entry["dest"].removeprefix(SET + "/")
        path = root / rel
        try:
            if path.stat().st_size != entry["size"]:
                raise Unavailable(f"{path} has the wrong size (run scripts/download_models.py --with {SET})")
            if rel.startswith("lib/"):
                data = path.read_bytes()
                if hashlib.sha256(data).hexdigest() != entry["sha256"]:
                    raise Unavailable(f"{path} is not the pinned file (run scripts/download_models.py --with {SET})")
                if rel == _TRANSFORMERS:
                    if data.count(_IMPORT_FROM) != 1:
                        raise Unavailable(f"{path}: expected exactly one ONNX Runtime import to redirect")
                    patched[rel] = data.replace(_IMPORT_FROM, _IMPORT_TO)
        except OSError:
            raise Unavailable(f"{path} is missing (run scripts/download_models.py --with {SET})") from None
        files[rel] = entry["size"]
    digest = hashlib.sha256(_IMPORT_TO)
    for entry in sorted(entries, key=lambda f: f["dest"]):
        digest.update(f"{entry['dest']}={entry['sha256']};".encode())
    return Assets(root, files, patched, digest.hexdigest()[:12])
