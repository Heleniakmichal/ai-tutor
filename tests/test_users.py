"""Users are kept apart (docs/security.md, "Users"): two people on one server, each trying to read, continue, delete and
spend what is the other's. The second one exists only here (App.add_user): there are no accounts yet.

The model and the database are fakes (test_api_agent.FakeClient, test_saved.FakeDb); no network."""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import http.client
import inspect
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hermetic  # noqa: E402,F401  (neutral environment first, see tests/hermetic.py)

from ai_tutor import api_agent, claude_api, config, device_voice, prompts, saved, stt_test, users  # noqa: E402
from ai_tutor import server as vcs  # noqa: E402

from test_api_agent import KEY, FakeClient, Gate, block, delta, end, reply_events, start  # noqa: E402
from test_saved import FakeDb, flush  # noqa: E402
from test_server import TOKEN, fake_stt, fake_wav  # noqa: E402

OTHER_TOKEN = "u" * 43
A_SECRET, B_SECRET = "my heliotrope secret", "my vermilion secret"
A_NAME = "Ownername"        # what the owner configured to be called
# every route of the server, and the tests below that hold two users against each other on it. `None`: it neither reads
# nor changes anything that belongs to a person.
ROUTES = {
    "/auth/exchange": "sign_in", "/api/login": "sign_in", "/api/auth-info": None,
    "/api/status": "what_the_tutor_remembers", "/api/conversation": "what_the_tutor_remembers",
    "/api/turn": "audio_turn", "/api/text-turn": "file_history", "/api/context-news": "news",
    "/api/reset": "file_history", "/api/logout": "file_history",
    "/api/segment": "segments", "/api/segment-text": "segments",
    "/api/speak": "rate_limits", "/api/device-voice-report": "rate_limits", "/api/call-visibility": "rate_limits",
    "/api/mic-report": "rate_limits",
    "/api/tts-test": None, "/api/tts-test-result": "rate_limits",
    "/api/stt-test": "recognition_comparison", "/api/stt-test-result": "rate_limits",
    "/api/stt-test-reference": "recognition_comparison",
    "/api/store": "saved_conversations", "/api/conversations": "saved_conversations",
    "/api/conversations/": "saved_conversations", "/api/saving": "consent",
    "/api/conversations/delete": "saved_conversations", "/api/conversations/delete-all": "saved_conversations",
    "/api/admin/restart": "restart",
    "/api/voices": None, "/api/stt": None, "/api/device-voice": None,
}


class Person:
    """One signed-in browser."""

    def __init__(self, case, token: str):
        self.case, self.token, self.cookie = case, token, ""
        st, resp, data = case.raw("POST", "/auth/exchange", json.dumps({"token": token}),
                                  {"Content-Type": "application/json"})
        case.assertEqual(st, 200, data)
        self.cookie = resp.getheader("Set-Cookie").split(";")[0]

    def req(self, method, path, body=None, headers=None):
        h = {"Cookie": self.cookie, "Content-Type": "application/json", **(headers or {})}
        return self.case.raw(method, path, body, h)

    def get(self, path, status=200):
        st, _, data = self.req("GET", path)
        self.case.assertEqual(st, status, data)
        return json.loads(data)

    def post(self, path, body=None, status=200):
        st, _, data = self.req("POST", path, json.dumps({} if body is None else body))
        self.case.assertEqual(st, status, data)
        return json.loads(data)

    def turn(self, text, conversation="", path="/api/text-turn", body=None, status=200):
        headers = {"X-Conversation": conversation} if conversation else {}
        st, _, data = self.req("POST", path, json.dumps({"text": text}) if body is None else body, headers)
        self.case.assertEqual(st, status, data)
        if status != 200:
            return json.loads(data)
        return {e["type"]: e for e in map(json.loads, data.splitlines())}

    def info(self):
        return self.get("/api/conversation")


