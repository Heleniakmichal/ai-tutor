"""Usage records of the model API (docs/adr/0008): fake model, fake database. No network, nothing billed.
The SQL itself is tested against a real server in test_db_postgres.py."""
from __future__ import annotations

import contextlib
import io
import json
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hermetic  # noqa: E402,F401  (neutral environment first, see tests/hermetic.py)

from ai_tutor import api_agent, claude_api, config, db, telemetry  # noqa: E402
from ai_tutor import server as vcs  # noqa: E402

from test_api_agent import (KEY, AgentCase, FakeClient, Gate, block, delta, reply_events, start,  # noqa: E402
                            status_error)
from test_saved import FakeDb  # noqa: E402
from test_server import TOKEN, fake_stt, fake_wav  # noqa: E402

SECRET = "zebra-umbrella"           # must never appear in a record


class UsageDb:
    """What UsageLog needs of db.Database. `down`: every write fails; `hold`: writes wait for it."""

    def __init__(self):
        self.records, self.migrations, self.down, self.hold, self.closed = [], 0, False, None, False

    def migrate(self):
        if self.down:
            raise db.DbError("OperationalError", down=True)
        self.migrations += 1

    def add_usage(self, record):
        if self.hold:
            self.hold.wait(10)
        if self.down:
            raise db.DbError("OperationalError", down=True)
        self.records.append(record)

    def close(self):
        self.closed = True


class RecordCase(AgentCase):
    def make(self, *scripts, **budget):
        agent, client = super().make(*scripts, **budget)
        self.addCleanup(agent.usage.close)
        return agent, client

    def records(self, agent):
        self.assertTrue(agent.usage.flush())
        return telemetry.read_usage(agent.usage.path, "")

    def only(self, agent):
        records = self.records(agent)
        self.assertEqual(len(records), 1, records)
        return records[0]


