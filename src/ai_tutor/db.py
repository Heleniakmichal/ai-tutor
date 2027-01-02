"""Postgres storage for saved conversations and notes (docs/adr/0006) and the API usage records (docs/adr/0008).
ALL SQL is in this file.

Rules: every statement that touches a person's data names the user id; values are always passed as parameters; an error
is reported as a class name and SQLSTATE only, because a driver message can quote the values (the conversation).

    python -m ai_tutor.db migrate                  apply pending schema migrations (the server does this too)
    python -m ai_tutor.db status                   schema version, row counts, one round trip's time; reads only
    python -m ai_tutor.db import-note FILE [NAME]  save a text / markdown file as a note; the same name replaces it
    python -m ai_tutor.db notes                    list the notes (names and sizes)
    python -m ai_tutor.db delete-note NAME
    python -m ai_tutor.db usage [--days N]         tokens, cost and latency per day and model (default 30); reads only,
                                                   works without a database too
"""
from __future__ import annotations

import logging
import os
import re
import socket
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

from . import config, telemetry

# (version, name, SQL). Never edit one that has been released: add the next number.
MIGRATIONS = [
    (1, "users, conversations, messages, notes", """
        CREATE TABLE users (
            id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            handle        text NOT NULL UNIQUE,
            saving             boolean,                     -- consent to keep conversations; NULL = not asked yet
            saving_decided_at  timestamptz,
            created_at    timestamptz NOT NULL DEFAULT now()
        );
        CREATE TABLE conversations (
            user_id     bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            id          uuid NOT NULL,
            title       text NOT NULL DEFAULT '' CHECK (length(title) <= 200),
            created_at  timestamptz NOT NULL DEFAULT now(),
            updated_at  timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, id)
        );
        CREATE INDEX conversations_recent ON conversations (user_id, updated_at DESC);
        CREATE TABLE messages (
            user_id          bigint NOT NULL,
            conversation_id  uuid NOT NULL,
            id               uuid NOT NULL,
            position         bigint GENERATED ALWAYS AS IDENTITY,       -- order within a conversation
            role             text NOT NULL CHECK (role IN ('user', 'assistant')),
            text             text NOT NULL,
            source           text NOT NULL DEFAULT 'speech' CHECK (source IN ('speech', 'news')),
            model            text NOT NULL DEFAULT '',
            interrupted      boolean NOT NULL DEFAULT false,
            links            text NOT NULL DEFAULT '',                   -- shown under a news reply
            created_at       timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, id),
            FOREIGN KEY (user_id, conversation_id) REFERENCES conversations (user_id, id) ON DELETE CASCADE
        );
        CREATE INDEX messages_order ON messages (user_id, conversation_id, position);
        CREATE TABLE notes (
            user_id     bigint NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            name        text NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
            content     text NOT NULL,
            updated_at  timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, name)
        );
    """),
    # no user id and no foreign keys on purpose: numbers only, kept with or without consent to save conversations
    (2, "api usage records", """
        CREATE TABLE api_usage (
            id                                     uuid PRIMARY KEY,
            started_at                             timestamptz NOT NULL,
            gen_ai_request_model                   text NOT NULL,
            gen_ai_request_reasoning_level         text NOT NULL,
            ai_tutor_mode                          text NOT NULL,
            gen_ai_conversation_id                 text,
            gen_ai_usage_input_tokens              bigint NOT NULL,
            gen_ai_usage_cache_read_input_tokens   bigint NOT NULL,
            gen_ai_usage_cache_write_input_tokens  bigint NOT NULL,
            gen_ai_usage_output_tokens             bigint NOT NULL,
            ai_tutor_web_searches                  integer NOT NULL,
            ai_tutor_usage_estimated               boolean NOT NULL,
            ai_tutor_cost_usd                      double precision NOT NULL,
            ai_tutor_time_to_first_text            double precision,
            gen_ai_client_inference_duration       double precision NOT NULL,
            ai_tutor_outcome                       text NOT NULL CHECK (ai_tutor_outcome IN ('ok', 'error', 'aborted')),
            error_type                             text
        );
        CREATE INDEX api_usage_started ON api_usage (started_at);
    """),
]
USAGE_SCHEMA = 2                    # the first version that has api_usage

