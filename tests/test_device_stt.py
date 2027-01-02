#!/usr/bin/env python3
"""On-device speech recognition (docs/adr/0001): the file allowlist, the transcript endpoint, headers, and the pure
helpers of web/stt-client.js (under node). The model itself runs only in a browser and is not exercised here; the
server tests use small stand-in files, so they need no download.

Run:  .venv/bin/python -m unittest tests/test_device_stt.py -v
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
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

from ai_tutor import config, device_stt, telemetry  # noqa: E402
from ai_tutor import server as vcs  # noqa: E402
from test_server import ServerCase  # noqa: E402

try:
    import opentelemetry.sdk  # noqa: F401
    HAVE_OTEL = True
except ImportError:
    HAVE_OTEL = False

FAKE = {
    "lib/transformers.web.min.js": b'import*as o from"onnxruntime-web/webgpu";export{o};',
    "lib/ort.wasm.min.mjs": b"export default 1;",
    "lib/ort-wasm-simd-threaded.wasm": b"\0asm-stand-in",
    "models/onnx-community/moonshine-base-ONNX/config.json": b"{}",
    "models/onnx-community/moonshine-base-ONNX/onnx/encoder_model.onnx": b"x" * 200_000,
}


def fake_files(root: Path, files: dict = FAKE) -> Path:
    """Write stand-in files and a manifest for them; returns the manifest path."""
    entries = []
    for rel, data in files.items():
        path = root / device_stt.SET / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        entries.append({"set": device_stt.SET, "dest": f"{device_stt.SET}/{rel}", "size": len(data),
                        "sha256": hashlib.sha256(data).hexdigest()})
    manifest = root / "manifest.json"
    manifest.write_text(json.dumps({"files": entries}))
    return manifest


class AssetsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ai-tutor-stt-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.manifest = fake_files(self.tmp)

    def load(self):
        return device_stt.load(self.tmp, self.manifest)

    def test_runtime_import_is_redirected_to_the_cpu_build(self):
        a = self.load()
        rel, source, length = a.lookup(a.prefix + "lib/transformers.web.min.js")
        self.assertEqual(source, b'import*as o from"./ort.wasm.min.mjs";export{o};')
        self.assertEqual(length, len(source))

    def test_only_listed_files_are_served(self):
        a = self.load()
        for path in (a.prefix + "../manifest.json", a.prefix + "lib/../../manifest.json", a.prefix, "/stt/other/lib/x",
                     a.prefix + "lib/nope.js", "/lib/ort.wasm.min.mjs"):
            self.assertIsNone(a.lookup(path), path)

    def test_info_lists_the_big_files_and_totals_everything(self):
        info = self.load().info()
        self.assertEqual(sorted(f["url"].split("/", 3)[3] for f in info["files"]),
                         sorted(r for r in FAKE if not r.endswith((".js", ".mjs"))))
        self.assertGreater(info["total_bytes"], info["model_bytes"])
        self.assertEqual(info["model_bytes"], 200_002)

    def test_tag_changes_with_any_file(self):
        first = self.load().tag
        other = fake_files(self.tmp, {**FAKE, "lib/ort.wasm.min.mjs": b"export default 2;"})
        self.assertNotEqual(first, device_stt.load(self.tmp, other).tag)

    def test_missing_wrong_size_and_altered_code_are_refused(self):
        code = self.tmp / device_stt.SET / "lib/ort.wasm.min.mjs"
        code.write_bytes(b"export default 9;")                   # same size, different content
        with self.assertRaisesRegex(device_stt.Unavailable, "not the pinned file"):
            self.load()
        code.write_bytes(b"short")
        with self.assertRaisesRegex(device_stt.Unavailable, "wrong size"):
            self.load()
        code.unlink()
        with self.assertRaisesRegex(device_stt.Unavailable, "missing"):
            self.load()

    def test_real_manifest_set_is_optional_and_pinned(self):
        m = json.loads(device_stt.MANIFEST.read_text(encoding="utf-8"))
        self.assertFalse(m["sets"][device_stt.SET]["default"])
        files = [f for f in m["files"] if f["set"] == device_stt.SET]
        self.assertTrue(files)
        for f in files:
            self.assertRegex(f["sha256"], r"^[0-9a-f]{64}$")
            self.assertTrue(f["dest"].startswith(device_stt.SET + "/"), f["dest"])
            self.assertRegex(f["url"], r"(@\d+\.\d+\.\d+/|/resolve/[0-9a-f]{40}/)", "URL is not pinned to a version")

    def test_on_by_default_and_easy_to_turn_off(self):
        self.assertTrue(config.DEVICE_STT)
        code = "from ai_tutor import config; print(config.DEVICE_STT)"
        for value, want in (("", "True"), ("1", "True"), ("0", "False"), ("off", "False"), ("No", "False")):
            env = {**os.environ, "AI_TUTOR_DEVICE_STT": value, "PYTHONPATH": str(ROOT / "src")}
            out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
            self.assertEqual(out.stdout.strip(), want, repr(value))

    def test_setup_downloads_the_files(self):
        self.assertIn("--only stt-browser", (ROOT / "scripts" / "setup.sh").read_text(encoding="utf-8"))

    def test_missing_files_mean_server_recognition_and_no_failure(self):
        with mock.patch.object(config, "MODELS_DIR", self.tmp / "nothing"):
            assets, line = vcs.load_device_stt()
        self.assertIsNone(assets)
        self.assertRegex(line, r"^info .*server recognises speech .*--with stt-browser")

    def test_damaged_files_are_a_warning(self):
        with mock.patch.object(config, "MODELS_DIR", self.tmp):      # the folder exists, the real files are not in it
            assets, line = vcs.load_device_stt()
        self.assertIsNone(assets)
        self.assertTrue(line.startswith("warn "), line)

    def test_switched_off(self):
        with mock.patch.object(config, "DEVICE_STT", False):
            assets, line = vcs.load_device_stt()
        self.assertIsNone(assets)
        self.assertIn("off (AI_TUTOR_DEVICE_STT=0)", line)


class FeatureOffTests(ServerCase):
    def test_sign_in_page_says_nothing_about_a_download(self):
        st, _, data = self.req("GET", "/", headers={"Accept": "text/html"})
        self.assertEqual(st, 401)
        self.assertNotIn(b"downloads about", data)
        self.assertNotIn(b'id="go"', data)

    def test_nothing_new_is_served(self):
        for path in ("/api/stt", "/stt-client.js", "/stt-worker.js", "/stt/abc/lib/ort.wasm.min.mjs"):
            st, r, _ = self.req("GET", path, headers=self.bearer())
            self.assertEqual(st, 404, path)
        st, _, _ = self.req("POST", "/api/segment-text", b'{"text":"hello there"}', self.bearer())
        self.assertEqual(st, 404)

    def test_page_says_off_and_no_isolation_headers(self):
        st, r, data = self.req("GET", "/", headers=self.bearer())
        self.assertIn(b'<meta name="tutor-stt" content="0">', data)
        self.assertIn(b"machine-generated", data)
        self.assertIsNone(r.getheader("Cross-Origin-Embedder-Policy"))
        self.assertIsNone(r.getheader("Cross-Origin-Opener-Policy"))

    def test_fallback_header_is_ignored(self):
        out = io.StringIO()
        with contextlib.redirect_stderr(out), contextlib.redirect_stdout(out):
            st, _, _ = self.req("POST", "/api/segment", b"audio", self.bearer({"X-Stt-Fallback": "1"}))
        self.assertEqual(st, 200)
        self.assertNotIn("stt=", out.getvalue())
        self.assertNotIn("why=", out.getvalue())


class FeatureOnTests(ServerCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.files = Path(tempfile.mkdtemp(prefix="ai-tutor-stt-files-"))
        cls.assets = device_stt.load(cls.files, fake_files(cls.files))
        cls.app.stt_assets = cls.assets

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(cls.files, ignore_errors=True)

    def send(self, obj, headers=None, raw=None):
        body = raw if raw is not None else json.dumps(obj).encode()
        st, _, data = self.req("POST", "/api/segment-text", body,
                               self.bearer({"Content-Type": "application/json", **(headers or {})}))
        return st, json.loads(data)

    def test_sign_in_page_announces_the_download_before_entry(self):
        st, _, data = self.req("GET", "/", headers={"Accept": "text/html"})
        self.assertEqual(st, 401)
        page = data.decode()
        self.assertRegex(page, r"downloads about \d+ MB of speech recognition once and runs it on your device")
        self.assertIn("your audio stays on your device", page)
        self.assertIn("You can talk when it is downloaded and loaded.", page)
        self.assertNotIn("Until it is ready", page)                 # the server does not cover the download
        self.assertIn('<button id="go" type="button" hidden>Continue</button>', page)

    def test_no_way_to_turn_it_off_in_the_page(self):
        client = (ROOT / "web" / "stt-client.js").read_text(encoding="utf-8")
        page = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        for text in ("Turn off", "Use the server", "No, use", "get('sttChoice')"):
            self.assertNotIn(text, client + page)

    def test_isolation_headers_and_strict_page_policy(self):
        st, r, data = self.req("GET", "/", headers=self.bearer())
        self.assertIn(b'<meta name="tutor-stt" content="1">', data)
        self.assertEqual(r.getheader("Cross-Origin-Opener-Policy"), "same-origin")
        self.assertEqual(r.getheader("Cross-Origin-Embedder-Policy"), "require-corp")
        for path in ("/", "/app.js", "/stt-client.js", "/api/stt"):
            csp = self.req("GET", path, headers=self.bearer())[1].getheader("Content-Security-Policy")
            self.assertNotIn("wasm", csp, path)
        for path in ("/stt-worker.js", self.assets.prefix + "lib/ort.wasm.min.mjs"):
            csp = self.req("GET", path, headers=self.bearer())[1].getheader("Content-Security-Policy")
            self.assertIn("script-src 'self' 'wasm-unsafe-eval';", csp, path)
            self.assertNotIn("'unsafe-eval'", csp)
            self.assertNotIn("http", csp)

    def test_assets_need_the_token_and_are_complete(self):
        rel = "models/onnx-community/moonshine-base-ONNX/onnx/encoder_model.onnx"
        self.assertEqual(self.req("GET", self.assets.prefix + rel)[0], 401)
        st, r, data = self.req("GET", self.assets.prefix + rel, headers=self.bearer())
        self.assertEqual((st, data), (200, FAKE[rel]))
        self.assertEqual(r.getheader("Cache-Control"), "no-store")       # the page keeps it in Cache Storage
        st, r, data = self.req("GET", self.assets.prefix + "lib/transformers.web.min.js", headers=self.bearer())
        self.assertIn(b'from"./ort.wasm.min.mjs"', data)
        self.assertIn("immutable", r.getheader("Cache-Control"))
        st, r, data = self.req("HEAD", self.assets.prefix + rel, headers=self.bearer())
        self.assertEqual((st, data, r.getheader("Content-Length")), (200, b"", str(len(FAKE[rel]))))
        self.assertEqual(self.req("GET", self.assets.prefix + "../manifest.json", headers=self.bearer())[0], 404)

    def test_transcript_is_cleaned_and_never_logged(self):
        out = io.StringIO()
        with contextlib.redirect_stderr(out), contextlib.redirect_stdout(out):
            st, d = self.send({"text": "  my\x00 private\n\twords \ud800 ", "stt_ms": 900, "audio_s": 3.2, "rms": 0.05})
        self.assertEqual(st, 200)
        self.assertEqual(d, {"text": "my private words", "dropped": "", "stt_ms": 900, "audio_s": 3.2})
        self.assertIn("stt=device", out.getvalue())
        self.assertNotIn("private", out.getvalue())

    def test_same_junk_guard_as_server_recognition(self):
        self.assertEqual(self.send({"text": " . "})[1]["dropped"], "empty")
        self.assertEqual(self.send({"text": "Thank you."}, {"X-Seg-Voiced-Ms": "300"})[1]["dropped"], "hallucination")
        self.assertEqual(self.send({"text": "Thank you.", "rms": 0.05}, {"X-Seg-Voiced-Ms": "2000"})[1]["dropped"], "")

    def test_untrusted_input_is_refused_or_clamped(self):
        for raw in (b"nope", b"[]", b'{"text": 5}', b"[" * 30000, b"\xff\xfe"):
            self.assertEqual(self.send(None, raw=raw)[0], 400, raw[:20])
        st, d = self.send(None, raw=b'{"text":"hello there","stt_ms":NaN,"audio_s":Infinity,"rms":"x"}')
        self.assertEqual((st, d["stt_ms"], d["audio_s"]), (200, 0, 0))
        st, d = self.send({"text": "hello there", "stt_ms": 10**30, "audio_s": -5})
        self.assertEqual((d["stt_ms"], d["audio_s"]), (600000, 0))
        self.assertEqual(self.send({"text": "a" * (vcs.MAX_TEXT_CHARS + 1)})[0], 413)
        self.assertEqual(self.send(None, raw=b" " * (vcs.MAX_TEXT_BODY + 1))[0], 413)

    def segment_line(self, headers):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            st, _, _ = self.req("POST", "/api/segment", b"audio", self.bearer(headers))
        self.assertEqual(st, 200)
        lines = [line for line in err.getvalue().splitlines() if "segment idx=" in line]
        self.assertEqual(len(lines), 1, err.getvalue())
        return lines[0]

    def test_the_reason_of_a_fallback_is_logged(self):
        for why in sorted(vcs.STT_FALLBACK_REASONS):
            for hidden in ("0", "1"):
                self.app.owner_space.segments.times.clear()
                line = self.segment_line({"X-Stt-Fallback": "1", "X-Stt-Why": why, "X-Stt-Hidden": hidden})
                self.assertTrue(line.endswith(f" stt=fallback why={why} hidden={hidden} voiced_ms=-"), line)

    def test_only_fixed_words_of_the_reason_reach_the_log(self):
        line = self.segment_line({"X-Stt-Fallback": "1", "X-Stt-Why": "SECRET words", "X-Stt-Hidden": "SECRET"})
        self.assertTrue(line.endswith(" stt=fallback why=unknown hidden=- voiced_ms=-"), line)
        self.assertNotIn("SECRET", line)
        for why in ("x" * 4000, "Timeout", "timeout dropped=-", ""):
            self.assertIn(" why=unknown ", self.segment_line({"X-Stt-Fallback": "1", "X-Stt-Why": why}))
        # a page loaded before this change sends no reason
        self.assertTrue(self.segment_line({"X-Stt-Fallback": "1"}).endswith(" why=unknown hidden=- voiced_ms=-"))

    def test_no_reason_without_a_fallback(self):
        line = self.segment_line({"X-Stt-Why": "timeout", "X-Stt-Hidden": "1"})
        self.assertTrue(line.endswith(" stt=server"), line)

    def test_a_fallback_line_has_the_voiced_time_as_a_clamped_number(self):
        for header, logged in (("1840", "1840"), ("731.6", "732"), ("-5", "0"), ("1e12", "600000"), ("nan", "-"),
                               ("inf", "-"), ("SECRET", "-"), ("", "-")):
            self.app.owner_space.segments.times.clear()
            line = self.segment_line({"X-Stt-Fallback": "1", "X-Stt-Why": "no_text", "X-Seg-Voiced-Ms": header})
            self.assertTrue(line.endswith(f" why=no_text hidden=- voiced_ms={logged}"), line)

    def test_a_segment_the_page_dropped_is_logged_with_numbers_only(self):
        headers = {"X-Seg": "4", "X-Seg-Voiced-Ms": "720", "X-Stt-Why": "no_text", "X-Stt-Hidden": "0"}
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            st, d = self.send({"text": "", "stt_ms": 840, "audio_s": 1.9, "rms": 0.03}, headers)
        self.assertEqual((st, d), (200, {"text": "", "dropped": "empty", "stt_ms": 840, "audio_s": 1.9}))
        line = next(x for x in err.getvalue().splitlines() if "segment idx=" in x)
        self.assertTrue(line.endswith("segment idx=4 audio_s=1.9 stt_ms=840 chars=0 dropped=empty stt=device "
                                      "why=no_text hidden=0 voiced_ms=720"), line)
        with contextlib.redirect_stderr(io.StringIO()) as err:       # a transcript is never a dropped segment
            self.send({"text": "hello there"}, headers)
        self.assertNotIn("why=", err.getvalue())

    def segment_of(self, heard, headers):
        """What /api/segment answers when server recognition hears `heard` -> (reply, log line)."""
        self.app.owner_space.segments.times.clear()
        result = {"text": heard, "seconds": 1.0, "rms": 0.05, "no_speech_prob": 0.1}
        err = io.StringIO()
        with mock.patch.object(self.app, "stt", lambda path: result), contextlib.redirect_stderr(err):
            st, _, data = self.req("POST", "/api/segment", b"audio", self.bearer({"X-Seg-Voiced-Ms": "900", **headers}))
        self.assertEqual(st, 200)
        return json.loads(data), next(line for line in err.getvalue().splitlines() if "segment idx=" in line)

    def test_throat_noises_are_dropped_after_the_device_heard_nothing(self):
        no_text = {"X-Stt-Fallback": "1", "X-Stt-Why": "no_text"}
        for heard in ("Hmm.", "hmm", "Mm-hmm.", "Uh-huh.", "Um, uh...", "Mhm", "Ahem."):
            d, line = self.segment_of(heard, no_text)
            self.assertEqual((d["text"], d["dropped"]), ("", "filler"), heard)
            self.assertIn(" dropped=filler stt=fallback why=no_text ", line)
        for heard in ("Yes.", "No.", "Okay.", "Oh.", "Hmm, yes.", "Um, I think so", "Uh-uh.", "Mm-mm.", "Hum"):
            d, _ = self.segment_of(heard, no_text)
            self.assertEqual((d["text"], d["dropped"]), (heard, ""), heard)

    def test_the_same_noises_recognised_any_other_way_are_kept(self):
        others = [{}, {"X-Stt-Why": "no_text"}]
        others += [{"X-Stt-Fallback": "1", "X-Stt-Why": why} for why in sorted(vcs.STT_FALLBACK_REASONS - {"no_text"})]
        for headers in others:
            self.assertEqual(self.segment_of("Hmm.", headers)[0]["dropped"], "", headers)
        headers = {"X-Seg-Voiced-Ms": "900", "X-Stt-Why": "no_text", "X-Stt-Fallback": "1"}
        with contextlib.redirect_stderr(io.StringIO()):               # recognised on the device: not a fallback
            self.assertEqual(self.send({"text": "Hmm.", "rms": 0.05}, headers)[1]["text"], "Hmm.")

    def test_every_code_the_page_sends_is_known_to_the_server(self):
        client = (ROOT / "web" / "stt-client.js").read_text(encoding="utf-8")
        app = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        sent = set(re.findall(r"why: '(\w+)'", app))
        for argument in re.findall(r"\bfallback\(([^()\n]+)\)", client):       # 'code' or test ? 'code' : 'code'
            sent |= set(re.findall(r"(?:^|[?:]\s*)'(\w+)'", argument))
        self.assertEqual(sent, set(vcs.STT_FALLBACK_REASONS))
        self.assertNotIn("location: 'fallback' }", client)        # every fallback says why
        for header in ("X-Stt-Fallback", "X-Stt-Why", "X-Stt-Hidden"):
            self.assertIn(f"headers['{header}']", app)

    def test_auth_origin_and_the_shared_rate_limit(self):
        body = b'{"text":"hello there"}'
        self.assertEqual(self.req("POST", "/api/segment-text", body)[0], 401)
        self.assertEqual(self.send(None, {"Origin": "https://evil.example"}, raw=body)[0], 403)
        for _ in range(vcs.SEGMENTS_PER_MINUTE):
            self.assertTrue(self.app.segment_allowed(self.app.owner_space))
        self.assertEqual(self.send(None, raw=body)[0], 429)
        self.assertEqual(self.req("POST", "/api/segment", b"audio", self.bearer())[0], 429)

    @unittest.skipUnless(HAVE_OTEL, "opentelemetry-sdk not installed")
    def test_telemetry_records_where_and_how_long_but_no_text(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "t.jsonl"
            self.assertTrue(telemetry.configure("jsonl", path))
            try:
                self.send({"text": "SECRET sentence", "stt_ms": 1500, "audio_s": 4})
                self.req("POST", "/api/segment", b"audio", self.bearer({"X-Stt-Fallback": "1"}))
                self.req("POST", "/api/segment", b"audio", self.bearer())
            finally:
                telemetry.shutdown()
            raw = path.read_text()
            telemetry.configure("off")
        self.assertNotIn("SECRET", raw)
        spans = [json.loads(x) for x in raw.splitlines()]
        seg = [s["attributes"] for s in spans if s.get("name") == "ai_tutor.segment"]
        self.assertEqual([a["ai_tutor.location"] for a in seg], ["device", "fallback", "server"])
        self.assertEqual(seg[0]["ai_tutor.duration_s"], 1.5)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class ClientFallbackTests(unittest.TestCase):
    def test_every_fallback_says_why_and_whether_the_page_was_hidden(self):
        r = subprocess.run([shutil.which("node"), str(ROOT / "tests" / "stt_fallback_test.js")], capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("stt fallback ok", r.stdout)

    def test_the_page_drops_a_short_segment_the_device_makes_nothing_of(self):
        r = subprocess.run([shutil.which("node"), str(ROOT / "tests" / "segment_drop_test.js")], capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("segment drop page ok", r.stdout)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class ClientHelperTests(unittest.TestCase):
    def test_trim_text_limits_and_thresholds(self):
        script = r"""
