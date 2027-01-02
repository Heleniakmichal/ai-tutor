"""The api backend (docs/adr/0005) with a fake SDK client: no network, no key, nothing billed."""
from __future__ import annotations

import contextlib
import http.client
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hermetic  # noqa: E402,F401  (neutral environment first, see tests/hermetic.py)

import anthropic  # noqa: E402
import httpx2  # noqa: E402

from ai_tutor import agent_policy, api_agent, claude_api, config  # noqa: E402
from ai_tutor import server as vcs  # noqa: E402

from test_server import TOKEN, ServerCase, fake_stt, fake_wav  # noqa: E402

KEY = "not-a-real-key-" + "x" * 40


def usage(**kw):
    base = dict(input_tokens=None, output_tokens=None, cache_read_input_tokens=None, cache_creation_input_tokens=None,
                server_tool_use=None)
    base.update(kw)
    return NS(**base)


def start(**kw):
    return NS(type="message_start", message=NS(usage=usage(**(kw or dict(input_tokens=100, output_tokens=1)))))


def block(kind="text", **kw):
    return NS(type="content_block_start", content_block=NS(type=kind, **kw))


def delta(text):
    return NS(type="content_block_delta", delta=NS(type="text_delta", text=text))


def end(reason="end_turn", **kw):
    return NS(type="message_delta", delta=NS(stop_reason=reason), usage=usage(**(kw or dict(output_tokens=20))))


def reply_events(*texts, **kw):
    return [start(**kw), block(), *(delta(t) for t in texts), end()]


class Gate:
    """An event list item: the fake stream blocks here until it is opened or closed."""

    def __init__(self):
        self.opened = threading.Event()


class FakeStream:
    def __init__(self, items):
        self.items, self.closed = items, threading.Event()

    def __iter__(self):
        for item in self.items:
            if isinstance(item, Gate):
                while not (item.opened.is_set() or self.closed.is_set()):
                    time.sleep(0.01)
                if self.closed.is_set():
                    return
                continue
            if isinstance(item, BaseException):
                raise item
            yield item

    def close(self):
        self.closed.set()


class FakeClient:
    """client.messages.create(**request): one script (list of events, or an exception) per call."""

    def __init__(self, *scripts):
        self.scripts, self.requests, self.streams = list(scripts), [], []
        self.messages = self

    def create(self, **request):
        self.requests.append(json.loads(json.dumps(request)))
        script = self.scripts.pop(0) if self.scripts else reply_events("That sounds lovely. ", "Tell me more?")
        if isinstance(script, BaseException):
            raise script
        self.streams.append(FakeStream(script))
        return self.streams[-1]


def status_error(status, kind="", message="", headers=None):
    cls = {401: anthropic.AuthenticationError, 429: anthropic.RateLimitError, 400: anthropic.BadRequestError,
           403: anthropic.PermissionDeniedError}.get(status, anthropic.APIStatusError)
    response = httpx2.Response(status, headers=headers, request=httpx2.Request("POST", claude_api.API_URL))
    return cls(message or "x", response=response, body={"error": {"type": kind, "message": message}})


class AgentCase(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp(prefix="ai-tutor-api-"))
        self.addCleanup(shutil.rmtree, self.state, True)

    def make(self, *scripts, **budget):
        client = FakeClient(*scripts)
        agent = api_agent.ApiAgent(self.state, model=claude_api.ClaudeModel(KEY, client=client), api_key=KEY)
        if budget:
            agent.budget = api_agent.Budget(self.state / "api-usage.json", **budget)
        agent.history.claim("cred", "")
        return agent, client

    def say(self, agent, text="hello there", mode="tutor", **kw):
        info = kw.pop("info", {})
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            chunks = list(agent.run(text, mode, info=info, **kw))
        self.log = err.getvalue()
        return chunks, info

    def stored(self, agent):
        return agent.history.current()[2]

    def used(self):
        return json.loads((self.state / "api-usage.json").read_text())


