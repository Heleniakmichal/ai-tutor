#!/usr/bin/env python3
"""Headless-Chromium test of the END-OF-UTTERANCE PHRASE mode against a RUNNING ai-tutor server (a TEST instance!).

Plays Piper/Kokoro-spoken audio through Chromium's fake microphone into the REAL page and checks what happens:

  pause      "<part 1>" + 3 s silence + "<part 2>" + 1.2 s + "That's over for now."
             -> nothing is sent at the 3 s pause, the live bubble holds both parts, the phrase is stripped, ONE
                /api/text-turn with the whole sentence, the agent answers, time from phrase to first audio.
  midphrase  the phrase in the MIDDLE of a sentence -> the turn is NOT sent (then Clear is tapped).
             Run it with the DEFAULT 10 s timeout: with a shorter one the timeout may send the turn before Clear is tapped.
  timeout    no phrase: sent by the silence timeout (the server's AI_TUTOR_END_TIMEOUT_MS; start the test server with a
             short value such as 4000), countdown hint visible.
  button     no phrase: the Send button sends it.
  clear      speech, Clear -> nothing sent, bubble gone.

Needs playwright + chromium in the python that runs this script (`pip install playwright && playwright install chromium`)
and the project venv in AI_TUTOR_PYTHON (default .venv/bin/python) for the speech synthesis. Use a test instance on
another port with its own state dir (the real agent answers: one model turn for pause / timeout / button):
    AI_TUTOR_PORT=8793 AI_TUTOR_STATE_DIR=/tmp/tutor-phrase AI_TUTOR_E2E_SERVER_PID=<pid> \
        python3 tests/e2e_browser_phrase.py pause|midphrase|timeout|button|clear
It does NOT prove anything about a real phone, a real microphone or a real accent.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
PORT = int(os.environ.get("AI_TUTOR_PORT", "8765"))
STATE = Path(os.environ.get("AI_TUTOR_STATE_DIR") or ROOT / "state")
SERVER_PID = int(os.environ.get("AI_TUTOR_E2E_SERVER_PID", "0") or 0)
VENV_PY = Path(os.environ.get("AI_TUTOR_PYTHON") or ROOT / ".venv/bin/python")
PHRASE = "That's over for now."

SCENARIOS = {
    "pause": [("sil", 1.5), ("say", "Yesterday I went to the cinema with my friend and"), ("sil", 3.0),
              ("say", "we watched a really funny movie about a dog."), ("sil", 1.2), ("say", PHRASE), ("sil", 14.0)],
    "midphrase": [("sil", 1.5), ("say", "I told him that's over for now because I was tired of waiting."), ("sil", 14.0)],
    "timeout": [("sil", 1.5), ("say", "I would like to practise talking about my job today."), ("sil", 25.0)],
    "button": [("sil", 1.5), ("say", "I want to tell you about my weekend and"), ("sil", 25.0)],
    "clear": [("sil", 1.5), ("say", "This sentence will be thrown away."), ("sil", 14.0)],
}


def tts_wav_bytes(text: str) -> bytes:
    out = subprocess.run(
        [str(VENV_PY), "-c", "import sys;sys.path.insert(0,'src');from ai_tutor import server as v, tts;"
         "p=[x.id for x in tts.available_voices() if x.engine=='piper'] or [x.id for x in tts.available_voices()];"
         "sys.stdout.buffer.write(v.tts_wav(sys.argv[1],p[0])[0])", text],
        cwd=ROOT, check=True, capture_output=True).stdout
    return out


def build_mic(parts, dst: Path, tmp: Path) -> dict:
    """Concatenate speech + silence into one 16-bit mono WAV; returns offsets (s) of every part in the file."""
    frames = bytearray()
    rate = None
    marks = []
    for i, (kind, val) in enumerate(parts):
        if kind == "say":
            p = tmp / f"p{i}.wav"
            p.write_bytes(tts_wav_bytes(val))
            with wave.open(str(p), "rb") as w:
                rate = rate or w.getframerate()
                start = len(frames) / 2 / rate
                frames += w.readframes(w.getnframes())
                marks.append((val, start, len(frames) / 2 / rate))
        else:
            rate = rate or 22050
            frames += b"\x00\x00" * int(rate * val)
    with wave.open(str(dst), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(bytes(frames))
    return {"marks": marks, "total": len(frames) / 2 / rate}


def cpu_sampler(pid: int, stop: threading.Event, out: list) -> None:
    if not pid:
        return
    tck = os.sysconf("SC_CLK_TCK")
    def ticks():
        try:
            f = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            return (int(f[11]) + int(f[12])) / tck
        except OSError:
            return None
    last_t, last = time.time(), ticks()
    while not stop.wait(0.5):
        now, cur = time.time(), ticks()
        if cur is None or last is None:
            return
        out.append((now, 100.0 * (cur - last) / (now - last_t)))   # % of ONE core (400 = all four)
        last_t, last = now, cur


def main() -> int:
    name = sys.argv[1] if len(sys.argv) > 1 else "pause"
    parts = SCENARIOS[name]
    token = (STATE / "voice-call-token").read_text().strip()
    errors: list[str] = []
    events: list[str] = []
    reqs: dict = {"segments": [], "turns": []}
    with tempfile.TemporaryDirectory(prefix="ai-tutor-phrase-e2e-") as td:
        td = Path(td)
        info = build_mic(parts, td / "mic22.wav", td)
        ffmpeg = subprocess.check_output(
            [str(VENV_PY), "-c", "import sys;sys.path.insert(0,'src');from ai_tutor import stt;print(stt.ffmpeg_exe())"],
            cwd=ROOT, text=True, stderr=subprocess.DEVNULL).strip().splitlines()[-1]
        subprocess.run([ffmpeg, "-nostdin", "-loglevel", "error", "-y", "-i", str(td / "mic22.wav"), "-ar", "48000",
                        "-ac", "1", str(td / "mic.wav")], check=True)
        print(f"[{name}] mic file {info['total']:.1f} s; parts:", [(m[0][:40], round(m[1], 1), round(m[2], 1)) for m in info["marks"]])
        cpu: list = []
        stop = threading.Event()
        th = threading.Thread(target=cpu_sampler, args=(SERVER_PID, stop, cpu), daemon=True)
        with sync_playwright() as p:
            b = p.chromium.launch(args=[
                "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                f"--use-file-for-fake-audio-capture={td}/mic.wav%noloop", "--autoplay-policy=no-user-gesture-required"])
            ctx = b.new_context(viewport={"width": 390, "height": 800}, permissions=["microphone"])
            page = ctx.new_page()
            t0 = [time.time()]
            T = lambda: round(time.time() - t0[0], 2)  # noqa: E731
            page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
            page.on("console", lambda m: (errors.append(f"console.error: {m.text}") if m.type == "error" else
                                          events.append(f"{T():6.2f}s console: {m.text[:300]}") if m.type == "log" else None))
            def on_request(rq):
                if rq.url.endswith("/api/segment"):
                    reqs["segments"].append(T())
                    events.append(f"{T():6.2f}s -> POST /api/segment ({len(rq.post_data_buffer or b'')} B)")
                elif rq.url.endswith("/api/text-turn"):
                    reqs["turns"].append((T(), rq.post_data))
                    events.append(f"{T():6.2f}s -> POST /api/text-turn {rq.post_data[:400]}")
                elif rq.url.endswith("/api/turn"):
                    events.append(f"{T():6.2f}s -> POST /api/turn (OLD audio path!)")
            page.on("request", on_request)
            page.goto(f"http://127.0.0.1:{PORT}/#t={token}")
            if page.locator("#go").count():       # recognition in the browser is on: the download notice waits for a tap
                page.click("#go")
            page.wait_for_selector("#callBtn", timeout=10000)
            page.wait_for_function("() => document.querySelectorAll('#voice option').length > 1", timeout=10000)
            errors.clear()   # the 401 console line of the intentional first visit without cookie is not an error of the page
            page.select_option("#model", "haiku")
            page.evaluate("() => { window.__states = []; const o = document.getElementById('orb');"
                          "const rec = () => { const s = o.className.replace('orb','').trim(); const l = window.__states;"
                          "if (l[l.length-1] !== s) l.push(s); }; rec(); new MutationObserver(rec).observe(o, {attributes:true, attributeFilter:['class']}); }")
            th.start()
            page.click("#callBtn")
            t0[0] = time.time()                       # the fake mic starts reading its file now
            page.wait_for_function("() => document.getElementById('callBtn').textContent === 'Hang up'", timeout=10000)
            print(f"[{name}] call started; phrase = {page.get_attribute('#phrase', 'placeholder')!r}")

            def snap():
                return page.evaluate("() => ({orb: document.getElementById('orb').className.replace('orb','').trim(),"
                                     "hint: document.getElementById('accHint').textContent, bar: !document.getElementById('accBar').hidden,"
                                     "live: (document.querySelector('.msg.me.live .txt')||{}).textContent || null,"
                                     "sendDisabled: document.getElementById('sendBtn').disabled})")
            seen = []
            def watch(until, cond=None):
                """poll the page until `until` s since mic start; log every change of (orb, live, hint) ."""
                while T() < until:
                    s = snap()
                    key = (s["orb"], s["live"], s["hint"])
                    if not seen or seen[-1][0] != key:
                        seen.append((key, T()))
                        print(f"  {T():6.2f}s orb={s['orb']:9} bar={s['bar']!s:5} live={s['live']!r} hint={s['hint']!r}")
                    if cond and cond(s):
                        return s
                    time.sleep(0.15)
                return snap()

            marks = info["marks"]
            speech_end = marks[-1][2]
            if name == "pause":
                # (1) at the 3 s pause (just before part 2 starts) nothing may have been sent
                pause_probe = marks[1][1] - 0.3
                watch(pause_probe)
                s = snap()
                print(f"[pause] at {T():.1f}s (end of the 3 s pause): turns sent so far = {len(reqs['turns'])} (must be 0); "
                      f"segments uploaded = {len(reqs['segments'])}; live bubble = {s['live']!r}")
                assert not reqs["turns"], "turn was sent at the pause!"
                page.wait_for_selector(".msg.al", timeout=60000)
                print(f"[pause] reply bubble at {T():.1f}s (phrase ended at {speech_end:.1f}s in the file):", repr(page.inner_text(".msg.al .txt")))
            elif name == "midphrase":
                s = watch(speech_end + 8, cond=lambda s: bool(s["live"]) and s["live"] != "…")   # wait for the segment's STT
                time.sleep(0.5)
                s = snap()
                print(f"[midphrase] {T():.1f}s after start: turns sent = {len(reqs['turns'])} (must be 0); live bubble = {s['live']!r}")
                assert not reqs["turns"]
                assert s["live"] and "over for now" in s["live"].lower()
                page.click("#clearBtn")
                watch(T() + 7.5)
                print(f"[midphrase] after Clear + waiting past the timeout: turns sent = {len(reqs['turns'])} (must be 0); live bubble = {snap()['live']!r}")
                assert not reqs["turns"]
            elif name == "clear":
                s = watch(speech_end + 6, cond=lambda s: bool(s["live"]) and s["orb"] == "listening")
                page.click("#clearBtn")
                watch(T() + 7)
                print(f"[clear] turns sent = {len(reqs['turns'])} (must be 0); segment uploads = {len(reqs['segments'])}; live = {snap()['live']!r}")
                assert not reqs["turns"] and snap()["live"] is None
            elif name == "timeout":
                watch(speech_end + 8)           # logs the live bubble + the visible countdown hint during the silence
                page.wait_for_selector(".msg.al", timeout=90000)
                print(f"[timeout] reply at {T():.1f}s; speech ended at {speech_end:.1f}s:", repr(page.inner_text(".msg.al .txt")))
            elif name == "button":
                s = watch(speech_end + 12, cond=lambda s: bool(s["live"]) and s["orb"] == "listening" and "…" != s["live"])
                print(f"[button] live bubble before Send: {s['live']!r}; clicking Send at {T():.1f}s (turns so far {len(reqs['turns'])})")
                assert not reqs["turns"]
                t_click = T()
                page.click("#sendBtn")
                page.wait_for_selector(".msg.al", timeout=90000)
                print(f"[button] reply at {T():.1f}s ({T() - t_click:.1f}s after Send):", repr(page.inner_text(".msg.al .txt")))
            if name in ("pause", "timeout", "button"):
                page.wait_for_function("() => { const s = window.__states; return s.includes('speaking') && s[s.length-1]==='listening'; }", timeout=90000)
                lt = page.evaluate("() => window.__lastTurn || null")
                print(f"[{name}] page-side timing of the turn:", json.dumps(lt))
                print(f"[{name}] bubbles:", page.evaluate("() => Array.from(document.querySelectorAll('.msg')).map(m => m.className + ': ' + m.textContent)"))
            print(f"[{name}] state sequence:", " -> ".join(page.evaluate("window.__states")))
            for tt, body in reqs["turns"]:
                print(f"[{name}] text-turn POSTed at {tt:.1f}s: {body}")
            print(f"[{name}] segment uploads at:", reqs["segments"])
            page.click("#callBtn")
            b.close()
        stop.set()
        if cpu:
            vals = [v for _, v in cpu]
            speech = [v for t, v in cpu if t0[0] < t < t0[0] + info["total"]]
            print(f"[{name}] server CPU (% of one core, 4 cores = 400): mean {sum(vals)/len(vals):.0f}, max {max(vals):.0f}; "
                  f"during the call audio: mean {(sum(speech)/len(speech)) if speech else 0:.0f}")
        print("\n--- event log ---")
        print("\n".join(events))
        print("JS errors:", errors or "none")
        return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