class TwoUsers(unittest.TestCase):
    database = False
    settings: dict = {}

    def setUp(self):
        self.state = Path(tempfile.mkdtemp(prefix="ai-tutor-users-"))
        self.addCleanup(shutil.rmtree, self.state, True)
        for target, values in ((prompts, {"LEARNER": A_NAME}), (config, self.settings)):
            if values:
                patcher = mock.patch.multiple(target, **values)
                patcher.start()
                self.addCleanup(patcher.stop)
        err = contextlib.redirect_stderr(io.StringIO())
        err.__enter__()
        self.addCleanup(err.__exit__, None, None, None)
        self.client, self.db = FakeClient(), FakeDb()
        history = api_agent.HistoryStore(self.state / "conversations")
        if self.database:
            history = saved.SavedStore(history, self.db, self.state, start=False)
        api = api_agent.ApiAgent(self.state, model=claude_api.ClaudeModel(KEY, client=self.client), api_key=KEY,
                                 history=history)
        self.app = vcs.App(TOKEN, self.state, stt=fake_stt, tts=fake_wav, api=api)
        self.app.add_user("guest", OTHER_TOKEN)
        self.app.stt_assets = self.app.tts_assets = None
        self.srv = vcs.make_server(self.app, 0)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.stop)
        self.a, self.b = Person(self, TOKEN), Person(self, OTHER_TOKEN)

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()
        for space in list(self.app._spaces.values()):
            if space.store:
                space.store.close()

    def raw(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, r, data

    def sent(self, i=-1) -> str:
        """Everything the model was given in one request."""
        return json.dumps(self.client.requests[i])

    def space(self, key):
        return self.app.space(self.app.owner_space.user if key == "owner" else users.other(key))

    def count(self, key) -> int:
        path = self.state / "users" / key / "api-usage.json"
        return json.loads(path.read_text())["turns"] if path.is_file() else 0


class RouteListTests(unittest.TestCase):
    def test_every_route_has_a_two_user_test_or_is_known_to_hold_nothing_personal(self):
        code = inspect.getsource(vcs.Handler)
        found = set(re.findall(r'"(/(?:api|auth)/[a-z/-]*)"', code))
        self.assertEqual(found, set(ROUTES))
        tests = " ".join(name for cls in (FileTests, SavedTests, LimitTests) for name in dir(cls))
        for route, test in ROUTES.items():
            if test:
                self.assertIn(f"test_{test}", tests, route)


class FileTests(TwoUsers):
    """Without a database: the conversation in files, limits, sign-in."""

    def test_sign_in(self):
        self.assertNotEqual(self.a.cookie, self.b.cookie)
        # the owner's cookie and the tags derived from it are what the previous release issued: nobody is signed out,
        # and neither the stored conversation nor the copy in the browser changes owner
        self.assertEqual(self.a.cookie, f"{vcs.COOKIE_NAME}={vcs.cookie_value_for(TOKEN)}")
        old = hmac.new(vcs.cookie_value_for(TOKEN).encode(), b"transcript-owner|", hashlib.sha256).hexdigest()[:24]
        self.assertEqual((self.a.info()["user"], self.a.info()["account"]), (old, "owner"))
        self.assertEqual(self.b.info()["account"], "guest")
        self.assertNotEqual(self.b.info()["user"], old)
        for person, token, account in ((self.a, TOKEN, "owner"), (self.b, OTHER_TOKEN, "guest")):
            for headers in ({"Authorization": f"Bearer {token}"}, {"Cookie": person.cookie}):
                self.assertEqual(json.loads(self.raw("GET", "/api/conversation", headers=headers)[2])["account"], account)
        st, resp, _ = self.raw("POST", "/api/login", json.dumps({"token": OTHER_TOKEN}))
        self.assertEqual((st, resp.getheader("Set-Cookie").split(";")[0]), (200, self.b.cookie))

    def test_an_unknown_sign_in_is_nobody_on_every_route(self):
        self.a.turn(A_SECRET)
        before = len(self.client.requests)
        for route in ROUTES:
            if route in ("/auth/exchange", "/api/login", "/api/auth-info"):
                continue
            for headers in ({}, {"Authorization": "Bearer " + "x" * 43}, {"Cookie": f"{vcs.COOKIE_NAME}=zzz"}):
                self.app._auth_fails.clear()
                self.app._auth_fails_by_hint.clear()
                for method in ("GET", "POST"):
                    st, _, data = self.raw(method, route, "{}" if method == "POST" else None, headers)
                    self.assertEqual(st, 401, (route, method, data))
        self.assertEqual(len(self.client.requests), before)
        self.assertEqual(self.a.info()["conversation"], self.space("owner").history.current()[0])

    def test_what_the_tutor_remembers(self):
        conv = self.a.turn(A_SECRET)["transcript"]["conversation"]
        self.assertEqual(self.a.info()["conversation"], conv)
        self.assertTrue(self.a.get("/api/status")["session"])
        self.assertEqual(self.b.info()["conversation"], "")
        self.assertFalse(self.b.get("/api/status")["session"])

    def test_file_history(self):
        a = self.a.turn(A_SECRET)["transcript"]["conversation"]
        # B cannot continue it, also not by naming it
        b = self.b.turn(B_SECRET, conversation=a)["transcript"]["conversation"]
        self.assertNotEqual(a, b)
        self.assertNotIn(A_SECRET, self.sent())
        self.a.turn("and then")
        self.assertIn(A_SECRET, self.sent())
        self.assertNotIn(B_SECRET, self.sent())
        # their files are in different folders, private ones
        self.assertEqual([p.name for p in (self.state / "conversations").iterdir()], [f"{a}.json"])
        guest = self.state / "users" / "guest"
        self.assertEqual([p.name for p in (guest / "conversations").iterdir()], [f"{b}.json"])
        self.assertEqual({(self.state / "users").stat().st_mode & 0o777, guest.stat().st_mode & 0o777,
                          (guest / "conversations").stat().st_mode & 0o777}, {0o700})
        self.assertEqual((guest / "conversations" / f"{b}.json").stat().st_mode & 0o777, 0o600)
        # B's "New conversation" and "Sign out" leave A's alone, and the other way round
        for path in ("/api/reset", "/api/logout"):
            self.b.turn(B_SECRET)
            self.b.post(path)
            self.assertEqual((self.a.info()["conversation"], self.b.info()["conversation"]), (a, ""), path)
        self.b.turn(B_SECRET)
        self.a.post("/api/logout")
        self.assertEqual(self.a.info()["conversation"], "")
        self.assertNotEqual(self.b.info()["conversation"], "")

    def test_each_is_called_by_their_own_name(self):
        self.a.turn("hello there")
        self.assertIn(A_NAME, self.sent())
        self.b.turn("hello there")
        self.b.turn("and again", conversation="")
        self.assertNotIn(A_NAME, self.sent())
        self.assertNotIn(A_NAME, json.dumps(self.b.info()))

    def test_audio_turn(self):
        self.a.turn(A_SECRET)
        events = self.b.turn("", path="/api/turn", body=b"audio")
        self.assertNotIn(A_SECRET, self.sent())
        self.assertEqual(self.b.info()["conversation"], events["transcript"]["conversation"])
        self.assertEqual((self.count("owner"), self.count("guest")), (1, 1))

    def test_news(self):
        a = self.a.turn(A_SECRET)["transcript"]["conversation"]
        self.b.turn("", path="/api/context-news", body="{}")
        self.assertNotIn(A_SECRET, self.sent())
        self.assertEqual((self.a.info()["conversation"], self.count("owner"), self.count("guest")), (a, 1, 1))

    def test_segments(self):
        """Nothing is stored: what has to be separate is the allowance."""
        self.app.stt_assets = mock.Mock()
        for path, body in (("/api/segment", b"audio"), ("/api/segment-text", json.dumps({"text": "hi there"}))):
            self.space("owner").segments.times.clear()
            self.space("guest").segments.times.clear()
            self.app._all_segments.times.clear()
            with mock.patch.object(vcs, "SEGMENTS_PER_MINUTE", 2):
                self.assertEqual([self.b.req("POST", path, body)[0] for _ in range(3)], [200, 200, 429], path)
                self.assertEqual(self.a.req("POST", path, body)[0], 200, path)
        # B's jobs in flight do not take A's
        slots = self.space("guest").segment_slots
        for _ in range(vcs.MAX_SEGMENTS_INFLIGHT):
            self.assertTrue(slots.acquire(blocking=False))
        self.assertEqual(self.b.req("POST", "/api/segment", b"audio")[0], 429)
        self.assertEqual(self.a.req("POST", "/api/segment", b"audio")[0], 200)
        # a refusal over all users gives the user's own slot back
        taken = 0
        while self.app.segment_slots.acquire(blocking=False):
            taken += 1
        self.assertEqual(taken, vcs.MAX_SEGMENTS_INFLIGHT_ALL)
        self.assertEqual(self.a.req("POST", "/api/segment", b"audio")[0], 429)
        for _ in range(taken):
            self.app.segment_slots.release()
        self.assertEqual(self.a.req("POST", "/api/segment", b"audio")[0], 200)

    def test_recognition_comparison(self):
        """/stt-test: the recordings stay in the browser; the server says whose they may be and logs only the sender's."""
        self.app._stt_test = mock.Mock(**{"info.return_value": {"tag": "t"}})
        self.assertEqual((self.a.get("/api/stt-test")["account"], self.b.get("/api/stt-test")["account"]),
                         ("owner", "guest"))
        take = lambda account, text: {"ev": "take", "model": "base", "n": 1, "errors": 0, "account": account,  # noqa: E731
                                      "text": text}
        with mock.patch.object(vcs, "log") as log:
            self.a.post("/api/stt-test-result", take("owner", A_SECRET))
            self.b.post("/api/stt-test-result", take("guest", B_SECRET))
            # a page left open from the other sign-in, and one that does not say whose it is
            self.b.post("/api/stt-test-result", take("owner", A_SECRET), status=409)
            self.a.post("/api/stt-test-result", take("guest", B_SECRET), status=409)
            self.a.post("/api/stt-test-result", {"ev": "take", "n": 1}, status=409)
        lines = [c.args[0] for c in log.call_args_list if c.args[0].startswith("stt test")]
        self.assertEqual(lines, [f'stt test ev=take model=base n=1 errors=0 text="{A_SECRET}"',
                                 "stt test user=other ev=take model=base n=1 errors=0"])

        # recordings are sent for a reference by the owner only, and only the owner's own
        self.assertEqual((self.a.get("/api/stt-test")["reference"], self.b.get("/api/stt-test")["reference"]),
                         (True, False))
        self.app.stt = mock.Mock(return_value={"text": A_SECRET, "seconds": 1.0})
        send = lambda person, account: person.req(  # noqa: E731
            "POST", "/api/stt-test-reference", b"audio", {"X-Take": "1", "X-Mic": "phone", "X-Account": account})[0]
        self.assertEqual([send(self.b, "guest"), send(self.b, "owner"), send(self.a, "guest")], [403, 403, 409])
        self.app.stt.assert_not_called()
        self.assertEqual(send(self.a, "owner"), 200)
        self.app.stt.assert_called_once()

    def test_restart(self):
        with mock.patch.object(vcs, "running_under_systemd", lambda: True):
            self.app.restart_delay = 60
            self.b.post("/api/admin/restart", status=403)
            self.assertFalse(self.app.restarting)
            self.a.post("/api/admin/restart", status=202)
            self.app._restart_timer.cancel()
        self.assertNotIn(b'<button id="restartBtn" class="link" hidden', self.a.req("GET", "/")[2])
        self.assertIn(b'<button id="restartBtn" class="link" hidden', self.b.req("GET", "/")[2])

    def test_a_second_user_needs_the_api_backend_and_a_token_of_their_own(self):
        with self.assertRaises(ValueError):
            vcs.App(TOKEN, self.state).add_user("guest", OTHER_TOKEN)        # OpenCode reads files of the computer
        for key, token in (("guest2", TOKEN), ("guest2", OTHER_TOKEN), ("guest2", "short"), ("owner", "v" * 43),
                           ("guest", "v" * 43), ("../x", "v" * 43), ("", "v" * 43)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.app.add_user(key, token)


class SavedTests(TwoUsers):
    """With a database and consent."""

    database = True

    def setUp(self):
        super().setUp()
        self.a.post("/api/saving", {"on": True})
        self.b.post("/api/saving", {"on": True})
        self.db.note_rows[(self.uid("owner"), "cv.md")] = "note about the heliotrope job"
        self.space("owner").store._load_notes()

    def uid(self, handle):
        return self.db.users[handle]["id"]

    def texts(self, handle):
        return " ".join(m["text"] for k, c in self.db.convs.items() if k[0] == self.uid(handle) for m in c["messages"])

    def save(self):
        for key in ("owner", "guest"):
            flush(self.space(key).store)

    def test_saved_conversations(self):
        a = self.a.turn(A_SECRET)["transcript"]["conversation"]
        self.save()
        self.assertEqual(self.b.get("/api/conversations")["conversations"], [])
        self.assertEqual(self.b.get(f"/api/conversations/{a}", status=404)["gone"], True)
        self.assertEqual(self.b.get("/api/store")["current"], "")
        self.assertEqual(self.b.info()["conversation"], "")
        # naming it does not continue it
        b = self.b.turn(B_SECRET, conversation=a)["transcript"]["conversation"]
        self.assertNotEqual(a, b)
        self.assertNotIn(A_SECRET, self.sent())
        self.save()
        self.assertIn(A_SECRET, self.texts("owner"))
        self.assertNotIn(B_SECRET, self.texts("owner"))
        self.assertNotIn(A_SECRET, self.texts("guest"))
        # neither does a page that says nothing: "the latest one" is one's own latest
        self.b.turn("what did we say")
        self.assertNotIn(A_SECRET, self.sent())
        self.save()
        self.assertEqual([r["id"] for r in self.b.get("/api/conversations")["conversations"]], [b])
        # deleting: one by id, then all
        self.b.post("/api/conversations/delete", {"id": a})
        self.assertEqual([r["id"] for r in self.a.get("/api/conversations")["conversations"]], [a])
        self.assertIn(A_SECRET, json.dumps(self.a.get(f"/api/conversations/{a}")))
        self.b.post("/api/conversations/delete-all", {"all": True})
        self.assertEqual(self.texts("guest"), "")
        self.assertIn(A_SECRET, self.texts("owner"))
        # ... and B's deletion of A's id did not hide it from A either
        self.assertEqual(self.a.turn("go on", conversation=a)["transcript"]["conversation"], a)
        self.assertIn(A_SECRET, self.sent())
        self.a.post("/api/conversations/delete-all", {"all": True})
        self.assertEqual(self.texts("owner"), "")

    def test_notes(self):
        self.a.turn("hello there")
        self.assertIn("heliotrope job", self.sent())
        self.b.turn("hello there")
        self.assertNotIn("heliotrope", self.sent())
        self.assertEqual(self.b.get("/api/store")["notes"], [])
        self.assertEqual(self.a.get("/api/store")["notes"], ["cv.md"])

    def test_consent(self):
        self.b.post("/api/saving", {"on": False})
        self.assertEqual((self.a.get("/api/store")["saving"], self.b.get("/api/store")["saving"]), (True, False))
        self.assertEqual([self.db.users[h]["saving"] for h in ("owner", "guest")], [True, False])
        self.assertTrue(self.a.info()["store"]["saving"])
        marker = lambda folder: json.loads((folder / "db-saving.json").read_text())["saving"]      # noqa: E731
        self.assertEqual((marker(self.state), marker(self.state / "users" / "guest")), (True, False))
        conv = self.b.turn(B_SECRET)["transcript"]["conversation"]
        self.assertIsNone(saved.parse_id(conv))
        self.save()
        self.assertEqual(self.texts("guest"), "")

    def test_what_waits_for_the_database_stays_with_its_user_and_survives_a_restart(self):
        self.db.down = True
        self.a.turn(A_SECRET)
        self.b.turn(B_SECRET)
        self.assertNotIn(A_SECRET, self.sent())
        self.assertEqual((self.a.get("/api/store")["pending"], self.b.get("/api/store")["pending"]), (1, 1))
        guest = self.state / "users" / "guest" / "db-outbox.json"
        self.assertIn(B_SECRET, guest.read_text())
        self.assertNotIn(A_SECRET, guest.read_text())
        self.assertNotIn(B_SECRET, (self.state / "db-outbox.json").read_text())
        self.assertEqual(guest.stat().st_mode & 0o777, 0o600)
        # a new process: the guest's store is opened at once, and writes under the guest's id
        self.db.down = False
        history = saved.SavedStore(api_agent.HistoryStore(self.state / "conversations"), self.db, self.state,
                                   start=False)
        api = api_agent.ApiAgent(self.state, model=claude_api.ClaudeModel(KEY, client=self.client), api_key=KEY,
                                 history=history)
        again = vcs.App(TOKEN, self.state, stt=fake_stt, tts=fake_wav, api=api)
        self.assertIn("guest", again._spaces)
        guest_store = again._spaces["guest"].store
        self.addCleanup(guest_store.close)
        deadline = time.monotonic() + 10
        while guest.is_file() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertIn(B_SECRET, self.texts("guest"))
        self.assertNotIn(B_SECRET, self.texts("owner"))


class LimitTests(TwoUsers):
    settings = {"API_USER_DAILY_TURNS": 2, "API_USER_DAILY_USD": 1.0}

    def test_daily_limits_are_per_user_inside_a_ceiling_over_all(self):
        self.app.api.budget.max_turns = 10          # the ceiling; the owner's own limit is taken from it
        self.assertEqual(self.space("owner").api.budget.own.max_turns, config.API_DAILY_TURNS)
        for _ in range(2):
            self.assertIn("reply", self.b.turn("hello there"))
        sent = len(self.client.requests)
        error = self.b.turn("hello there")["error"]["message"]
        self.assertIn("Your limit for today is reached (2 of 2", error)
        self.assertEqual(len(self.client.requests), sent)          # nothing was sent, nothing counted
        self.assertIn("reply", self.a.turn("hello there"))         # ... and A is not touched by it
        self.assertEqual((self.count("owner"), self.count("guest")), (1, 2))
        total = json.loads((self.state / "api-usage.json").read_text())
        self.assertEqual(total["turns"], 3)
        cost = lambda key: json.loads((self.state / "users" / key / "api-usage.json").read_text())["usd"]   # noqa: E731
        self.assertAlmostEqual(total["usd"], cost("owner") + cost("guest"))
        self.assertGreater(cost("guest"), cost("owner"))           # B's two replies are on B's count

    def test_the_ceiling_stops_everybody_and_tells_only_the_owner_the_totals(self):
        self.app.api.budget.max_turns = 1
        self.assertIn("reply", self.a.turn("hello there"))
        other = self.b.turn("hello there")["error"]["message"]
        self.assertEqual(other, "Today's limit of this server is reached. It starts again tomorrow.")
        self.assertIn("1 of 1 replies", self.a.turn("hello there")["error"]["message"])

    def test_one_turn_at_a_time_per_user_and_a_few_over_all(self):
        gate = Gate()
        self.addCleanup(gate.opened.set)
        self.client.scripts = [[start(), block(), delta("A long story. "), gate, end()]]
        results = []
        running = threading.Thread(target=lambda: results.append(self.a.turn(A_SECRET)), daemon=True)
        running.start()
        deadline = time.monotonic() + 10
        while not self.client.streams and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.a.turn("again", status=429)["error"], "another turn is still running")
        self.assertIn("reply", self.b.turn(B_SECRET))              # B is not held up by A
        self.assertNotIn(A_SECRET, self.sent())
        # the cap over all users: fill what is left
        taken = 0
        while self.app.turn_slots.acquire(blocking=False):
            taken += 1
        self.assertEqual(taken, config.TURNS_AT_ONCE - 1)
        before = self.count("guest")
        self.assertIn("busy", self.b.turn("hello there", status=429)["error"])
        self.assertEqual(self.count("guest"), before)              # a refusal costs nothing
        self.assertFalse(self.space("guest").turn_lock.locked())   # and holds nothing
        for _ in range(taken):
            self.app.turn_slots.release()
        self.assertIn("reply", self.b.turn("hello there"))
        gate.opened.set()
        running.join(10)
        self.assertIn("reply", results[0])

    def test_rate_limits(self):
        self.app.tts_assets = mock.Mock()
        routes = [
            ("/api/speak", json.dumps({"text": "Hello."}), (device_voice, "SPEAK_PER_MINUTE"), "speaks"),
            ("/api/device-voice-report", json.dumps({}), (device_voice, "REPORTS_PER_MINUTE"), "voice_reports"),
            ("/api/call-visibility", json.dumps({}), (vcs, "VISIBILITY_PER_MINUTE"), "visibility"),
            ("/api/mic-report", json.dumps({}), (vcs, "MIC_REPORTS_PER_MINUTE"), "mic_reports"),
            ("/api/tts-test-result", json.dumps({}), (vcs, "TTS_TEST_REPORTS_PER_MINUTE"), "tts_test_reports"),
            ("/api/stt-test-result", json.dumps({}), (stt_test, "REPORTS_PER_MINUTE"), "stt_test_reports"),
            ("/api/text-turn", json.dumps({"text": "hello there"}), (vcs, "TURNS_PER_MINUTE"), "turns"),
        ]
        for path, body, (module, name), window in routes:
            with self.subTest(path=path), mock.patch.object(module, name, 1):
                first = self.b.req("POST", path, body)[0]
                self.assertNotEqual(first, 429)
                self.assertEqual(self.b.req("POST", path, body)[0], 429)
                self.assertEqual(self.a.req("POST", path, body)[0], first)
                self.assertEqual(len(getattr(self.space("owner"), window).times), 1)

    def test_the_ceilings_over_all_users_are_above_what_one_user_can_use(self):
        with mock.patch.object(vcs, "TURNS_PER_MINUTE", 2):
            self.assertEqual([self.app.turn_allowed(self.space("guest")) for _ in range(9)].count(True), 2)
            self.assertTrue(self.app.turn_allowed(self.space("owner")))


class PageTests(unittest.TestCase):
    """The browser: another person on it sees nothing of the previous one."""

    def test_claim_under_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        js = """
const assert = require('assert'); const Chat = require(process.argv[1]);
let data = {};
const storage = { getItem: (k) => k in data ? data[k] : null, removeItem: (k) => { delete data[k]; },
                  setItem: (k, v) => { data[k] = String(v); } };
const s = Chat.createStore(() => storage);
const fill = () => { data = { 'alcall.chat': 'a', 'alcall.conv': 'b', 'alcall.phrase': 'c', 'alcall.mode': 'tutor' }; };
// what was stored before there were accounts is the owner's: kept for the owner, removed for anybody else
fill(); assert.strictEqual(s.claim('owner'), false);
assert.deepStrictEqual(Object.keys(data).sort(), ['alcall.account', 'alcall.chat', 'alcall.conv', 'alcall.mode', 'alcall.phrase']);
fill(); assert.strictEqual(s.claim('guest'), true);
assert.deepStrictEqual(data, { 'alcall.mode': 'tutor', 'alcall.account': 'guest' });
// the same person again keeps everything; the next one, and the owner coming back, do not get it
data['alcall.conv'] = 'x'; assert.strictEqual(s.claim('guest'), false); assert.strictEqual(data['alcall.conv'], 'x');
assert.strictEqual(s.claim('owner'), true); assert(!('alcall.conv' in data)); assert.strictEqual(s.claim('owner'), false);
// a server without accounts changes nothing; no storage is no error
fill(); assert.strictEqual(s.claim(undefined), false); assert.strictEqual(Object.keys(data).length, 4);
assert.strictEqual(Chat.createStore(() => { throw new Error('SecurityError'); }).claim('guest'), false);
"""
        r = subprocess.run([node, "-e", js, str(ROOT / "web" / "chat-store.js")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_page_wiring(self):
        app = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        shelf = (ROOT / "web" / "saved.js").read_text(encoding="utf-8")
        sync = app[app.index("function syncChat()"):]
        # the claim comes before anything of the answer is shown or saved.js reads what is stored
        self.assertLess(sync.index("chats.claim(info.account)"), sync.index("restoreChat(info)"))
        self.assertLess(sync.index("chats.claim(info.account)"), sync.index("syncShelf(info.store)"))
        self.assertIn("location.reload()", sync[:sync.index("restoreChat(info)")])
        self.assertIn("window.TutorChat.ACCOUNT_KEY", app)
        self.assertIn("shelf.signedOut()", app)
        self.assertIn("signedOut: function ()", shelf)
        # whatever the page keeps in the browser is either removed with the person or a setting of the device
        keys = set(re.findall(r"(?:loadSetting|loadStr|saveSetting|saveStr)\('([a-zA-Z]+)'", app))
        self.assertEqual(keys, {"mode", "model", "effort", "barge", "voice", "dvsteps", "anim", "phrase"})


if __name__ == "__main__":
    unittest.main()