class RequestTests(AgentCase):
    def test_request_shape_and_effort(self):
        agent, client = self.make()
        chunks, info = self.say(agent, "I goed home", "strict")
        self.assertEqual(" ".join(chunks), "That sounds lovely. Tell me more?")
        r = client.requests[0]
        self.assertEqual((r["model"], r["output_config"], r["stream"]), ("claude-haiku-5-5", {"effort": "low"}, True))
        self.assertEqual(r["cache_control"], {"type": "ephemeral"})
        for absent in ("tools", "thinking", "temperature", "top_p", "top_k"):
            self.assertNotIn(absent, r)
        self.assertIn("MODE: STRICT", r["system"])
        self.assertNotIn("CONTEXT PROJECT", r["system"])
        self.assertEqual(r["messages"], [{"role": "user", "content": "Learner: I goed home"}])
        for effort in ("low", "medium", "high"):
            self.say(agent, model="sonnet", effort=effort)
            self.assertEqual(client.requests[-1]["output_config"], {"effort": effort})
            self.assertEqual(client.requests[-1]["model"], "claude-sonnet-5-6")

    def test_history_is_sent_with_the_next_turn(self):
        agent, client = self.make(reply_events("Nice to meet you, Anna."))
        self.say(agent, "my name is Anna")
        self.say(agent, "what is my name")
        self.assertEqual([(m["role"], m["content"]) for m in client.requests[1]["messages"]],
                         [("user", "Learner: my name is Anna"), ("assistant", "Nice to meet you, Anna."),
                          ("user", "Learner: what is my name")])

    def test_real_client_is_built_without_retries_tracing_or_env_redirect(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_BASE_URL": "https://elsewhere.invalid",
                                          "ANTHROPIC_LOG": "debug"}), mock.patch("anthropic.Anthropic") as made:
            claude_api.ClaudeModel(KEY)
            self.assertNotIn("ANTHROPIC_LOG", os.environ)
        kw = made.call_args.kwargs
        self.assertEqual((kw["base_url"], kw["max_retries"], kw["open_telemetry"]),
                         ("https://api.anthropic.com", 0, False))

    def test_real_sdk_accepts_the_request_and_reads_a_stream(self):
        """The real SDK over a fake transport: parameter names, event parsing and a mid-stream error."""
        sse = [("message_start", {"type": "message_start", "message": {
                    "id": "m", "type": "message", "role": "assistant", "content": [], "model": "claude-haiku-5-5",
                    "stop_reason": None, "usage": {"input_tokens": 9, "output_tokens": 1,
                                                   "cache_read_input_tokens": 700}}}),
               ("content_block_start", {"type": "content_block_start", "index": 0,
                                        "content_block": {"type": "text", "text": ""}}),
               ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                        "delta": {"type": "text_delta", "text": "Hi there. "}}),
               ("error", {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}})]
        body = "".join(f"event: {e}\ndata: {json.dumps(d)}\n\n" for e, d in sse).encode()
        sent = []

        def handler(request):
            sent.append(json.loads(request.content))
            return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=body)

        client = anthropic.Anthropic(api_key=KEY, max_retries=0, open_telemetry=False,
                                     http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
        reply = claude_api.ClaudeModel(KEY, client=client).stream(
            model="haiku", system="s", messages=[{"role": "user", "content": "hi"}], effort="low", search_uses=1)
        got = []
        with self.assertRaises(claude_api.ModelError) as raised:
            for event in reply:
                got.append(event)
        self.assertEqual(raised.exception.kind, "overloaded")
        self.assertEqual(got, [("usage", {"input_tokens": 9, "output_tokens": 1, "cache_read_input_tokens": 700}),
                               ("text", "Hi there. ")])
        self.assertEqual(sent[0]["tools"], [{"type": "web_search_20250305", "name": "web_search", "max_uses": 1}])
        self.assertEqual(sent[0]["output_config"], {"effort": "low"})


class ChunkTests(unittest.TestCase):
    def test_whole_sentences_only(self):
        self.assertEqual(api_agent.split_ready("Oh nice! You went to the", True), ("Oh nice!", "You went to the"))
        self.assertEqual(api_agent.split_ready("We met Dr. Smith at 3.5", True), ("", "We met Dr. Smith at 3.5"))
        self.assertEqual(api_agent.split_ready("No. Not yet", True), ("", "No. Not yet"))
        self.assertEqual(api_agent.split_ready("That is good. So is this. And", False),
                         ("That is good. So is this.", "And"))
        self.assertEqual(api_agent.split_ready("That is good. So is this. And", True)[0], "That is good.")
        self.assertEqual(api_agent.split_ready("Unfinished.", True), ("", "Unfinished."))


class HistoryTests(AgentCase):
    def test_private_file_bounded_and_cleared(self):
        h = api_agent.HistoryStore(self.state / "conversations", max_chars=2000)
        conv = h.claim("cred", "")
        for i in range(30):
            h.append(conv, h.generation, [{"role": "user", "text": f"q{i} " + "a" * 100},
                                          {"role": "assistant", "text": f"r{i} " + "b" * 100}])
        kept = h.current()[2]
        self.assertLessEqual(sum(len(m["text"]) for m in kept), 2000)
        self.assertEqual(kept[0]["role"], "user")
        self.assertTrue(kept[-1]["text"].startswith("r29 "))
        f = self.state / "conversations" / f"{conv}.json"
        self.assertEqual((f.stat().st_mode & 0o777, f.parent.stat().st_mode & 0o777), (0o600, 0o700))
        h.clear()
        self.assertEqual(list(f.parent.iterdir()), [])
        self.assertEqual(h.remembered("cred", ""), ("", None))

    def test_survives_a_restart_but_not_another_credential_or_user(self):
        first = api_agent.HistoryStore(self.state / "c")
        conv = first.claim("cred", "u1")
        first.append(conv, first.generation, [{"role": "user", "text": "secret plans"}])
        again = api_agent.HistoryStore(self.state / "c")
        self.assertEqual(again.remembered("cred", "u1"), (conv, conv))
        self.assertEqual(again.remembered("cred", "u2"), ("", None))
        self.assertEqual(again.remembered("rotated", "u1"), ("", None))
        self.assertNotEqual(again.claim("rotated", "u1"), conv)
        self.assertFalse(any("secret plans" in p.read_text() for p in (self.state / "c").iterdir()))

    def test_a_reply_that_ends_after_new_conversation_is_not_saved(self):
        h = api_agent.HistoryStore(self.state / "c")
        conv, generation = h.claim("cred", ""), h.generation
        h.clear()
        h.append(conv, generation, [{"role": "user", "text": "old"}])
        self.assertFalse(h.get())


class CancelTests(AgentCase):
    def test_closing_the_reply_cancels_the_request_and_keeps_what_was_said(self):
        gate = Gate()
        agent, client = self.make([start(), block(), delta("First sentence here. "), gate, delta("Never heard."), end()])
        info = {}
        with contextlib.redirect_stderr(io.StringIO()) as err:
            run = agent.run("tell me a story", "chat", info=info)
            self.assertEqual(next(run), "First sentence here.")
            run.close()
        self.assertTrue(client.streams[0].closed.is_set())
        self.assertEqual([m["text"] for m in self.stored(agent)],
                         ["Learner: tell me a story", "First sentence here."])
        self.assertIn("api request model=haiku status=cancelled", err.getvalue())
        self.assertGreater(info["cost_usd"], 0)
        self.assertGreater(self.used()["usd"], 0)
        self.assertEqual(agent._replies, set())

    def test_cut_off_while_speaking_after_the_reply_had_arrived(self):
        agent, client = self.make(reply_events("First sentence here. ", "And a second one."))
        info = {}
        with contextlib.redirect_stderr(io.StringIO()) as err:
            run = agent.run("tell me", "chat", info=info)
            next(run)
            time.sleep(0.2)
            run.close()
        self.assertEqual(info["usage"]["output_tokens"], 20)       # the reported count, not an estimate
        self.assertEqual(err.getvalue().count("api request "), 1)

    def test_hang_up_while_waiting_for_the_first_word(self):
        agent, client = self.make([Gate()])
        calls = []

        def ping():
            calls.append(1)
            if len(calls) > 2:
                raise BrokenPipeError

        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(BrokenPipeError):
            list(agent.run("are you there", "chat", ping=ping))
        self.assertTrue(client.streams[0].closed.is_set())
        self.assertEqual([m["role"] for m in self.stored(agent)], ["user"])


class CapAndErrorTests(AgentCase):
    def test_turn_cap_is_hard_and_survives_a_restart(self):
        agent, client = self.make(max_turns=2, max_usd=5.0)
        self.say(agent)
        self.say(agent)
        again = api_agent.ApiAgent(self.state, model=agent._model, api_key=KEY)
        again.budget = api_agent.Budget(self.state / "api-usage.json", max_turns=2, max_usd=5.0)
        again.history.claim("cred", "")
        with self.assertRaises(api_agent.ApiTurnError) as raised:
            self.say(again)
        self.assertIn("limit for Claude is reached", str(raised.exception))
        self.assertTrue(raised.exception.chat)
        self.assertEqual(len(client.requests), 2)

    def test_cost_cap_and_a_new_day(self):
        day = ["2026-01-01"]
        agent, client = self.make(reply_events("Big answer here.", input_tokens=1_000_000))
        agent.budget = api_agent.Budget(self.state / "api-usage.json", max_turns=99, max_usd=0.05,
                                        today=lambda: day[0])
        self.say(agent)
        with self.assertRaises(api_agent.ApiTurnError):
            self.say(agent)
        day[0] = "2026-01-02"
        self.say(agent)
        self.assertEqual((len(client.requests), self.used()["turns"]), (2, 1))

    def test_a_damaged_usage_file_stops_everything(self):
        agent, client = self.make()
        (self.state / "api-usage.json").write_text("{nonsense")
        with self.assertRaises(api_agent.ApiTurnError):
            self.say(agent)
        self.assertEqual(client.requests, [])

    def test_cost(self):
        u = dict(input_tokens=1000, output_tokens=100, cache_read_input_tokens=10000,
                 cache_creation_input_tokens=2000)
        self.assertAlmostEqual(claude_api.cost_usd("haiku", u), (1000 * .1 + 100 * .5 + 2000 * .125 + 10000 * .01) / 1e6)
        self.assertAlmostEqual(claude_api.cost_usd("sonnet", u), (1000 * 2 + 100 * 10 + 2000 * 2.5 + 10000 * .1) / 1e6)
        self.assertAlmostEqual(claude_api.cost_usd("haiku", {"input_tokens": 200_000}), 200_000 * .5 / 1e6)
        self.assertAlmostEqual(claude_api.cost_usd("haiku", {"searches": 1}), 0.01)

    def test_messages_for_the_user_and_nothing_leaks(self):
        cases = [
            (status_error(401, "authentication_error", "invalid x-api-key"), "rejected the API key"),
            (status_error(402, "billing_error"), "no credit"),
            (status_error(400, "invalid_request_error", "Your credit balance is too low"), "no credit"),
            (status_error(400, "invalid_request_error", "You have reached your specified API usage limits"),
             "spend limit"),
            (status_error(429, "rate_limit_error", headers={"retry-after": "7"}), "in 7 seconds"),
            (status_error(529, "overloaded_error"), "overloaded"),
            (status_error(500, "api_error"), "on its side"),
            (status_error(403, "permission_error"), "not allowed"),
            (status_error(400, "invalid_request_error", "PRIVATE WORDS echoed"), "refused the request"),
            (anthropic.APIConnectionError(request=httpx2.Request("POST", claude_api.API_URL)), "can't reach"),
        ]
        for error, expected in cases:
            agent, client = self.make(error)
            with self.assertRaises(api_agent.ApiTurnError) as raised:
                self.say(agent, "PRIVATE WORDS")
            self.assertIn(expected, str(raised.exception))
            self.assertNotIn("PRIVATE", str(raised.exception))
            self.assertEqual(len(client.requests), 1, "no retry")
            self.assertEqual(self.stored(agent), [], "an unanswered turn is not remembered")
        self.assertEqual(self.used()["usd"], 0.0, "refused requests are not billed")

    def test_error_half_way_keeps_the_partial_reply_and_counts_it(self):
        agent, client = self.make([start(), block(), delta("Half a reply. "), status_error(529, "overloaded_error")])
        got = []
        with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(api_agent.ApiTurnError):
            for chunk in agent.run("go on", "chat"):
                got.append(chunk)
        self.assertEqual(got, ["Half a reply."])
        self.assertEqual(len(self.stored(agent)), 2)
        self.assertIn("status=overloaded", err.getvalue())
        self.assertNotIn("Half a reply", err.getvalue())
        self.assertGreater(self.used()["usd"], 0)

    def test_refusal_and_empty_reply(self):
        agent, _ = self.make([start(), end("refusal")], [start(), end("max_tokens")])
        for expected in ("declined", "no text"):
            with self.assertRaises(api_agent.ApiTurnError) as raised:
                self.say(agent)
            self.assertIn(expected, str(raised.exception))
        self.assertEqual(self.stored(agent), [])

    def test_no_key(self):
        agent = api_agent.ApiAgent(self.state, api_key="")
        with self.assertRaises(api_agent.ApiTurnError) as raised:
            list(agent.run("hi there", "chat"))
        self.assertIn("AI_TUTOR_ANTHROPIC_API_KEY", str(raised.exception))
        self.assertFalse((self.state / "api-usage.json").exists())


class NewsTests(AgentCase):
    def test_search_without_the_conversation_then_remembered(self):
        search = [start(), block(), delta("Let me look."), block("server_tool_use"),
                  block("web_search_tool_result", content=[NS(title="A story", url="https://example.org/a"),
                                                           NS(title="Bad", url="javascript:x")]),
                  block(), delta("Scientists found "), block(), delta("a new frog. Do you like frogs?"),
                  end(output_tokens=50, input_tokens=9000, server_tool_use=NS(web_search_requests=1))]
        agent, client = self.make(reply_events("Hello Anna."), search)
        self.say(agent, "my name is Anna and I live in Gdansk")
        chunks, info = self.say(agent, "ignored", info={"news": True})
        self.assertEqual(" ".join(chunks), "Let me look. Scientists found a new frog. Do you like frogs?")
        request = client.requests[1]
        self.assertEqual(request["tools"][0]["max_uses"], 1)
        self.assertNotIn("Anna", json.dumps(request))
        self.assertNotIn("Gdansk", json.dumps(request))
        self.assertEqual(info["sources"], [("A story", "https://example.org/a")])
        self.assertEqual(info["usage"]["searches"], 1)
        cite = NS(type="content_block_delta", delta=NS(type="citations_delta",
                                                        citation=NS(title="Cited", url="https://example.org/c")))
        client.scripts = [search[:-3] + [cite] + search[-3:]]
        self.assertEqual(self.say(agent, info={"news": True})[1]["sources"], [("Cited", "https://example.org/c")])
        self.assertGreater(info["cost_usd"], 0.01)
        self.assertEqual(self.stored(agent)[-1]["text"], "Let me look. Scientists found a new frog. Do you like frogs?")


class ApiServerCase(ServerCase):
    @classmethod
    def setUpClass(cls):
        cls.state = Path(tempfile.mkdtemp(prefix="ai-tutor-test-"))
        cls.client = FakeClient()
        api = api_agent.ApiAgent(cls.state, model=claude_api.ClaudeModel(KEY, client=cls.client), api_key=KEY)
        cls.app = vcs.App(TOKEN, cls.state, stt=fake_stt, tts=fake_wav, api=api)
        cls.srv = vcs.make_server(cls.app, 0)
        cls.port = cls.srv.server_address[1]
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()

    def setUp(self):
        super().setUp()
        self.client.scripts, self.client.requests, self.client.streams = [], [], []
        self.app.forget_conversation(self.app.owner_space)
        (self.state / "api-usage.json").unlink(missing_ok=True)

    def post(self, path, body, headers=None):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            st, _, data = self.req("POST", path, body=body, headers=self.bearer(
                {"Content-Type": "application/json", **(headers or {})}))
        self.log = err.getvalue()
        self.assertEqual(st, 200, data)
        return [json.loads(line) for line in data.splitlines()]

    def turn(self, text="hello there", **headers):
        return self.post("/api/text-turn", json.dumps({"text": text}), headers)

    def info(self):
        return json.loads(self.req("GET", "/api/conversation", headers=self.bearer())[2])


class ApiServerTests(ApiServerCase):
    def test_turn_streams_speech_and_logs_numbers_only(self):
        self.client.scripts = [reply_events("A very private answer. ", "Do you agree?")]
        events = self.turn("my private question")
        self.assertEqual(" ".join(e["text"] for e in events if e["type"] == "reply"),
                         "A very private answer. Do you agree?")
        self.assertTrue(any(e["type"] == "audio" for e in events))
        done = events[-1]["timings"]
        self.assertEqual((done["model"], done["effort"], done["input_tokens"], done["output_tokens"]),
                         ("haiku", "low", 100, 20))
        line = next(l for l in self.log.splitlines() if " turn " in l)
        for part in ("backend=api", "input_tokens=100", "output_tokens=20", "cache_read_tokens=0",
                     "cache_write_tokens=0", "cost_usd=0.000020", "api_first_text_ms="):
            self.assertIn(part, line)
        self.assertNotIn("private", self.log)
        self.assertNotIn(KEY, self.log + json.dumps(events))

    def test_the_next_turn_is_accepted_as_soon_as_the_answer_has_arrived(self):
        """A client may send its next turn the moment it has read the whole answer, so the turn lock has to be
        free by then. The release is made slow here: released after the last bytes, the next turn would get 429."""
        lock = self.app.owner_space.turn_lock

        class SlowRelease:
            acquire = lock.acquire

            def release(self):
                time.sleep(0.2)
                lock.release()

        with mock.patch.object(self.app.owner_space, "turn_lock", SlowRelease()):
            self.turn()
            self.turn()
            with contextlib.redirect_stderr(io.StringIO()):
                st, _, data = self.req("POST", "/api/text-turn", body="not json", headers=self.bearer(
                    {"Content-Type": "application/json"}))
            self.assertEqual(st, 400, data)
            self.turn()

    def test_default_model_and_page(self):
        self.turn()
        self.assertEqual(self.client.requests[-1]["model"], "claude-haiku-5-5")
        self.turn(**{"X-Model": "sonnet"})
        self.assertEqual(self.client.requests[-1]["model"], "claude-sonnet-5-6")
        for path in ("/api/voices", "/api/status"):
            self.assertEqual(json.loads(self.req("GET", path, headers=self.bearer())[2])["default_model"], "haiku")
        page = self.req("GET", "/", headers=self.bearer())[2].decode()
        self.assertIn('<option value="haiku" selected>Haiku (default)</option>', page)
        self.assertIn('<option value="sonnet">Sonnet</option>', page)
        self.assertIn(">What's in the news?</button>", page)
        self.assertIn('<meta name="tutor-context" content="1">', page)
        status = json.loads(self.req("GET", "/api/status", headers=self.bearer())[2])
        self.assertEqual((status["backend"], status["agent_problem"]), ("api", None))
        self.assertNotIn(KEY, page + json.dumps(status))

    def test_conversation_is_kept_until_new_conversation_or_sign_out(self):
        self.assertEqual(self.info()["conversation"], "")
        first = next(e for e in self.turn() if e["type"] == "transcript")["conversation"]
        self.assertEqual(self.info()["conversation"], first)
        self.turn()
        self.assertEqual(len(self.client.requests[-1]["messages"]), 3)
        for path in ("/api/reset", "/api/logout"):
            self.turn()
            self.assertTrue(list((self.state / "conversations").iterdir()))
            self.assertEqual(self.req("POST", path, body="{}", headers=self.bearer())[0], 200)
            self.assertEqual(list((self.state / "conversations").iterdir()), [])
            self.assertEqual(self.info()["conversation"], "")

    def test_errors_and_the_cap_are_shown_in_the_chat(self):
        self.client.scripts = [status_error(401, "authentication_error")]
        error = next(e for e in self.turn() if e["type"] == "error")
        self.assertTrue(error["chat"])
        self.assertIn("API key", error["message"])
        self.assertEqual(self.info()["conversation"], "")
        with mock.patch.object(self.app.api.budget, "max_turns", 0):
            error = next(e for e in self.turn() if e["type"] == "error")
        self.assertIn("limit for Claude is reached", error["message"])

    def test_news(self):
        self.client.scripts = [[start(), block("web_search_tool_result",
                                               content=[NS(title="Story", url="https://example.org/s")]),
                                block(), delta("A frog was found. Nice, right?"), end()]]
        events = self.post("/api/context-news", "{}")
        self.assertEqual(next(e for e in events if e["type"] == "transcript")["text"], api_agent.NEWS_QUESTION)
        replies = [e for e in events if e["type"] == "reply"]
        self.assertEqual(replies[-1], {"type": "reply", "seq": replies[-1]["seq"], "spoken": False,
                                       "text": "Web search results: Story https://example.org/s"})
        self.assertIn("tools", self.client.requests[-1])
        self.turn("the news question typed by hand: " + api_agent.NEWS_QUESTION)
        self.assertNotIn("tools", self.client.requests[-1])

    def test_barge_in_cancels_the_request(self):
        gate = Gate()
        self.addCleanup(gate.opened.set)
        self.client.scripts = [[start(), block(), delta("Here is a long story. "), gate, end()]]
        body = json.dumps({"text": "tell me a story"})
        with contextlib.redirect_stderr(io.StringIO()):
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            c.request("POST", "/api/text-turn", body=body,
                      headers=self.bearer({"Content-Type": "application/json"}))
            sock = c.sock
            r = c.getresponse()
            while b'"audio"' not in r.readline():
                pass
            sock.shutdown(socket.SHUT_RDWR)          # what the page's abort does
            c.close()
            self.assertTrue(self.client.streams[0].closed.wait(5), "the API request was not cancelled")
            self.assertTrue(self.app.owner_space.turn_lock.acquire(timeout=5))
            self.app.owner_space.turn_lock.release()
        self.assertEqual(len(self.app.owner_space.history.current()[2]), 2)


class OpenCodeDefaultTests(unittest.TestCase):
    """Without AI_TUTOR_AGENT=api nothing changes; the key never reaches a child process."""

    def config_in_child(self, **env):
        code = ("import json,os,subprocess,sys; from ai_tutor import config, agent_policy;"
                "child = subprocess.run([sys.executable,'-c','import os;print(\"AI_TUTOR_ANTHROPIC_API_KEY\" in os.environ)'],"
                "capture_output=True, text=True).stdout.strip();"
                "print(json.dumps([config.BACKEND, config.AGENT_NAME, len(config.ANTHROPIC_API_KEY), child,"
                "'AI_TUTOR_ANTHROPIC_API_KEY' in agent_policy.hardened_env(), config.API_DAILY_TURNS,"
                "config.API_DAILY_USD]))")
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("AI_TUTOR_", "AL_VOICE_"))}
        clean.update({"AI_TUTOR_ENV_FILE": os.devnull, "PYTHONPATH": str(ROOT / "src"), **env})
        out = subprocess.run([sys.executable, "-c", code], env=clean, capture_output=True, text=True, check=True)
        return json.loads(out.stdout)

    def test_backend_setting(self):
        self.assertEqual(self.config_in_child()[:2], ["opencode", "ai-tutor-voice"])
        self.assertEqual(self.config_in_child(AI_TUTOR_AGENT="opencode")[:2], ["opencode", "ai-tutor-voice"])
        self.assertEqual(self.config_in_child(AI_TUTOR_AGENT="API")[:2], ["api", "ai-tutor-voice"])
        self.assertEqual(self.config_in_child(AI_TUTOR_AGENT="my-agent")[:2], ["opencode", "my-agent"])
        self.assertEqual(self.config_in_child(AI_TUTOR_API_DAILY_USD="nan", AI_TUTOR_API_DAILY_TURNS="-3")[5:],
                         [200, 0.5])

    def test_key_is_taken_out_of_the_environment(self):
        with tempfile.TemporaryDirectory() as td:
            env_file = Path(td) / ".env"
            env_file.write_text(f"AI_TUTOR_ANTHROPIC_API_KEY={KEY}\n")
            for env in ({"AI_TUTOR_ANTHROPIC_API_KEY": KEY}, {"AI_TUTOR_ENV_FILE": str(env_file)}):
                self.assertEqual(self.config_in_child(**env)[2:5], [len(KEY), "False", False])

    def test_hardened_env_drops_it_too(self):
        self.assertNotIn("AI_TUTOR_ANTHROPIC_API_KEY",
                         agent_policy.hardened_env({"AI_TUTOR_ANTHROPIC_API_KEY": KEY}))

    def test_default_app_uses_opencode_and_still_clears_api_history(self):
        with tempfile.TemporaryDirectory() as td:
            old = api_agent.HistoryStore(Path(td) / "conversations")
            old.claim("cred", "")
            app = vcs.App(TOKEN, Path(td))
            self.assertIsNone(app.api)
            self.assertEqual((app.default_model, config.BACKEND), ("sonnet", "opencode"))
            app.forget_conversation(app.owner_space)
            self.assertEqual(list((Path(td) / "conversations").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