_NOTE_NAME = re.compile(r"(?=.*\S)[\w .-]{1,100}")     # it appears inside the tutor's instructions
# A tunnel that stops forwarding still acknowledges what is sent to it, so neither TCP nor the server's own timeouts end
# the wait. After this long the socket is cut here (longer than statement_timeout, which should win when it can).
ANSWER_DEADLINE_S = 10.0
_SCHEMA_TABLE = ("CREATE TABLE IF NOT EXISTS schema_migrations (version integer PRIMARY KEY, name text NOT NULL, "
                 "applied_at timestamptz NOT NULL DEFAULT now())")
_MIGRATION_LOCK = 0x7475746F72          # advisory lock: two processes never migrate at once

SQL_USER_ADD = "INSERT INTO users (handle) VALUES (%s) ON CONFLICT (handle) DO NOTHING"
SQL_USER_ID = "SELECT id FROM users WHERE handle = %s"
SQL_SAVING_GET = "SELECT saving FROM users WHERE id = %s"
SQL_SAVING_SET = "UPDATE users SET saving = %s, saving_decided_at = now() WHERE id = %s"
SQL_RECENT = "SELECT id::text FROM conversations WHERE user_id = %s ORDER BY updated_at DESC, id LIMIT 1"
SQL_LIST = """
    SELECT c.id::text, c.title, extract(epoch FROM c.updated_at)::float8, count(m.id)
    FROM conversations c LEFT JOIN messages m ON m.user_id = c.user_id AND m.conversation_id = c.id
    WHERE c.user_id = %s
    GROUP BY c.user_id, c.id
    ORDER BY c.updated_at DESC, c.id
    LIMIT %s"""
# one statement = one round trip: a missing conversation gives no row, an empty one a row without a message
SQL_LOAD = """
    SELECT c.title, m.id::text, m.role, m.text, m.source, m.model, m.interrupted, m.links
    FROM conversations c LEFT JOIN messages m ON m.user_id = c.user_id AND m.conversation_id = c.id
    WHERE c.user_id = %s AND c.id = %s
    ORDER BY m.position"""
# the conversation (created when new) and its messages in one statement, so one round trip and atomic. Repeating it after
# an unclear outcome changes nothing: message ids are chosen by the server.
SQL_SAVE = """
    WITH c AS (
        INSERT INTO conversations (user_id, id, title, created_at, updated_at)
        VALUES (%(user_id)s, %(conv)s, %(title)s, to_timestamp(%(at)s), to_timestamp(%(at)s))
        ON CONFLICT (user_id, id) DO UPDATE SET
            updated_at = greatest(conversations.updated_at, excluded.updated_at),
            title = CASE WHEN conversations.title = '' THEN excluded.title ELSE conversations.title END
        RETURNING user_id, id
    )
    INSERT INTO messages (user_id, conversation_id, id, role, text, source, model, interrupted, links, created_at)
    SELECT c.user_id, c.id, m.id, m.role, m.text, m.source, m.model, m.interrupted, m.links, to_timestamp(m.at)
    FROM c, unnest(%(ids)s::uuid[], %(roles)s::text[], %(texts)s::text[], %(sources)s::text[], %(models)s::text[],
                   %(interrupted)s::boolean[], %(links)s::text[], %(ats)s::float8[])
         WITH ORDINALITY AS m (id, role, text, source, model, interrupted, links, at, n)
    ORDER BY m.n
    ON CONFLICT (user_id, id) DO NOTHING"""
