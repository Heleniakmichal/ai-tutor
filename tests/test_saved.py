"""Saved conversations and notes (docs/adr/0006) on an in-memory stand-in for the database: no network, no Postgres.
The SQL itself is tested against a real server in test_db_postgres.py."""
from __future__ import annotations

import contextlib
import io
import json
import re
import shutil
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

from ai_tutor import api_agent, claude_api, config, db, prompts, saved  # noqa: E402
from ai_tutor import server as vcs  # noqa: E402

from test_api_agent import KEY, ApiServerCase, FakeClient, reply_events  # noqa: E402
from test_server import TOKEN, ServerCase, fake_agent, fake_stt, fake_wav  # noqa: E402


class FakeDb:
    """db.Database in memory. `down`: unreachable; `refuse`: a statement is rejected; `hold`: writes wait for it."""

    def __init__(self):
        self.users, self.convs, self.note_rows, self.calls = {}, {}, {}, []
        self.down = self.refuse = False
        self.hold: threading.Event | None = None
        self.clock = 0

    def _call(self, name):
        self.calls.append(name)
        if self.down:
            raise db.DbError("OperationalError", down=True)

    def close(self):
        pass

    def migrate(self):
        self._call("migrate")
        return []

    def schema_version(self):
        self._call("schema_version")
        return db.MIGRATIONS[-1][0]

    def ping(self):
        self._call("ping")

    def user_id(self, handle):
        self._call("user_id")
        return self.users.setdefault(handle, {"id": len(self.users) + 1, "saving": None})["id"]

    def _user(self, uid):
        return next(u for u in self.users.values() if u["id"] == uid)

    def saving(self, uid):
        self._call("saving")
        return self._user(uid)["saving"]

    def set_saving(self, uid, on):
        self._call("set_saving")
        self._user(uid)["saving"] = on

    def recent(self, uid):
        self._call("recent")
        mine = [(c["updated"], k[1]) for k, c in self.convs.items() if k[0] == uid]
        return max(mine)[1] if mine else None

    def conversations(self, uid, limit=200):
        self._call("conversations")
        rows = [{"id": k[1], "title": c["title"], "updated": c["updated"], "messages": len(c["messages"])}
                for k, c in self.convs.items() if k[0] == uid]
        return sorted(rows, key=lambda r: -r["updated"])[:limit]

    def load(self, uid, conv):
        self._call("load")
        c = self.convs.get((uid, conv))
        keys = ("id", "role", "text", "source", "model", "interrupted", "links")
        return None if c is None else {"title": c["title"], "messages": [{k: m[k] for k in keys} for m in c["messages"]]}

    def save(self, uid, conv, title, messages):
        if self.hold:
            self.hold.wait(10)
        self._call("save")
        if self.refuse:
            raise db.DbError("DataError(22021)", down=False)
        c = self.convs.setdefault((uid, conv), {"title": "", "updated": 0, "messages": []})
        c["title"] = c["title"] or title
        have = {m["id"] for m in c["messages"]}
        c["messages"] += [dict(m) for m in messages if m["id"] not in have]
        self.clock += 1
        c["updated"] = self.clock

    def delete(self, uid, conv):
        self._call("delete")
        return self.convs.pop((uid, conv), None) is not None

    def delete_all(self, uid):
        self._call("delete_all")
        keys = [k for k in self.convs if k[0] == uid]
        for k in keys:
            del self.convs[k]
        return len(keys)

    def notes(self, uid):
        self._call("notes")
        return [(name, body) for (owner, name), body in sorted(self.note_rows.items()) if owner == uid]

    def texts(self):
        return [m["text"] for c in self.convs.values() for m in c["messages"]]


def turn(store, user_text, reply="Sure.", wanted="", source="speech", cred="c", login="l"):
    """What api_agent does with the store during one turn. -> the conversation id."""
    conv = store.claim(cred, login, "", wanted)
    _, generation, _ = store.current()
    store.append(conv, generation, [
        {"role": "user", "text": f"{prompts.LABEL}: {user_text}", "shown": user_text, "source": source},
        {"role": "assistant", "text": reply, "model": "haiku"}])
    return conv


