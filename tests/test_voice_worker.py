#!/usr/bin/env python3
"""Tests for the voice worker and its client, the sharing of sentences between the two machines, and telemetry.

Real: the worker's HTTP server and the client on 127.0.0.1. Faked: every speech engine.

Run:  .venv/bin/python -m unittest tests/test_voice_worker.py -v
"""
from __future__ import annotations

import http.client
import importlib.util
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hermetic  # noqa: E402,F401

from ai_tutor import config, remote_tts, server, stt, telemetry, tts, tts_worker  # noqa: E402

SECRET = "s" * 40
try:
    HAVE_OTEL = importlib.util.find_spec("opentelemetry.sdk") is not None
except ModuleNotFoundError:          # no "opentelemetry" package at all
    HAVE_OTEL = False


def wav_bytes(seconds: float = 0.5) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(b"\x00\x00" * int(8000 * seconds))
    return buf.getvalue()


class FakeSynth:
    def __init__(self):
        self.calls, self.delay, self.fail = [], 0.0, False
        self.release = threading.Event()
        self.block = False

    def __call__(self, text, voice_id, info=None, cancelled=None, steps=None, speed=None):
        self.calls.append((text, voice_id, steps, speed))
        if self.block:
            self.release.wait(5)
        time.sleep(self.delay)
        if self.fail:
            raise stt.VoiceError("boom")
        info["queue_wait_s"] = 0.25
        return wav_bytes(), 0.5


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class WorkerCase(unittest.TestCase):
    queue = 4

    def setUp(self):
        self.synth = FakeSynth()
        self.worker = tts_worker.Worker(SECRET, queue=self.queue, synth=self.synth)
        self.srv = tts_worker.make_worker_server(self.worker, "127.0.0.1", 0)
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.clock = Clock()
        self.log = mock.patch.object(remote_tts, "_log").start()
        mock.patch.object(tts_worker, "log").start()
        mock.patch.object(tts.Voice, "installed", property(lambda v: v.name != "M3")).start()

    def tearDown(self):
        self.synth.release.set()
        self.srv.shutdown()
        self.srv.server_close()
        mock.patch.stopall()

    def client(self, secret=SECRET, timeout=5.0, url=None):
        return remote_tts.RemoteTTS(url or self.url, secret, timeout, cooldown=30, clock=self.clock)

    def reason(self, client, text="Hello there.", voice="F1", steps=8, speed=0.95):
        with self.assertRaises(remote_tts.RemoteUnavailable) as cm:
            client.synth(text, voice, steps, speed)
        return cm.exception.reason


