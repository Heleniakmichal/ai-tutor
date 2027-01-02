"""The second agent backend (AI_TUTOR_AGENT=api): the tutor calls the model API itself (docs/adr/0005).

Differences from the OpenCode backend (agent.py):
  * the server keeps the conversation: with AI_TUTOR_DATABASE_URL and the user's consent in the database (saved.py),
    otherwise one private file in <state>/conversations/ (dir 700, files 600), bounded, deleted on "New conversation"
    and "Sign out";
  * the model has NO tools on a normal turn: no files, no shell. The news button is the one exception: it may search the
    web, and that request carries none of the conversation, so nothing you said can end up in a search query;
  * a hard daily cap on turns and on estimated cost (<state>/api-usage.json);
  * no text is logged: names and numbers only;
  * every API request leaves one usage record, also numbers only (telemetry.UsageLog, docs/adr/0008).
"""
from __future__ import annotations

import copy
import json
import os
import queue
import re
import secrets
import threading
import time
import uuid
from pathlib import Path

from . import claude_api, config, prompts, telemetry
from .agent import AgentError, log, write_private

NEWS_SEARCHES = 1                   # web searches per news question
MAX_SOURCES = 3                     # source links shown under a news reply
POLL_S = 0.2                        # how often a waiting turn looks whether the page is still there
# trimming drops old turns in steps (down to this share of the limit), so that the cached start of the conversation
# stays the same for a while instead of moving on every turn
TRIM_TO = 0.75


class ApiTurnError(AgentError):
    chat = True                     # the page shows the message in the conversation too


# --------------------------------------------------------------------------- conversation history

class HistoryStore:
    """<dir>/<conv>.json = {"conv", "cred", "user", "messages": [{"role", "text"}]}. The method names match SessionStore,
    so the server treats "what does the tutor still remember" the same way for both backends. One folder belongs to one
    user (users.py): a new conversation replaces whatever was stored in it before."""

    _NAME = re.compile(r"[0-9a-f]{16}\.json(\.tmp\d+)?")

    def __init__(self, path: Path, max_chars: int = config.API_HISTORY_CHARS):
        self.path = path
        self.max_chars = max_chars
        self.generation = 0
        self._current: str | None = None
        self._lock = threading.Lock()

    def _files(self) -> list[Path]:
        try:
            return [p for p in self.path.iterdir() if self._NAME.fullmatch(p.name)]
        except OSError:
            return []

    def _records(self) -> list[dict]:
        out = []
        for p in self._files():
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(d, dict) and p.name == f"{d.get('conv')}.json" and isinstance(d.get("messages"), list):
                out.append(d)
        return out

    def _file(self, conv: str) -> Path:
        return self.path / f"{conv}.json"

    def _write(self, d: dict) -> None:
        self.path.mkdir(parents=True, exist_ok=True)
        os.chmod(self.path, 0o700)
        write_private(self._file(d["conv"]), json.dumps(d, ensure_ascii=False))

    @staticmethod
    def _continues(d: dict, cred: str, user: str) -> bool:
        return d.get("cred") == cred and not (user and d.get("user") not in (None, "", user))

    def _find(self, cred: str, user: str) -> dict | None:
        return next((d for d in self._records() if self._continues(d, cred, user)), None)

    def get(self) -> bool:
        with self._lock:
            return any(d["messages"] for d in self._records())

    def claim(self, cred: str, user: str, cwd: str = "", wanted: str = "") -> str:
        """At the start of a turn: -> the id of the conversation this turn belongs to. (`wanted` is for saved
        conversations, see saved.py: there is only one here.)"""
        with self._lock:
            d = self._find(cred, user)
            if d is None:
                self._clear()           # somebody else's (or a signed-out) conversation is never continued or kept
                d = {"conv": secrets.token_hex(8), "cred": cred, "user": user, "messages": []}
                self._write(d)
            elif user and not d.get("user"):
                d["user"] = user
                self._write(d)
            self._current = d["conv"]
            return d["conv"]

    def remembered(self, cred: str, user: str, cwd: str = "") -> tuple[str, str | None]:
        with self._lock:
            d = self._find(cred, user)
            return (d["conv"], d["conv"]) if d and d["messages"] else ("", None)

    def current(self) -> tuple[str, int, list]:
        """(id, generation, messages) of the conversation of the running turn."""
        with self._lock:
            d = next((d for d in self._records() if d["conv"] == self._current), None)
            return (self._current, self.generation, d["messages"]) if d else ("", self.generation, [])

    def append(self, conv: str, generation: int, entries: list) -> None:
        with self._lock:
            if generation != self.generation:
                return                  # "New conversation" / sign-out arrived while the reply was being written
            d = next((d for d in self._records() if d["conv"] == conv), None)
            if d is None:
                return
            d["messages"] = self._bounded(d["messages"] + [{"role": e["role"], "text": e["text"]} for e in entries])
            d["updated"] = int(time.time())
            self._write(d)

    def _bounded(self, messages: list) -> list:
        if sum(len(m["text"]) for m in messages) <= self.max_chars:
            return messages
        size, start = 0, len(messages)
        while start > 0 and size + len(messages[start - 1]["text"]) <= self.max_chars * TRIM_TO:
            start -= 1
            size += len(messages[start]["text"])
        while start < len(messages) and messages[start]["role"] != "user":
            start += 1
        log(f"api history over {self.max_chars} characters: dropped the oldest {start} messages")
        return messages[start:]

    def _clear(self) -> None:
        for p in self._files():
            p.unlink(missing_ok=True)
        self._current = None
        self.generation += 1

    def forget(self, conv: str) -> None:
        with self._lock:
            self._file(conv).unlink(missing_ok=True)

    def clear(self) -> None:
        with self._lock:
            self._clear()


