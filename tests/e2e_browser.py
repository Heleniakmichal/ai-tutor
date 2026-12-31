#!/usr/bin/env python3
"""Headless-Chromium smoke test of the REAL page against a RUNNING ai-tutor server.

Uses Chromium's fake microphone fed with a Piper-spoken question, so it exercises login via
URL fragment, cookie exchange, Call tap, getUserMedia, VAD, MediaRecorder upload, NDJSON
streaming, WebAudio playback and the return to "listening". Uses the real agent (one model
turn). It does NOT prove anything about a real phone, iOS Safari or a real microphone.

Optional (not part of the unit tests). Needs playwright + a chromium (`pip install playwright && playwright install
chromium`) in the python that runs this script, and the project venv path in AI_TUTOR_PYTHON (default .venv/bin/python):
    AI_TUTOR_PORT=8766 AI_TUTOR_STATE_DIR=/tmp/tutor-test python3 tests/e2e_browser.py "What is the tallest mountain in the world?"
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
PORT = int(os.environ.get("AI_TUTOR_PORT", "8765"))
STATE = Path(os.environ.get("AI_TUTOR_STATE_DIR") or ROOT / "state")   # state dir of the server under test
STATES_JS = """
() => { window.__states = []; const o = document.getElementById('orb');
  const rec = () => { const s = o.className.replace('orb','').trim(); const l = window.__states;
     if (l[l.length-1] !== s) l.push(s); };
  rec(); new MutationObserver(rec).observe(o, {attributes:true, attributeFilter:['class']}); }
"""


def main() -> int:
    question = sys.argv[1] if len(sys.argv) > 1 else "What is the tallest mountain in the world?"
    token = (STATE / "voice-call-token").read_text().strip()
    venv_py = Path(os.environ.get("AI_TUTOR_PYTHON") or ROOT / ".venv/bin/python")
    with tempfile.TemporaryDirectory(prefix="ai-tutor-browser-e2e-") as td:
        td = Path(td)
        # Piper (project venv) -> padded WAV for Chromium's fake mic: 1.5 s silence, speech, 6 s silence.
        subprocess.run([str(venv_py), "-c",
                        "import sys;sys.path.insert(0,'src');from ai_tutor import server as v, tts;"
                        "p=[x.id for x in tts.available_voices() if x.engine=='piper'] or [x.id for x in tts.available_voices()];"
                        "open(sys.argv[1],'wb').write(v.tts_wav(sys.argv[2],p[0])[0])", str(td / "q.wav"), question],
                       cwd=ROOT, check=True, capture_output=True)
        ffmpeg = subprocess.check_output(
            [str(venv_py), "-c", "import sys;sys.path.insert(0,'src');from ai_tutor import stt;print(stt.ffmpeg_exe())"],
            cwd=ROOT, text=True, stderr=subprocess.DEVNULL).strip().splitlines()[-1]
        subprocess.run([ffmpeg, "-nostdin", "-loglevel", "error", "-y", "-i", str(td / "q.wav"),
                        "-af", "adelay=1500|1500,apad=pad_dur=6", "-ar", "48000", "-ac", "1", str(td / "mic.wav")], check=True)
        errors: list[str] = []
        with sync_playwright() as p:
            b = p.chromium.launch(args=[
                "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                f"--use-file-for-fake-audio-capture={td}/mic.wav%noloop", "--autoplay-policy=no-user-gesture-required",
            ])
            ctx = b.new_context(viewport={"width": 390, "height": 800}, permissions=["microphone"])
            page = ctx.new_page()
            page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
            page.on("console", lambda m: errors.append(f"console.{m.type}: {m.text}") if m.type == "error" else None)
            t0 = time.time()
            r = page.goto(f"http://127.0.0.1:{PORT}/")
            print("1. first visit without token ->", r.status, "(login stub, expected 401)")
            page.goto(f"http://127.0.0.1:{PORT}/#t={token}")
            if page.locator("#go").count():       # recognition in the browser is on: the download notice waits for a tap
                page.click("#go")
            page.wait_for_selector("#callBtn", timeout=10000)
            print("2. after fragment exchange -> page loaded:", page.title(), "| url now:", page.url.split("#")[0],
                  "| fragment cleared:", "#" not in page.url)
            errors.clear()  # the 401 console error above is the intentional unauthenticated first visit
            page.wait_for_function("() => document.querySelectorAll('#voice option').length > 1", timeout=10000)
            page.evaluate("document.getElementById('opts').open = true")     # phone width: the options start closed
            print("   heading:", repr(page.inner_text("h1")), "| context button visible:", page.is_visible("#newsBtn"),
                  "| interview option:", repr(page.inner_text("#mode option[value=interview]")))
            print("   model default:", page.input_value("#model"), "| models:",
                  page.eval_on_selector_all("#model option", "o => o.map(x => x.value)"))
            print("   mode default:", page.input_value("#mode"), "| voices:",
                  page.eval_on_selector_all("#voice option", "o => o.map(x => x.value)"),
                  "| voice default:", page.input_value("#voice"))
            if os.environ.get("AL_E2E_PICK_MODE"):
                page.select_option("#mode", os.environ["AL_E2E_PICK_MODE"])
            if os.environ.get("AL_E2E_PICK_MODEL"):
                page.select_option("#model", os.environ["AL_E2E_PICK_MODEL"])
                page.reload()                       # the choice must survive a reload (localStorage)
                page.wait_for_selector("#callBtn", timeout=10000)
                page.evaluate("document.getElementById('opts').open = true")
                print("   model after reload (remembered per browser):", page.input_value("#model"))
                page.wait_for_function("() => document.querySelectorAll('#voice option').length > 1", timeout=10000)
            if os.environ.get("AL_E2E_PICK_VOICE"):
                page.select_option("#voice", os.environ["AL_E2E_PICK_VOICE"])
            sent: dict = {}
            page.on("request", lambda rq: sent.update(rq.headers) if rq.url.endswith("/api/turn") else None)
            page.evaluate(STATES_JS)
            page.click("#callBtn")
            page.wait_for_function("() => document.getElementById('callBtn').textContent === 'Hang up'", timeout=10000)
            print("3. tapped Call; button text:", page.inner_text("#callBtn"))
            page.wait_for_selector(".msg.me", timeout=40000)
            print(f"4. my transcript appeared after {time.time() - t0:.1f}s:", repr(page.inner_text(".msg.me .txt")))
            page.wait_for_selector(".msg.al", timeout=90000)
            print("5. tutor bubble:", repr(page.inner_text(".msg.al .txt")))
            # wait until playback finished and we are listening again
            page.wait_for_function("() => { const s = window.__states; return s.includes('speaking') && s[s.length-1]==='listening'; }",
                                   timeout=90000)
            print("   /api/turn headers sent by the page: X-Mode =", sent.get("x-mode"), "| X-Model =", sent.get("x-model"),
                  "| X-Voice =", sent.get("x-voice"))
            print("   tutor bubble label:", repr(page.inner_text(".msg.al small")), "| call notice:", repr(page.inner_text(".msg.sys")))
            print("6. state sequence:", " -> ".join(page.evaluate("window.__states")))
            page.click("#muteBtn")
            print("7. mute button ->", page.inner_text("#muteBtn"), "| orb:", page.get_attribute("#orb", "class"))
            page.click("#muteBtn")
            page.click("#callBtn")
            print("8. hung up; orb:", page.get_attribute("#orb", "class"), "| log tail:", page.inner_text(".msg.sys:last-child"))
            b.close()
        print("JS errors:", errors or "none")
        return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
