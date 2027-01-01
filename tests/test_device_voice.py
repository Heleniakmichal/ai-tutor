#!/usr/bin/env python3
"""Voice on this device (experimental): a turn answered with text only, /api/speak, the report line, and the page (under
node, tests/device_voice_test.js). The synthesis itself runs only in a browser and is not exercised here.

Run:  .venv/bin/python -m unittest tests/test_device_voice.py -v
"""
from __future__ import annotations

import contextlib
import io
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hermetic  # noqa: E402,F401

from ai_tutor import device_voice  # noqa: E402
from ai_tutor import server as vcs  # noqa: E402
from test_server import ServerCase, fake_wav  # noqa: E402

LONG_OPENER = "Well, that sounds like a really lovely weekend, and I am glad you enjoyed it so much."


class ReportLineTests(unittest.TestCase):
    def line(self, obj):
        return device_voice.report_line(json.dumps(obj).encode())

    def test_a_reply_is_one_line_of_numbers(self):
        self.assertEqual(self.line({"ev": "reply", "steps": 5, "pieces": 2, "first_sound_ms": 4210.0, "gap_ms": 900,
                                    "synth_ms": [4000, 6000], "audio_ms": [2900, 6100], "threads": 3, "cold": 0,
                                    "fallback": 0, "interrupted": 0, "hidden": 0}),
                         "device voice ev=reply steps=5 pieces=2 first_sound_ms=4210 gap_ms=900 synth_ms=4000,6000 "
                         "audio_ms=2900,6100 threads=3 cold=0 fallback=0 interrupted=0 hidden=0")

    def test_nothing_else_reaches_the_log(self):
        line = self.line({"ev": "error", "stage": "SECRET", "code": "x\nforged", "text": "SECRET", "steps": 10 ** 30,
                          "synth_ms": [-5] * 100})
        self.assertNotIn("SECRET", line)
        self.assertNotIn("\n", line)
        self.assertIn("stage=? code=? steps=32", line)
        self.assertEqual(line.split("synth_ms=")[1].split(","), ["0"] * device_voice.MAX_PIECES)

    def test_not_a_report(self):
        for bad in (b"", b"[]", b"{}", b'{"ev":"x"}', b'{"ev":"reply","steps":"five"}', b'{"ev":"reply","synth_ms":3}',
                    b'{"ev":"reply","gap_ms":1e999}', b"[" * 2000):
            with self.subTest(bad=bad[:30]):
                self.assertRaises(ValueError, device_voice.report_line, bad)


