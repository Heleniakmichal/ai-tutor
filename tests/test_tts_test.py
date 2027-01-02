#!/usr/bin/env python3
"""The speech synthesis speed test (/tts-test): the file allowlist, sign-in and headers, the report line. The synthesis
runs only in a browser and is not exercised here; the server tests use small stand-in files, so they need no download.

Run:  .venv/bin/python -m unittest tests/test_tts_test.py -v
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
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

from ai_tutor import config, speech_text, tts_test  # noqa: E402
from ai_tutor import server as vcs  # noqa: E402
from test_server import ServerCase  # noqa: E402

DESTS = (["stt-browser/lib/" + f for f in tts_test.CPU_RUNTIME] + ["tts-test/lib/" + f for f in tts_test.GPU_RUNTIME]
         + ["supertonic3/" + f for f in tts_test.MODEL_FILES])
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
        self.tmp = Path(tempfile.mkdtemp(prefix="ai-tutor-tts-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.manifest = fake_files(self.tmp)

    def load(self):
        return tts_test.load(self.tmp, self.manifest)

    def test_only_listed_files_are_served(self):
        a = self.load()
        self.assertEqual(len(a.files), len(DESTS))
        self.assertIsNotNone(a.lookup(a.prefix + "model/onnx/vocoder.onnx"))
        for rel in ("", "model/../manifest.json", "../manifest.json", "model/voice_styles/M1.json", "lib/nope.mjs"):
            self.assertIsNone(a.lookup(a.prefix + rel), rel)
        self.assertIsNone(a.lookup("/tts-test/other/model/onnx/vocoder.onnx"))

    def test_info_is_what_the_server_voice_would_get(self):
        info = self.load().info(0.95)
        self.assertEqual((info["voice"], info["steps"], info["speed"], info["lang"]), ("F1", 8, 0.95, "en"))
        self.assertEqual([s["chars"] for s in info["sentences"]], [42, 81, 158])
        for sentence, raw in zip(info["sentences"], tts_test.SENTENCES):
            self.assertEqual(sentence["text"], speech_text.prepare_for_speech(raw))
            self.assertEqual(len(sentence["text"]), sentence["chars"])      # plain sentences: nothing is rewritten
        urls = [f["url"] for f in info["files"]]
        self.assertTrue(all(u.startswith(info["base"]) for u in urls))
        self.assertFalse([u for u in urls if u.endswith((".mjs", "LICENSE"))])
        self.assertEqual(sum(1 for u in urls if u.endswith(".wasm")), 2)
        self.assertEqual(info["total_bytes"], sum(f["size"] for f in info["files"]))

    def test_altered_code_wrong_size_and_missing_files_are_refused(self):
        code = self.tmp / "tts-test/lib/ort.webgpu.min.mjs"
        good = code.read_bytes()
        code.write_bytes(good.upper())
        with self.assertRaisesRegex(tts_test.Unavailable, "not the pinned file"):
            self.load()
        code.write_bytes(b"short")
        with self.assertRaisesRegex(tts_test.Unavailable, "wrong size"):
            self.load()
        code.unlink()
        with self.assertRaisesRegex(tts_test.Unavailable, "missing"):
            self.load()

    def test_the_real_manifest_lists_every_file_pinned(self):
        m = json.loads(tts_test.MANIFEST.read_text(encoding="utf-8"))
        entries = {f["dest"]: f for f in m["files"]}
        self.assertEqual([d for d in DESTS if d not in entries], [])
        self.assertFalse(m["sets"][tts_test.RUNTIME_SET]["default"])
        version = lambda f: f["url"].split("onnxruntime-web@")[1].split("/")[0]      # noqa: E731
        self.assertEqual({version(entries["tts-test/lib/" + f]) for f in tts_test.GPU_RUNTIME},
                         {version(entries["stt-browser/lib/" + f]) for f in tts_test.CPU_RUNTIME})

    def test_the_deploy_script_fetches_the_files(self):
        script = (ROOT / "scripts" / "deploy-vps.sh").read_text(encoding="utf-8")
        for name in ("supertonic-3", "stt-browser", "tts-test"):
            self.assertIn(f"--only {name}", script)

    def test_the_service_worker_leaves_the_downloads_alone(self):
        self.assertIn("path.indexOf('/tts-test/') === 0", (ROOT / "web" / "sw.js").read_text(encoding="utf-8"))

    def test_the_page_passes_on_the_model_licence(self):
        page = (ROOT / "web" / "tts-test.html").read_text(encoding="utf-8")
        for words in ("Open RAIL-M", "Attachment&nbsp;A", 'id="licence"', "machine-generated", "400</b>&nbsp;MB"):
            self.assertIn(words, page)


class ReportTests(unittest.TestCase):
    def line(self, **fields):
        return tts_test.report_line(json.dumps(fields).encode())

    def test_a_measurement(self):
        self.assertEqual(
            self.line(ev="run", backend="webgpu", chars=81, run=2, synth_ms=1234.6, audio_s=6.0813, threads=4, hidden=0,
                      os="android", browser="brave", major=142, cores=8, mem_gb=8),
            "tts test ev=run backend=webgpu chars=81 run=2 synth_ms=1234 audio_s=6.08 threads=4 hidden=0 "
            "os=android browser=brave major=142 cores=8 mem_gb=8")

    def test_only_listed_words_and_clamped_numbers_reach_the_log(self):
        line = self.line(ev="error", backend="a\nforged line", code="secret text", stage="load", chars=10 ** 12,
                         cores=-5, message="free text", text="more")
        self.assertEqual(line, "tts test ev=error backend=? stage=load code=? chars=1000 cores=0")

    def test_not_a_report(self):
        for body in (b"", b"[]", b"{}", b'{"ev":"other"}', b'{"ev":["run"]}', b'{"ev":"run","chars":"x"}',
                     b'{"ev":"run","audio_s":NaN}', b'{"ev":"run","chars":Infinity}', b"[" * 5000):
            with self.subTest(body=body[:40]), self.assertRaises(ValueError):
                tts_test.report_line(body)


class ServedTests(ServerCase):
    def setUp(self):
        super().setUp()
        self.tmp = Path(tempfile.mkdtemp(prefix="ai-tutor-tts-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        manifest = fake_files(self.tmp)
        for patch in (mock.patch.object(config, "MODELS_DIR", self.tmp), mock.patch.object(tts_test, "MANIFEST", manifest)):
            patch.start()
            self.addCleanup(patch.stop)
        self.app._tts_test = None
        self.app.owner_space.tts_test_reports.times.clear()

    def info(self):
        st, _, data = self.req("GET", "/api/tts-test", headers=self.bearer())
        self.assertEqual(st, 200)
        return json.loads(data)

    def test_everything_needs_the_sign_in(self):
        base = self.info()["base"]
        for method, path in (("GET", "/tts-test"), ("GET", "/tts-test.js"), ("GET", "/tts-test-worker.js"),
                             ("GET", "/api/tts-test"), ("GET", base + "model/onnx/vocoder.onnx"),
                             ("GET", base + "model/LICENSE"), ("POST", "/api/tts-test-result")):
            with self.subTest(path=path):
                st, _, _ = self.req(method, path, body=b'{"ev":"run"}' if method == "POST" else None)
                self.assertEqual(st, 401)

    def test_page_and_worker_headers(self):
        st, r, data = self.req("GET", "/tts-test", headers=self.bearer())
        self.assertEqual(st, 200)
        self.assertIn(b'src="/tts-test.js"', data)
        self.assertEqual(r.getheader("Cross-Origin-Embedder-Policy"), "require-corp")
        self.assertNotIn("unsafe", r.getheader("Content-Security-Policy"))
        _, r, _ = self.req("GET", "/tts-test-worker.js", headers=self.bearer())
        self.assertIn("'wasm-unsafe-eval'", r.getheader("Content-Security-Policy"))
        self.assertEqual(r.getheader("Cross-Origin-Embedder-Policy"), "require-corp")
        for path in ("/tts-test.js", "/tts-test.css", "/tts-test-pipeline.js"):
            self.assertEqual(self.req("GET", path, headers=self.bearer())[0], 200, path)

    def test_the_call_page_is_unchanged(self):
        _, r, data = self.req("GET", "/", headers=self.bearer())
        self.assertIsNone(r.getheader("Cross-Origin-Embedder-Policy"))      # recognition on the device is off here
        self.assertNotIn(b"tts-test", data)

    def test_files(self):
        base = self.info()["base"]
        st, r, data = self.req("GET", base + "model/onnx/vocoder.onnx", headers=self.bearer())
        self.assertEqual((st, data), (200, b"stand-in for supertonic3/onnx/vocoder.onnx"))
        self.assertEqual(r.getheader("Content-Length"), str(len(data)))
        self.assertEqual(r.getheader("Cache-Control"), "no-store")
        st, r, data = self.req("GET", base + "model/LICENSE", headers=self.bearer())
        self.assertEqual((st, r.getheader("Content-Type")), (200, "text/plain; charset=utf-8"))
        _, r, _ = self.req("GET", base + "lib/ort.webgpu.min.mjs", headers=self.bearer())
        self.assertEqual(r.getheader("Content-Type"), "text/javascript; charset=utf-8")
        self.assertIn("'wasm-unsafe-eval'", r.getheader("Content-Security-Policy"))
        self.assertEqual(self.req("GET", base + "model/voice_styles/M1.json", headers=self.bearer())[0], 404)

    def test_missing_files_are_said_and_a_later_download_is_enough(self):
        path = self.tmp / "supertonic3/onnx/vocoder.onnx"
        data = path.read_bytes()
        path.unlink()
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            st, _, body = self.req("GET", "/api/tts-test", headers=self.bearer())
        self.assertEqual((st, json.loads(body)), (503, {"error": "the files are not on the server"}))
        path.write_bytes(data)
        self.info()

    def post(self, body, headers=None):
        out = io.StringIO()
        with contextlib.redirect_stderr(out), contextlib.redirect_stdout(out):
            st, _, _ = self.req("POST", "/api/tts-test-result", body, self.bearer(headers))
        return st, out.getvalue()

    def test_a_report_is_one_log_line(self):
        st, out = self.post(b'{"ev":"load","backend":"wasm","load_ms":4200,"threads":2}')
        self.assertEqual(st, 200)
        self.assertIn("tts test ev=load backend=wasm load_ms=4200 threads=2", out)

    def test_bad_reports_are_refused(self):
        self.assertEqual(self.post(b"nonsense")[0], 400)
        self.assertEqual(self.post(b'{"ev":"run","x":"' + b"a" * 2000 + b'"}')[0], 413)
        st, out = self.post(b'{"ev":"run"}', {"Origin": "https://evil.example"})
        self.assertEqual(st, 403)
        self.assertNotIn("tts test", out)

    def test_rate_limit(self):
        with mock.patch.object(vcs, "TTS_TEST_REPORTS_PER_MINUTE", 2):
            self.assertEqual([self.post(b'{"ev":"run"}')[0] for _ in range(3)], [200, 200, 429])


class PipelineTests(unittest.TestCase):
    @unittest.skipUnless(NODE, "node is not installed")
    def test_text_preprocessing_equals_the_python_package(self):
        try:
            from supertonic.core import UnicodeProcessor
        except ImportError:
            self.skipTest("supertonic is not installed")
        python = UnicodeProcessor.__new__(UnicodeProcessor)          # preprocessing needs no model file
        texts = [*tts_test.SENTENCES, "no full stop", "  spaced   out , really !  ", "e.g., a “quote” — and/or [this]",
                 "mail me @ home #1 ''twice'' 😀 ♥", "café naïve"]
        script = ("const fs=require('fs');const src=fs.readFileSync(process.argv[1],'utf8');"
                  "import('data:text/javascript,'+encodeURIComponent(src)).then(m=>process.stdout.write("
                  "JSON.stringify(JSON.parse(process.argv[2]).map(t=>m.preprocessText(t,'en')))))")
        out = subprocess.run([NODE, "-e", script, str(ROOT / "web" / "tts-test-pipeline.js"), json.dumps(texts)],
                             capture_output=True, text=True, check=True, timeout=60).stdout
        self.assertEqual(json.loads(out), [python._preprocess_text(t, "en") for t in texts])


if __name__ == "__main__":
    unittest.main()