# --------------------------------------------------------------------------- daily cap

class Budget:
    """Turns and estimated cost of today (the computer's date), kept across restarts. A turn is counted BEFORE its
    request is sent. When the file cannot be read or written, nothing is sent."""

    def __init__(self, path: Path, max_turns: int = config.API_DAILY_TURNS, max_usd: float = config.API_DAILY_USD,
                 today=lambda: time.strftime("%Y-%m-%d")):
        self.path, self.max_turns, self.max_usd, self.today = path, max_turns, max_usd, today
        self._lock = threading.Lock()

    def _read(self) -> dict:
        day = self.today()
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            d = {}
        except (OSError, ValueError):
            d = None
        try:
            if d.get("day") != day:
                return {"day": day, "turns": 0, "usd": 0.0}
            return {"day": day, "turns": int(d["turns"]), "usd": float(d["usd"])}
        except (AttributeError, KeyError, TypeError, ValueError):
            raise ApiTurnError(f"The daily usage file is damaged, so nothing is sent to Claude. Delete {self.path.name} "
                               "in the state folder on the computer.") from None

    def _write(self, d: dict) -> None:
        try:
            write_private(self.path, json.dumps(d))
        except OSError:
            raise ApiTurnError("The daily usage file cannot be written, so nothing is sent to Claude.") from None

    def _full(self, d: dict) -> bool:
        full = d["turns"] >= self.max_turns or d["usd"] >= self.max_usd
        if full:
            log(f"api daily cap reached turns={d['turns']}/{self.max_turns} "
                f"cost_usd={d['usd']:.4f}/{self.max_usd:.2f}")
        return full

    def _reached(self, d: dict) -> ApiTurnError:
        return ApiTurnError(
            f"Today's limit for Claude is reached ({d['turns']} of {self.max_turns} replies, "
            f"${d['usd']:.2f} of ${self.max_usd:.2f}). It starts again tomorrow; the limits are "
            "AI_TUTOR_API_DAILY_TURNS and AI_TUTOR_API_DAILY_USD on the computer.")

    def reserve(self) -> None:
        with self._lock:
            d = self._read()
            if self._full(d):
                raise self._reached(d)
            d["turns"] += 1
            self._write(d)

    def add(self, usd: float) -> None:
        with self._lock:
            d = self._read()
            d["usd"] = round(d["usd"] + usd, 8)
            self._write(d)


