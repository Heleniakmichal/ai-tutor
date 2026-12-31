#!/usr/bin/env python3
"""Download (or verify) the speech models for ai-tutor, with SHA-256 verification. Standard library only.

    python scripts/download_models.py                       # default set -> <repo>/models
    python scripts/download_models.py --models-dir ~/tutor-models
    python scripts/download_models.py --with piper:en_GB-alba-medium    # one extra voice (repeatable; or --with all)
    python scripts/download_models.py --fallback-voice en_GB-alba-medium   # permissive fallback INSTEAD of en_US-lessac-medium
    python scripts/download_models.py --from ~/old/voice-models         # reuse files you already have (copied + verified)
    python scripts/download_models.py --verify                           # check what is on disk, download nothing
    python scripts/download_models.py --check-urls                       # HEAD every URL: reachable + size matches
    python scripts/download_models.py --list

Sets (see scripts/models.manifest.json for URLs, sizes, checksums and licences):
    default:  whisper-small.en  kokoro  piper:en_US-lessac-medium
    extra:    piper:en_GB-alba-medium  piper:en_GB-cori-high  piper:en_US-lessac-high
    extra:    supertonic-3 (voice tiers)  stt-browser (recognition in the browser; scripts/setup.sh fetches it)

The fallback voice (default set: piper:en_US-lessac-medium, research-only licence) can be swapped for any other Piper
set of the manifest with `--fallback-voice NAME` or `AI_TUTOR_FALLBACK_VOICE=NAME` (environment or .env); the default
set then downloads that voice and NOT en_US-lessac-medium. The app reads the same variable (see THIRD_PARTY_NOTICES.md).

Every file is downloaded to `<name>.part`, hashed, and only renamed into place when the SHA-256 matches the manifest.
An interrupted download resumes (HTTP Range). Files that already match are skipped. Exit code 0 only if every
requested file is present and verified.
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))      # the shared path parser lives in ai_tutor.config (standard library only)
from ai_tutor import config  # noqa: E402
MANIFEST = Path(__file__).resolve().parent / "models.manifest.json"
UA = "ai-tutor-setup/1 (+model download with checksum verification)"
CHUNK = 1024 * 1024


def models_dir_from(option: str | None) -> Path:
    """--models-dir, else AI_TUTOR_MODELS_DIR (environment or .env), else <repo>/models: parsed with the shared,
    validated helper of the app (a typo like ~name/x gives one clear line, not a traceback)."""
    if option:
        return config.parse_path("--models-dir", option, is_dir=True, resolve=True)
    relevant = ("AI_TUTOR_HOME", "AI_TUTOR_MODELS_DIR", "AL_VOICE_MODELS")     # the other settings are not this script's business
    config.ensure_valid(tuple(k for k in config.CONFIG_PROBLEMS if k not in relevant))
    return config.MODELS_DIR.resolve()


def _env_setting(name: str) -> str | None:
    v = os.environ.get(name)
    if v and v.strip():
        return v.strip()
    envfile = Path(os.environ.get("AI_TUTOR_ENV_FILE") or ROOT / ".env")
    if envfile.is_file():
        for line in envfile.read_text(encoding="utf-8").splitlines():
            k, _, val = line.partition("=")
            if k.strip() == name and val.strip():
                return val.split(" #", 1)[0].strip().strip("\"'")
    return None


def fallback_set(cli: str | None = None) -> str | None:
    """Manifest set name of the requested fallback voice ('en_GB-alba-medium' or 'piper:en_GB-alba-medium'), or None
    when nothing was requested. Order: --fallback-voice, AI_TUTOR_FALLBACK_VOICE, legacy AI_TUTOR_FALLBACK_TTS."""
    v = cli or _env_setting("AI_TUTOR_FALLBACK_VOICE") or _env_setting("AI_TUTOR_FALLBACK_TTS")
    if not v:
        return None
    return v if ":" in v else "piper:" + v


def default_sets(sets: dict, fallback: str | None) -> list[str]:
    """The sets installed by default; a requested fallback voice replaces the default Piper fallback set."""
    names = [n for n, s in sets.items() if s["default"]]
    if fallback and fallback.startswith("piper:") and fallback in sets:
        names = [n for n in names if not n.startswith("piper:")] + [fallback]
    return names


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            b = f.read(CHUNK)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def is_ok(path: Path, entry: dict) -> bool:
    return path.is_file() and path.stat().st_size == entry["size"] and sha256_of(path) == entry["sha256"]


def human(n: float) -> str:
    return f"{n / 1e6:.1f} MB" if n >= 1e6 else f"{n / 1e3:.1f} kB"


def say(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def download(entry: dict, dest: Path, retries: int = 3) -> bool:
    part = dest.with_name(dest.name + ".part")
    dest.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(1, retries + 1):
        have = part.stat().st_size if part.exists() else 0
        if have > entry["size"]:
            part.unlink()
            have = 0
        req = urllib.request.Request(entry["url"], headers={"User-Agent": UA})
        if have:
            req.add_header("Range", f"bytes={have}-")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                if have and r.status != 206:      # server ignored Range: start over
                    have = 0
                mode = "ab" if have else "wb"
                got = have
                t0 = time.time()
                last = 0.0
                with part.open(mode) as f:
                    while True:
                        b = r.read(CHUNK)
                        if not b:
                            break
                        f.write(b)
                        got += len(b)
                        if time.time() - last > 2 and entry["size"] > 5 * CHUNK:
                            last = time.time()
                            rate = (got - have) / max(0.1, time.time() - t0)
                            say(f"    {got / entry['size']:4.0%}  {human(got)} / {human(entry['size'])}  ({human(rate)}/s)")
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            say(f"    attempt {attempt}/{retries} failed: {e}")
            time.sleep(2 * attempt)
            continue
        if part.stat().st_size != entry["size"]:
            say(f"    size mismatch: got {part.stat().st_size}, expected {entry['size']} (attempt {attempt}/{retries})")
            continue
        digest = sha256_of(part)
        if digest != entry["sha256"]:
            say(f"    CHECKSUM MISMATCH for {entry['dest']}: got {digest}, expected {entry['sha256']}")
            part.unlink(missing_ok=True)       # never keep a corrupt file around
            return False
        os.replace(part, dest)
        return True
    return False


def reuse_from(entry: dict, src_root: Path, dest: Path) -> bool:
    """Copy a matching file from an existing models dir (flat layout or Hugging Face cache layout)."""
    rel = entry["dest"]
    cands = [src_root / rel]
    name = Path(rel).name
    if rel.startswith("whisper/"):
        cands += [Path(p) for p in glob.glob(str(src_root / "whisper" / "models--Systran--faster-whisper-*" / "snapshots" / "*" / name))]
    for c in cands:
        c = Path(os.path.realpath(c))
        if c.is_file() and c.stat().st_size == entry["size"] and sha256_of(c) == entry["sha256"]:
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.name + ".part")
            shutil.copyfile(c, tmp)
            os.replace(tmp, dest)
            return True
    return False


def check_url(entry: dict) -> tuple[bool, str]:
    req = urllib.request.Request(entry["url"], method="HEAD", headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            length = r.headers.get("Content-Length")
            if length is not None and int(length) != entry["size"]:
                return False, f"HTTP {r.status} but Content-Length {length} != manifest size {entry['size']}"
            return True, f"HTTP {r.status}, {length or '?'} bytes"
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}"
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return False, str(e)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models-dir", default=None, help="target folder (default: AI_TUTOR_MODELS_DIR or <repo>/models)")
    ap.add_argument("--with", dest="extra", action="append", default=[], metavar="SET", help="also fetch this extra set (or 'all')")
    ap.add_argument("--fallback-voice", default=None, metavar="NAME",
                    help="Piper voice to install as the fallback instead of en_US-lessac-medium (e.g. en_GB-alba-medium)")
    ap.add_argument("--only", action="append", default=[], metavar="SET", help="fetch only these sets (repeatable)")
    ap.add_argument("--from", dest="src", default=None, help="reuse matching files from this existing models folder")
    ap.add_argument("--verify", action="store_true", help="only verify what is on disk")
    ap.add_argument("--check-urls", action="store_true", help="HEAD every URL (no download)")
    ap.add_argument("--list", action="store_true", help="list sets and files")
    args = ap.parse_args(argv)

    m = json.loads(MANIFEST.read_text(encoding="utf-8"))
    sets = m["sets"]
    if args.list:
        for name, s in sets.items():
            tot = sum(f["size"] for f in m["files"] if f["set"] == name)
            print(f"{'*' if s['default'] else ' '} {name:28s} {human(tot):>10s}  {s['license']}")
        print("(* = installed by default)")
        return 0
    fb = fallback_set(args.fallback_voice)
    if fb and fb.startswith("piper:") and fb not in sets:
        say(f"unknown fallback voice {fb}; available: {', '.join(n for n in sets if n.startswith('piper:'))}")
        return 2
    wanted = list(args.only) or default_sets(sets, fb)
    for e in args.extra:
        wanted += list(sets) if e == "all" else [e]
    unknown = [w for w in wanted if w not in sets]
    if unknown:
        say(f"unknown set(s): {', '.join(unknown)}; known: {', '.join(sets)}")
        return 2
    wanted = list(dict.fromkeys(wanted))
    files = [f for f in m["files"] if f["set"] in wanted]
    try:
        models_dir = models_dir_from(args.models_dir)
        src_dir = config.parse_path("--from", args.src, is_dir=True, must_exist=True, resolve=True) if args.src else None
    except config.ConfigError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    if args.check_urls:
        bad = 0
        for f in files:
            ok, msg = check_url(f)
            bad += not ok
            print(f"{'ok  ' if ok else 'FAIL'} {f['dest']}: {msg}")
        return 1 if bad else 0

    say(f"models folder: {models_dir}")
    for name in wanted:
        say(f"  set {name}: {sets[name]['label']} - licence: {sets[name]['license']}")
    failed = 0
    for f in files:
        dest = models_dir / f["dest"]
        if is_ok(dest, f):
            say(f"ok       {f['dest']} ({human(f['size'])})")
            continue
        if args.verify:
            say(f"MISSING/BAD {f['dest']}")
            failed += 1
            continue
        if src_dir and reuse_from(f, src_dir, dest):
            say(f"reused   {f['dest']} (copied from {src_dir}, checksum ok)")
            continue
        say(f"download {f['dest']} ({human(f['size'])}) <- {f['url']}")
        if download(f, dest):
            say(f"ok       {f['dest']}")
        else:
            say(f"FAILED   {f['dest']}")
            failed += 1
    if failed:
        say(f"{failed} file(s) missing or failed")
        return 1
    say("all requested model files are present and verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