class Worker(WorkerCase):
    def test_synthesises_supertonic_with_the_apps_voice_steps_and_speed(self):
        wav, seconds, queue_s = self.client().synth("Hello there.", "F3", 5, 1.1)
        self.assertEqual((wav, seconds, queue_s), (wav_bytes(), 0.5, 0.25))
        self.assertEqual(self.synth.calls, [("Hello there.", "supertonic:F3", 5, 1.1)])
        self.assertTrue(self.client().health())

    def test_a_response_that_closes_its_socket_with_the_last_byte(self):
        # Python 3.12 (the server's) does that; touching the socket afterwards then fails with "Bad file descriptor"
        read1 = http.client.HTTPResponse.read1

        def closing_read1(res, n=-1):
            data = read1(res, n)
            if res.length == 0 and not res.isclosed():
                res._close_conn()
            return data

        with mock.patch.object(http.client.HTTPResponse, "read1", closing_read1):
            client = self.client()
            self.assertTrue(client.health())
            self.assertEqual(client.synth("Hello there.", "F1", 8, 0.95), (wav_bytes(), 0.5, 0.25))

    def test_needs_the_secret(self):
        self.assertEqual(self.reason(self.client(secret="x" * 40)), "auth")
        self.assertFalse(self.client(secret="x" * 40).health())
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
        c.request("POST", "/synth", body=b'{"text": "hi", "voice": "F1", "steps": 8, "speed": 1}')
        self.assertEqual(c.getresponse().status, 401)
        c.close()
        self.assertEqual(self.synth.calls, [])

    def test_refuses_weak_secret(self):
        with self.assertRaises(ValueError):
            tts_worker.Worker("short")

    def test_bad_requests_do_not_trip_the_breaker(self):
        client = self.client()
        bad = (dict(text="x" * 601), dict(text=""), dict(voice="../x"), dict(voice="af_heart"),
               dict(voice="M3"),                 # in the catalogue but not installed: no other voice instead
               dict(steps=0), dict(steps=99), dict(speed=9.0), dict(speed=float("nan")))
        for change in bad:
            self.assertEqual(self.reason(client, **change), "rejected", change)
        self.assertEqual(self.synth.calls, [])
        client.synth("Hello.", "F1", 8, 0.95)

    def test_full_queue_is_busy_not_down(self):
        self.worker.slots = threading.BoundedSemaphore(1)
        self.worker.slots.acquire()
        client = self.client()
        self.assertEqual(self.reason(client), "busy")
        self.worker.slots.release()
        client.synth("Hello.", "F1", 8, 0.95)

    def test_slow_worker_times_out_and_is_then_left_alone(self):
        self.synth.delay = 0.6
        client = self.client(timeout=0.2)
        self.assertEqual(self.reason(client), "timeout")
        calls = len(self.synth.calls)
        for _ in range(5):
            self.assertEqual(self.reason(client), "down")
        self.assertEqual(len(self.synth.calls), calls)
        self.assertEqual(self.log.call_count, 1)

    def test_error_then_recovery_after_the_cooldown(self):
        self.synth.fail = True
        client = self.client()
        self.assertEqual(self.reason(client), "error")
        self.synth.fail = False
        self.assertEqual(self.reason(client), "down")
        self.clock.now += 31
        client.synth("Hello.", "F1", 8, 0.95)
        client.synth("Hello.", "F1", 8, 0.95)
        self.assertEqual(len(self.synth.calls), 3)
        self.assertIn("back", self.log.call_args[0][0])

    def test_only_one_request_probes_a_dead_worker(self):
        self.synth.fail = True
        client = self.client()
        self.reason(client)
        self.clock.now += 31
        self.synth.fail, self.synth.block = False, True
        probe = threading.Thread(target=client.synth, args=("Probe.", "F1", 8, 0.95))
        probe.start()
        for _ in range(100):
            if len(self.synth.calls) == 2:
                break
            time.sleep(0.01)
        self.assertEqual(self.reason(client), "down")
        self.assertFalse(client.usable())
        self.synth.release.set()
        probe.join(5)
        self.assertTrue(client.usable())
        client.synth("Hello.", "F1", 8, 0.95)

    def test_unreachable(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]          # bound, not listening
            self.assertEqual(self.reason(self.client(url=f"http://127.0.0.1:{port}")), "unreachable")

    def test_bad_url(self):
        with self.assertRaises(ValueError):
            self.client(url="example.org:8766")


