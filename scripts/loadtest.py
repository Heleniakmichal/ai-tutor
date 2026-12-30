#!/usr/bin/env python3
"""Load test of the speech engines: no web server, no agent, no LLM call.

    python scripts/loadtest.py                                  # saturation: 1, 5, 10 users who ask again at once
    python scripts/loadtest.py --every 60 --users 2,4,6,8       # realistic: each user asks about once a minute
    AI_TUTOR_TTS=supertonic:F1 AI_TUTOR_WORKER_URL=http://127.0.0.1:8766 python scripts/loadtest.py --every 60

Voice replies: every simulated user asks for a ~250 character reply, cut into sentences exactly as the server does, and
gets them synthesised by the app's own code (tts.speak; with AI_TUTOR_WORKER_URL two sentences at a time, one on each
machine).
    saturation (default)  all users start at once and ask again as soon as their reply is done (replies/min)
    realistic (--every S) each user asks again S/2 .. 3S/2 seconds after the last time, starting at a random moment; one
                          step of --minutes per user count, stopping at the first whose p95 first audio is over --target.
                          The arrival times depend only on --seed and the user count: setups can be compared.
    first audio   = request -> first sentence ready          full reply = request -> last sentence ready
    silence       = how long the listener would wait between sentences (next one not ready when the last one ends)
STT fallback (--stt): every user sends a short clip to the server recogniser at once (one inference thread).

The web server today runs ONE turn at a time (a second one gets 429), so this measures the engines behind a queue, not
the current HTTP server. Network, audio upload and the model's thinking time are not included.
"""
from __future__ import annotations

import argparse
import functools
import math
import os
import random
import resource
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

REPLY = ("That sounds like a solid plan. You measured before deciding, which is exactly what an interviewer wants to hear. "
         "Quick tip: say, I measured it first, not I was measuring it first. "
         "What would you do if the server became too slow next month?")
CLIP_TEXT = "Yesterday I finally finished the report, and today I want to talk about my next job interview."