def flush(store):
    while store.status()["pending"] and store.flush_one():
        pass


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp(prefix="ai-tutor-test-"))
        self.db = FakeDb()
        self.stores = []
        self.err = io.StringIO()
        quiet = contextlib.redirect_stderr(self.err)
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)
        self.addCleanup(self.drop)

    def drop(self):
        for s in self.stores:
            s.close()
        shutil.rmtree(self.state, ignore_errors=True)

    def make(self, start=False, **kw):
        files = api_agent.HistoryStore(self.state / "conversations")
        store = saved.SavedStore(files, self.db, self.state, start=start, **kw)
        self.stores.append(store)
        return store

    def consented(self, **kw):
        store = self.make(**kw)
        store.set_saving(True, "c", "l")
        return store


class ConsentTests(StoreCase):
    def test_nothing_reaches_the_database_before_consent(self):
        store = self.make()
        store._warm_up()
        self.assertEqual((store.status()["saving"], store.status()["ask"]), (False, True))
        conv = turn(store, "a private sentence")
        self.assertIsNone(saved.parse_id(conv))                       # a file conversation
        self.assertNotIn("save", self.db.calls)
        self.assertEqual(self.db.convs, {})
        self.assertTrue(list((self.state / "conversations").iterdir()))
        self.assertFalse((self.state / "db-outbox.json").exists())

    def test_not_now_is_remembered_and_keeps_the_current_behaviour(self):
        store = self.make()
        store.set_saving(False, "c", "l")
        first = turn(store, "one")
        self.assertEqual(turn(store, "two"), first)
        store.clear()
        self.assertNotEqual(turn(store, "three"), first)
        again = self.make()
        again._warm_up()
        self.assertEqual((again.status()["saving"], again.status()["ask"]), (False, False))
        self.assertEqual(self.db.convs, {})

    def test_accepting_moves_the_running_conversation_and_removes_the_file(self):
        store = self.make()
        turn(store, "what we said before accepting", "Yes, we did.")
        conv = store.set_saving(True, "c", "l")
        flush(store)
        self.assertEqual(self.db.texts(), ["what we said before accepting", "Yes, we did."])
        self.assertEqual(store.open(conv)["messages"][0]["role"], "user")
        self.assertEqual(list((self.state / "conversations").iterdir()), [])
        self.assertEqual(turn(store, "and after", wanted=conv), conv)

    def test_a_turn_that_is_running_while_the_user_accepts_is_saved_too(self):
        store = self.make()
        turn(store, "before")
        running = store.claim("c", "l")
        _, generation, _ = store.current()
        conv = store.set_saving(True, "c", "l")
        store.append(running, generation, [{"role": "user", "text": "Learner: during", "shown": "during"}])
        flush(store)
        self.assertIn("during", self.db.texts())
        self.assertEqual([k[1] for k in self.db.convs], [conv])

    def test_stopping_works_while_the_database_is_away_and_is_told_to_it_later(self):
        store = self.consented()
        self.db.down = True
        store.set_saving(False, "c", "l")
        self.assertFalse(store.saving())
        self.db.down = False
        again = self.make()
        again._warm_up()
        self.assertFalse(again.saving())
        self.assertIs(self.db.users[db.USER_HANDLE]["saving"], False)