class TwoMachines(unittest.TestCase):
    """tts.speak with a worker: real sharing logic, both engines faked."""

    def setUp(self):
        mock.patch.object(tts.Voice, "installed", property(lambda v: v.engine != "piper")).start()
        mock.patch.object(tts, "WORKER_URL", "http://worker.invalid").start()
        mock.patch.object(tts, "_machines", remote_tts.Machines()).start()
        mock.patch.object(tts, "synth_wav", side_effect=self.local).start()
        self.client = mock.Mock()
        self.client.usable.return_value = True
        self.client.synth.side_effect = self.worker
        mock.patch.object(tts, "remote", return_value=self.client).start()
        self.log, self.lock = [], threading.Lock()
        self.delay = {"local": 0.0, "remote": 0.0}
        self.gate = {"local": threading.Event(), "remote": threading.Event()}
        for g in self.gate.values():
            g.set()

    def tearDown(self):
        for g in self.gate.values():
            g.set()
        mock.patch.stopall()

    def work(self, machine, text):
        with self.lock:
            self.log.append((machine, text))
        self.gate[machine].wait(5)
        time.sleep(self.delay[machine])

    def local(self, text, voice_id=None, info=None, cancelled=None):
        self.work("local", text)
        info.update(engine=voice_id.split(":")[0], queue_wait_s=0.0)
        return b"local", 1.0

    def worker(self, text, voice, steps, speed):
        self.work("remote", text)
        return b"remote", 1.0, 0.0

    def say(self, text, voice="supertonic:F1"):
        info = {}
        wav, _ = tts.speak(text, voice, info)
        return wav, info

    def background(self, text):
        t = threading.Thread(target=self.say, args=(text,))
        t.start()
        return t

    def wait_for(self, n):
        for _ in range(500):
            if len(self.log) >= n:
                return
            time.sleep(0.005)
        self.fail(f"only {self.log} started")

    def test_idle_worker_first_with_the_same_voice_steps_and_speed(self):
        wav, info = self.say("Hi.", "supertonic:M3")
        self.assertEqual((wav, info["location"], info["engine"]), (b"remote", "remote", "supertonic"))
        self.client.synth.assert_called_once_with("Hi.", "M3", tts.SUPERTONIC_STEPS, tts.SPEED)

    def test_both_work_at_once_and_the_third_waits(self):
        for g in self.gate.values():
            g.clear()
        threads = [self.background("one")]
        self.wait_for(1)
        threads.append(self.background("two"))
        self.wait_for(2)
        self.assertEqual(self.log, [("remote", "one"), ("local", "two")])    # worker busy -> here
        threads.append(self.background("three"))
        time.sleep(0.1)
        self.assertEqual(len(self.log), 2)
        self.gate["local"].set()                                             # whoever is free first takes it
        self.wait_for(3)
        self.assertEqual(self.log[2], ("local", "three"))
        self.gate["remote"].set()
        for t in threads:
            t.join(5)

    def test_first_sentences_go_before_later_ones_that_are_waiting(self):
        for g in self.gate.values():
            g.clear()
        threads = [self.background("busy-one")]
        self.wait_for(1)
        threads.append(self.background("busy-two"))
        self.wait_for(2)
        for text, first in (("later", False), ("first-a", True), ("first-b", True)):
            threads.append(threading.Thread(target=tts.speak, args=(text, "supertonic:F1", {"first": first})))
            threads[-1].start()
            for _ in range(500):
                if len(tts._machines._waiting) == len(threads) - 2:
                    break
                time.sleep(0.005)
        self.gate["local"].set()
        self.wait_for(5)
        for g in self.gate.values():
            g.set()
        for t in threads:
            t.join(5)
        self.assertEqual([text for _, text in self.log][2:], ["first-a", "first-b", "later"])

    def test_when_both_are_idle_the_quicker_one_is_used(self):
        self.delay["remote"] = 0.1
        for g in self.gate.values():
            g.clear()
        first = self.background("x" * 20)
        self.wait_for(1)
        second = self.background("y" * 20)
        self.wait_for(2)
        for g in self.gate.values():
            g.set()
        first.join(5)
        second.join(5)
        self.assertEqual(self.say("z" * 20)[1]["location"], "local")

    def test_a_failing_worker_is_covered_here_in_the_same_voice(self):
        for reason in ("timeout", "busy", "unreachable"):
            self.client.synth.side_effect = remote_tts.RemoteUnavailable(reason)
            wav, info = self.say("Hi.")
            self.assertEqual((wav, info["location"], info["fallback"]), (b"local", "local", reason))
            self.assertEqual(self.log[-1], ("local", "Hi."))

    def test_open_breaker_means_no_request_at_all(self):
        self.client.usable.return_value = False
        wav, info = self.say("Hi.")
        self.assertEqual((wav, info["fallback"]), (b"local", "down"))
        self.client.synth.assert_not_called()

    def test_misconfigured_worker_still_speaks(self):
        tts.remote.side_effect = stt.VoiceError("no secret")
        wav, info = self.say("Hi.")
        self.assertEqual((wav, info["fallback"]), (b"local", "config"))

    def test_local_failure_frees_the_machine(self):
        self.client.usable.return_value = False
        tts.synth_wav.side_effect = stt.VoiceError("boom")
        for _ in range(2):
            with self.assertRaises(stt.VoiceError):
                self.say("Hi.")

    def test_other_engines_stay_here(self):
        wav, info = self.say("Hi.", "kokoro:af_heart")
        self.assertEqual((wav, info["location"]), (b"local", "local"))
        self.client.synth.assert_not_called()
        self.assertEqual((tts.lanes(tts.resolve("kokoro:af_heart")), tts.lanes(tts.resolve("supertonic:F1"))), (1, 2))

    def test_no_worker_is_unchanged(self):
        mock.patch.object(tts, "WORKER_URL", "").start()
        info = {}
        self.assertEqual(tts.speak("Hi.", None, info)[0], b"local")
        self.assertNotIn("fallback", info)
        self.assertEqual(tts.lanes(tts.resolve("supertonic:F1")), 1)
        self.client.synth.assert_not_called()