def percentile(values: list[float], p: float) -> float:
    """Nearest rank (p in 0..100)."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * p / 100) - 1)]


def run_users(users: int, rounds: int, one) -> tuple[list, float]:
    """`users` threads start together, each calls one() `rounds` times -> (results, wall seconds)."""
    results: list = []
    errors: list[BaseException] = []
    gate = threading.Barrier(users + 1)

    def user() -> None:
        gate.wait()
        try:
            for _ in range(rounds):
                results.append(one())
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=user, daemon=True) for _ in range(users)]
    for t in threads:
        t.start()
    gate.wait()
    t0 = time.monotonic()
    for t in threads:
        t.join()
    if errors:
        raise SystemExit(f"load test failed: {type(errors[0]).__name__}: {errors[0]}")
    return results, time.monotonic() - t0


def arrivals(users: int, every: float, duration: float, seed: int) -> list[list[float]]:
    """Per user, the moments (seconds from the start of the step) at which that user asks."""
    rng = random.Random(f"{seed}/{users}")
    out = []
    for _ in range(users):
        times, t = [], rng.uniform(0, every)
        while t < duration:
            times.append(t)
            t += rng.uniform(0.5, 1.5) * every
        out.append(times)
    return out


def run_arrivals(schedule: list[list[float]], one) -> list:
    """One thread per user calls one() at its moments (at once when the previous call ran late) -> results."""
    results: list = []
    errors: list[BaseException] = []
    t0 = time.monotonic()

    def user(times: list[float]) -> None:
        try:
            for at in times:
                time.sleep(max(0.0, t0 + at - time.monotonic()))
                results.append(one())
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=user, args=(times,), daemon=True) for times in schedule]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        raise SystemExit(f"load test failed: {type(errors[0]).__name__}: {errors[0]}")
    return results


def machines(results: list) -> str:
    """How much each machine synthesised: two table cells, "sentences / seconds of audio"."""
    cells = []
    for where in ("local", "remote"):
        parts = [seconds for r in results for location, seconds in r["parts"] if location == where]
        cells.append(f"{len(parts)} / {sum(parts):.0f}")
    return " | ".join(cells)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--users", default="1,5,10", help="comma separated user counts")
    ap.add_argument("--requests", type=int, default=10, help="saturation: at least this many requests per row")
    ap.add_argument("--every", type=float, default=0, help="realistic mode: seconds between one user's requests")
    ap.add_argument("--minutes", type=float, default=4, help="realistic mode: length of one step")
    ap.add_argument("--target", type=float, default=3.0, help="realistic mode: allowed p95 time to first audio")
    ap.add_argument("--seed", type=int, default=1, help="realistic mode: arrival times")
    ap.add_argument("--voice", default=None, help="voice id, e.g. supertonic:F1 or kokoro:af_heart")
    ap.add_argument("--no-tts", action="store_true", help="skip the voice reply test")
    ap.add_argument("--stt", action="store_true", help="also load test the server speech recognition")
    ap.add_argument("--stt-model", default=None, help="Whisper model for --stt, e.g. base.en")
    ap.add_argument("--clip", default=None, help="audio file for --stt (default: synthesised with the voice)")
    args = ap.parse_args(argv)
    counts = [int(x) for x in args.users.split(",") if x.strip()]
    if args.stt_model:
        os.environ["AI_TUTOR_STT_MODEL"] = args.stt_model

    from ai_tutor import config, server, stt, telemetry, tts

    config.ensure_valid()
    voice = tts.resolve(args.voice)
    sentences = server.speakable_sentences(REPLY, voice)
    lanes = tts.lanes(voice)
    worker = "none"
    if lanes > 1:
        if not tts.remote().health():
            raise SystemExit("AI_TUTOR_WORKER_URL is set but the worker does not answer")
        worker = "shared"
    print(f"cpus={len(os.sched_getaffinity(0))} threads={config.STT_THREADS} worker={worker} voice={voice.id} "
          f"steps={tts.SUPERTONIC_STEPS} reply={len(REPLY)} chars in {len(sentences)} chunks")

    def rounds_for(users: int) -> int:
        return max(2, -(-args.requests // users))

    if not args.no_tts:
        def reply() -> dict:
            t0 = time.monotonic()
            first = play_end = None
            silence = audio = 0.0
            parts = []
            fallbacks = 0
            infos: list[dict] = [{"first": n == 0} for n in range(len(sentences))]      # as the server does
            calls = [functools.partial(tts.speak, s, voice.id, i) for s, i in zip(sentences, infos)]
            for result, info in zip(tts.run_in_order(calls, lanes), infos):
                _wav, seconds = result.result()
                now = time.monotonic()
                if first is None:
                    first, play_end = now - t0, now
                silence += max(0.0, now - play_end)
                play_end = max(play_end, now) + seconds
                audio += seconds
                parts.append((info.get("location", "local"), seconds))
                fallbacks += bool(info.get("fallback"))
            return {"first": first, "full": time.monotonic() - t0, "silence": silence, "audio": audio,
                    "parts": parts, "fallbacks": fallbacks}

        tts.synth_wav(sentences[0], voice.id)     # warm up: model loading is not part of the numbers
        reply()

        def cells(res: list, key: str) -> str:
            values = [r[key] for r in res]
            return f"{percentile(values, 50):.1f} / {percentile(values, 95):.1f}"

        head = ("| users | replies | first audio p50 / p95 (s) | silence p50 / p95 (s) | full reply p50 / p95 (s) "
                "| this machine: sentences / audio s | worker: sentences / audio s | worker failures |")
        rule = "|---" * 8 + "|"
        if args.every:
            print(f"one request per user every {args.every:.0f} s on average, {args.minutes:g} min per step, "
                  f"seed {args.seed}\n\n{head}\n{rule}")
            best = None
            for users in counts:
                res = run_arrivals(arrivals(users, args.every, args.minutes * 60, args.seed), reply)
                if not res:
                    continue
                print(f"| {users} | {len(res)} | {cells(res, 'first')} | {cells(res, 'silence')} | {cells(res, 'full')} "
                      f"| {machines(res)} | {sum(r['fallbacks'] for r in res)} |", flush=True)
                if percentile([r["first"] for r in res], 95) > args.target:
                    break
                best = users
            print(f"largest tested user count with p95 first audio <= {args.target:g} s: {best or 'none'}")
        else:
            print(f"\n{head} replies/min |\n{rule}---|")
            for users in counts:
                res, wall = run_users(users, rounds_for(users), reply)
                print(f"| {users} | {len(res)} | {cells(res, 'first')} | {cells(res, 'silence')} | {cells(res, 'full')} "
                      f"| {machines(res)} | {sum(r['fallbacks'] for r in res)} | {len(res) / wall * 60:.1f} |", flush=True)

    if args.stt:
        ok, why = stt.stt_available()
        if not ok:
            raise SystemExit(f"speech recognition unavailable: {why}")
        with tempfile.TemporaryDirectory(prefix="ai-tutor-load-") as td:
            if args.clip:
                clip = Path(args.clip)
            else:
                clip = Path(td) / "clip.wav"
                clip.write_bytes(tts.speak(CLIP_TEXT, voice.id)[0])
            warm = stt.transcribe(clip)           # loads the model

            def recognise() -> float:
                t0 = time.monotonic()
                stt.transcribe(clip)
                return time.monotonic() - t0

            print(f"\nSTT {stt.STT_MODEL}, beam {stt.STT_BEAM}, clip {warm['seconds']:.1f} s\n\n"
                  "| users | clips | latency p50 / p95 (s) | clips/min |\n|---|---|---|---|")
            for users in counts:
                res, wall = run_users(users, rounds_for(users), recognise)
                print(f"| {users} | {len(res)} | {percentile(res, 50):.1f} / {percentile(res, 95):.1f} "
                      f"| {len(res) / wall * 60:.1f} |", flush=True)
    print(f"\npeak memory of this process: {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024:.0f} MB")
    telemetry.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