class WritingTests(StoreCase):
    def test_the_reply_never_waits_for_a_write(self):
        self.db.hold = threading.Event()
        store = self.consented(start=True)
        t0 = time.monotonic()
        conv = turn(store, "first")
        self.assertEqual(turn(store, "second", wanted=conv), conv)
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertEqual(store.status()["pending"], 2)                # not claimed to be saved
        self.db.hold.set()
        for _ in range(200):
            if not store.status()["pending"]:
                break
            time.sleep(0.02)
        self.assertEqual(self.db.texts(), ["first", "Sure.", "second", "Sure."])

    def test_a_turn_in_a_known_conversation_asks_the_database_nothing(self):
        store = self.consented()
        conv = turn(store, "first", wanted="new")
        flush(store)
        store._load_notes()
        self.db.calls.clear()
        store.claim("c", "l", "", conv)
        store.claim("c", "l", "", "new")
        store.current()
        self.assertEqual(self.db.calls, [])

    def test_unsaved_messages_survive_an_outage_and_a_restart(self):
        store = self.consented()
        self.db.down = True
        conv = turn(store, "said while the database was away", wanted="new")
        self.assertFalse(store.flush_one())
        status = store.status()
        self.assertEqual((status["reachable"], status["pending"]), (False, 1))
        outbox = self.state / "db-outbox.json"
        self.assertEqual(outbox.stat().st_mode & 0o777, 0o600)
        store.close()
        again = self.make()
        self.assertTrue(again.saving())                                # remembered without the database
        self.assertEqual(turn(again, "still talking", wanted=conv), conv)
        self.db.down = False
        flush(again)
        self.assertEqual(self.db.texts(), ["said while the database was away", "Sure.", "still talking", "Sure."])
        self.assertFalse(outbox.exists())
        self.assertNotIn("database was away", self.err.getvalue())

    def test_start_with_the_database_down_still_takes_turns(self):
        self.db.down = True
        store = self.make(start=True)
        t0 = time.monotonic()
        turn(store, "hello")
        self.assertLess(time.monotonic() - t0, 3.0)
        self.assertEqual((store.status()["ask"], store.status()["reachable"]), (False, False))

    def test_a_conversation_that_cannot_be_read_is_reported_and_continued(self):
        store = self.consented()
        conv = turn(store, "earlier", wanted="new")
        flush(store)
        fresh = self.make()
        self.db.down = True
        self.assertEqual(fresh.claim("c", "l", "", conv), conv)
        self.assertFalse(fresh.memory_ok(conv))
        self.db.down = False
        fresh._down_at = 0
        turn(fresh, "later", wanted=conv)
        self.assertTrue(fresh.memory_ok(conv))
        flush(fresh)
        self.assertEqual(self.db.texts()[::2], ["earlier", "later"])

    def test_a_database_that_refuses_the_setup_does_not_cost_messages(self):
        store = self.consented()
        turn(store, "waiting patiently", wanted="new")
        store._user = None
        with mock.patch.object(self.db, "migrate", side_effect=db.DbError("InsufficientPrivilege(42501)", down=False)):
            self.assertFalse(store.flush_one())
        self.assertEqual((store.status()["pending"], store.status()["refused"]), (1, 0))
        flush(store)
        self.assertEqual(self.db.texts(), ["waiting patiently", "Sure."])

    def test_a_refused_write_is_kept_aside_and_does_not_block_the_next(self):
        store = self.consented()
        self.db.refuse = True
        turn(store, "refused one", wanted="new")
        flush(store)
        self.assertEqual((store.status()["pending"], store.status()["refused"]), (0, 1))
        self.assertIn("refused one", (self.state / "db-refused.json").read_text())
        self.db.refuse = False
        turn(store, "accepted one", wanted="new")
        flush(store)
        self.assertEqual(self.db.texts(), ["accepted one", "Sure."])
        refused = json.loads((self.state / "db-refused.json").read_text())[0]["conv"]
        store.delete(refused)                                        # deleting removes that copy too
        self.assertFalse((self.state / "db-refused.json").exists())
        self.assertEqual(store.status()["refused"], 0)

    def test_only_a_bounded_tail_goes_into_the_request_and_all_of_it_is_stored(self):
        store = self.consented(max_chars=2000)
        conv = turn(store, "x" * 300, "y" * 300, wanted="new")
        for _ in range(8):
            turn(store, "x" * 300, "y" * 300, wanted=conv)
        flush(store)
        _, _, history = store.current()
        self.assertLessEqual(sum(len(m["text"]) for m in history), 2000)
        self.assertEqual(history[0]["role"], "user")
        self.assertEqual(len(self.db.texts()), 18)
        self.assertEqual(len(store.open(conv)["messages"]), 18)


class RaceTests(StoreCase):
    """The writer finishes between a read of the database and its merge with what still waits to be written."""

    def racing(self, method):
        store = self.consented()
        conv = turn(store, "written while being read", wanted="new")
        real = getattr(self.db, method)

        def read_then_write(*args):
            result = real(*args)
            setattr(self.db, method, real)
            store.flush_one()
            return result

        setattr(self.db, method, read_then_write)
        store._cache.clear()
        return store, conv

    def test_opening(self):
        store, conv = self.racing("load")
        self.assertEqual(len(store.open(conv)["messages"]), 2)

    def test_continuing(self):
        store, conv = self.racing("load")
        self.assertEqual(store.claim("c", "l", "", conv), conv)
        self.assertEqual(len(store.current()[2]), 2)

    def test_listing(self):
        store, conv = self.racing("conversations")
        self.assertEqual([(r["id"], r["messages"]) for r in store.list()], [(conv, 2)])