class UserBudget:
    """One user's daily count inside the ceiling over everybody: a turn needs room in both and is counted in both."""

    def __init__(self, ceiling: Budget, own: Budget, show_ceiling: bool):
        """`show_ceiling`: only the operator is told what everybody together has used."""
        self.ceiling, self.own, self.show_ceiling = ceiling, own, show_ceiling

    def reserve(self) -> None:
        with self.ceiling._lock, self.own._lock:
            total, mine = self.ceiling._read(), self.own._read()
            if self.ceiling._full(total):
                if self.show_ceiling:
                    raise self.ceiling._reached(total)
                raise ApiTurnError("Today's limit of this server is reached. It starts again tomorrow.")
            if self.own._full(mine):
                raise ApiTurnError(
                    f"Your limit for today is reached ({mine['turns']} of {self.own.max_turns} replies). "
                    "It starts again tomorrow.")
            total["turns"] += 1
            mine["turns"] += 1
            self.own._write(mine)
            self.ceiling._write(total)

    def add(self, usd: float) -> None:
        self.ceiling.add(usd)
        self.own.add(usd)


# --------------------------------------------------------------------------- reply text -> chunks

_END = re.compile(r"[.!?…]+[\"'”’)\]]*(?=\s)|\n")
_ABBREV = re.compile(r"\b(?:Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|vs|etc|e\.g|i\.e)\.$", re.I)
MIN_CHUNK = 8


def split_ready(buffer: str, first: bool) -> tuple[str, str]:
    """-> (finished sentences to speak now, the rest). `first`: only the first sentence, to start speaking soon;
    later all finished sentences at once (two of them can then be synthesised side by side)."""
    cut = 0
    for m in _END.finditer(buffer):
        head = buffer[:m.end()].rstrip()
        if len(head.strip()) < MIN_CHUNK or _ABBREV.search(head):
            continue
        cut = m.end()
        if first:
            break
    return (buffer[:cut].strip(), buffer[cut:].lstrip()) if cut else ("", buffer)


# --------------------------------------------------------------------------- the backend

def system_prompt(mode: str, notes: str = "", who: prompts.Learner | None = None):
    """The `system` of a request: a string, or with saved notes two blocks. The first (persona and notes) has its own
    cache breakpoint, so changing the mode does not make the notes be processed again."""
    modes = prompts.mode_prompts(None, who)     # no context project: this backend cannot read files
    base = "\n\n".join((
        prompts.voice_prompt(who),
        "You remember this whole conversation, also after they hang up and call again. You do not see their other "
        "conversations. In it you have no tools: you cannot open their files or look anything up, so never pretend "
        "to. News stories you told earlier in this conversation did come from a real web search made at that moment: "
        "do not take them back.",
    ))
    mode_text = modes[prompts.normalize_mode(mode)]
    if not notes:
        return f"{base}\n\n{mode_text}"
    return [{"type": "text", "text": f"{base}\n\n{notes}", "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": mode_text}]


def sources_line(info: dict) -> str:
    """Where a news reply comes from, as shown (not spoken) under it. "" when there is nothing to show."""
    if not info.get("sources"):
        return ""
    label = "Sources: " if info.get("sources_cited") else "Web search results: "
    return label + " · ".join(f"{title} {url}" for title, url in info["sources"])


# Sent without the conversation and without the learner's name or language (see the module docstring).
NEWS_QUESTION = "What's in the news today? Tell me one or two interesting stories."
NEWS_SYSTEM = (
    "You are a friendly English conversation partner on a voice call with a language learner. Search the web for "
    "today's news, then tell the learner one or two interesting stories in plain, simple spoken English: at most four "
    "short sentences, no markdown, lists, URLs or file paths. Pick calm topics (science, culture, technology, nature) "
    "over distressing ones, say nothing you did not find, do not announce that you are searching, and finish with one "
    "easy question about a story.")