class OneRecordPerRequestTests(RecordCase):
    def test_a_normal_reply(self):
        agent, _ = self.make(reply_events(f"Nice {SECRET}. ", "And you?", input_tokens=100, output_tokens=1,
                                          cache_read_input_tokens=700, cache_creation_input_tokens=50))
        self.say(agent, f"my secret is {SECRET}", "strict", model="sonnet", effort="medium")
        r = self.only(agent)
        self.assertEqual(set(r), set(telemetry.USAGE_FIELDS))
        self.assertEqual((r["gen_ai.request.model"], r["gen_ai.request.reasoning.level"], r["ai_tutor.mode"],
                          r["ai_tutor.outcome"], r["error.type"], r["ai_tutor.usage.estimated"]),
                         ("claude-sonnet-5-6", "medium", "strict", "ok", None, False))
        self.assertEqual(r["gen_ai.conversation.id"], agent.history.current()[0])
        # the convention counts cached tokens as input; the price is still worked out on the separate numbers
        self.assertEqual((r["gen_ai.usage.input_tokens"], r["gen_ai.usage.cache_read.input_tokens"],
                          r["gen_ai.usage.cache_write.input_tokens"], r["gen_ai.usage.output_tokens"]),
                         (850, 700, 50, 20))
        self.assertAlmostEqual(r["ai_tutor.cost_usd"], claude_api.cost_usd("sonnet", {
            "input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 700,
            "cache_creation_input_tokens": 50}), places=8)
        self.assertGreaterEqual(r["gen_ai.client.inference.duration"], r["ai_tutor.time_to_first_text"])
        self.assertTrue(r["started_at"].endswith("+00:00"))
        text = agent.usage.path.read_text()
        for private in (SECRET, KEY, "cred"):
            self.assertNotIn(private, text)
        self.assertEqual(stat.S_IMODE(agent.usage.path.stat().st_mode), 0o600)

    def test_a_news_reply(self):
        events = reply_events("A probe landed. ", "Did you hear?")
        events[-1].usage.server_tool_use = mock.Mock(web_search_requests=1)
        agent, _ = self.make(events)
        self.say(agent, info={"news": True}, mode="chat")
        r = self.only(agent)
        self.assertEqual((r["ai_tutor.mode"], r["ai_tutor.web_searches"], r["ai_tutor.outcome"]), ("news", 1, "ok"))
        self.assertGreaterEqual(r["ai_tutor.cost_usd"], claude_api.SEARCH_PRICE)
        for text in (api_agent.NEWS_QUESTION, "probe"):
            self.assertNotIn(text, agent.usage.path.read_text())

    def test_the_duration_does_not_include_the_time_we_take_to_speak_the_reply(self):
        agent, _ = self.make()
        with contextlib.redirect_stderr(io.StringIO()):
            chunks = agent.run("hi", "chat")
            next(chunks)
            time.sleep(0.6)                     # synthesis of the first sentence
            list(chunks)
        self.assertLess(self.only(agent)["gen_ai.client.inference.duration"], 0.5)

    def test_refused_before_anything_was_generated(self):
        agent, _ = self.make(status_error(401, "authentication_error"))
        with self.assertRaises(api_agent.ApiTurnError):
            self.say(agent, SECRET)
        r = self.only(agent)
        self.assertEqual((r["ai_tutor.outcome"], r["error.type"], r["ai_tutor.usage.estimated"]),
                         ("error", "authentication", False))
        self.assertEqual((r["gen_ai.usage.input_tokens"], r["gen_ai.usage.output_tokens"], r["ai_tutor.cost_usd"],
                          r["ai_tutor.time_to_first_text"]), (0, 0, 0, None))

    def test_failed_half_way_the_counts_are_marked_as_estimated(self):
        agent, _ = self.make([start(), block(), delta("Half a reply. "), claude_api.ModelError("overloaded", SECRET)])
        with self.assertRaises(api_agent.ApiTurnError):
            self.say(agent)
        r = self.only(agent)
        self.assertEqual((r["ai_tutor.outcome"], r["error.type"], r["ai_tutor.usage.estimated"]),
                         ("error", "overloaded", True))
        self.assertGreater(r["gen_ai.usage.output_tokens"], 1)
        self.assertNotIn(SECRET, agent.usage.path.read_text())

    def test_hang_up_and_abort_all_are_aborted(self):
        gate = Gate()
        agent, _ = self.make([start(), block(), delta("First sentence here. "), gate],
                             [start(), block(), delta("First sentence here. "), Gate()])
        with contextlib.redirect_stderr(io.StringIO()):
            chunks = agent.run("hi", "chat")
            next(chunks)
            chunks.close()                      # the page hung up
            chunks = agent.run("hi", "chat")
            next(chunks)
            self.assertEqual(agent.abort_all(), 1)      # new conversation, sign-out, restart
            with contextlib.suppress(api_agent.ApiTurnError):
                list(chunks)
        records = self.records(agent)
        self.assertEqual([(r["ai_tutor.outcome"], r["error.type"], r["ai_tutor.usage.estimated"]) for r in records],
                         [("aborted", None, True)] * 2)
        self.assertEqual((agent._replies, agent._aborted), (set(), set()))

    def test_timeout_refusal_and_cut_off_stream(self):
        refusal = reply_events("No. ")
        refusal[-1].delta.stop_reason = "refusal"
        agent, _ = self.make([start(), Gate()], refusal, [start(), block(), delta("Cut")])
        for limit in (0.3, 30, 30):
            with mock.patch.object(config, "AGENT_TIMEOUT", limit), contextlib.suppress(api_agent.ApiTurnError):
                self.say(agent)
        self.assertEqual([r["error.type"] for r in self.records(agent)], ["timeout", "refusal", "incomplete"])

    def test_no_request_no_record(self):
        agent, client = self.make(max_turns=0)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(api_agent.ApiTurnError):
            list(agent.run("hi", "chat"))
        self.assertEqual((client.requests, self.records(agent)), ([], []))


