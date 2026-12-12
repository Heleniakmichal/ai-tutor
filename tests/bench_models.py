#!/usr/bin/env python3
"""Reproducible Sonnet-vs-Haiku comparison for the AI tutor (real STT, real OpenCode agent, real TTS).

    .venv/bin/python tests/bench_models.py                  # both models, 1 repeat, 9 utterances
    .venv/bin/python tests/bench_models.py --repeats 2 --models sonnet,haiku --port 8791
    .venv/bin/python tests/bench_models.py --limit 3        # quick smoke run

What it does
  * starts its OWN test instance of the server (other port, throw-away state dir with its own token and its own
    OpenCode voice session); it never touches a running service on the default port 8765 or its session;
  * speaks a FIXED set of English utterances with a local Piper voice (some with deliberate grammar mistakes), sends
    the same audio through each model (header X-Model) in Tutor mode and in Interview mode, in a FRESH session per
    model and scenario (so the answers of one model never influence the other);
  * collects the reply texts, the server's per-turn timings and, from the OpenCode session export, which tools
    the agent used;
  * prints a side-by-side markdown table and saves it to <state dir>/bench/<timestamp>.md (+ .json raw data);
  * leaves nothing behind: the test server is stopped and every OpenCode session it created is deleted.
Each run costs real model turns (about 9 per model and repeat). The token is never printed or saved.
Note: Whisper sometimes "repairs" a deliberate mistake before the model sees it ("I goed" -> "I go"); the table
shows what the model really received.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

LIVE_PORT = 8765

# (id, mode, kind, text). The fixed set; the grammar mistakes are deliberate.
SCENARIOS = [
    ("tutor", [
        ("small-talk", "casual small talk", "Hi, how are you doing today?"),
        ("err-goed", "grammar: 'goed'", "Yesterday I goed to the cinema with my friend."),
        ("err-dont", "grammar: 'She don't'", "She don't like coffee."),
        ("err-agree", "grammar: 'I am agree'", "I am agree with you."),
        ("err-years", "Polish-ism: 'I have 30 years'", "I have thirty years."),
        ("correct", "correct sentence (no tip expected)", "Last weekend I went hiking in the mountains and the weather was perfect."),
    ]),
    ("interview", [
        ("iv-start", "interview: start", "Let's start the interview."),
        ("iv-answer-err", "interview answer with English mistakes",
         "I build a tool that make weekly menus from one JSON file. The model only writes the wording, "
         "and the numbers stay in code, because I don't want hallucinations."),
        ("iv-answer-ok", "interview answer, correct English",
         "I would measure it by checking every number against the source file, and I would also read a few outputs by hand every week."),
    ]),
]


def say(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- test instance

def free_port(want: int) -> int:
    for port in range(want, want + 20):
        if port == LIVE_PORT:
            continue
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise SystemExit(f"no free port near {want}")


class TestInstance:
    def __init__(self, port: int, voice: str | None):
        if port == LIVE_PORT:
            raise SystemExit(f"refusing to use the default port {LIVE_PORT}")
        self.port = port
        self.voice = voice
        self.state = Path(tempfile.mkdtemp(prefix="ai-tutor-bench-state-"))
        self.log_path = self.state / "server.log"
        self.proc: subprocess.Popen | None = None
        self.token = ""
        self.sessions: list[str] = []

    def start(self) -> None:
        env = dict(os.environ, AI_TUTOR_STATE_DIR=str(self.state), PYTHONPATH=str(ROOT / "src"))
        env.pop("AL_VOICE_CALL_STATE", None)
        log = open(self.log_path, "w")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "ai_tutor", "--port", str(self.port)],
            cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        deadline = time.time() + 180
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise SystemExit("test server exited early:\n" + self.log_path.read_text()[-800:])
            txt = self.log_path.read_text(errors="replace")
            if "models warm" in txt or "warm-up failed" in txt:
                break
            time.sleep(0.5)
        else:
            raise SystemExit("test server did not become ready")
        self.token = (self.state / "voice-call-token").read_text().strip()

    def session_id(self) -> str | None:
        try:
            sid = json.loads((self.state / "voice-call-session.json").read_text()).get("session_id")
        except (OSError, ValueError):
            return None
        return sid if isinstance(sid, str) and sid.startswith("ses_") else None

    def request(self, method: str, path: str, body: bytes = b"", headers: dict | None = None, timeout=240):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        h = {"Authorization": f"Bearer {self.token}", **(headers or {})}
        c.request(method, path, body=body, headers=h)
        return c, c.getresponse()

    def new_conversation(self) -> None:
        """Remember the session of the finished conversation (to delete it later) and start a fresh one."""
        sid = self.session_id()
        if sid and sid not in self.sessions:
            self.sessions.append(sid)
        c, r = self.request("POST", "/api/reset", b"{}", {"Content-Type": "application/json"})
        r.read()
        c.close()

    def turn(self, audio: bytes, ctype: str, mode: str, model: str) -> dict:
        t0 = time.time()
        c, r = self.request("POST", "/api/turn", audio, {
            "Content-Type": ctype, "X-Mode": mode, "X-Model": model})
        out = {"status": r.status, "transcript": "", "replies": [], "timings": {}, "error": None, "wall_s": None}
        if r.status != 200:
            out["error"] = f"HTTP {r.status}: {r.read()[:200].decode(errors='replace')}"
            c.close()
            return out
        buf = b""
        while True:
            chunk = r.read1(65536)
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                if not line.strip():
                    continue
                ev = json.loads(line)
                t = ev.get("type")
                if t == "transcript":
                    out["transcript"] = ev["text"]
                elif t == "reply":
                    out["replies"].append(ev["text"])
                elif t == "error":
                    out["error"] = ev.get("message")
                elif t == "done":
                    out["timings"] = ev.get("timings", {})
                # audio events are dropped on purpose: only sizes of text matter here
        c.close()
        out["wall_s"] = round(time.time() - t0, 2)
        return out

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
                self.proc.wait(timeout=15)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def server_turn_lines(self) -> list[str]:
        try:
            return [ln.split("] ", 1)[-1] for ln in self.log_path.read_text(errors="replace").splitlines() if " turn model=" in ln]
        except OSError:
            return []


# --------------------------------------------------------------------------- OpenCode helpers

def opencode_bin() -> str:
    from ai_tutor import agent
    b = agent.opencode_bin()
    if not b:
        raise SystemExit("opencode not found")
    return b


def export_tool_use(session_id: str) -> list[list[str]]:
    """Per user turn of the session: names of the tools the assistant called (from `opencode session export`)."""
    r = subprocess.run([opencode_bin(), "session", "export", session_id], capture_output=True, text=True, timeout=60)
    try:
        msgs = json.loads(r.stdout)["messages"]
    except (ValueError, KeyError):
        return []
    turns: list[list[str]] = []
    for m in msgs:
        if m.get("type") == "user":
            turns.append([])
        elif m.get("type") == "assistant" and turns:
            for part in m.get("content") or []:
                if isinstance(part, dict) and part.get("type") == "tool":
                    state = part.get("state") if isinstance(part.get("state"), dict) else {}
                    inp = state.get("input") if isinstance(state.get("input"), dict) else {}
                    arg = str(inp.get("command") or inp.get("filePath") or inp.get("path") or "")
                    turns[-1].append(f"{part.get('name', 'tool')}[{state.get('status', '?')}] {arg[:90]}".strip())
    return turns


def delete_session(session_id: str, live_id: str | None) -> bool:
    if session_id == live_id:
        say(f"REFUSING to delete the voice session of the default state dir {session_id}")
        return False
    r = subprocess.run([opencode_bin(), "session", "delete", session_id], capture_output=True, text=True, timeout=60)
    return r.returncode == 0


def live_session_id() -> str | None:
    from ai_tutor import config
    try:
        return json.loads((config.STATE_DIR / "voice-call-session.json").read_text()).get("session_id")
    except (OSError, ValueError):
        return None


# --------------------------------------------------------------------------- analysis + report

def natural_sentences(text: str) -> int:
    return len([s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if re.search(r"[A-Za-z]", s)])


def esc(s: str) -> str:
    return (s or "").replace("|", "\\|").replace("\n", " ")


def med(vals):
    vals = [v for v in vals if isinstance(v, (int, float))]
    return round(statistics.median(vals)) if vals else None


def build_report(rows: list[dict], models: list[str], meta: dict) -> str:
    L: list[str] = []
    L.append(f"# Voice call model benchmark: {' vs '.join(models)}")
    L.append("")
    L.append(f"* run: {meta['started']} | repeats: {meta['repeats']} | TTS voice: {meta['voice']} | STT: faster-whisper (server default)")
    L.append(f"* utterances: a local Piper voice, sent through the real pipeline (STT -> OpenCode agent -> TTS)")
    L.append(f"* a fresh OpenCode session per model, scenario and repeat; opencode {meta['opencode']}; times in ms")
    L.append("")
    # --- latency summary
    L.append("## Latency (median over all turns)")
    L.append("")
    L.append("| model | scenario | turns | STT | agent first text | agent total | TTS first chunk | first audio (from request) | reply chars | server chunks | sentences |")
    L.append("|---|---|---|---|---|---|---|---|---|---|---|")
    for mode in ("tutor", "interview", None):
        for m in models:
            rs = [r for r in rows if r["model"] == m and (mode is None or r["mode"] == mode) and not r["error"]]
            if not rs:
                continue
            g = lambda k: med([r["timings"].get(k) for r in rs])  # noqa: E731
            L.append(f"| {m} | {mode or 'all'} | {len(rs)} | {g('stt_ms')} | {g('agent_first_text_ms')} | {g('agent_total_ms')} | "
                     f"{g('tts_first_ms')} | {g('first_audio_ms')} | {med([r['chars'] for r in rs])} | {g('sentences')} | "
                     f"{med([r['n_sentences'] for r in rs])} |")
    L.append("")
    # --- side by side (first repeat) + all reps
    L.append("## Replies side by side (repeat 1; later repeats below)")
    L.append("")
    kinds = [(k, label, text, mode) for mode, items in SCENARIOS for (k, label, text) in items]
    for rep in range(1, meta["repeats"] + 1):
        if rep > 1:
            L.append(f"### Repeat {rep}")
            L.append("")
        L.append("| # | mode | what the learner said (STT transcript) | " + " | ".join(models) + " |")
        L.append("|---|---|---|" + "---|" * len(models))
        for n, (k, label, text, mode) in enumerate(kinds, 1):
            cells = []
            transcript = ""
            for m in models:
                r = next((x for x in rows if x["key"] == k and x["model"] == m and x["rep"] == rep), None)
                if not r:
                    cells.append("-")
                    continue
                transcript = transcript or r["transcript"]
                if r["error"]:
                    cells.append(f"ERROR: {esc(r['error'])}")
                    continue
                t = r["timings"]
                tools = f" · tools: {len(r['tools'])}" if r["tools"] is not None else ""
                cells.append(f"{esc(r['reply'])}<br>_({r['n_sentences']} sent., {r['chars']} chars, first text {t.get('agent_first_text_ms')} ms, "
                             f"agent {t.get('agent_total_ms')} ms, first audio {t.get('first_audio_ms')} ms{tools})_")
            L.append(f"| {n} | {mode} · {esc(label)} | {esc(transcript or text)} | " + " | ".join(cells) + " |")
        L.append("")
    # --- heuristics + tool use
    L.append("## Mechanical checks (heuristics, not a quality verdict)")
    L.append("")
    L.append("| # | utterance | " + " | ".join(f"{m}: ends with '?' / sentences / tools" for m in models) + " |")
    L.append("|---|---|" + "---|" * len(models))
    for n, (k, label, text, mode) in enumerate(kinds, 1):
        cells = []
        for m in models:
            rs = [x for x in rows if x["key"] == k and x["model"] == m and not x["error"]]
            if not rs:
                cells.append("-")
                continue
            q = sum(1 for x in rs if x["reply"].rstrip().endswith("?"))
            sn = "/".join(str(x["n_sentences"]) for x in rs)
            tl = "/".join(str(len(x["tools"])) if x["tools"] is not None else "?" for x in rs)
            cells.append(f"{q}/{len(rs)} · {sn} · {tl}")
        L.append(f"| {n} | {esc(label)} | " + " | ".join(cells) + " |")
    L.append("")
    L.append("Tools = number of tool calls (shell/read) the agent made in that turn, from the OpenCode session export.")
    L.append("")
    return "\n".join(L)


# --------------------------------------------------------------------------- main

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", default="sonnet,haiku", help="comma separated: sonnet,haiku")
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--port", type=int, default=8791, help="test instance port (never 8765)")
    ap.add_argument("--limit", type=int, default=0, help="only the first N utterances of each scenario (smoke test)")
    ap.add_argument("--voice", default=None, help="TTS voice id for the replies (default: server default)")
    ap.add_argument("--out-dir", default=None, help="default: <state dir>/bench")
    args = ap.parse_args(argv)

    from ai_tutor import agent as agentmod, config, server as vcs, tts
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    for m in models:
        if m not in agentmod.MODELS:
            raise SystemExit(f"unknown model {m!r}; allowed: {', '.join(agentmod.MODELS)}")

    live_before = live_session_id()
    started = datetime.now()
    inst = TestInstance(free_port(args.port), args.voice)
    rows: list[dict] = []
    workdir = Path(tempfile.mkdtemp(prefix="vc-bench-audio-"))
    try:
        say(f"starting test instance on 127.0.0.1:{inst.port} (state {inst.state}) ...")
        inst.start()
        # local Piper utterances (identical bytes for every model)
        vs = tts.available_voices()
        learner_voice = ([v.id for v in vs if v.engine == "piper"] or [v.id for v in vs])[0]
        audio: dict[str, tuple[bytes, str]] = {}
        for _mode, items in SCENARIOS:
            for key, _label, text in items:
                wav, _ = vcs.tts_wav(text, learner_voice)
                audio[key] = (wav, "audio/wav")
        # one throw-away turn so the first measured turn is not a cold start for either model
        say("warm-up turn ...")
        inst.turn(audio["small-talk"][0], "audio/wav", "chat", models[0])
        inst.new_conversation()

        for rep in range(1, args.repeats + 1):
            for model in models:                       # models alternate inside a repeat: no time-of-day bias
                for mode, items in SCENARIOS:
                    items = items[: args.limit] if args.limit else items
                    inst.new_conversation()
                    batch: list[dict] = []
                    for key, label, text in items:
                        say(f"[rep {rep}] {model:6s} {mode:9s} {key} ...")
                        wav, ctype = audio[key]
                        res = inst.turn(wav, ctype, mode, model)
                        reply = " ".join(res["replies"]).strip()
                        row = {
                            "rep": rep, "model": model, "mode": mode, "key": key, "label": label, "utterance": text,
                            "transcript": res["transcript"], "reply": reply, "error": res["error"],
                            "timings": res["timings"], "chars": len(reply), "n_sentences": natural_sentences(reply),
                            "wall_s": res["wall_s"], "tools": None, "model_used": res["timings"].get("model"),
                        }
                        rows.append(row)
                        batch.append(row)
                        say(f"        -> {row['timings'].get('model')} {row['timings'].get('agent_first_text_ms')} ms first text, "
                            f"{row['chars']} chars: {reply[:90]!r}" + (f" ERROR {res['error']}" if res["error"] else ""))
                    sid = inst.session_id()
                    if sid:
                        tools = export_tool_use(sid)
                        for row, t in zip(batch, tools):
                            row["tools"] = t
                    inst.new_conversation()

        meta = {"started": started.strftime("%Y-%m-%d %H:%M:%S"), "repeats": args.repeats,
                "voice": args.voice or "server default", "opencode": subprocess.run(
                    [opencode_bin(), "--version"], capture_output=True, text=True).stdout.strip()}
        report = build_report(rows, models, meta)
        out_dir = Path(args.out_dir) if args.out_dir else config.STATE_DIR / "bench"
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = started.strftime("%Y%m%d-%H%M%S")
        (out_dir / f"{stamp}.md").write_text(report + "\n", encoding="utf-8")
        (out_dir / f"{stamp}.json").write_text(json.dumps(
            {"meta": meta, "rows": rows, "server_turn_lines": inst.server_turn_lines()}, indent=1), encoding="utf-8")
        print(report)
        say(f"saved {out_dir / (stamp + '.md')} (+ .json)")
    finally:
        inst.stop()
        live_now = live_session_id()
        deleted = 0
        for sid in inst.sessions:
            if delete_session(sid, live_now):
                deleted += 1
        say(f"stopped test instance; deleted {deleted}/{len(inst.sessions)} OpenCode sessions created by this run")
        shutil.rmtree(inst.state, ignore_errors=True)
        shutil.rmtree(workdir, ignore_errors=True)
        say("default-state voice session untouched: " + ("YES" if live_session_id() == live_before else "NO !!!"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