class DeletingTests(StoreCase):
    def test_delete_and_delete_all_remove_the_rows_and_what_still_waits(self):
        store = self.consented()
        a = turn(store, "alpha", wanted="new")
        flush(store)
        b = turn(store, "bravo", wanted="new")
        store.delete(b)                                              # not written yet
        flush(store)
        self.assertEqual(self.db.texts(), ["alpha", "Sure."])
        turn(store, "charlie", wanted="new")
        store.delete_all()
        flush(store)
        self.assertEqual((self.db.convs, store.status()["pending"]), ({}, 0))
        self.assertIsNone(store.open(a))

    def test_a_reply_that_ends_after_the_deletion_does_not_bring_it_back(self):
        store = self.consented()
        for delete in (lambda c: store.delete(c), lambda c: store.delete_all()):
            conv = store.claim("c", "l", "", "new")
            _, generation, _ = store.current()
            delete(conv)
            store.append(conv, generation, [{"role": "user", "text": "Learner: late"}])
            flush(store)
            self.assertEqual(self.db.convs, {})

    def test_nothing_is_dropped_when_the_database_cannot_delete(self):
        store = self.consented()
        conv = turn(store, "keep me", wanted="new")
        flush(store)
        self.db.down = True
        with self.assertRaises(saved.Unavailable):
            store.delete(conv)
        with self.assertRaises(saved.Unavailable):
            store.delete_all()
        self.db.down = False
        self.assertEqual(len(store.open(conv)["messages"]), 2)

    def test_a_conversation_deleted_elsewhere_is_replaced_by_a_new_one(self):
        store = self.consented()
        conv = turn(store, "gone soon", wanted="new")
        flush(store)
        other = self.make()
        other.delete(conv)
        fresh = self.make()
        self.assertNotEqual(fresh.claim("c", "l", "", conv), conv)


class TitleAndNoteTests(StoreCase):
    def test_titles_need_no_model(self):
        for said, title in [("Hi! Um, I want to talk about my job interview tomorrow. It is at nine.",
                             "I want to talk about my job interview tomorrow"),
                            ("so can we practise ordering food in a restaurant please",
                             "Can we practise ordering food in a restaurant…"),
                            ("hello", ""), ("yes, okay", ""), ("", "")]:
            with self.subTest(said=said):
                self.assertEqual(saved.make_title(said), title)
        store = self.consented()
        conv = turn(store, "hello", wanted="new")
        turn(store, "let us talk about cooking tonight", wanted=conv)
        flush(store)
        self.assertEqual(store.list()[0]["title"], "Let us talk about cooking tonight")

    def test_notes_are_capped_in_a_fixed_order_and_marked_for_caching(self):
        store = self.make(notes_chars=30)
        self.assertEqual(store.notes_prompt(), "")
        uid = self.db.user_id(db.USER_HANDLE)
        self.db.note_rows = {(uid, "b.md"): "B" * 40, (uid, "a.md"): "A" * 20, (uid + 1, "x.md"): "not mine"}
        store._load_notes()
        text = store.notes_prompt()
        self.assertIn('<note name="a.md">\n' + "A" * 20 + "\n</note>", text)
        self.assertNotIn("not mine", text)
        self.assertLess(text.index('name="a.md"'), text.index('name="b.md"'))
        self.assertIn("B" * 10 + "\n[cut here", text)
        self.assertNotIn("B" * 11, text)
        self.assertEqual(text, store.notes_prompt())
        system = api_agent.system_prompt("tutor", text)
        self.assertEqual(system[0]["cache_control"], {"type": "ephemeral"})
        self.assertEqual(system[0]["text"], api_agent.system_prompt("strict", text)[0]["text"])
        self.assertIn(text, system[0]["text"])
        self.assertIsInstance(api_agent.system_prompt("tutor"), str)

    def test_note_files_must_be_text(self):
        good = self.state / "n.md"
        good.write_bytes("﻿# Zażółć\n".encode())
        self.assertEqual(db.read_note(str(good)), "# Zażółć\n")
        for name, raw in [("bin", b"\x00\x01"), ("latin", b"\xff\xfe\xfa"), ("empty", b"  \n")]:
            (self.state / name).write_bytes(raw)
            with self.subTest(name=name), self.assertRaises(ValueError):
                db.read_note(str(self.state / name))
        with self.assertRaises(ValueError):
            db.read_note(str(self.state / "missing"))
        self.assertFalse(db._NOTE_NAME.fullmatch('a"><x'))
        self.assertTrue(db._NOTE_NAME.fullmatch("ai-tutor project notes.md"))

    def test_every_statement_on_personal_data_names_the_user(self):
        statements = {n: v for n, v in vars(db).items() if n.startswith("SQL_")}
        self.assertGreater(len(statements), 10)
        for name, sql in statements.items():
            with self.subTest(name=name):
                for table in ("conversations", "messages", "notes"):
                    if re.search(rf"(FROM|INTO|JOIN|UPDATE)\s+{table}\b", sql):
                        self.assertIn("user_id", sql)
                if re.search(r"(FROM|UPDATE)\s+users\b", sql):
                    self.assertRegex(sql, r"\b(id|handle) = %")
                self.assertNotIn("{", sql)                          # nothing is formatted into a statement