class Turn(unittest.TestCase):
    """A whole turn through the server with two sentences synthesised at once."""

    REPLY = "This is the first sentence of the reply. And here is the second sentence of it."

    def turn(self, speaker):
        def agent(text, mode, ping=None):
            yield self.REPLY

        mock.patch.object(tts.Voice, "installed", property(lambda v: v.engine == "supertonic")).start()
        mock.patch.object(tts, "WORKER_URL", "http://worker.invalid").start()
        self.log = mock.patch.object(server, "log").start()
        self.addCleanup(mock.patch.stopall)
        with tempfile.TemporaryDirectory() as td:
            app = server.App("t" * 43, Path(td), tts=speaker, agent=agent)
            srv = server.make_server(app, 0)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
                c.request("POST", "/api/text-turn", body=json.dumps({"text": "hello there"}),
                          headers={"Authorization": "Bearer " + "t" * 43})
                events = [json.loads(line) for line in c.getresponse().read().decode().splitlines()]
                c.close()
            finally:
                srv.shutdown()
                srv.server_close()
        return events

    def test_order_is_kept_when_the_second_sentence_is_ready_first(self):
        second_done = threading.Event()
        waited, urgent = [], {}

        def speaker(text, voice=None, info=None):
            urgent[text.split()[2]] = info["first"]
            if "first" in text:
                waited.append(second_done.wait(5))     # only returns if both run at the same time
            else:
                second_done.set()
            return wav_bytes(0.1), float(len(text))

        events = self.turn(speaker)
        self.assertEqual(waited, [True])
        self.assertEqual(sorted(urgent.values()), [False, True])
        replies = [e for e in events if e["type"] == "reply"]
        audio = [e for e in events if e["type"] == "audio"]
        self.assertEqual([e["seq"] for e in audio], [0, 1])
        self.assertIn("first", replies[0]["text"])
        self.assertEqual(audio[0]["duration"], float(len(replies[0]["text"])))

    def test_fallback_is_silent_for_the_listener_and_logged(self):
        def speaker(text, voice=None, info=None):
            info["fallback"] = "unreachable"
            return wav_bytes(0.1), 0.1

        events = self.turn(speaker)
        self.assertEqual({e["type"] for e in events} - {"state", "transcript", "reply", "audio", "done", "ping"}, set())
        self.assertNotIn("voice_fallback", json.dumps(events))
        self.assertIn("voice_fallback=unreachable", self.log.call_args_list[-1][0][0])

    def test_a_sentence_that_fails_is_shown_and_the_rest_is_spoken(self):
        def speaker(text, voice=None, info=None):
            if "first" in text:
                raise stt.VoiceError("boom")
            return wav_bytes(0.1), 0.1

        events = self.turn(speaker)
        self.assertEqual([(e["seq"], e["spoken"]) for e in events if e["type"] == "reply"], [(0, False), (1, True)])
        self.assertEqual([e["seq"] for e in events if e["type"] == "audio"], [1])


class Settings(unittest.TestCase):
    def cfg(self, expr, **env):
        e = {k: v for k, v in os.environ.items() if not k.startswith(("AI_TUTOR_", "AL_VOICE_"))}
        e.update(env, AI_TUTOR_ENV_FILE=os.devnull, PYTHONPATH=str(ROOT / "src"))
        r = subprocess.run([sys.executable, "-c", f"import sys; from ai_tutor import config; print({expr})"],
                           capture_output=True, text=True, env=e)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def test_defaults(self):
        self.assertEqual(self.cfg("config.TTS_DEFAULT, repr(config.WORKER_URL), config.TELEMETRY, config.WORKER_HOST, "
                                  "repr(config.worker_secret())"), "kokoro:af_heart '' off 127.0.0.1 ''")

    def test_secret_from_env_or_file_and_never_a_short_one(self):
        self.assertEqual(self.cfg("config.worker_secret()", AI_TUTOR_WORKER_SECRET=SECRET), SECRET)
        self.assertEqual(self.cfg("repr(config.worker_secret())", AI_TUTOR_WORKER_SECRET="short"), "''")
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "key"
            f.write_text(SECRET + "\n")
            self.assertEqual(self.cfg("config.worker_secret()", AI_TUTOR_WORKER_SECRET_FILE=str(f)), SECRET)

    def test_thread_count_fits_the_machine(self):
        self.assertLessEqual(tts._threads(), len(os.sched_getaffinity(0)))
        self.assertGreaterEqual(tts._threads(), 1)