class DeviceVoiceServerTests(ServerCase):
    def setUp(self):
        super().setUp()
        self.spoken: list[str] = []
        self.app.tts = lambda text: self.spoken.append(text) or fake_wav(text)
        self.app._speaks.clear()
        self.app._voice_reports.clear()
        self.old_agent = self.app.agent

    def tearDown(self):
        self.app.agent = self.old_agent

    def turn(self, headers=None, chunks=(LONG_OPENER,)):
        self.app.agent = lambda text, mode, ping=None: iter(chunks)
        out = io.StringIO()
        with contextlib.redirect_stderr(out):
            st, _, data = self.req("POST", "/api/text-turn", body=b'{"text":"hello there"}',
                                   headers=self.bearer({"Content-Type": "application/json", **(headers or {})}))
        self.assertEqual(st, 200)
        return [json.loads(x) for x in data.decode().splitlines() if x.strip()], out.getvalue()

    def post(self, path, obj, headers=None, signed_in=True):
        h = {"Content-Type": "application/json", **(headers or {})}
        out = io.StringIO()
        with contextlib.redirect_stderr(out):
            st, r, data = self.req("POST", path, body=json.dumps(obj).encode(), headers=self.bearer(h) if signed_in else h)
        return st, r, data, out.getvalue()

    def test_without_the_header_the_protocol_is_what_it_was(self):
        # any value but "1" is not the header
        for headers in (None, {"X-Device-Voice": "0"}):
            with self.subTest(headers=headers):
                self.spoken.clear()
                events, logged = self.turn(headers)
                split = vcs.speakable_sentences(LONG_OPENER, vcs.tts.resolve(None))     # the server voice's cut
                self.assertEqual([e["type"] for e in events],
                                 ["transcript", "state"] + ["reply", "audio"] * len(split) + ["done"])
                self.assertEqual(sorted(events[0]), ["conversation", "effort", "model", "text", "type"])
                replies = [e for e in events if e["type"] == "reply"]
                self.assertEqual([sorted(e) for e in replies], [["seq", "spoken", "text", "type"]] * len(split))
                self.assertEqual([e["text"] for e in replies], split)
                self.assertEqual(self.spoken, split)
                self.assertNotEqual(events[-1]["timings"]["voice"], "device")
                self.assertNotIn("voice=device", logged)

    def test_with_the_header_text_only_and_a_short_first_piece(self):
        events, logged = self.turn({"X-Device-Voice": "1"})
        self.assertEqual([e["type"] for e in events], ["transcript", "state", "reply", "reply", "done"])
        self.assertEqual(events[0]["voice"], "device")
        self.assertEqual([(e["seq"], e["text"], e["spoken"]) for e in events[2:4]],
                         [(0, "Well, that sounds like a really lovely weekend,", True),
                          (1, "and I am glad you enjoyed it so much.", True)])
        self.assertEqual(self.spoken, [])                                   # the server synthesised nothing
        self.assertEqual((events[-1]["timings"]["voice"], events[-1]["timings"]["sentences"]), ("device", 2))
        self.assertIn("voice=device", logged)

    def test_only_what_the_server_would_say_is_marked_spoken(self):
        sentence = "This is a rather ordinary sentence about the weather today. "
        events, _ = self.turn({"X-Device-Voice": "1"}, chunks=(sentence * 20,))
        replies = [e for e in events if e["type"] == "reply"]
        said = sum(len(e["text"]) for e in replies if e["spoken"])
        self.assertTrue(0 < said <= vcs.MAX_SPOKEN_CHARS + len(sentence), said)
        self.assertFalse(replies[-1]["spoken"])

    def test_speak_one_sentence(self):
        st, r, data, logged = self.post("/api/speak", {"text": "Only this SECRET sentence."})
        self.assertEqual((st, r.getheader("Content-Type"), data[:4]), (200, "audio/wav", b"RIFF"))
        self.assertEqual(self.spoken, ["Only this SECRET sentence."])
        self.assertNotIn("SECRET", logged)

    def test_speak_limits(self):
        body = {"text": "Hello."}
        self.assertEqual(self.post("/api/speak", body, signed_in=False)[0], 401)
        self.assertEqual(self.post("/api/speak", body, {"Origin": "https://evil.example"})[0], 403)
        for bad in ({}, {"text": 5}, {"text": "..."}, []):
            self.assertEqual(self.post("/api/speak", bad)[0], 400, bad)
        self.assertEqual(self.post("/api/speak", {"text": "a" * (device_voice.MAX_SPEAK_CHARS + 1)})[0], 413)
        self.assertEqual(self.post("/api/speak", {"text": "a" * device_voice.MAX_SPEAK_BODY})[0], 413)
        self.assertEqual(self.spoken, [])
        for _ in range(device_voice.SPEAK_PER_MINUTE):
            self.assertTrue(self.app.speak_allowed())
        self.assertEqual(self.post("/api/speak", body)[0], 429)

    def test_speak_says_when_synthesis_fails(self):
        def broken(text):
            raise vcs.VoiceError("no voice")

        self.app.tts = broken
        st, _, data, _ = self.post("/api/speak", {"text": "Hello."})
        self.assertEqual((st, json.loads(data)), (503, {"error": "speech synthesis failed"}))

    def test_report(self):
        body = {"ev": "load", "load_ms": 5300, "threads": 3}
        st, _, _, logged = self.post("/api/device-voice-report", body)
        self.assertEqual(st, 200)
        self.assertIn("[ai-tutor] device voice ev=load load_ms=5300 threads=3\n", logged)
        self.assertEqual(self.post("/api/device-voice-report", body, signed_in=False)[0], 401)
        self.assertEqual(self.post("/api/device-voice-report", body, {"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.post("/api/device-voice-report", {"ev": "other"})[0], 400)
        self.assertEqual(self.post("/api/device-voice-report", {"ev": "reply", "x": "a" * 3000})[0], 413)
        for _ in range(device_voice.REPORTS_PER_MINUTE):
            self.app.voice_report_allowed()
        self.assertEqual(self.post("/api/device-voice-report", body)[0], 429)

    def test_the_script_needs_sign_in(self):
        self.assertEqual(self.req("GET", "/device-voice.js")[0], 401)
        st, _, data = self.req("GET", "/device-voice.js", headers=self.bearer())
        self.assertEqual(st, 200)
        self.assertIn(b"TutorDeviceVoice", data)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class PageTests(unittest.TestCase):
    def test_the_call_page_with_the_voice_on_this_device(self):
        r = subprocess.run([shutil.which("node"), str(ROOT / "tests" / "device_voice_test.js")], capture_output=True,
                           text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.count("\nok   ") + r.stdout.startswith("ok   "), 14, r.stdout)


if __name__ == "__main__":
    unittest.main()