SQL_DELETE = "DELETE FROM conversations WHERE user_id = %s AND id = %s"           # messages go with it (cascade)
SQL_DELETE_ALL = "DELETE FROM conversations WHERE user_id = %s"
SQL_NOTES = "SELECT name, content FROM notes WHERE user_id = %s ORDER BY name"
SQL_NOTE_PUT = """
    INSERT INTO notes (user_id, name, content) VALUES (%s, %s, %s)
    ON CONFLICT (user_id, name) DO UPDATE SET content = excluded.content, updated_at = now()
    RETURNING (xmax = 0)"""
SQL_NOTE_DELETE = "DELETE FROM notes WHERE user_id = %s AND name = %s"
SQL_COUNTS = """
    SELECT (SELECT count(*) FROM users WHERE id = %(u)s), (SELECT count(*) FROM conversations WHERE user_id = %(u)s),
           (SELECT count(*) FROM messages WHERE user_id = %(u)s), (SELECT count(*) FROM notes WHERE user_id = %(u)s)"""
_USAGE_COLUMNS = ", ".join(f.replace(".", "_") for f in telemetry.USAGE_FIELDS)
SQL_USAGE_ADD = (f"INSERT INTO api_usage ({_USAGE_COLUMNS}) VALUES ({', '.join(['%s'] * len(telemetry.USAGE_FIELDS))}) "
                 "ON CONFLICT (id) DO NOTHING")
SQL_USAGE_SINCE = f"SELECT {_USAGE_COLUMNS} FROM api_usage WHERE started_at >= %s ORDER BY started_at"


class DbError(Exception):
    """`kind` is safe to log. `down` = the database could not be reached (try again later), as opposed to a statement
    it refused."""

    def __init__(self, kind: str, down: bool):
        super().__init__(kind)
        self.kind = kind
        self.down = down