const assert = require('assert'), S = require(process.argv[1]);
const tone = (n, a) => Float32Array.from({length: n}, (_, i) => a * Math.sin(i / 5));
const join = (...p) => { const o = new Float32Array(p.reduce((s, x) => s + x.length, 0)); let at = 0;
  for (const x of p) { o.set(x, at); at += x.length; } return o; };
assert.strictEqual(S.trimLeadingSilence(new Float32Array(32000)), null);
assert.strictEqual(S.trimLeadingSilence(tone(32000, 0.001)), null);
const late = join(new Float32Array(16000 * 5), tone(16000, 0.2));
const cut = S.trimLeadingSilence(late);
assert.strictEqual(cut.length, 16000 + 4000);                       // 250 ms kept before the speech
const click = join(new Float32Array(16000), tone(320, 0.5), new Float32Array(16000), tone(16000, 0.2));
assert.ok(S.trimLeadingSilence(click).length < 21000);              // one click is not the start of speech
const speech = tone(8000, 0.2);
assert.strictEqual(S.trimLeadingSilence(speech).length, 8000);
assert.ok(S.usableText('Ok.') && !S.usableText(' . ') && !S.usableText('') && !S.usableText('a'));
assert.strictEqual(S.maxTokens(0.5), 8);
assert.strictEqual(S.maxTokens(10), 65);
assert.strictEqual(S.jobTimeoutMs(2), 8000);
assert.strictEqual(S.jobTimeoutMs(20), 20000);
assert.ok(S.testPassed(S.DEVICE_TEST_MAX_MS) && !S.testPassed(S.DEVICE_TEST_MAX_MS + 1));
assert.ok(S.notTheDevice('Failed to fetch dynamically imported module: x') && S.notTheDevice('a downloaded file is missing'));
assert.ok(!S.notTheDevice('timeout') && !S.notTheDevice('Array buffer allocation failed'));
// phones get two recognition threads, a computer keeps the runtime's own choice
assert.strictEqual(S.threadsFor('Mozilla/5.0 (Linux; Android 14) Chrome/130.0 Mobile Safari/537.36', false), 2);
assert.strictEqual(S.threadsFor('Mozilla/5.0 (X11; Linux x86_64) Chrome/130.0 Safari/537.36', true), 2);   // "desktop site"
assert.strictEqual(S.threadsFor('Mozilla/5.0 (X11; Linux x86_64) Chrome/130.0 Safari/537.36', false), 0);
"""
        r = subprocess.run(["node", "-e", script, str(ROOT / "web" / "stt-client.js")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