class NeverInTheWayTests(RecordCase):
    def test_a_database_that_hangs_does_not_delay_the_reply(self):
        agent, _ = self.make()
        store = UsageDb()
        store.hold = threading.Event()
        agent.usage.db = store
        t0 = time.monotonic()
        chunks, _ = self.say(agent)
        self.assertTrue(chunks)
        self.assertLess(time.monotonic() - t0, 2)
        store.hold.set()
        self.assertTrue(agent.usage.flush())
        self.assertEqual((len(store.records), store.migrations), (1, 1))
        self.assertFalse(agent.usage.path.exists())

    def test_database_down_goes_to_the_file_and_says_so_once(self):
        agent, _ = self.make()
        store = UsageDb()
        store.down = True
        agent.usage.db = store
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            for _ in range(2):
                list(agent.run("hi", "chat"))
            self.assertTrue(agent.usage.flush())
        self.assertEqual(err.getvalue().count("usage: database write failed (OperationalError)"), 1)
        self.assertEqual(len(telemetry.read_usage(agent.usage.path, "")), 2)
        store.down = False                      # back again: the database takes the next one
        self.say(agent)
        self.assertTrue(agent.usage.flush())
        self.assertEqual((len(store.records), len(telemetry.read_usage(agent.usage.path, ""))), (1, 2))

    def test_nowhere_to_write_drops_with_a_log_line(self):
        agent, _ = self.make()
        agent.usage.path = self.state           # a folder: cannot be appended to
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertTrue(list(agent.run("hi", "chat")))
            self.assertTrue(agent.usage.flush())
        self.assertIn("usage record dropped", err.getvalue())

    def test_a_broken_recorder_does_not_break_the_reply(self):
        agent, _ = self.make()
        with mock.patch.object(agent.usage, "record", side_effect=RuntimeError(SECRET)):
            chunks, _ = self.say(agent)
        self.assertTrue(chunks)
        self.assertIn("api usage record dropped (RuntimeError)", self.log)
        self.assertEqual(len(agent.history.current()[2]), 2)

    def test_close_writes_what_is_waiting_also_when_the_database_hangs(self):
        store = UsageDb()
        store.hold = threading.Event()
        self.addCleanup(store.hold.set)
        log = telemetry.UsageLog(self.state / "u.jsonl", store)
        for n in range(3):
            log.record(dict.fromkeys(telemetry.USAGE_FIELDS, str(n)))
        with mock.patch.object(telemetry, "CLOSE_WAIT_S", 0.2):
            log.close()
        self.assertEqual(sorted(r["id"] for r in telemetry.read_usage(log.path, "")), ["0", "1", "2"])
        log.record(dict.fromkeys(telemetry.USAGE_FIELDS, "late"))
        self.assertEqual(len(telemetry.read_usage(log.path, "")), 4)


class ServerWiringTests(unittest.TestCase):
    def test_recorded_in_the_database_also_without_consent_to_save_conversations(self):
        state = Path(tempfile.mkdtemp(prefix="ai-tutor-test-"))
        self.addCleanup(shutil.rmtree, state, True)
        made = []

        def database(url):
            fake = FakeDb()
            fake.add_usage = lambda record: fake.calls.append(("usage", record))
            made.append(fake)
            return fake

        with contextlib.redirect_stderr(io.StringIO()), mock.patch.object(db, "Database", database), \
                mock.patch.multiple(config, BACKEND="api", DATABASE_URL="postgresql://example.invalid/x",
                                    ANTHROPIC_API_KEY=KEY):
            app = vcs.App(TOKEN, state, stt=fake_stt, tts=fake_wav)
            app.api._model = claude_api.ClaudeModel(KEY, client=FakeClient())
            self.addCleanup(app.owner_space.store.close)
            app.claim_conversation(app.identify(f"Bearer {TOKEN}", None)[1])
            list(app.run_agent(app.owner_space, "hi", "chat", lambda: None, "haiku", {}))
            app.api.close()
        self.assertEqual(len(made), 2)          # the recorder has its own connection
        self.assertIsNot(app.api.usage.db, app.owner_space.store.db)
        self.assertEqual([c[0] for c in app.api.usage.db.calls if isinstance(c, tuple)], ["usage"])
        self.assertFalse(app.owner_space.store.saving())