class Database:
    """Two connections ("read" for what somebody waits for, "write" for the background writer and deletions), opened when
    first needed and kept: a new connection costs several round trips."""

    def __init__(self, url: str):
        self._url = url
        self._conns: dict = {}
        self._locks = {"read": threading.Lock(), "write": threading.Lock()}

    def _connect(self):
        import psycopg

        logging.getLogger("psycopg").setLevel(logging.CRITICAL)
        # short timeouts: a dead tunnel must be noticed, not waited for
        return psycopg.connect(self._url, autocommit=True, connect_timeout=3, keepalives=1, keepalives_idle=30,
                               keepalives_interval=5, keepalives_count=2, tcp_user_timeout=8000,
                               options="-c statement_timeout=8000 -c lock_timeout=5000",
                               application_name="ai-tutor")

    def _run(self, lane: str, fn):
        """fn(connection). A kept connection that turns out to be broken (the tunnel restarted) is replaced once; every
        operation here can safely be repeated."""
        try:
            import psycopg
        except ImportError:
            raise DbError("the psycopg package is not installed", down=True) from None

        with self._locks[lane]:
            for attempt in (1, 2):
                conn = self._conns.get(lane)
                reused = conn is not None
                if conn is None:
                    try:
                        conn = self._conns[lane] = self._connect()
                    except Exception as e:  # noqa: BLE001 - whatever it is (also a bad address): not reachable
                        raise DbError(_kind(e), down=True) from None
                cut = threading.Event()
                watchdog = threading.Timer(ANSWER_DEADLINE_S, _cut, (conn, cut))
                watchdog.daemon = True
                watchdog.start()
                try:
                    return fn(conn)
                except (psycopg.OperationalError, psycopg.InterfaceError) as e:
                    self._drop(lane)
                    if cut.is_set():
                        raise DbError("no answer in time", down=True) from None
                    if not (reused and attempt == 1):
                        raise DbError(_kind(e), down=True) from None
                except psycopg.Error as e:
                    self._drop(lane)
                    raise DbError(_kind(e), down=False) from None
                finally:
                    watchdog.cancel()

    def _drop(self, lane: str) -> None:
        conn = self._conns.pop(lane, None)
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    def close(self) -> None:
        for lane, lock in self._locks.items():
            with lock:
                self._drop(lane)

    def _rows(self, lane: str, sql: str, params=()):
        return self._run(lane, lambda c: c.execute(sql, params).fetchall())

    def _count(self, lane: str, sql: str, params=()) -> int:
        return self._run(lane, lambda c: c.execute(sql, params).rowcount)

    # -- schema
    def migrate(self) -> list[int]:
        """Apply what is missing, each migration in its own transaction. -> the versions applied now."""
        def run(c):
            c.execute("SELECT pg_advisory_lock(%s)", (_MIGRATION_LOCK,))
            try:
                c.execute(_SCHEMA_TABLE)
                have = {r[0] for r in c.execute("SELECT version FROM schema_migrations").fetchall()}
                done = []
                for version, name, sql in MIGRATIONS:
                    if version in have:
                        continue
                    with c.transaction():
                        c.execute(sql)              # no parameters: several statements are allowed
                        c.execute("INSERT INTO schema_migrations (version, name) VALUES (%s, %s)", (version, name))
                    done.append(version)
                return done
            finally:
                c.execute("SELECT pg_advisory_unlock(%s)", (_MIGRATION_LOCK,))
        return self._run("read", run)

    def schema_version(self) -> int:
        def run(c):
            if c.execute("SELECT to_regclass('schema_migrations')").fetchone()[0] is None:
                return 0
            return c.execute("SELECT coalesce(max(version), 0) FROM schema_migrations").fetchone()[0]
        return self._run("read", run)

    # -- users
    def user_id(self, handle: str) -> int:
        def run(c):
            row = c.execute(SQL_USER_ID, (handle,)).fetchone()
            if row is None:
                c.execute(SQL_USER_ADD, (handle,))
                row = c.execute(SQL_USER_ID, (handle,)).fetchone()
            return row[0]
        return self._run("read", run)

    def find_user(self, handle: str) -> int | None:
        rows = self._rows("read", SQL_USER_ID, (handle,))
        return rows[0][0] if rows else None

    def saving(self, user_id: int) -> bool | None:
        """None = the user has not answered yet."""
        rows = self._rows("read", SQL_SAVING_GET, (user_id,))
        return rows[0][0] if rows else None

    def set_saving(self, user_id: int, on: bool) -> None:
        self._count("write", SQL_SAVING_SET, (on, user_id))

    # -- conversations
    def recent(self, user_id: int) -> str | None:
        rows = self._rows("read", SQL_RECENT, (user_id,))
        return rows[0][0] if rows else None

    def conversations(self, user_id: int, limit: int = 200) -> list[dict]:
        return [{"id": i, "title": t, "updated": u, "messages": n}
                for i, t, u, n in self._rows("read", SQL_LIST, (user_id, limit))]

    def load(self, user_id: int, conv: str) -> dict | None:
        rows = self._rows("read", SQL_LOAD, (user_id, conv))
        if not rows:
            return None
        keys = ("id", "role", "text", "source", "model", "interrupted", "links")
        return {"title": rows[0][0], "messages": [dict(zip(keys, r[1:])) for r in rows if r[1] is not None]}

    def save(self, user_id: int, conv: str, title: str, messages: list) -> None:
        params = {"user_id": user_id, "conv": conv, "title": title, "at": messages[0]["at"]}
        for column, key in (("ids", "id"), ("roles", "role"), ("texts", "text"), ("sources", "source"),
                            ("models", "model"), ("interrupted", "interrupted"), ("links", "links"), ("ats", "at")):
            params[column] = [m[key] for m in messages]
        self._count("write", SQL_SAVE, params)

    def delete(self, user_id: int, conv: str) -> bool:
        return self._count("write", SQL_DELETE, (user_id, conv)) > 0

    def delete_all(self, user_id: int) -> int:
        return self._count("write", SQL_DELETE_ALL, (user_id,))

    # -- notes
    def notes(self, user_id: int) -> list[tuple[str, str]]:
        return [(n, c) for n, c in self._rows("read", SQL_NOTES, (user_id,))]

    def put_note(self, user_id: int, name: str, content: str) -> bool:
        """-> True when the note is new, False when one of that name was replaced."""
        return bool(self._run("write", lambda c: c.execute(SQL_NOTE_PUT, (user_id, name, content)).fetchone()[0]))

    def delete_note(self, user_id: int, name: str) -> bool:
        return self._count("write", SQL_NOTE_DELETE, (user_id, name)) > 0

    def counts(self, user_id: int) -> dict:
        row = self._rows("read", SQL_COUNTS, {"u": user_id})[0]
        return dict(zip(("users", "conversations", "messages", "notes"), row))

    # -- usage of the model API (no user data: numbers and names, see telemetry.USAGE_FIELDS)
    def add_usage(self, record: dict) -> None:
        self._count("write", SQL_USAGE_ADD, [record[f] for f in telemetry.USAGE_FIELDS])

    def usage_since(self, since: str) -> list[dict]:
        out = []
        for row in self._rows("read", SQL_USAGE_SINCE, (since,)):
            record = dict(zip(telemetry.USAGE_FIELDS, row))
            record["id"] = str(record["id"])
            record["started_at"] = record["started_at"].astimezone(timezone.utc).isoformat(timespec="milliseconds")
            out.append(record)
        return out

    def ping(self) -> None:
        self._rows("read", "SELECT 1")


