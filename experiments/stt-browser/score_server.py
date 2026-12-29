#!/usr/bin/env python3
"""Score the server's faster-whisper small.en on the clips recorded by the browser benchmark.

    .venv/bin/python experiments/stt-browser/score_server.py experiments/stt-browser/results/<timestamp>

Same model and settings as ai_tutor/stt.py (int8, beam 5, English, VAD filter, temperature 0) and the same
word error rate rules as app.js. Writes server_scores.json into the results folder.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODEL_DIR = ROOT / "models" / "whisper" / "small.en"


def words(text: str) -> list[str]:
    text = re.sub(r"[-\u2013\u2014/]", " ", text.lower())
    return [w for w in re.sub(r"[^a-z0-9 ]", "", text).split(" ") if w]


def word_errors(ref: list[str], hyp: list[str]) -> int:
    row = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        nxt = [i]
        for j, h in enumerate(hyp, 1):
            nxt.append(min(row[j] + 1, nxt[j - 1] + 1, row[j - 1] + (r != h)))
        row = nxt
    return row[-1]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("folder", type=Path, help="one results/<timestamp> folder")
    ap.add_argument("--threads", type=int, default=0, help="CPU threads (0 = CTranslate2 default)")
    args = ap.parse_args()

    try:
        sentences = json.loads((args.folder / "results.json").read_text())["sentences"]
    except (OSError, ValueError, KeyError) as e:
        print(f"cannot read {args.folder / 'results.json'}: {e}", file=sys.stderr)
        return 1
    wavs = [(n, args.folder / f"clip{n}.wav") for n in range(1, len(sentences) + 1)]
    wavs = [(n, p) for n, p in wavs if p.is_file()]
    if not wavs:
        print("no recordings in this folder (was 'send my recordings' unticked?)", file=sys.stderr)
        return 1
    if not (MODEL_DIR / "model.bin").is_file():
        print(f"model missing: {MODEL_DIR}", file=sys.stderr)
        return 1

    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    try:
        import numpy as np
        from faster_whisper import WhisperModel
    except ImportError as e:
        print(f"{e}: run this with the project venv, {ROOT / '.venv/bin/python'}", file=sys.stderr)
        return 1

    def read(path: Path):
        with wave.open(str(path), "rb") as w:
            return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0

    def transcribe(model, audio) -> str:
        segments, _ = model.transcribe(audio, language="en", beam_size=5, vad_filter=True,
                                       condition_on_previous_text=False, temperature=0.0)
        return " ".join(s.text.strip() for s in segments).strip()

    t0 = time.perf_counter()
    model = WhisperModel(str(MODEL_DIR), device="cpu", compute_type="int8", cpu_threads=args.threads)
    load_s = time.perf_counter() - t0
    transcribe(model, read(wavs[0][1]))  # warm-up, as in the browser
    print(f"faster-whisper small.en int8 beam 5: loaded in {load_s:.1f} s")

    clips, errors, total_words = [], 0, 0
    for n, path in wavs:
        audio = read(path)
        t = time.perf_counter()
        text = transcribe(model, audio)
        took = time.perf_counter() - t
        ref = words(sentences[n - 1])
        err = word_errors(ref, words(text))
        errors += err
        total_words += len(ref)
        seconds = len(audio) / 16000
        clips.append({"n": n, "seconds": seconds, "timeS": took, "text": text, "errors": err,
                      "refWords": len(ref), "wer": err / len(ref)})
        print(f"#{n}: {took:5.2f} s for {seconds:4.1f} s of audio, WER {100 * err / len(ref):3.0f} %  {text!r}")

    avg = sum(c["timeS"] for c in clips) / len(clips)
    print(f"total: WER {100 * errors / total_words:.1f} %, average {avg:.2f} s per clip, {len(clips)}/{len(sentences)} clips")
    (args.folder / "server_scores.json").write_text(
        json.dumps({"loadS": load_s, "wer": errors / total_words, "avgS": avg, "clips": clips}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
