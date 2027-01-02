#!/usr/bin/env python3
"""The recognition comparison page (/stt-test): the file allowlist, sign-in and headers, the report line, and (under node)
how word errors are counted. Recognition itself runs only in a browser and is not exercised here; the server tests use
small stand-in files, so they need no download.

Run:  .venv/bin/python -m unittest tests/test_stt_test.py -v
"""
from __future__ import annotations

import contextlib
import hashlib
import http.client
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

from ai_tutor import config, stt, stt_test  # noqa: E402
from ai_tutor import server as vcs  # noqa: E402
from test_server import ServerCase  # noqa: E402

DESTS = list(stt_test.wanted().values())
NODE = shutil.which("node")


def fake_files(root: Path) -> Path:
    """Stand-in files and a manifest for them; returns the manifest path."""
    entries = []
    for dest in DESTS:
        data = f"stand-in for {dest}".encode()
        (root / dest).parent.mkdir(parents=True, exist_ok=True)
        (root / dest).write_bytes(data)
        entries.append({"dest": dest, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    manifest = root / "manifest.json"
    manifest.write_text(json.dumps({"files": entries}))
    return manifest


class FilesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ai-tutor-stt-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.manifest = fake_files(self.tmp)

    def load(self):
        return stt_test.load(self.tmp, self.manifest)

    def test_only_listed_files_are_served(self):
        a = self.load()
        self.assertEqual(len(a.files), len(stt_test.LIB) + 3 * len(stt_test.MODEL_FILES))
        self.assertIsNotNone(a.lookup(a.prefix + "small/encoder.ort"))
        for rel in ("", "small/../manifest.json", "../manifest.json", "large/encoder.ort", "lib/index.js"):
            self.assertIsNone(a.lookup(a.prefix + rel), rel)
        self.assertIsNone(a.lookup("/stt-test/other/small/encoder.ort"))

    def test_info(self):
        info = self.load().info()
        self.assertEqual([(m["id"], m["arch"]) for m in info["models"]], [("tiny", 2), ("small", 4), ("medium", 5)])
        self.assertEqual(info["sentences"], list(stt_test.SENTENCES))
        self.assertEqual(len(info["sentences"]), 20)
        urls = [f["url"] for f in info["files"]]
        self.assertTrue(all(u.startswith(info["base"]) for u in urls))
        self.assertFalse([u for u in urls if u.endswith((".js", ".mjs"))])
        self.assertIn(info["base"] + "lib/moonshine.wasm", urls)
        self.assertEqual(len(urls), 1 + 3 * len(stt_test.MODEL_FILES))
        self.assertEqual(sum(f["size"] for f in info["files"]),
                         sum(m["bytes"] for m in info["models"])
                         + self.load().files["lib/moonshine.wasm"][1])

    def test_the_sentences_cover_the_interview_words(self):
        text = " ".join(stt_test.SENTENCES)
        for word in ("AI architect", "PWA", "Core Web Vitals", "OpenTelemetry", "Latency", "Observability",
                     "evaluation", "Magento", "Next.js", "..."):
            self.assertIn(word, text)

    def test_altered_code_wrong_size_and_missing_files_are_refused(self):
        code = self.tmp / "stt-test/lib/moonshine.mjs"
        good = code.read_bytes()
        code.write_bytes(good.upper())
        with self.assertRaisesRegex(stt_test.Unavailable, "not the pinned file"):
            self.load()
        code.write_bytes(b"short")
        with self.assertRaisesRegex(stt_test.Unavailable, "wrong size"):
            self.load()
        code.unlink()
        with self.assertRaisesRegex(stt_test.Unavailable, "missing"):
            self.load()

    def test_the_real_manifest_lists_every_file_pinned(self):
        m = json.loads(stt_test.MANIFEST.read_text(encoding="utf-8"))
        entries = {f["dest"]: f for f in m["files"]}
        self.assertEqual([d for d in DESTS if d not in entries], [])
        self.assertFalse(m["sets"][stt_test.SET]["default"])
        self.assertEqual(sorted(d for d, f in entries.items() if f["set"] == stt_test.SET), sorted(DESTS))
        for dest in DESTS:
            self.assertRegex(entries[dest]["sha256"], "^[0-9a-f]{64}$")
            self.assertRegex(entries[dest]["url"], r"^https://(cdn\.jsdelivr\.net/npm/@moonshine-ai/moonshine-wasm@0\.1\.6/"
                                                   r"|download\.moonshine\.ai/model/)")

    def test_the_deploy_script_fetches_the_files(self):
        self.assertIn("--only stt-test", (ROOT / "scripts" / "deploy-vps.sh").read_text(encoding="utf-8"))

    def test_the_service_worker_leaves_the_downloads_alone(self):
        self.assertIn("path.indexOf('/stt-test/') === 0", (ROOT / "web" / "sw.js").read_text(encoding="utf-8"))


class ReportTests(unittest.TestCase):
    def line(self, owner=True, **fields):
        account = "owner" if owner else "guest"
        return stt_test.report_line(json.dumps({"account": account, **fields}).encode(), account, owner)

    def test_a_take(self):
        self.assertEqual(
            self.line(ev="take", model="small", voice=1, n=11, errors=2, words=12, wait_ms=1234.6, settled_ms=400,
                      proc_ms=900, audio_s=6.138, behind_ms=0, segments=1, hidden=0, os="android", browser="brave",
                      major=142, cores=8, mem_gb=8, text="Our Core Web Vitals improved."),
            "stt test ev=take model=small voice=1 n=11 errors=2 words=12 wait_ms=1234 settled_ms=400 proc_ms=900 "
            'audio_s=6.14 behind_ms=0 segments=1 hidden=0 os=android browser=brave major=142 cores=8 mem_gb=8 '
            'text="Our Core Web Vitals improved."')

    def test_only_listed_words_clamped_numbers_and_plain_text_reach_the_log(self):
        line = self.line(ev="take", model="a\nforged", n=99, cores=-5, message="free text", recording="x",
                         text='one" two=3\nstt test ev=done \x1b[31m ' + "z" * 400)
        self.assertNotIn("\n", line)
        self.assertNotIn("\x1b", line)
        self.assertTrue(line.startswith('stt test ev=take model=? n=20 cores=0 text="one? two?3 stt test ev?done ?'))
        self.assertEqual(line.count('"'), 2)
        self.assertLessEqual(len(line.split('text="')[1]), stt_test.MAX_TEXT + 1)
        self.assertNotIn("free text", line)

    def test_text_only_with_a_numbered_take(self):
        self.assertNotIn("secret", self.line(ev="error", n=1, text="secret"))
        self.assertNotIn("secret", self.line(ev="take", model="base", text="secret"))
        self.assertNotIn("secret", self.line(ev="take", model="base", n=0, text="secret"))

    def test_another_user_logs_numbers_only(self):
        self.assertEqual(self.line(owner=False, ev="take", model="base", n=1, errors=2, text="what I said"),
                         "stt test user=other ev=take model=base n=1 errors=2")

    def test_a_report_of_another_sign_in_is_refused(self):
        for account in ("guest", None, ["owner"]):
            body = json.dumps({"ev": "take", "n": 1, "text": "x", "account": account}).encode()
            with self.subTest(account=account), self.assertRaises(stt_test.OtherAccount):
                stt_test.report_line(body, "owner", True)

    def test_the_set_the_microphone_and_the_server_row(self):
        self.assertEqual(self.line(ev="record", mic="phone", n=3, rate=48000, echo=1, noise=0, gain=1,
                                   mime="audio/webm;codecs=opus", label="Pixel Buds", deviceId="abc"),
                         "stt test ev=record mic=phone n=3 rate=48000 echo=1 noise=0 gain=1 mime=audio/webm;codecs=opus")
        self.assertEqual(self.line(ev="take", model="server", mic="bluetooth", n=1, errors=1, words=4, text="Yes."),
                         'stt test ev=take model=server mic=bluetooth n=1 errors=1 words=4 text="Yes."')
        self.assertEqual(self.line(ev="record", mic="Mic of Anna", mime='audio/mp4; codecs="mp4a.40.2"'),
                         "stt test ev=record mic=? mime=audio/mp4;codecs=mp4a.40.2")
        for mime in ("audio/webm text=x", 'x"\nstt test', ["audio/webm"], "audio/" + "a" * 50):
            self.assertEqual(self.line(ev="record", mime=mime), "stt test ev=record mime=?", mime)

    def test_the_page_offers_the_same_microphones(self):
        page = (ROOT / "web" / "stt-test.html").read_text(encoding="utf-8")
        self.assertEqual(tuple(re.findall(r'<option value="([a-z]+)"', page)), stt_test.MICS)

    def test_not_a_report(self):
        mine = b'{"account":"owner","ev":"take",'      # the right account: refused for what else they hold
        for body in (b"", b"[]", b"{}", b'{"ev":"other"}', b'{"ev":["take"]}', mine + b'"n":"x"}',
                     mine + b'"audio_s":NaN}', mine + b'"words":Infinity}', mine + b'"n":1,"text":["a"]}',
                     b"[" * 5000):
            with self.subTest(body=body[:60]), self.assertRaises(ValueError):
                stt_test.report_line(body, "owner", True)


class ServedTests(ServerCase):
    def setUp(self):
        super().setUp()
        self.tmp = Path(tempfile.mkdtemp(prefix="ai-tutor-stt-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        manifest = fake_files(self.tmp)
        for patch in (mock.patch.object(config, "MODELS_DIR", self.tmp), mock.patch.object(stt_test, "MANIFEST", manifest)):
            patch.start()
            self.addCleanup(patch.stop)
        self.app._stt_test = None
        self.app.owner_space.stt_test_reports.times.clear()

    def info(self):
        st, _, data = self.req("GET", "/api/stt-test", headers=self.bearer())
        self.assertEqual(st, 200)
        return json.loads(data)

    def test_everything_needs_the_sign_in(self):
        base = self.info()["base"]
        paths = [("GET", p) for p in stt_test.STATIC_ROUTES] + [
            ("GET", "/api/stt-test"), ("GET", base + "small/encoder.ort"), ("GET", base + "lib/moonshine.mjs"),
            ("POST", "/api/stt-test-result"), ("POST", "/api/stt-test-reference")]
        for method, path in paths:
            with self.subTest(path=path):
                st, _, _ = self.req(method, path, body=b'{"ev":"take"}' if method == "POST" else None)
                self.assertEqual(st, 401)

    def test_page_headers_and_eval_only_for_the_two_workers(self):
        base = self.info()["base"]
        for path in stt_test.STATIC_ROUTES:
            with self.subTest(path=path):
                st, r, _ = self.req("GET", path, headers=self.bearer())
                self.assertEqual(st, 200)
                self.assertEqual(r.getheader("Cross-Origin-Embedder-Policy"), "require-corp")
                self.assertEqual("'unsafe-eval'" in r.getheader("Content-Security-Policy"), path == "/stt-test-worker.js")
        for rel, allowed in (("lib/moonshine.mjs", True), ("lib/module.js", False), ("lib/transcriber.js", False)):
            with self.subTest(rel=rel):
                st, r, _ = self.req("GET", base + rel, headers=self.bearer())
                self.assertEqual((st, r.getheader("Content-Type")), (200, "text/javascript; charset=utf-8"))
                self.assertEqual("'unsafe-eval'" in r.getheader("Content-Security-Policy"), allowed)
                self.assertEqual(r.getheader("Cross-Origin-Embedder-Policy"), "require-corp")
        for path in ("/", "/app.js", "/tts-test", "/tts-test-worker.js"):
            _, r, _ = self.req("GET", path, headers=self.bearer())
            self.assertNotIn("'unsafe-eval'", r.getheader("Content-Security-Policy"), path)

    def test_the_call_page_is_unchanged(self):
        _, r, data = self.req("GET", "/", headers=self.bearer())
        self.assertIsNone(r.getheader("Cross-Origin-Embedder-Policy"))      # recognition on the device is off here
        self.assertNotIn(b"stt-test", data)

    def test_files(self):
        base = self.info()["base"]
        st, r, data = self.req("GET", base + "medium/decoder_kv.ort", headers=self.bearer())
        self.assertEqual((st, data), (200, b"stand-in for stt-test/medium/decoder_kv.ort"))
        self.assertEqual(r.getheader("Content-Length"), str(len(data)))
        self.assertEqual(r.getheader("Cache-Control"), "no-store")
        _, r, _ = self.req("GET", base + "lib/moonshine.wasm", headers=self.bearer())
        self.assertEqual(r.getheader("Content-Type"), "application/wasm")
        self.assertEqual(self.req("GET", base + "lib/index.js", headers=self.bearer())[0], 404)

    def test_missing_files_are_said_and_a_later_download_is_enough(self):
        path = self.tmp / "stt-test/small/encoder.ort"
        data = path.read_bytes()
        path.unlink()
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            st, _, body = self.req("GET", "/api/stt-test", headers=self.bearer())
        self.assertEqual((st, json.loads(body)), (503, {"error": "the files are not on the server"}))
        path.write_bytes(data)
        self.info()

    def post(self, body, headers=None):
        out = io.StringIO()
        with contextlib.redirect_stderr(out), contextlib.redirect_stdout(out):
            st, _, _ = self.req("POST", "/api/stt-test-result", body, self.bearer(headers))
        return st, out.getvalue()

    def test_a_report_is_one_log_line(self):
        st, out = self.post(b'{"ev":"load","model":"medium","load_ms":4200,"account":"owner"}')
        self.assertEqual(st, 200)
        self.assertIn("stt test ev=load model=medium load_ms=4200", out)

    def test_bad_reports_are_refused(self):
        self.assertEqual(self.post(b"nonsense")[0], 400)
        self.assertEqual(self.post(b'{"ev":"take","x":"' + b"a" * 3000 + b'"}')[0], 413)
        st, out = self.post(b'{"ev":"take"}', {"Origin": "https://evil.example"})
        self.assertEqual(st, 403)
        self.assertNotIn("stt test", out)

    def test_rate_limit(self):
        with mock.patch.object(stt_test, "REPORTS_PER_MINUTE", 2):
            body = b'{"ev":"take","account":"owner"}'
            self.assertEqual([self.post(body)[0] for _ in range(3)], [200, 200, 429])


class ReferenceTests(ServerCase):
    """POST /api/stt-test-reference: one recording through the server's recognition."""

    def setUp(self):
        super().setUp()
        self.app.owner_space.stt_test_references.times.clear()
        self.seen = []

        def stt(path):
            self.seen.append((path, path.read_bytes()))
            return {"text": " What I read. ", "seconds": 1.234}

        self.app.stt = stt

    def send(self, body=b"opus bytes", status=200, **headers):
        all_headers = {"X-Take": "3", "X-Mic": "bluetooth", "X-Account": "owner",
                       **{k.replace("_", "-"): v for k, v in headers.items()}}
        out = io.StringIO()
        with contextlib.redirect_stderr(out), contextlib.redirect_stdout(out):
            st, _, data = self.req("POST", "/api/stt-test-reference", body,
                                   self.bearer({k: v for k, v in all_headers.items() if v is not None}))
        self.assertEqual(st, status, data)
        self.log = out.getvalue()
        return json.loads(data)

    def test_one_recording_is_transcribed_and_not_kept(self):
        reply = self.send()
        self.assertEqual((reply["text"], reply["audio_s"]), ("What I read.", 1.23))
        self.assertIsInstance(reply["stt_ms"], int)
        path, data = self.seen[0]
        self.assertEqual(data, b"opus bytes")
        self.assertFalse(path.exists())
        self.assertFalse(path.parent.exists())
        # numbers only here: the text comes with the page's report, next to the score
        self.assertIn("stt test reference n=3 mic=bluetooth bytes=10 audio_s=1.23", self.log)
        self.assertNotIn("What I read", self.log)

    def test_a_failure_keeps_nothing_and_quotes_nothing(self):
        for error, status in ((stt.VoiceError("ffmpeg said /secret/path"), 422), (RuntimeError("boom /secret"), 500)):
            def fail(path, error=error):
                self.seen.append((path, b""))
                raise error

            self.app.stt = fail
            with self.subTest(status=status):
                self.assertEqual(self.send(status=status), {"error": "speech recognition failed"})
                self.assertNotIn("secret", self.log)
                self.assertFalse(self.seen[-1][0].parent.exists())
        # ... and the next one is not refused as busy
        self.app.stt = lambda path: {"text": "ok", "seconds": 1}
        self.send()

    def test_what_is_refused(self):
        # refused on the announced length alone: nothing of the body is read
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        c.putrequest("POST", "/api/stt-test-reference")
        for name, value in (*self.bearer().items(), ("Content-Length", str(stt_test.MAX_TAKE_BYTES + 1))):
            c.putheader(name, value)
        c.endheaders()
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(c.getresponse().status, 413)
        c.close()
        self.send(status=400, body=b"")
        for headers in ({"X_Take": "0"}, {"X_Take": "21"}, {"X_Take": "1.5"}, {"X_Take": None}, {"X_Mic": "car"},
                        {"X_Mic": None}):
            with self.subTest(headers=headers):
                self.send(status=400, **headers)
        self.send(status=409, X_Account="guest")
        self.send(status=409, X_Account=None)
        self.send(status=403, Origin="https://evil.example")
        self.assertEqual(self.seen, [])

    def test_one_at_a_time(self):
        lock = self.app.owner_space.stt_test_reference_lock
        with lock:
            self.assertEqual(self.send(status=429), {"error": "speech recognition is busy"})
        self.send()
        # a call's segments have their own slots: a reference takes none of them
        inside = []
        self.app.stt = lambda path: inside.append(self.app.owner_space.segment_slots._value) or {"text": ""}
        self.send()
        self.assertEqual(inside, [vcs.MAX_SEGMENTS_INFLIGHT])

    def test_rate_limit(self):
        with mock.patch.object(stt_test, "REFERENCES_PER_MINUTE", 2):
            self.send()
            self.send()
            self.assertEqual(self.send(status=429), {"error": "too many recordings, slow down"})
        self.assertEqual(len(self.seen), 2)


class OtherAccountTests(unittest.TestCase):
    @unittest.skipUnless(NODE, "node is not installed")
    def test_the_call_page_removes_the_recordings_of_another_account(self):
        js = """
const assert = require('assert'); const Chat = require(process.argv[1]);
const deleted = []; global.indexedDB = { deleteDatabase: (name) => deleted.push(name) };
const data = { 'stttest.results': 'r', 'stttest.busy': 'b', 'stttest.mic': 'm' };
const storage = { getItem: (k) => k in data ? data[k] : null, removeItem: (k) => { delete data[k]; },
                  setItem: (k, v) => { data[k] = String(v); } };
const s = Chat.createStore(() => storage);
s.claim('owner'); assert.deepStrictEqual(deleted, []); assert.strictEqual(data['stttest.results'], 'r');
assert.strictEqual(s.claim('guest'), true); assert.deepStrictEqual(deleted, ['ai-tutor-stttest']);
assert.deepStrictEqual(data, { 'alcall.account': 'guest' });
"""
        r = subprocess.run([NODE, "-e", js, str(ROOT / "web" / "chat-store.js")], capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        page = (ROOT / "web" / "stt-test.js").read_text(encoding="utf-8")
        self.assertIn("indexedDB.open('ai-tutor-stttest'", page)
        # opened directly, without the call page: removed before anything stored is read
        init = page[page.index("async function init()"):]
        self.assertLess(init.index("claimStorage()"), init.index("loadTakes()"))
        self.assertLess(init.index("claimStorage()"), init.index("read('busy')"))


class ScoringTests(unittest.TestCase):
    @unittest.skipUnless(NODE, "node is not installed")
    def test_scoring_under_node(self):
        r = subprocess.run([NODE, str(ROOT / "tests" / "stt_test_score_test.js")], capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