def _cut(conn, cut: threading.Event) -> None:
    """Make a call that waits on this connection fail now."""
    cut.set()
    try:
        with socket.socket(fileno=os.dup(conn.fileno())) as s:
            s.shutdown(socket.SHUT_RDWR)
    except Exception:  # noqa: BLE001 - already closed
        pass


def _kind(e: Exception) -> str:
    state = getattr(e, "sqlstate", None)
    return f"{type(e).__name__}({state})" if state else type(e).__name__


# The handle of the owner's row. The server names the handle of whoever signed in (users.py); the commands below (notes,
# status) are the operator's and work on the owner's data only.
USER_HANDLE = "owner"


MAX_NOTE_CHARS = 200_000
_USAGE = ("usage: python -m ai_tutor.db migrate | status | import-note FILE [NAME] | notes | delete-note NAME | "
          "usage [--days N]")
_ARGS = {"migrate": (0, 0), "status": (0, 0), "import-note": (1, 2), "notes": (0, 0), "delete-note": (1, 1)}


def read_note(path: str) -> str:
    """The text of a note file. Raises ValueError with a message for the user."""
    try:
        with open(path, "rb") as f:
            raw = f.read(4 * MAX_NOTE_CHARS + 1)
    except OSError as e:
        raise ValueError(f"cannot read the file ({type(e).__name__})") from None
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("not a UTF-8 text file") from None
    if "\0" in text or not text.strip():
        raise ValueError("not a text file, or empty")
    if len(text) > MAX_NOTE_CHARS:
        raise ValueError(f"longer than {MAX_NOTE_CHARS} characters")
    return text


