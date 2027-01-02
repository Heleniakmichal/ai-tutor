#!/usr/bin/env python3
"""Speech synthesis on the device (docs/adr/0009): the files, the sign-in notice, a turn answered with text only,
/api/speak, the report line, and the page with its decisions (under node, tests/device_voice_test.js). The synthesis
itself runs only in a browser and is not exercised here; the server tests use small stand-in files.

Run:  .venv/bin/python -m unittest tests/test_device_voice.py -v
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hermetic  # noqa: E402,F401

from ai_tutor import config, device_voice, tts_test  # noqa: E402
from ai_tutor import server as vcs  # noqa: E402
from test_server import ServerCase, fake_wav  # noqa: E402
from test_tts_test import fake_files as speed_test_files  # noqa: E402

LONG_OPENER = "Well, that sounds like a really lovely weekend, and I am glad you enjoyed it so much."


GPU = ["tts-test/lib/" + f for f in tts_test.GPU_RUNTIME]
LICENCE_URL = "https://example.invalid/LICENSE?a=1&b=2"


def fake_files(root: Path) -> Path:
    """The speed test's stand-in files plus the other voice styles; returns the manifest path."""
    manifest = speed_test_files(root)
    entries = json.loads(manifest.read_text())["files"]
    for name in ("F3", "M1", "M3"):
        dest, data = f"supertonic3/voice_styles/{name}.json", f"style {name}".encode()
        (root / dest).write_bytes(data)
        entries.append({"dest": dest, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    next(e for e in entries if e["dest"] == "supertonic3/LICENSE")["url"] = LICENCE_URL
    manifest.write_text(json.dumps({"files": entries}))
    return manifest


class TempFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ai-tutor-voice-files-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.manifest = fake_files(self.tmp)

    def load(self):
        return device_voice.load(self.tmp, self.manifest)


class FilesTests(TempFiles):
    def test_no_webgpu_files_needed_or_offered(self):
        for dest in GPU:
            (self.tmp / dest).unlink()
        info = self.load().info(0.95)
        urls = [f["url"] for f in info["files"]]
        self.assertFalse([u for u in urls if "asyncify" in u or "webgpu" in u])
        self.assertEqual(sorted(u.removeprefix(info["base"]) for u in urls if u.endswith(".wasm")),
                         ["lib/ort-wasm-simd-threaded.wasm"])
        self.assertFalse([u for u in urls if u.endswith((".mjs", "LICENSE")) or "voice_styles" in u])
        self.assertEqual(info["runtime"], {"module": "lib/ort.wasm.min.mjs", "mjs": "lib/ort-wasm-simd-threaded.mjs",
                                           "wasm": "lib/ort-wasm-simd-threaded.wasm"})

    def test_the_urls_are_the_speed_tests_so_nothing_is_downloaded_twice(self):
        call, page = self.load().info(0.95), tts_test.load(self.tmp, self.manifest).info(0.95)
        self.assertEqual(call["base"], page["base"])
        shared = {f["url"] for f in page["files"]}
        self.assertTrue({f["url"] for f in call["files"]} <= shared)
        self.assertIn(call["voices"]["F1"]["url"], shared)          # the same key: no "?v=" on the default voice

    def test_every_supertonic_voice_has_its_style(self):
        a = self.load()
        voices = a.info(0.95)["voices"]
        self.assertEqual(sorted(voices), ["F1", "F3", "M1", "M3"])
        for name, voice in voices.items():
            path = voice["url"].split("?")[0]
            self.assertEqual(a.lookup(path)[1].read_bytes()[:5], b"stand" if name == "F1" else b"style")
        self.assertRegex(voices["M1"]["url"], r"/model/voice_styles/M1\.json\?v=[0-9a-f]{8}$")

    def test_the_first_download(self):
        a = self.load()
        self.assertEqual(a.download_bytes(), sum(f["size"] for f in a.info(1)["files"]) + a.info(1)["voices"]["F1"]["size"])

    def test_missing_or_altered_files_are_refused(self):
        code = self.tmp / "stt-browser/lib/ort.wasm.min.mjs"
        code.write_bytes(code.read_bytes().upper())
        with self.assertRaisesRegex(device_voice.Unavailable, "not the pinned file"):
            self.load()
        code.unlink()
        with self.assertRaisesRegex(device_voice.Unavailable, "missing"):
            self.load()

    def test_on_by_default_and_easy_to_turn_off(self):
        with mock.patch.object(config, "MODELS_DIR", self.tmp), mock.patch.object(tts_test, "MANIFEST", self.manifest):
            assets, line = vcs.load_device_voice()
            self.assertTrue(assets and line.startswith("ok "), line)
            with mock.patch.object(config, "DEVICE_TTS", False):
                assets, line = vcs.load_device_voice()
            self.assertEqual((assets, "AI_TUTOR_DEVICE_TTS=0" in line), (None, True))
        with mock.patch.object(config, "MODELS_DIR", self.tmp / "nothing"), mock.patch.object(tts_test, "MANIFEST", self.manifest):
            assets, line = vcs.load_device_voice()
        self.assertEqual((assets, line.startswith("info ")), (None, True), line)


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

    def test_a_call_says_which_voice_it_used_and_why(self):
        self.assertEqual(self.line({"ev": "call", "path": "mixed", "why": "downloading,slow", "steps": 5,
                                    "device_replies": 2, "server_replies": 1, "mixed_replies": 0}),
                         "device voice ev=call path=mixed why=downloading,slow steps=5 device_replies=2 server_replies=1 "
                         "mixed_replies=0")
        line = self.line({"ev": "call", "path": "SECRET", "why": "slow,SECRET\nx=1"})
        self.assertEqual(line, "device voice ev=call path=? why=slow,?")
        self.assertEqual(self.line({"ev": "off", "code": "memory"}), "device voice ev=off code=memory")

    def test_every_word_the_page_uses_for_why_is_known(self):
        js = (ROOT / "web" / "device-voice.js").read_text(encoding="utf-8")
        table = js[js.index("var WHY = {"):js.index("var because")]
        used = set(re.findall(r"(\w+): '", table))
        used |= {"loading", "downloading", "voice", "waiting", "weak", "consent", "unsupported", "unavailable"}
        self.assertEqual(used - set(device_voice.WHY), set())

    def test_not_a_report(self):
        for bad in (b"", b"[]", b"{}", b'{"ev":"x"}', b'{"ev":"reply","steps":"five"}', b'{"ev":"reply","synth_ms":3}',
                    b'{"ev":"reply","gap_ms":1e999}', b'{"ev":"call","why":["slow"]}', b"[" * 2000):
            with self.subTest(bad=bad[:30]):
                self.assertRaises(ValueError, device_voice.report_line, bad)


class FeatureOffTests(ServerCase):
    def test_nothing_new_is_served_and_the_header_is_ignored(self):
        self.assertEqual(self.req("GET", "/api/device-voice", headers=self.bearer())[0], 404)
        for path in ("/api/speak", "/api/device-voice-report"):
            self.assertEqual(self.req("POST", path, b'{"ev":"load","text":"Hi."}', self.bearer())[0], 404, path)
        _, r, data = self.req("GET", "/", headers=self.bearer())
        self.assertIn(b'<meta name="tutor-tts" content="0">', data)
        self.assertIsNone(r.getheader("Cross-Origin-Embedder-Policy"))
        _, _, data = self.req("GET", "/", headers={"Accept": "text/html"})
        self.assertNotIn(b"tutor's voice", data)
        self.assertIn(b'data-voice=""', data)
        st, _, data = self.req("POST", "/api/text-turn", b'{"text":"hello there"}',
                               self.bearer({"Content-Type": "application/json", "X-Device-Voice": "1"}))
        events = [json.loads(x) for x in data.splitlines()]
        self.assertIn("audio", [e["type"] for e in events])
        self.assertNotIn("voice", events[0])


class DeviceVoiceServerTests(ServerCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.files = Path(tempfile.mkdtemp(prefix="ai-tutor-voice-files-"))
        cls.manifest = fake_files(cls.files)
        cls.app.tts_assets = device_voice.load(cls.files, cls.manifest)

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(cls.files, ignore_errors=True)

    def setUp(self):
        super().setUp()
        self.spoken: list[str] = []
        self.app.tts = lambda text: self.spoken.append(text) or fake_wav(text)
        self.app.owner_space.speaks.times.clear()
        self.app.owner_space.voice_reports.times.clear()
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
            self.assertTrue(self.app.speak_allowed(self.app.owner_space))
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
            self.app.voice_report_allowed(self.app.owner_space)
        self.assertEqual(self.post("/api/device-voice-report", body)[0], 429)

    def sign_in_page(self, default_voice):
        with mock.patch.object(vcs.tts, "default_voice", lambda: vcs.tts._BY_ID[default_voice]):
            st, _, data = self.req("GET", "/", headers={"Accept": "text/html"})
        return st, data.decode()

    def test_no_download_is_announced_when_the_default_voice_is_only_on_the_server(self):
        _, page = self.sign_in_page("kokoro:af_heart")
        self.assertNotIn("tutor's voice", page)
        self.assertIn('data-voice=""', page)              # so the call page shows size and licence before any download

    def test_the_sign_in_page_announces_size_and_licence_before_entry(self):
        st, page = self.sign_in_page("supertonic:F1")
        self.assertEqual(st, 401)
        self.assertRegex(page, r"downloads about \d+ MB once for the tutor's voice")
        self.assertIn(f'<a href="{LICENCE_URL.replace("&", "&amp;")}" target="_blank"', page)
        self.assertIn("use restrictions apply to you", page)
        self.assertIn("You can talk when both downloads are done and loaded.", page)
        self.assertIn('<button id="go" type="button" hidden>Continue</button>', page)
        self.assertIn(f'data-voice="{self.app.tts_assets.tag}"', page)
        self.assertIn("localStorage.setItem('alcall.dvSeen',v)", page)

    def test_the_files_need_the_sign_in_and_the_page_is_isolated(self):
        st, r, data = self.req("GET", "/api/device-voice", headers=self.bearer())
        info = json.loads(data)
        self.assertEqual(st, 200)
        for url in [info["base"] + info["runtime"]["module"], info["voices"]["M1"]["url"]] + [f["url"] for f in info["files"]]:
            self.assertEqual(self.req("GET", url)[0], 401, url)
            st, r, data = self.req("GET", url, headers=self.bearer())
            self.assertEqual((st, len(data)), (200, int(r.getheader("Content-Length"))), url)
        _, r, data = self.req("GET", "/", headers=self.bearer())
        self.assertIn(b'<meta name="tutor-tts" content="1">', data)
        self.assertEqual(r.getheader("Cross-Origin-Embedder-Policy"), "require-corp")
        _, r, _ = self.req("GET", "/tts-test-worker.js", headers=self.bearer())
        self.assertIn("'wasm-unsafe-eval'", r.getheader("Content-Security-Policy"))

    def test_the_speed_test_page_still_gets_its_webgpu_files_under_the_same_urls(self):
        with mock.patch.object(config, "MODELS_DIR", self.files), mock.patch.object(tts_test, "MANIFEST", self.manifest):
            self.app._tts_test = None
            base = self.app.tts_assets.prefix
            st, _, data = self.req("GET", base + "lib/ort-wasm-simd-threaded.asyncify.wasm", headers=self.bearer())
            self.assertEqual((st, data[:8]), (200, b"stand-in"))
            self.app._tts_test = None

    def test_the_script_needs_sign_in(self):
        self.assertEqual(self.req("GET", "/device-voice.js")[0], 401)
        st, _, data = self.req("GET", "/device-voice.js", headers=self.bearer())
        self.assertEqual(st, 200)
        self.assertIn(b"TutorDeviceVoice", data)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class PageTests(unittest.TestCase):
    def test_the_call_page_with_speech_synthesis_on_the_device(self):
        r = subprocess.run([shutil.which("node"), str(ROOT / "tests" / "device_voice_test.js")], capture_output=True,
                           text=True, timeout=200)
        self.assertEqual(r.returncode, 0, r.stdout[:20000] + r.stderr)
        self.assertRegex(r.stdout, r"\ndevice voice page ok \d\d\n")
        # everything the page reported in those calls is a report the server takes, with no unknown word in it
        reports = json.loads(next(x for x in r.stdout.splitlines() if x.startswith("REPORTS "))[8:])
        self.assertGreater(len(reports), 20)
        for report in reports:
            line = device_voice.report_line(json.dumps(report).encode())
            self.assertNotIn("?", line, report)


if __name__ == "__main__":
    unittest.main()