def record(day="2026-03-05", model="claude-haiku-5-5", wait=1.0, **kw):
    r = {"id": str(uuid.uuid4()), "started_at": f"{day}T10:00:00.000+00:00", "gen_ai.request.model": model,
         "gen_ai.request.reasoning.level": "low", "ai_tutor.mode": "chat", "gen_ai.conversation.id": None,
         "gen_ai.usage.input_tokens": 1000, "gen_ai.usage.cache_read.input_tokens": 600,
         "gen_ai.usage.cache_write.input_tokens": 100, "gen_ai.usage.output_tokens": 50, "ai_tutor.web_searches": 0,
         "ai_tutor.usage.estimated": False, "ai_tutor.cost_usd": 0.001, "ai_tutor.time_to_first_text": wait,
         "gen_ai.client.inference.duration": 2.0, "ai_tutor.outcome": "ok", "error.type": None}
    r.update(kw)
    return r


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp(prefix="ai-tutor-test-"))
        self.addCleanup(shutil.rmtree, self.state, True)

    def run_usage(self, *args, url=""):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.multiple(config, DATABASE_URL=url, STATE_DIR=self.state,
                                 TELEMETRY_FILE=self.state / "telemetry.jsonl"), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = db.main(["usage", *args])
        return code, out.getvalue(), err.getvalue()

    def rows(self, out):
        return [line.split() for line in out.splitlines()[1:] if line[:2] == "20"]

    def test_numbers_per_day_and_model(self):
        records = [record(wait=n / 10) for n in range(1, 21)]
        records += [record(model="claude-sonnet-5-6", wait=None, **{"ai_tutor.outcome": "error",
                                                                    "ai_tutor.usage.estimated": True})]
        out = telemetry.usage_report(records + records[:3])          # an id is counted once
        rows = self.rows(out)
        self.assertEqual(rows[0], ["2026-03-05", "claude-haiku-5-5", "20", "0", "20000", "12000", "2000", "1000", "0",
                                   "0.0200", "0.00100", "60%", "1.00", "1.90"])
        self.assertEqual(rows[1][1:4] + rows[1][-2:], ["claude-sonnet-5-6", "1", "1", "-", "-"])
        self.assertIn("total: 21 API requests, $0.0210; 1 with estimated token counts", out)

    def test_from_the_file_without_a_database_and_only_the_asked_days(self):
        log = telemetry.UsageLog(self.state / "telemetry.jsonl")
        log.record(record(day=telemetry.now_iso()[:10]))
        log.record(record(day="2001-01-01"))
        log.close()
        with open(log.path, "a") as f:
            f.write('{"name": "ai_tutor.turn"}\nbroken gen_ai.client.inference line\n')
        code, out, _ = self.run_usage("--days", "7")
        self.assertEqual((code, len(self.rows(out))), (0, 1), out)
        self.assertEqual(len(self.rows(self.run_usage("--days=9999")[1])), 2)
        for bad in (["--days"], ["--days", "0"], ["--days", "x"], ["7"]):
            self.assertEqual(self.run_usage(*bad)[0], 2, bad)

    def test_nothing_recorded(self):
        code, out, _ = self.run_usage()
        self.assertEqual((code, out.strip()), (0, "no usage records in this period"))

    def test_database_down_shows_the_file_and_says_so(self):
        code, out, err = self.run_usage(url="postgresql://someone:hunter2@127.0.0.1:1/nothing_test")
        self.assertEqual(code, 1)
        self.assertIn("only the records in the local file", err)
        self.assertNotIn("hunter2", out + err)


if __name__ == "__main__":
    unittest.main()