def usage_command(rest: list[str]) -> int:
    """The usage report: the database's records and those that had to go to the local file."""
    if len(rest) == 1 and rest[0].startswith("--days="):
        rest = rest[0].split("=", 1)
    days = 30
    if rest:
        if len(rest) != 2 or rest[0] != "--days" or not re.fullmatch(r"[1-9][0-9]{0,3}", rest[1]):
            print(_USAGE, file=sys.stderr)
            return 2
        days = int(rest[1])
    since = f"{(datetime.now(timezone.utc) - timedelta(days=days - 1)).date().isoformat()}T00:00:00.000+00:00"
    path = telemetry.usage_file(config.STATE_DIR)
    code, records = 0, []
    if config.DATABASE_URL:
        db = Database(config.DATABASE_URL)
        try:
            if db.schema_version() >= USAGE_SCHEMA:
                records = db.usage_since(since)
            else:
                print("warn the database has no usage table yet: run `python -m ai_tutor.db migrate` or start the server",
                      file=sys.stderr)
        except DbError as e:
            print(f"error: database: {e.kind}; only the records in the local file are shown", file=sys.stderr)
            code = 1
        finally:
            db.close()
    try:
        local = telemetry.read_usage(path, since)
    except OSError as e:
        print(f"error: cannot read {path.name} ({type(e).__name__})", file=sys.stderr)
        local, code = [], 1
    print(telemetry.usage_report(records + local))
    if config.DATABASE_URL and local:
        print(f"includes {len(local)} records from {path.name} (written while the database did not take them)")
    return code


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    command, rest = (args[0], args[1:]) if args else ("", [])
    if command == "usage":
        return usage_command(rest)
    low, high = _ARGS.get(command, (1, 0))
    if not low <= len(rest) <= high:
        print(_USAGE, file=sys.stderr)
        return 2
    if not config.DATABASE_URL:
        print("error: AI_TUTOR_DATABASE_URL is not set", file=sys.stderr)
        return 2
    content, name = "", ""
    if command == "import-note":
        try:
            content = read_note(rest[0])
        except ValueError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        name = rest[1] if len(rest) > 1 else os.path.basename(rest[0])
        if not _NOTE_NAME.fullmatch(name):
            print("error: a note's name is 1-100 characters: letters, digits, spaces and . _ -", file=sys.stderr)
            return 2
    db = Database(config.DATABASE_URL)
    try:
        if command in ("migrate", "import-note"):
            done = db.migrate()
            if done:
                print(f"applied migrations: {', '.join(map(str, done))}")
            elif command == "migrate":
                print("schema is up to date")
        if command in ("migrate", "status"):
            t0 = time.monotonic()
            db.ping()
            db_ms = (time.monotonic() - t0) * 1000
            t0 = time.monotonic()
            db.ping()
            ping_ms = (time.monotonic() - t0) * 1000
            version = db.schema_version()
            print(f"schema version {version} of {MIGRATIONS[-1][0]}; connect {db_ms:.0f} ms, "
                  f"one round trip {ping_ms:.0f} ms")
            if version:
                user = db.find_user(USER_HANDLE)
                c = db.counts(user if user is not None else 0)
                answer = {True: "on", False: "off", None: "not asked yet"}
                print(f"conversations {c['conversations']}, messages {c['messages']}, notes {c['notes']}"
                      + ("; no user yet" if user is None else f"; saving conversations: {answer[db.saving(user)]}"))
            return 0
        if command == "import-note":
            user = db.user_id(USER_HANDLE)
            new = db.put_note(user, name, content)
            total = sum(len(body.strip()) for _, body in db.notes(user))
            print(f"{'saved' if new else 'replaced'} note {name!r}: {len(content)} characters")
            print(f"all notes: {total} characters; up to {config.NOTES_CHARS} go into the tutor's instructions"
                  + (" (THE REST IS CUT: raise AI_TUTOR_NOTES_CHARS)" if total > config.NOTES_CHARS else ""))
            print("Notes are sent to the model provider (Anthropic) with every reply.")
            return 0
        user = db.find_user(USER_HANDLE) if db.schema_version() else None
        if command == "notes":
            for note, body in db.notes(user) if user is not None else []:
                print(f"{note}\t{len(body)} characters")
            return 0
        if user is not None and db.delete_note(user, rest[0]):
            print(f"deleted note {rest[0]!r}")
            return 0
        print("error: no note of that name", file=sys.stderr)
        return 1
    except DbError as e:
        print(f"error: database: {e.kind}", file=sys.stderr)
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
