"""db.py and saved.py against a REAL Postgres. Skipped unless TUTOR_TEST_DATABASE_URL points to a database whose name
ends in _test: every test DROPS its tables. A throwaway server:

    docker run -d --name tutor-test-pg -e POSTGRES_PASSWORD=test -e POSTGRES_DB=tutor_test -p 127.0.0.1:55432:5432 postgres:17
    TUTOR_TEST_DATABASE_URL=postgresql://postgres:test@127.0.0.1:55432/tutor_test .venv/bin/python -m unittest discover -s tests
    docker rm -f tutor-test-pg
"""
from __future__ import annotations

import contextlib
import io
import os
import shutil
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

from ai_tutor import api_agent, config, db, saved, telemetry  # noqa: E402

import test_usage  # noqa: E402

URL = os.environ.get("TUTOR_TEST_DATABASE_URL", "")
THROWAWAY = URL.split("?")[0].endswith("_test")


def message(text, role="user", mid=None, **kw):
    return {"id": mid or str(uuid.uuid4()), "role": role, "text": text, "source": "speech", "model": "",
            "interrupted": False, "links": "", "at": time.time(), **kw}


@unittest.skipUnless(THROWAWAY, "no throwaway database (TUTOR_TEST_DATABASE_URL, a name ending in _test)")
class PostgresCase(unittest.TestCase):
    def setUp(self):
        self.db = db.Database(URL)
        self.addCleanup(self.db.close)
        self.drop_tables()
        self.db.migrate()

    def sql(self, statement, params=None):
        def run(c):
            cur = c.execute(statement, params)
            return cur.fetchall() if cur.description else cur.rowcount
        return self.db._run("read", run)

    def drop_tables(self):
        self.sql("DROP TABLE IF EXISTS api_usage, notes, messages, conversations, users, schema_migrations")


class SchemaTests(PostgresCase):
    def test_migrations_run_once_also_when_two_processes_start_together(self):
        self.assertEqual(self.db.schema_version(), db.MIGRATIONS[-1][0])
        self.assertEqual(self.db.migrate(), [])
        self.drop_tables()
        others, results = [db.Database(URL) for _ in range(3)], []
        threads = [threading.Thread(target=lambda d=d: results.append(d.migrate())) for d in others]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        for d in others:
            d.close()
        self.assertEqual(sorted(map(len, results)), [0, 0, len(db.MIGRATIONS)])

    def test_save_load_list_and_delete(self):
        uid = self.db.user_id("owner")
        self.assertEqual(self.db.user_id("owner"), uid)
        conv = str(uuid.uuid4())
        self.assertIsNone(self.db.load(uid, conv))
        first = [message("Zażółć ‘quoted’ '; DROP TABLE users; --"),
                 message("reply", "assistant", model="haiku", interrupted=True, links="Sources: a https://a.example")]
        self.db.save(uid, conv, "A title", first)
        self.db.save(uid, conv, "A title", first)                     # repeated after an unclear outcome
        self.db.save(uid, conv, "Another", [message("again")])
        got = self.db.load(uid, conv)
        self.assertEqual(got["title"], "A title")
        self.assertEqual([m["text"] for m in got["messages"]], [first[0]["text"], "reply", "again"])
        self.assertEqual((got["messages"][1]["interrupted"], got["messages"][1]["links"]), (True, first[1]["links"]))
        self.assertEqual([(r["id"], r["messages"]) for r in self.db.conversations(uid)], [(conv, 3)])
        self.assertEqual(self.db.recent(uid), conv)
        self.assertTrue(self.db.delete(uid, conv))
        self.assertEqual(self.sql("SELECT count(*) FROM messages")[0][0], 0)       # rows really gone

    def test_one_user_never_sees_or_changes_anothers(self):
        a, b = self.db.user_id("a"), self.db.user_id("b")
        conv = str(uuid.uuid4())
        self.db.save(a, conv, "mine", [message("secret of a")])
        self.db.put_note(a, "n.md", "note of a")
        self.assertIsNone(self.db.load(b, conv))
        self.assertIsNone(self.db.recent(b))
        self.assertEqual((self.db.conversations(b), self.db.notes(b)), ([], []))
        self.assertFalse(self.db.delete(b, conv))
        self.assertFalse(self.db.delete_note(b, "n.md"))
        self.assertEqual(self.db.delete_all(b), 0)
        self.db.save(b, conv, "b's", [message("of b")])               # the same id is a different conversation
        self.assertEqual([m["text"] for m in self.db.load(a, conv)["messages"]], ["secret of a"])
        self.assertEqual(self.db.delete_all(a), 1)
        self.assertEqual(len(self.db.load(b, conv)["messages"]), 1)

    def test_consent_and_notes(self):
        uid = self.db.user_id("owner")
        self.assertIsNone(self.db.saving(uid))
        for answer in (True, False):
            self.db.set_saving(uid, answer)
            self.assertIs(self.db.saving(uid), answer)
        self.assertTrue(self.db.put_note(uid, "p.md", "one"))
        self.assertFalse(self.db.put_note(uid, "p.md", "two"))
        self.assertEqual(self.db.notes(uid), [("p.md", "two")])
        self.assertEqual(self.db.counts(uid)["notes"], 1)
        self.assertTrue(self.db.delete_note(uid, "p.md"))