class SavedServerTests(ApiServerCase):
    @classmethod
    def setUpClass(cls):
        cls.state = Path(tempfile.mkdtemp(prefix="ai-tutor-test-"))
        cls.client, cls.db = FakeClient(), FakeDb()
        cls.store = saved.SavedStore(api_agent.HistoryStore(cls.state / "conversations"), cls.db, cls.state)
        api = api_agent.ApiAgent(cls.state, model=claude_api.ClaudeModel(KEY, client=cls.client), api_key=KEY,
                                 history=cls.store)
        cls.app = vcs.App(TOKEN, cls.state, stt=fake_stt, tts=fake_wav, api=api)
        cls.srv = vcs.make_server(cls.app, 0)
        cls.port = cls.srv.server_address[1]
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        cls.store.close()

    def setUp(self):
        ServerCase.setUp(self)
        self.client.scripts, self.client.requests, self.client.streams = [], [], []
        self.db.down = False
        (self.state / "api-usage.json").unlink(missing_ok=True)
        err = contextlib.redirect_stderr(io.StringIO())
        err.__enter__()
        self.addCleanup(err.__exit__, None, None, None)
        self.store.set_saving(True, "c", "l")
        self.store.delete_all()
        self.db.note_rows = {}
        self.store._load_notes()

    def call(self, method, path, body=None, status=200):
        st, _, data = self.req(method, path, body=None if body is None else json.dumps(body),
                               headers=self.bearer({"Content-Type": "application/json"}))
        self.assertEqual(st, status, data)
        return json.loads(data)

    def say(self, text, conversation):
        self.client.scripts.append(reply_events(f"Reply to: {text}."))
        events = self.turn(text, **{"X-Conversation": conversation})
        return events, next(e for e in events if e["type"] == "transcript")

    def settle(self):
        for _ in range(300):
            if not self.store.status()["pending"]:
                return
            time.sleep(0.01)
        self.fail("not written")

    def test_a_conversation_is_listed_opened_and_continued_from_another_device(self):
        events, first = self.say("my holiday plans for spring", "new")
        conv = first["conversation"]
        self.assertTrue(events[-1]["store"]["saving"])
        self.assertIn("store_wait_ms", events[-1]["timings"])
        _, other = self.say("something completely different here", "new")
        self.settle()
        rows = self.call("GET", "/api/conversations")["conversations"]
        self.assertEqual([r["title"] for r in rows],
                         ["Something completely different here", "My holiday plans for spring"])
        opened = self.call("GET", f"/api/conversations/{conv}")
        self.assertEqual([(m["role"], m["text"], m["saved"]) for m in opened["messages"]],
                         [("user", "my holiday plans for spring", True),
                          ("assistant", "Reply to: my holiday plans for spring.", True)])
        _, again = self.say("and the hotel", conv)
        self.assertEqual(again["conversation"], conv)
        sent = [m["content"] for m in self.client.requests[-1]["messages"]]
        self.assertEqual(len(sent), 3)
        self.assertIn("holiday plans", sent[0])
        self.assertNotIn("different", " ".join(sent))

    def test_new_conversation_and_sign_out_keep_what_is_saved(self):
        self.say("remember this one please", "new")
        self.settle()
        for path in ("/api/reset", "/api/logout"):
            self.call("POST", path, {})
        self.assertEqual(len(self.call("GET", "/api/conversations")["conversations"]), 1)

    def test_delete_one_and_all(self):
        conv = self.say("first conversation topic", "new")[1]["conversation"]
        self.say("second conversation topic", "new")
        self.settle()
        self.call("POST", "/api/conversations/delete", {"id": conv})
        self.assertEqual(self.call("GET", f"/api/conversations/{conv}", status=404)["gone"], True)
        self.call("POST", "/api/conversations/delete-all", {"all": True})
        self.assertEqual((self.call("GET", "/api/conversations")["conversations"], self.db.convs), ([], {}))
        for path, body in [("/api/conversations/delete", {"id": "../x"}), ("/api/conversations/delete-all", {}),
                           ("/api/saving", {"on": "yes"})]:
            self.call("POST", path, body, status=400)
        self.call("GET", "/api/conversations/nonsense", status=404)

    def test_the_call_works_without_the_database_and_nothing_claims_to_be_saved(self):
        conv = self.say("before the outage happened", "new")[1]["conversation"]
        self.settle()
        self.db.down = True
        events, first = self.say("a very private remark", conv)
        self.assertTrue(any(e["type"] == "audio" for e in events))
        time.sleep(0.1)
        self.assertFalse(self.store.flush_one() and not self.store.status()["pending"])
        status = self.call("GET", "/api/store")
        self.assertEqual((status["reachable"], status["pending"]), (False, 1))
        self.assertIn("can't be reached", self.call("GET", "/api/conversations", status=503)["error"])
        self.assertIn("not confirmed", self.call("POST", "/api/conversations/delete", {"id": conv}, 503)["error"])
        self.assertNotIn("private", self.log)
        self.db.down = False
        self.assertTrue(self.store.flush_one())
        self.settle()
        self.assertIn("a very private remark", self.db.texts())

    def test_notes_reach_the_tutor_but_no_log_and_not_the_news_search(self):
        uid = self.db.users[db.USER_HANDLE]["id"]
        self.db.note_rows = {(uid, "p.md"): "SECRET-NOTE about the project"}
        self.store._load_notes()
        self.say("what do you know", "new")
        system = self.client.requests[-1]["system"]
        self.assertIn("SECRET-NOTE", system[0]["text"])
        self.assertNotIn("SECRET-NOTE", self.log)
        self.assertEqual(self.call("GET", "/api/store")["notes"], ["p.md"])
        self.client.scripts.append(reply_events("No news."))
        self.post("/api/context-news", "{}", {"X-Conversation": "new"})
        self.assertNotIn("SECRET-NOTE", json.dumps(self.client.requests[-1]["system"]))

    def test_the_new_requests_need_the_sign_in_and_the_same_origin(self):
        for method, path in [("GET", "/api/conversations"), ("GET", "/api/store"), ("GET", "/saved.js"),
                             ("POST", "/api/saving"), ("POST", "/api/conversations/delete"),
                             ("POST", "/api/conversations/delete-all")]:
            with self.subTest(path=path):
                self.assertEqual(self.req(method, path, body=b"{}" if method == "POST" else None)[0], 401)
        body = json.dumps({"all": True})
        st, _, _ = self.req("POST", "/api/conversations/delete-all", body=body, headers=self.bearer(
            {"Content-Type": "application/json", "Origin": "https://elsewhere.example"}))
        self.assertEqual(st, 403)


class WiringTests(unittest.TestCase):
    def app(self, **patches):
        state = Path(tempfile.mkdtemp(prefix="ai-tutor-test-"))
        self.addCleanup(shutil.rmtree, state, True)
        with contextlib.redirect_stderr(io.StringIO()), mock.patch.multiple(config, **patches):
            return vcs.App(TOKEN, state, stt=fake_stt, tts=fake_wav)

    def test_the_database_is_used_by_the_api_backend_only(self):
        with mock.patch.object(db, "Database", lambda url: FakeDb()):
            api = self.app(BACKEND="api", DATABASE_URL="postgresql://example.invalid/x")
            self.assertIsNotNone(api.owner_space.store)
            api.owner_space.store.close()
            self.assertIsNone(self.app(BACKEND="opencode", DATABASE_URL="postgresql://example.invalid/x").owner_space.store)
        self.assertIsNone(self.app(BACKEND="api", DATABASE_URL="").owner_space.store)


if __name__ == "__main__":
    unittest.main()
