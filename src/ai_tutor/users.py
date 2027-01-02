"""Who a request belongs to, and what the server keeps for each user (ADR 0010, step 1: users are kept apart).

A request is resolved once, from its sign-in, to a Caller. Everything about a person (history, consent, notes, files,
daily count, turn lock, rate limits) hangs on that user's Space. There is no default user: a sign-in that is not known
gets nothing, and no function picks the owner because none was given.

The owner is the account that existed before this: their files stay where they always were (the state folder itself) and
their database rows keep the handle "owner", so an older release still finds them. Every other user has a folder of their
own under <state>/users/.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from . import prompts
from .db import USER_HANDLE

OWNER_KEY = USER_HANDLE
USERS_DIR = "users"
_KEY = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")        # it becomes a folder name


@dataclass(frozen=True)
class User:
    key: str                        # the handle in the database and the name of the user's folder
    learner: prompts.Learner        # what the tutor calls them

    @property
    def is_owner(self) -> bool:
        return self.key == OWNER_KEY


def valid_key(key: str) -> bool:
    return bool(_KEY.fullmatch(key or ""))


def owner() -> User:
    return User(OWNER_KEY, prompts.configured_learner())


def other(key: str) -> User:
    """A user who is not the owner: never called by the name the owner configured."""
    if not valid_key(key) or key == OWNER_KEY:
        raise ValueError("not a usable user key")
    return User(key, prompts.anonymous_learner())


@dataclass(frozen=True)
class Caller:
    """The identity of one request."""
    user: User
    cookie: str             # the session cookie that belongs to this sign-in (also for a request with a Bearer token)
    login: str = ""         # pseudonym of the tailnet login, "" without one

    def tag(self, label: str) -> str:
        return hmac.new(self.cookie.encode(), label.encode(), hashlib.sha256).hexdigest()[:24]


def user_dir(state_dir: Path, key: str) -> Path:
    if not valid_key(key):
        raise ValueError("not a usable user key")
    return state_dir / USERS_DIR / key


def history_dir(state_dir: Path, user: User) -> Path:
    """Where the user's conversation, consent marker and unwritten messages are."""
    return state_dir if user.is_owner else user_dir(state_dir, user.key)


def make_private_dir(path: Path) -> None:
    for d in (path.parent, path):
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)


class Window:
    """At most so many events in any 60 seconds."""

    def __init__(self):
        self.times: deque[float] = deque()
        self._lock = threading.Lock()

    def allow(self, per_minute: int) -> bool:
        with self._lock:
            now = time.monotonic()
            while self.times and now - self.times[0] > 60:
                self.times.popleft()
            if len(self.times) >= per_minute:
                return False
            self.times.append(now)
            return True


class Space:
    """What the running server keeps for one user. Filled in by server.App."""

    def __init__(self, user: User, segments_at_once: int):
        self.user = user
        self.sessions = None            # agent.SessionStore (the OpenCode backend)
        self.history = None             # api_agent.HistoryStore or saved.SavedStore
        self.store = None               # the same object when it is a SavedStore, else None
        self.api = None                 # api_agent.ApiAgent bound to this user's history and daily count
        self.turn_lock = threading.Lock()                   # one turn at a time
        self.segment_slots = threading.BoundedSemaphore(segments_at_once)
        self.turns, self.segments, self.visibility = Window(), Window(), Window()
        self.speaks, self.voice_reports, self.tts_test_reports = Window(), Window(), Window()
        self.mic_reports = Window()
        self.stt_test_reports, self.stt_test_references = Window(), Window()
        self.stt_test_reference_lock = threading.Lock()     # one recording of /stt-test transcribed at a time

    @property
    def conversations(self):
        """What the tutor remembers."""
        return self.history if self.api else self.sessions