class ApiAgent:
    def __init__(self, state_dir: Path, model=None, api_key: str | None = None, history: HistoryStore | None = None,
                 budget: Budget | None = None, usage: telemetry.UsageLog | None = None):
        """`model`: see claude_api (tests pass a fake). `history` can be shared with the server. `usage`: where the
        per-request records go; without one, only the file in the state folder."""
        self.usage = usage or telemetry.UsageLog(telemetry.usage_file(state_dir))
        self.history = history or HistoryStore(state_dir / "conversations")
        self.budget = budget or Budget(state_dir / "api-usage.json")
        self._key = config.ANTHROPIC_API_KEY if api_key is None else api_key
        self._model = model
        self._replies: set = set()
        self._aborted: set = set()          # replies that abort_all() cut off
        self._lock = threading.Lock()
        self.learner = prompts.configured_learner()
        self._shared: ApiAgent | None = None

    def for_user(self, history, budget, learner: prompts.Learner) -> "ApiAgent":
        """The same backend for one user's history, daily count and name. The model client, the usage records and the
        set of running replies stay shared, so abort_all() and close() on this one cover every user."""
        child = copy.copy(self)
        child.history, child.budget, child.learner, child._shared = history, budget, learner, self
        return child

    def problem(self) -> str | None:
        if self._model is not None:
            return None
        if not self._key:
            return "no Claude API key: set AI_TUTOR_ANTHROPIC_API_KEY in .env and restart the server"
        return claude_api.sdk_problem()

    def model(self):
        if self._shared is not None:
            return self._shared.model()
        problem = self.problem()
        if problem:
            raise ApiTurnError(problem)
        with self._lock:
            if self._model is None:
                self._model = claude_api.ClaudeModel(self._key)
            return self._model

    def abort_all(self) -> int:
        with self._lock:
            replies = list(self._replies)
            self._aborted.update(replies)
        for r in replies:
            r.close()
        return len(replies)

    def close(self, wait_s: float = 2.0) -> None:
        """At shutdown: cancel what is running, give it a moment to leave its record, write the records."""
        self.abort_all()
        deadline = time.monotonic() + wait_s
        while self._replies and time.monotonic() < deadline:
            time.sleep(0.02)
        self.usage.close()

    def run(self, text: str, mode: str, ping=None, model: str = claude_api.DEFAULT_MODEL, info: dict | None = None,
            effort: str = "default"):
        """Yield the reply in chunks of whole sentences as it streams in. Closing the generator (or `ping` raising,
        because the page hung up) cancels the request.

        `info`: in: news=True for the news button. Out: model, effort, first_text_s, total_s, usage (token counts and
        searches), cost_usd, sources [(title, url)] and sources_cited."""
        info = {} if info is None else info
        if model not in claude_api.MODEL_IDS:
            raise ApiTurnError(f"unknown model {model!r}")
        if effort not in config.EFFORTS:
            raise ApiTurnError(f"unknown effort {effort!r}")
        if effort == "default":
            effort = config.EFFORT
        if effort == "default":
            effort = claude_api.DEFAULT_EFFORT
        news = bool(info.get("news"))
        info.update(model=model, effort=effort, sources=[])
        client = self.model()
        conv, generation, history = self.history.current()
        said = NEWS_QUESTION if news else f"{self.learner.label}: {text.strip()}"
        messages = [] if news else [{"role": m["role"], "content": m["text"]} for m in history]
        messages.append({"role": "user", "content": said})
        notes = "" if news else getattr(self.history, "notes_prompt", str)()
        system = NEWS_SYSTEM if news else system_prompt(mode, notes, self.learner)

        self.budget.reserve()
        reply = client.stream(model=model, system=system, messages=messages, effort=effort,
                              search_uses=NEWS_SEARCHES if news else 0)
        events: queue.Queue = queue.Queue()
        t0 = time.time()
        started_at, ended = telemetry.now_iso(), []      # ended: when the API was done, not when we had spoken it

        def reader() -> None:
            try:
                for event in reply:
                    if event[0] == "text":
                        info.setdefault("first_text_s", time.time() - t0)
                    events.put(event)
            except claude_api.ModelError as e:
                events.put(("error", e))
            except Exception as e:  # noqa: BLE001
                events.put(("error", claude_api.ModelError(type(e).__name__, "Something went wrong while asking "
                                                                             "Claude. Try again.")))
            finally:
                ended.append(time.time())
                events.put(("end",))

        with self._lock:
            self._replies.add(reply)
        threading.Thread(target=reader, name="tutor-api-reader", daemon=True).start()
        usage: dict = {}
        buffer, said_back, stop, failure = "", [], None, None
        cited, found = {}, {}               # url -> title, in the order they came
        received = 0
        finished = cancelled = timed_out = False
        deadline = t0 + config.AGENT_TIMEOUT
        try:
            while not finished:
                if ping:
                    ping()                  # raises when the page hung up
                if time.time() > deadline:
                    timed_out = True
                    raise ApiTurnError(f"Claude did not answer within {config.AGENT_TIMEOUT}s")
                try:
                    batch = [events.get(timeout=POLL_S)]
                except queue.Empty:
                    continue
                while not events.empty():
                    batch.append(events.get_nowait())
                for event in batch:
                    if event[0] == "text":
                        buffer += event[1]
                        received += len(event[1])
                    elif event[0] == "gap":
                        buffer += " " if buffer and not buffer[-1].isspace() else ""
                    elif event[0] == "usage":
                        usage.update(event[1])
                    elif event[0] in ("cite", "source"):
                        if event[2].startswith(("https://", "http://")):
                            (cited if event[0] == "cite" else found).setdefault(event[2][:300], event[1][:120])
                    elif event[0] == "stop":
                        stop = event[1]
                    elif event[0] == "error":
                        failure = event[1]
                    else:
                        finished = True
                        info["total_s"] = time.time() - t0
                if finished:
                    break
                chunk, buffer = split_ready(buffer, first=not said_back)
                if chunk:
                    said_back.append(chunk)
                    yield chunk
            if stop == "refusal":
                said_back, buffer = [], ""
                raise ApiTurnError("Claude declined to answer that one.")
            # what the reply cites; what the search found only when it cites nothing
            info["sources"] = [(title, url) for url, title in (cited or found).items()][:MAX_SOURCES]
            info["sources_cited"] = bool(cited)
            rest = buffer.strip()
            if rest:
                said_back.append(rest)
                yield rest
            if failure:
                raise ApiTurnError(failure.message)
            if not said_back:
                raise ApiTurnError("Claude returned no text. Try again.")
        except (GeneratorExit, OSError):    # closed by the server, or `ping` found that the page hung up
            cancelled = True
            raise
        finally:
            reply.close()
            while not events.empty():       # cut off while speaking: the final counts may already be here
                event = events.get_nowait()
                if event[0] == "usage":
                    usage.update(event[1])
                elif event[0] == "stop":
                    stop = event[1]
                elif event[0] == "end":
                    finished = True
            complete = finished and failure is None and stop not in (None, "refusal") and bool(said_back)
            status = failure.kind if failure else "cancelled" if cancelled else "ok" if complete else "incomplete"
            with self._lock:
                aborted = reply in self._aborted
            # for the usage record: how the API request ended (a hang-up after the whole reply had come is "ok")
            error = (failure.kind if failure else None if complete or aborted or cancelled else
                     "timeout" if timed_out else "refusal" if stop == "refusal" else
                     "incomplete" if stop is None else "empty_reply")
            record = {
                "id": str(uuid.uuid4()), "started_at": started_at,
                "gen_ai.request.model": claude_api.MODEL_IDS[model], "gen_ai.request.reasoning.level": effort,
                "ai_tutor.mode": "news" if news else prompts.normalize_mode(mode),
                "gen_ai.conversation.id": conv or None,
                "ai_tutor.time_to_first_text": info.get("first_text_s"),
                "gen_ai.client.inference.duration": (ended[0] if ended else time.time()) - t0,
                "ai_tutor.outcome": "error" if error else "ok" if complete else "aborted", "error.type": error,
            }
            try:
                self._account(model, info, usage, complete, failure, system, messages, received, status, record)
            finally:
                with self._lock:
                    self._replies.discard(reply)
                    self._aborted.discard(reply)
            # Remember what was said. A cancelled reply keeps the question and what had been passed on; a request that
            # failed without any reply is not remembered (the learner will say it again).
            if said_back or cancelled:
                # "text" is what the file history keeps; the other keys are for saved conversations
                entries = [{"role": "user", "text": said, "shown": NEWS_QUESTION if news else text.strip(),
                            "source": "news" if news else "speech"}]
                if said_back:
                    entries.append({"role": "assistant", "text": " ".join(said_back), "model": model,
                                    "interrupted": cancelled or failure is not None, "links": sources_line(info)})
                try:
                    self.history.append(conv, generation, entries)
                except OSError as e:
                    log(f"api history could not be saved ({type(e).__name__})")

    def _account(self, model: str, info: dict, usage: dict, complete: bool, failure, system: str, messages: list,
                 received: int, status: str, record: dict) -> None:
        """Count the cost of a request, also one that was cancelled or failed half way, log it and record it: every
        request has its own line, whether or not the page stayed for the reply. Where the API did not report a number
        (a cancelled stream has no final usage), it is estimated on the high side from the text length."""
        refused = failure is not None and not usage and received == 0      # nothing was generated: not billed
        reported = dict(usage)
        if not complete and not refused:
            chars = sum(len(b["text"]) for b in system) if isinstance(system, list) else len(system)
            chars += sum(len(m["content"]) for m in messages)
            usage.setdefault("input_tokens", chars // 3)
            usage["output_tokens"] = max(usage.get("output_tokens", 0), received // 3 + 1)
        # refusal and empty_reply ended normally, so their counts are final unless the line above raised them
        unfinished = not complete and record["error.type"] not in ("refusal", "empty_reply")
        estimated = not refused and (unfinished or usage != reported)
        cost = claude_api.cost_usd(model, usage)
        fresh, out, read, write, searches = (usage.get(k) or 0 for k in claude_api.USAGE_KEYS)
        record.update({
            "gen_ai.usage.input_tokens": fresh + read + write,      # the convention counts cached tokens as input
            "gen_ai.usage.cache_read.input_tokens": read, "gen_ai.usage.cache_write.input_tokens": write,
            "gen_ai.usage.output_tokens": out, "ai_tutor.web_searches": searches,
            "ai_tutor.usage.estimated": estimated, "ai_tutor.cost_usd": round(cost, 8),
        })
        info["usage"] = {k: usage.get(k, 0) for k in claude_api.USAGE_KEYS}
        info["cost_usd"] = round(cost, 6)
        try:
            self.budget.add(cost)
        except ApiTurnError as e:
            log(f"api usage not recorded: {e}")
        log(f"api request model={model} status={status} {usage_log(info)}")
        try:
            self.usage.record(record)
        except Exception as e:  # noqa: BLE001 - recording never breaks a reply
            log(f"api usage record dropped ({type(e).__name__})")


def usage_log(info: dict) -> str:
    """The numbers of one request for a log line."""
    u = info.get("usage") or {}
    ttft = info.get("first_text_s")
    return ("input_tokens={} output_tokens={} cache_read_tokens={} cache_write_tokens={} searches={} cost_usd={:.6f} "
            "api_first_text_ms={}").format(*(u.get(k, 0) for k in claude_api.USAGE_KEYS), info.get("cost_usd", 0.0),
                                           "-" if ttft is None else round(1000 * ttft))
