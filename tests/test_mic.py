"""The choice of microphone (web/mic.js): POST /api/mic-report, the files of the two pages, and the page's behaviour
(tests/mic_test.js, under node)."""
from __future__ import annotations

import contextlib
import io
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ai_tutor import server as vcs  # noqa: E402

from test_server import ServerCase  # noqa: E402

REPORT = {"where": "call", "why": "open", "chosen": 1, "missing": 0, "input": "phone", "rate": 48000, "echo": 0,
          "noise": 1, "gain": 1}


class MicReportTests(ServerCase):
    def setUp(self):
        super().setUp()
        self.app.owner_space.mic_reports.times.clear()

    def post(self, body, headers=None):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            status = self.req("POST", "/api/mic-report", body=body,
                              headers=self.bearer(headers) if headers != {} else {})[0]
        return status, [ln for ln in err.getvalue().splitlines() if " mic where=" in ln]

    def test_one_line_of_listed_words_and_numbers(self):
        status, lines = self.post(json.dumps(REPORT))
        self.assertEqual(status, 200)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].endswith(
            "mic where=call why=open input=phone chosen=1 missing=0 rate=48000 echo=0 noise=1 gain=1"), lines[0])

    def test_a_device_name_or_id_never_reaches_the_log(self):
        bad = dict(REPORT, input="Anna's AirPods", why="x\nturn model=forged", label="Anna's AirPods",
                   deviceId="abc123", rate=10 ** 30, echo=7)
        status, lines = self.post(json.dumps(bad))
        self.assertEqual(status, 200)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].endswith(
            "mic where=call why=? input=? chosen=1 missing=0 rate=1000000 echo=1 noise=1 gain=1"), lines[0])

    def test_refusals(self):
        self.assertEqual(self.post(json.dumps(REPORT), headers={})[0], 401)
        self.assertEqual(self.post(json.dumps(REPORT), headers={"Origin": "https://elsewhere.example"})[0], 403)
        for body in ("not json", "[1]", json.dumps(dict(REPORT, rate="fast")), '{"rate": Infinity}'):
            with self.subTest(body=body):
                self.assertEqual(self.post(body), (400, []))
        self.assertEqual(self.post("x" * (vcs.MAX_MIC_BODY + 1)), (413, []))

    def test_the_script_is_served_to_both_pages_and_needs_sign_in(self):
        self.assertEqual(self.req("GET", "/mic.js")[0], 401)
        status, _, data = self.req("GET", "/mic.js", headers=self.bearer())
        self.assertEqual(status, 200)
        self.assertIn(b"TutorMic", data)
        for page, script in (("index.html", "/app.js"), ("stt-test.html", "/stt-test.js")):
            html = (ROOT / "web" / page).read_text(encoding="utf-8")
            self.assertLess(html.index('src="/mic.js"'), html.index(f'src="{script}"'), page)

    def test_every_page_opens_the_microphone_through_the_choice(self):
        """A new getUserMedia call elsewhere would ignore the chosen microphone."""
        users = sorted(p.name for p in (ROOT / "web").glob("*.js") if "getUserMedia(" in p.read_text(encoding="utf-8"))
        self.assertEqual(users, ["mic.js"])


@unittest.skipUnless(shutil.which("node"), "node not installed")
class PageTests(unittest.TestCase):
    def test_the_choice_of_microphone_in_a_call(self):
        r = subprocess.run([shutil.which("node"), str(ROOT / "tests" / "mic_test.js")], capture_output=True, text=True,
                           timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout[:20000] + r.stderr)
        self.assertIn("\nmicrophone choice ok\n", r.stdout)
        # everything the page reported is a report the server takes, with no unknown word in it
        reports = json.loads(next(x for x in r.stdout.splitlines() if x.startswith("REPORTS "))[8:])
        for report in reports:
            self.assertNotIn("?", vcs.mic_line(json.dumps(report).encode()), report)


if __name__ == "__main__":
    unittest.main()