class ConnectionTests(PostgresCase):
    def test_a_dropped_connection_is_replaced(self):
        uid = self.db.user_id("owner")
        other = db.Database(URL)
        self.addCleanup(other.close)
        other._run("read", lambda c: c.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE application_name = 'ai-tutor' AND datname = current_database() AND pid <> pg_backend_pid()"))
        time.sleep(0.2)
        self.assertEqual(self.db.user_id("owner"), uid)

    def test_a_call_that_gets_no_answer_is_given_up(self):
        def stuck(c):
            c.execute("SET statement_timeout = 0")
            c.execute("SELECT pg_sleep(20)")

        t0 = time.monotonic()
        with mock.patch.object(db, "ANSWER_DEADLINE_S", 0.5), self.assertRaises(db.DbError) as ctx:
            self.db._run("write", stuck)
        self.assertTrue(ctx.exception.down)
        self.assertLess(time.monotonic() - t0, 5)
        self.db.ping()

    def test_no_server_is_reported_as_down_quickly_and_without_the_address(self):
        gone = db.Database("postgresql://someone:hunter2@127.0.0.1:1/nothing_test")
        t0 = time.monotonic()
        with self.assertRaises(db.DbError) as ctx:
            gone.ping()
        self.assertTrue(ctx.exception.down)
        self.assertLess(time.monotonic() - t0, 5)
        for part in ("hunter2", "127.0.0.1"):
            self.assertNotIn(part, str(ctx.exception))

    def test_a_refused_statement_is_not_an_outage_and_does_not_quote_the_text(self):
        uid = self.db.user_id("owner")
        with self.assertRaises(db.DbError) as ctx:
            self.db.save(uid, str(uuid.uuid4()), "t" * 300, [message("private words")])
        self.assertFalse(ctx.exception.down)
        self.assertNotIn("private", ctx.exception.kind)
        self.assertEqual(self.sql("SELECT count(*) FROM conversations")[0][0], 0)


class StoreOnPostgresTests(PostgresCase):
    def test_consent_save_restart_continue_delete(self):
        state = Path(tempfile.mkdtemp(prefix="ai-tutor-test-"))
        self.addCleanup(shutil.rmtree, state, True)

        def make():
            store = saved.SavedStore(api_agent.HistoryStore(state / "conversations"), db.Database(URL), state)
            self.addCleanup(store.close)
            return store

        def turn(store, text, wanted):
            conv = store.claim("c", "l", "", wanted)
            _, generation, history = store.current()
            store.append(conv, generation, [{"role": "user", "text": f"Learner: {text}", "shown": text},
                                            {"role": "assistant", "text": "ok"}])
            return conv, history

        def settle(store):
            for _ in range(300):
                if not store.status()["pending"]:
                    return
                time.sleep(0.01)
            self.fail("not written")

        with contextlib.redirect_stderr(io.StringIO()):
            store = make()
            store.wait_ready()
            store.set_saving(True, "c", "l")
            conv, _ = turn(store, "before the restart we spoke", "new")
            settle(store)
            store.close()
            again = make()
            again.wait_ready()
            same, history = turn(again, "and after it", "")             # "": the latest is continued
            self.assertEqual((same, [m["text"] for m in history]),
                             (conv, ["Learner: before the restart we spoke", "ok"]))
            settle(again)
            self.assertEqual(len(again.open(conv)["messages"]), 4)
            again.delete(conv)
            self.assertEqual(again.list(), [])


class UsageTests(PostgresCase):
    def test_the_new_migration_keeps_what_version_1_has(self):
        self.drop_tables()
        with mock.patch.object(db, "MIGRATIONS", db.MIGRATIONS[:1]):
            self.db.migrate()
            uid = self.db.user_id("owner")
            self.db.put_note(uid, "p.md", "one")
        self.assertEqual(self.db.migrate(), [2])
        self.assertEqual(self.db.notes(uid), [("p.md", "one")])
        with mock.patch.object(db, "MIGRATIONS", db.MIGRATIONS[:1]):     # the previous release after a rollback
            self.assertEqual(self.db.migrate(), [])
            self.assertEqual(self.db.user_id("owner"), uid)

    def test_records_written_once_read_back_and_reported(self):
        first = test_usage.record(day=telemetry.now_iso()[:10])
        old = test_usage.record(day="2001-01-01", wait=None)
        for r in (first, first, old):
            self.db.add_usage(r)
        self.assertEqual(self.db.usage_since("2000-01-01T00:00:00.000+00:00"), [old, first])
        self.assertEqual(self.db.usage_since("2020-01-01T00:00:00.000+00:00"), [first])
        state = Path(tempfile.mkdtemp(prefix="ai-tutor-test-"))
        self.addCleanup(shutil.rmtree, state, True)
        out = io.StringIO()
        with mock.patch.multiple(config, DATABASE_URL=URL, STATE_DIR=state, TELEMETRY_FILE=state / "telemetry.jsonl"), \
                contextlib.redirect_stdout(out):
            self.assertEqual(db.main(["usage"]), 0)
        self.assertIn("total: 1 API requests", out.getvalue())

    def test_the_recorder_writes_through_a_real_database(self):
        state = Path(tempfile.mkdtemp(prefix="ai-tutor-test-"))
        self.addCleanup(shutil.rmtree, state, True)
        self.drop_tables()                                  # it migrates by itself
        log = telemetry.UsageLog(state / "telemetry.jsonl", db.Database(URL))
        log.record(test_usage.record())
        self.assertTrue(log.flush())
        log.close()
        self.assertEqual(len(self.db.usage_since("2000-01-01T00:00:00.000+00:00")), 1)
        self.assertFalse(log.path.exists())


class CommandTests(PostgresCase):
    def run_main(self, *args):
        out = io.StringIO()
        with mock.patch.object(config, "DATABASE_URL", URL), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(out):
            return db.main(list(args)), out.getvalue()

    def test_import_replace_list_delete_and_status(self):
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as f:
            f.write("first words")
        self.addCleanup(os.unlink, f.name)
        code, out = self.run_main("import-note", f.name, "plan.md")
        self.assertEqual(code, 0, out)
        self.assertIn("saved note 'plan.md'", out)
        self.assertIn("Anthropic", out)
        self.assertNotIn("first words", out)
        Path(f.name).write_text("second words", encoding="utf-8")
        self.assertIn("replaced note", self.run_main("import-note", f.name, "plan.md")[1])
        self.assertEqual(self.run_main("notes")[1].strip(), "plan.md\t12 characters")
        self.assertIn("notes 1; saving conversations: not asked yet", self.run_main("status")[1])
        self.assertEqual(self.run_main("delete-note", "plan.md")[0], 0)
        self.assertEqual(self.run_main("delete-note", "plan.md")[0], 1)
        self.assertEqual(self.run_main("nonsense")[0], 2)


class TwoUsersTests(PostgresCase):
    def test_two_stores_on_one_database_see_their_own_rows_only(self):
        """The server's two users against the real SQL (the routes are in test_users.py)."""
        state = Path(tempfile.mkdtemp(prefix="ai-tutor-test-"))
        self.addCleanup(shutil.rmtree, state, True)
        with contextlib.redirect_stderr(io.StringIO()):
            stores = {}
            for handle in ("owner", "guest"):
                stores[handle] = store = saved.SavedStore(
                    api_agent.HistoryStore(state / handle / "conversations"), self.db, state / handle, start=False,
                    handle=handle, owns_db=False)
                self.addCleanup(store.close)
                store.set_saving(True, "c", "l")
            a, b = stores["owner"], stores["guest"]
            ids = {h: self.db.find_user(h) for h in stores}
            self.assertNotEqual(ids["owner"], ids["guest"])
            self.db.put_note(ids["owner"], "cv.md", "heliotrope")
            a._load_notes()
            b._load_notes()
            conv = a.claim("c", "l")
            a.append(conv, a.generation, [{"role": "user", "text": "a secret"}])
            while a.status()["pending"] and a.flush_one():
                pass
            self.assertNotIn("heliotrope", b.notes_prompt())
            self.assertEqual((b.list(), b.open(conv)), ([], None))
            self.assertNotEqual(b.claim("c", "l", "", conv), conv)
            b.delete(conv)
            b.delete_all()
            self.assertEqual([m["text"] for m in a.open(conv)["messages"]], ["a secret"])
            b.set_saving(False, "c", "l")
            self.assertEqual((self.db.saving(ids["owner"]), self.db.saving(ids["guest"])), (True, False))