class FifoQueue(unittest.TestCase):
    def test_served_in_arrival_order(self):
        lock, order, threads = stt.FifoLock(), [], []

        def wait(i):
            with lock:
                order.append(i)

        with lock:
            for i in range(5):
                threads.append(threading.Thread(target=wait, args=(i,)))
                threads[-1].start()
                while len(lock._waiters) <= i:
                    time.sleep(0.001)
        for t in threads:
            t.join(5)
        self.assertEqual(order, list(range(5)))


class Telemetry(unittest.TestCase):
    def tearDown(self):
        telemetry.shutdown()

    def test_off_by_default_and_imports_nothing(self):
        code = ("import sys; from ai_tutor import telemetry\n"
                "with telemetry.span('x', a=1) as s: s.set(b=2)\n"
                "print(any(m.startswith('opentelemetry') for m in sys.modules))")
        e = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=e)
        self.assertEqual(r.stdout.strip(), "False", r.stderr)

    @unittest.skipUnless(HAVE_OTEL, "opentelemetry-sdk not installed (requirements-optional.txt)")
    def test_jsonl_has_numbers_and_never_text(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "t.jsonl"
            self.assertTrue(telemetry.configure("jsonl", path))
            with telemetry.span("ai_tutor.turn"):
                with telemetry.span("ai_tutor.tts", engine="supertonic", location="remote") as sp:
                    sp.set(audio_s=1.5, queue_wait_s=0.2, fallback=True, fallback_reason="timeout")
            with self.assertRaises(RuntimeError):
                with telemetry.span("ai_tutor.stt"):
                    raise RuntimeError("SECRET WORDS somebody said")
            telemetry.shutdown()
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            raw = path.read_text()
            lines = [json.loads(x) for x in raw.splitlines()]
        self.assertNotIn("SECRET WORDS", raw)
        spans = {x["name"]: x for x in lines if "name" in x}
        self.assertEqual(spans["ai_tutor.tts"]["parent_id"], spans["ai_tutor.turn"]["context"]["span_id"])
        attrs = spans["ai_tutor.tts"]["attributes"]
        self.assertEqual((attrs["ai_tutor.engine"], attrs["ai_tutor.fallback"], attrs["ai_tutor.audio_s"]),
                         ("supertonic", True, 1.5))
        self.assertIn("ai_tutor.duration_s", attrs)
        self.assertEqual(spans["ai_tutor.stt"]["attributes"]["ai_tutor.error"], "RuntimeError")
        for metric in ("ai_tutor.tts.duration", "ai_tutor.tts.queue_wait", "ai_tutor.tts.audio",
                       "ai_tutor.tts.fallbacks"):
            self.assertIn(f'"{metric}"', raw)


    @unittest.skipUnless(HAVE_OTEL, "opentelemetry-sdk not installed (requirements-optional.txt)")
    def test_no_span_is_lost_when_threads_race_to_set_it_up(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "t.jsonl"
            with mock.patch.object(config, "TELEMETRY", "jsonl"), mock.patch.object(config, "TELEMETRY_FILE", path):
                gate = threading.Barrier(8)

                def work():
                    gate.wait()
                    with telemetry.span("race"):
                        pass

                threads = [threading.Thread(target=work) for _ in range(8)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(10)
                telemetry.shutdown()
            self.assertEqual(path.read_text().count('"name": "race"'), 8)


class LoadTestMaths(unittest.TestCase):
    def load(self):
        spec = importlib.util.spec_from_file_location("lt", ROOT / "scripts" / "loadtest.py")
        lt = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(lt)
        return lt

    def test_arrivals_are_random_repeatable_and_about_as_often_as_asked(self):
        lt = self.load()
        schedule = lt.arrivals(20, 60, 600, seed=1)
        self.assertEqual(schedule, lt.arrivals(20, 60, 600, seed=1))
        self.assertNotEqual(schedule, lt.arrivals(20, 60, 600, seed=2))
        gaps = [b - a for times in schedule for a, b in zip(times, times[1:])]
        self.assertTrue(all(30 <= g <= 90 for g in gaps))
        self.assertAlmostEqual(sum(len(t) for t in schedule), 200, delta=20)

    def test_percentile_is_nearest_rank(self):
        lt = self.load()
        values = list(range(20, 0, -1))
        self.assertEqual((lt.percentile(values, 50), lt.percentile(values, 95), lt.percentile([3], 95)), (10, 19, 3))


if __name__ == "__main__":
    unittest.main()
