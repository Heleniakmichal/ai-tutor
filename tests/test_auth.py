#!/usr/bin/env python3
"""Tests for password sign-in (ai_tutor.auth + the login endpoint + the CLI commands).

Real: HTTP server on an ephemeral 127.0.0.1 port with a temp state dir, the real scrypt KDF, subprocesses for the CLI.
Faked: only the clock of the throttle (so lockouts need no sleeping) and the speech/agent engines (not used here).

Run:  .venv/bin/python -m unittest tests/test_auth.py -v
"""
from __future__ import annotations

import contextlib
import hmac
import http.client
import io
import json
import os
import select
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hermetic  # noqa: E402,F401  (neutral environment first, see tests/hermetic.py)

from ai_tutor import auth  # noqa: E402
from ai_tutor import server as vcs  # noqa: E402

PW = "plum harbor violin seven"          # throwaway test password
PW2 = "granite lantern otter nine"


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


# --------------------------------------------------------------------------- policy

class PolicyTests(unittest.TestCase):
    def bad(self, pw, token=None, fragment=""):
        with self.assertRaises(auth.PasswordError) as cm:
            auth.check_policy(pw, token)
        self.assertIn(fragment, str(cm.exception))
        self.assertNotIn(pw or "\0", str(cm.exception))      # the message never echoes the password back
        return str(cm.exception)

    def test_minimum_length_and_passphrase_hint(self):
        msg = self.bad("a1b2c3d4e5f", fragment="at least 12")
        self.assertIn("3-4 unrelated words", msg)
        self.assertIn("phone", msg)
        self.assertEqual(auth.check_policy("a1b2c3d4e5f6"), "a1b2c3d4e5f6")       # exactly 12 is fine

    def test_maximum_length(self):
        longest = ("ab1c4" * 52)[:256]
        self.assertEqual(len(auth.check_policy(longest)), 256)
        self.bad(longest + "xy", fragment="at most 256")
        self.bad("x" * 100000, fragment="at most 256")

    def test_obviously_weak_ones_are_refused(self):
        self.bad("a" * 20, fragment="repetitive")
        self.bad("abababababab", fragment="repetitive")
        self.bad("123456789012", fragment="sequence")
        self.bad("abcdefghijklmnop", fragment="sequence")
        self.bad("Password1234", fragment="common")
        self.bad("PASSWORD 20261212", fragment="common")
        self.bad("correct horse battery staple", fragment="common")
        self.bad("qwertyuiop12", fragment="common")

    def test_password_must_not_be_the_token(self):
        token = "Zq3-" * 11
        self.bad(token, token=token, fragment="token")
        self.bad(" " + token + " ", token=token, fragment="token")

    def test_control_characters_are_refused(self):
        self.bad("plum harbor\nviolin seven", fragment="control")
        self.bad("plum harbor\x00violin seven", fragment="control")

    def test_unicode_is_accepted_and_normalised_nfkc(self):
        self.assertEqual(auth.check_policy("zażółć gęślą jaźń"), "zażółć gęślą jaźń")
        self.assertEqual(auth.normalize("ＰＬＵＭ １２"), "PLUM 12")                       # full-width -> ASCII
        self.assertEqual(auth.normalize("é"), "é")                          # decomposed -> composed
        self.assertEqual(auth.normalize("  two words  "), "two words")            # phone auto-complete spaces

    def test_distinct_chars_are_counted_after_normalisation(self):
        self.bad("ａａａａａａａａａａａａ", fragment="repetitive")


# --------------------------------------------------------------------------- hash / verify / files

class HashTests(unittest.TestCase):
    def test_roundtrip_and_wrong_password(self):
        rec = auth.hash_password(PW)
        self.assertTrue(auth.verify(rec, PW))
        self.assertFalse(auth.verify(rec, PW + "x"))
        self.assertFalse(auth.verify(rec, ""))
        self.assertFalse(auth.verify(rec, "x" * 5000))

    def test_salted_and_line_format_has_no_plaintext(self):
        a, b = auth.hash_password(PW), auth.hash_password(PW)
        self.assertNotEqual(a.salt, b.salt)
        self.assertNotEqual(a.digest, b.digest)
        line = a.line()
        self.assertNotIn(PW, line)
        self.assertTrue(line.startswith("scrypt$v=1$n=32768,r=8,p=1$"))
        self.assertEqual(auth.parse_record(line), a)
        self.assertEqual(len(a.salt), 16)

    def test_nfkc_makes_equivalent_spellings_verify(self):
        rec = auth.hash_password(auth.check_policy("Zażółć gęślą jaźń"))
        decomposed = unicodedata.normalize("NFD", "Zażółć gęślą jaźń")
        self.assertNotEqual(decomposed, "Zażółć gęślą jaźń")
        self.assertTrue(auth.verify(rec, decomposed))                        # decomposed accents
        self.assertTrue(auth.verify(rec, "  Zażółć gęślą jaźń  "))
        self.assertTrue(auth.verify(auth.hash_password("full width 1234"), "ｆｕｌｌ　ｗｉｄｔｈ　１２３４"))

    def test_parse_rejects_hostile_or_garbage_files(self):
        good = auth.hash_password(PW)
        bad_lines = [
            "", "garbage", good.line().replace("scrypt", "bcrypt"), good.line().replace("v=1", "v=2"),
            f"scrypt$v=1$n={2 ** 30},r=8,p=1${auth._b64(good.salt)}${auth._b64(good.digest)}",     # memory bomb
            f"scrypt$v=1$n=32767,r=8,p=1${auth._b64(good.salt)}${auth._b64(good.digest)}",        # not a power of two
            f"scrypt$v=1$n=32768,r=999,p=1${auth._b64(good.salt)}${auth._b64(good.digest)}",
            f"scrypt$v=1$n=32768,r=8,p=1$AAAA${auth._b64(good.digest)}",                          # tiny salt
            f"scrypt$v=1$n=32768,r=8,p=1${auth._b64(good.salt)}$AAAA",                            # short hash
            f"scrypt$v=1$n=x,r=8,p=1${auth._b64(good.salt)}${auth._b64(good.digest)}",
        ]
        for line in bad_lines:
            with self.subTest(line=line[:50]):
                with self.assertRaises(ValueError):
                    auth.parse_record(line)

    def test_constant_time_compare_is_used_and_kdf_always_runs(self):
        rec = auth.hash_password(PW)
        with mock.patch.object(auth.hmac, "compare_digest", wraps=hmac.compare_digest) as spy:
            auth.verify(rec, PW)
            auth.verify(rec, "nope")
        self.assertEqual(spy.call_count, 2)
        with mock.patch.object(auth, "_scrypt", wraps=auth._scrypt) as kdf:
            for attempt in (PW, "x", "", "y" * 5000, "\u0000"):
                auth.verify(rec, attempt)
        self.assertEqual(kdf.call_count, 5)          # empty, tiny and oversized attempts cost the same full KDF

    def test_files_are_0600_atomic_and_hold_no_plaintext(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            auth.set_password(d, PW)
            for name in (auth.PASSWORD_FILE, auth.EPOCH_FILE):
                self.assertEqual(stat.S_IMODE((d / name).stat().st_mode), 0o600, name)
            self.assertNotIn(PW, (d / auth.PASSWORD_FILE).read_text())
            self.assertEqual(sorted(p.name for p in d.iterdir()), sorted([auth.PASSWORD_FILE, auth.EPOCH_FILE]))  # no temp files
            first = (d / auth.PASSWORD_FILE).read_text()
            epoch = (d / auth.EPOCH_FILE).read_text()
            auth.set_password(d, PW)                                    # same password again: new salt AND new epoch
            self.assertNotEqual(first, (d / auth.PASSWORD_FILE).read_text())
            self.assertNotEqual(epoch, (d / auth.EPOCH_FILE).read_text())

    def test_set_password_applies_the_policy_and_writes_nothing_on_refusal(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(auth.PasswordError):
                auth.set_password(Path(td), "short")
            self.assertEqual(list(Path(td).iterdir()), [])

    def test_clear_password(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            self.assertFalse(auth.clear_password(d))                    # nothing to clear, nothing written
            self.assertEqual(list(d.iterdir()), [])
            auth.set_password(d, PW)
            epoch = auth.read_epoch(d / auth.EPOCH_FILE)
            self.assertTrue(auth.clear_password(d))
            self.assertFalse((d / auth.PASSWORD_FILE).exists())
            self.assertNotEqual(auth.read_epoch(d / auth.EPOCH_FILE), epoch)       # clearing signs everybody out too

    def test_permission_warning(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "x"
            f.write_text("x")
            for mode, warn in ((0o600, False), (0o400, False), (0o640, True), (0o644, True), (0o606, True)):
                f.chmod(mode)
                self.assertEqual(auth.file_mode_warning(f) is not None, warn, oct(mode))


# --------------------------------------------------------------------------- throttle

class ThrottleTests(unittest.TestCase):
    def make(self, **kw):
        self.clock = Clock()
        return auth.AttemptThrottle(clock=self.clock, **kw)

    def test_exponential_backoff_ladder_and_cap(self):
        t = self.make()
        for i in range(auth.BUCKET_FREE_FAILS - 1):
            self.assertEqual(t.begin("a"), 0, i)                         # the first 4 attempts are free of lockout
        expected = [30, 60, 120, 240, 480, 900, 900, 900]
        for want in expected:
            self.assertEqual(t.begin("a"), 0)                            # admitted (and charged) ...
            wait = t.begin("a")                                          # ... and the next one is locked for `want` s
            self.assertAlmostEqual(wait, want, delta=0.01)
            self.clock.t += want                                         # wait it out
        self.assertEqual(auth.LOCK_CAP_S, 900)

    def test_locked_requests_are_not_charged(self):
        t = self.make()
        for _ in range(auth.BUCKET_FREE_FAILS):
            t.begin("a")
        n = t.failures("a")
        for _ in range(100):
            self.assertGreater(t.begin("a"), 0)
        self.assertEqual(t.failures("a"), n)

    def test_success_resets_the_bucket_and_the_global_counter(self):
        t = self.make()
        for _ in range(auth.BUCKET_FREE_FAILS - 1):
            t.begin("a")
        t.success("a")
        self.assertEqual(t.failures("a"), 0)
        for _ in range(auth.BUCKET_FREE_FAILS - 1):
            self.assertEqual(t.begin("a"), 0)

    def test_buckets_are_independent_until_the_global_ceiling(self):
        t = self.make()
        for _ in range(auth.BUCKET_FREE_FAILS):
            t.begin("noisy")
        self.assertGreater(t.begin("noisy"), 0)
        self.assertEqual(t.begin("other"), 0)

    def test_global_ceiling_holds_when_the_hint_is_rotated(self):
        t = self.make()
        for i in range(auth.GLOBAL_FREE_FAILS):
            self.assertEqual(t.begin(f"spoof{i}"), 0, i)
        wait = t.begin("brand-new-hint")
        self.assertAlmostEqual(wait, auth.LOCK_BASE_S, delta=0.01)
        self.clock.t += auth.LOCK_BASE_S
        self.assertEqual(t.begin("another-new-hint"), 0)
        self.assertAlmostEqual(t.begin("yet-another"), 2 * auth.LOCK_BASE_S, delta=0.01)      # doubled

    def test_forgets_after_a_quiet_hour(self):
        t = self.make()
        for _ in range(auth.BUCKET_FREE_FAILS):
            t.begin("a")
        self.clock.t += auth.FORGET_AFTER_S + 1
        self.assertEqual(t.begin("a"), 0)
        self.assertEqual(t.failures("a"), 1)

    def test_bucket_table_is_bounded(self):
        t = self.make()
        for i in range(auth.MAX_BUCKETS + 300):
            t.begin(f"h{i}")
        self.assertLessEqual(len(t._buckets), auth.MAX_BUCKETS + 1)


# --------------------------------------------------------------------------- the running server

class ServerBase(unittest.TestCase):
    PASSWORD: str | None = PW

    def setUp(self):
        self.state = Path(tempfile.mkdtemp(prefix="ai-tutor-auth-test-"))
        self.token_path = self.state / "voice-call-token"
        self.token = vcs.load_or_create_token(self.token_path)
        if self.PASSWORD:
            auth.set_password(self.state, self.PASSWORD, self.token)
        self.app = vcs.App(self.token, self.state, token_path=self.token_path)
        self.clock = Clock()
        self.app.pw_throttle = auth.AttemptThrottle(clock=self.clock)
        self.srv = vcs.make_server(self.app, 0)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        shutil.rmtree(self.state, ignore_errors=True)

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        c.request(method, path, body=body, headers=dict(headers or {}))
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, r, data

    def login(self, payload, hint=None, path="/auth/exchange", host=None):
        h = {}
        if hint:
            h["Tailscale-User-Login"] = hint
        if host:
            h["Host"] = host
        body = payload if isinstance(payload, (str, bytes)) else json.dumps(payload)
        return self.req("POST", path, body=body, headers=h)

    def status_with(self, resp):
        cookie = resp.getheader("Set-Cookie").split(";")[0]
        return self.req("GET", "/api/status", headers={"Cookie": cookie})[0]


class PasswordLoginTests(ServerBase):
    def test_password_signs_in_with_the_same_kind_of_cookie_as_the_token(self):
        st, r, data = self.login({"password": PW})
        self.assertEqual(st, 200, data)
        cookie = r.getheader("Set-Cookie")
        for flag in ("HttpOnly", "SameSite=Strict", f"Max-Age={vcs.COOKIE_MAX_AGE}", "Path=/"):
            self.assertIn(flag, cookie)
        self.assertNotIn("Secure", cookie)                                   # localhost host: as for the token
        self.assertNotIn(PW, cookie)
        self.assertEqual(self.status_with(r), 200)
        _, r_tok, _ = self.login({"token": self.token})
        self.assertEqual(r.getheader("Set-Cookie"), r_tok.getheader("Set-Cookie"))   # one session type, byte for byte

    def test_secure_flag_unchanged_for_a_public_host(self):
        _, r, _ = self.login({"password": PW}, host="machine.tailnet-name.ts.net")
        self.assertIn("Secure", r.getheader("Set-Cookie"))

    def test_api_login_is_an_alias(self):
        self.assertEqual(self.login({"password": PW}, path="/api/login")[0], 200)
        self.assertEqual(self.login({"token": self.token}, path="/api/login")[0], 200)
        self.assertEqual(self.login({"password": "wrong wrong wrong"}, path="/api/login")[0], 401)

    def test_token_still_works_and_both_credentials_are_accepted_together(self):
        self.assertEqual(self.login({"token": self.token})[0], 200)
        self.assertEqual(self.login({"token": self.token, "password": PW})[0], 200)
        self.assertEqual(self.login({"token": "wrong", "password": PW})[0], 200)          # either one is enough
        self.assertEqual(self.login({"token": self.token, "password": "wrong wrong wrong"})[0], 200)

    def test_wrong_or_missing_credentials_are_one_indistinguishable_401(self):
        bodies = set()
        for payload in ({"password": "wrong wrong wrong"}, {"token": "wrong"}, {"token": "wrong", "password": "wrong wrong"},
                        {}, {"password": ""}, {"password": 123}, {"password": ["x"]}, {"token": None},
                        "not json", "[1,2]", '"str"', b"\xff\xfe"):
            st, r, data = self.login(payload)
            self.assertEqual(st, 401, payload)
            self.assertIsNone(r.getheader("Set-Cookie"))
            bodies.add(data)
            self.clock.t += 10_000            # keep every case out of the lockout
            self.app._auth_fails.clear()
            self.app._auth_fails_by_hint.clear()
        self.assertEqual(bodies, {b'{"error": "unauthorized"}'})

    def test_oversized_password_is_just_wrong(self):
        with mock.patch.object(auth, "_scrypt", wraps=auth._scrypt) as kdf:
            self.assertEqual(self.login({"password": "x" * 1500})[0], 401)
        self.assertEqual(kdf.call_count, 1)

    def test_unicode_password_over_http(self):
        pw = "zażółć gęślą jaźń"
        auth.set_password(self.state, pw, self.token)
        self.assertEqual(self.login({"password": pw})[0], 200)
        decomposed = unicodedata.normalize("NFD", pw)
        self.assertEqual(self.login({"password": decomposed})[0], 200)
        self.assertEqual(self.login({"password": decomposed.upper()})[0], 401)     # still case-sensitive

    def test_auth_info_reveals_only_the_boolean(self):
        st, r, data = self.req("GET", "/api/auth-info")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(data), {"password_enabled": True})
        self.assertEqual(r.getheader("Cache-Control"), "no-store")
        self.assertIsNone(r.getheader("Set-Cookie"))
        for secret in (self.token, PW, "scrypt", "salt", "epoch"):
            self.assertNotIn(secret.encode(), data)
        self.assertEqual(self.req("POST", "/api/auth-info", body=b"{}")[0], 401)       # no other method, no other data
        self.assertEqual(self.req("GET", "/api/auth-info?x=1")[0], 200)

    def test_auth_info_without_password_and_unknown_host(self):
        auth.clear_password(self.state)
        self.assertEqual(json.loads(self.req("GET", "/api/auth-info")[2]), {"password_enabled": False})
        old = vcs.PUBLIC_HOST
        vcs.PUBLIC_HOST = "my-pc.tailnet-name.ts.net"
        try:
            self.assertEqual(self.req("GET", "/api/auth-info", headers={"Host": "evil.example"})[0], 421)
        finally:
            vcs.PUBLIC_HOST = old

    def test_login_page_flags_the_password_field_only_when_configured(self):
        st, r, data = self.req("GET", "/", headers={"Accept": "text/html"})
        self.assertEqual(st, 401)
        page = data.decode()
        self.assertIn('data-pw="1"', page)
        self.assertIn('autocomplete="current-password"', page)
        self.assertIn("Use access token / link instead", page)
        self.assertIn("/auth/exchange", page)
        self.assertNotIn(self.token, page)
        self.assertIn("nonce-", r.getheader("Content-Security-Policy"))
        auth.clear_password(self.state)
        self.assertIn('data-pw="0"', self.req("GET", "/", headers={"Accept": "text/html"})[2].decode())

    def test_password_is_never_logged_and_failures_are_logged_without_secrets(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.login({"password": "wrong wrong wrong"}, hint="secret-person@example.com")
            self.login({"password": PW}, hint="secret-person@example.com")
            self.login({"token": self.token})
        log = err.getvalue()
        self.assertIn("password sign-in failed", log)
        self.assertIn("sign-in ok via password", log)
        for secret in (PW, "wrong wrong wrong", "secret-person", self.token):
            self.assertNotIn(secret, log)


class NoPasswordTests(ServerBase):
    PASSWORD = None

    def test_token_only_exactly_as_before(self):
        self.assertFalse(self.app.password_enabled)
        self.assertEqual(json.loads(self.req("GET", "/api/auth-info")[2]), {"password_enabled": False})
        st, r, _ = self.login({"token": self.token})
        self.assertEqual(st, 200)
        self.assertEqual(self.status_with(r), 200)
        self.assertEqual(r.getheader("Set-Cookie").split(";")[0].split("=")[1], vcs.cookie_value_for(self.token))
        self.assertIn('data-pw="0"', self.req("GET", "/", headers={"Accept": "text/html"})[2].decode())

    def test_a_password_is_just_a_wrong_token_when_none_is_set(self):
        st, _, data = self.login({"password": PW})
        self.assertEqual((st, data), (401, b'{"error": "unauthorized"}'))
        with mock.patch.object(auth, "_scrypt") as kdf:                      # no KDF work for nothing
            self.login({"password": PW})
        kdf.assert_not_called()
        for _ in range(vcs.AUTH_FAIL_LIMIT):                                  # it is throttled like a wrong token
            self.login({"password": PW})
        self.assertEqual(self.login({"password": PW})[0], 429)
        self.assertEqual(self.login({"token": self.token})[0], 200)


class LockoutTests(ServerBase):
    WRONG = "wrong wrong wrong"

    def fail(self, n=1, hint="a@example.com"):
        return [self.login({"password": self.WRONG}, hint=hint)[0] for _ in range(n)]

    def test_five_failures_then_429_with_retry_after_and_doubling(self):
        self.assertEqual(self.fail(auth.BUCKET_FREE_FAILS), [401] * auth.BUCKET_FREE_FAILS)
        st, r, data = self.login({"password": self.WRONG}, hint="a@example.com")
        self.assertEqual(st, 429)
        self.assertEqual(r.getheader("Retry-After"), "30")
        self.assertEqual(json.loads(data), {"error": "too many failed attempts"})
        self.clock.t += 31
        self.assertEqual(self.fail(1), [401])                                 # one more try, charged ...
        st, r, _ = self.login({"password": self.WRONG}, hint="a@example.com")
        self.assertEqual((st, r.getheader("Retry-After")), (429, "60"))      # ... and the lock doubled

    def test_the_correct_password_is_refused_while_locked_and_no_kdf_runs(self):
        self.fail(auth.BUCKET_FREE_FAILS)
        with mock.patch.object(auth, "_scrypt") as kdf:
            st, r, _ = self.login({"password": PW}, hint="a@example.com")
        self.assertEqual(st, 429)
        self.assertIsNone(r.getheader("Set-Cookie"))
        kdf.assert_not_called()
        self.clock.t += 31
        self.assertEqual(self.login({"password": PW}, hint="a@example.com")[0], 200)     # after the wait it works again

    def test_a_locked_answer_is_identical_for_right_and_wrong_passwords(self):
        self.fail(auth.BUCKET_FREE_FAILS)
        a = self.login({"password": PW}, hint="a@example.com")
        b = self.login({"password": self.WRONG}, hint="a@example.com")
        self.assertEqual((a[0], a[2]), (b[0], b[2]))
        self.assertEqual(a[1].getheader("Retry-After"), b[1].getheader("Retry-After"))

    def test_token_still_signs_in_during_the_lockout_but_does_not_unlock_passwords(self):
        self.fail(auth.BUCKET_FREE_FAILS)
        st, r, _ = self.login({"token": self.token}, hint="a@example.com")
        self.assertEqual(st, 200)
        self.assertEqual(self.status_with(r), 200)
        self.assertEqual(self.login({"password": PW}, hint="a@example.com")[0], 429)       # still locked for passwords
        self.assertEqual(self.login({"token": "wrong", "password": PW}, hint="a@example.com")[0], 429)
        self.assertEqual(self.login({"token": "wrong", "password": PW})[0], 200)            # another bucket is unaffected

    def test_one_noisy_client_does_not_lock_another(self):
        self.fail(auth.BUCKET_FREE_FAILS, hint="noisy@example.com")
        self.assertEqual(self.fail(1, hint="noisy@example.com"), [429])
        self.assertEqual(self.login({"password": PW}, hint="owner@example.com")[0], 200)

    def test_global_ceiling_when_the_hint_is_rotated(self):
        for i in range(auth.GLOBAL_FREE_FAILS):
            self.assertEqual(self.fail(1, hint=f"spoof{i}@example.com"), [401], i)
        st, r, _ = self.login({"password": PW}, hint="fresh@example.com")
        self.assertEqual((st, r.getheader("Retry-After")), (429, str(auth.LOCK_BASE_S)))
        self.assertEqual(self.login({"token": self.token}, hint="fresh@example.com")[0], 200)

    def test_success_clears_the_failure_count(self):
        self.fail(auth.BUCKET_FREE_FAILS - 1)
        self.assertEqual(self.login({"password": PW}, hint="a@example.com")[0], 200)
        self.assertEqual(self.fail(auth.BUCKET_FREE_FAILS - 1), [401] * (auth.BUCKET_FREE_FAILS - 1))

    def test_parallel_guesses_cannot_overshoot_the_budget(self):
        results = []
        lock = threading.Lock()

        def go():
            st = self.login({"password": self.WRONG}, hint="p@example.com")[0]
            with lock:
                results.append(st)

        threads = [threading.Thread(target=go) for _ in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertLessEqual(results.count(401), auth.BUCKET_FREE_FAILS)       # charged up front: never more than the budget
        self.assertEqual(len(results), 12)

    def test_token_throttle_is_separate_from_the_password_throttle(self):
        for _ in range(vcs.AUTH_FAIL_LIMIT):
            self.assertEqual(self.login({"token": "wrong"}, hint="a@example.com")[0], 401)
        self.assertEqual(self.login({"token": "wrong"}, hint="a@example.com")[0], 429)
        self.assertEqual(self.login({"password": PW}, hint="a@example.com")[0], 200)      # the password budget is untouched


class KdfCapTests(ServerBase):
    def test_busy_kdf_slots_give_429_without_charging(self):
        for _ in range(auth.MAX_CONCURRENT_KDF):
            self.assertTrue(self.app.kdf_slots.acquire(blocking=False))
        try:
            st, r, data = self.login({"password": PW}, hint="a@example.com")
            self.assertEqual((st, r.getheader("Retry-After")), (429, "1"))
            self.assertEqual(json.loads(data), {"error": "busy"})
            self.assertEqual(self.app.pw_throttle.failures("a@example.com"), 0)           # not charged
            self.assertEqual(self.login({"token": self.token})[0], 200)                    # the token needs no KDF slot
        finally:
            for _ in range(auth.MAX_CONCURRENT_KDF):
                self.app.kdf_slots.release()
        self.assertEqual(self.login({"password": PW}, hint="a@example.com")[0], 200)

    def test_real_concurrency_is_capped(self):
        started, release = threading.Semaphore(0), threading.Event()
        peak = [0]
        running = [0]
        lock = threading.Lock()
        real = auth.verify

        def slow(record, candidate):
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            started.release()
            release.wait(10)
            with lock:
                running[0] -= 1
            return real(record, candidate)

        results = []

        def go():
            results.append(self.login({"password": PW}, hint=None)[0])

        with mock.patch.object(auth, "verify", slow):
            threads = [threading.Thread(target=go) for _ in range(5)]
            for t in threads:
                t.start()
            for _ in range(auth.MAX_CONCURRENT_KDF):
                self.assertTrue(started.acquire(timeout=10))
            deadline = time.time() + 10
            while results.count(429) < 5 - auth.MAX_CONCURRENT_KDF and time.time() < deadline:
                time.sleep(0.01)
            release.set()
            for t in threads:
                t.join()
        self.assertEqual(peak[0], auth.MAX_CONCURRENT_KDF)
        self.assertEqual(sorted(results), [200] * auth.MAX_CONCURRENT_KDF + [429] * (5 - auth.MAX_CONCURRENT_KDF))

    def test_slots_are_released_after_errors(self):
        with mock.patch.object(auth, "verify", side_effect=RuntimeError("boom")):
            try:
                self.login({"password": PW})
            except Exception:  # noqa: BLE001 - the connection may just be dropped by the failing handler
                pass
        for _ in range(auth.MAX_CONCURRENT_KDF):
            self.assertTrue(self.app.kdf_slots.acquire(blocking=False))
        for _ in range(auth.MAX_CONCURRENT_KDF):
            self.app.kdf_slots.release()


class RotationAndInvalidationTests(ServerBase):
    def cookie(self, payload):
        st, r, _ = self.login(payload)
        self.assertEqual(st, 200)
        return r.getheader("Set-Cookie").split(";")[0]

    def status(self, cookie):
        return self.req("GET", "/api/status", headers={"Cookie": cookie})[0]

    def test_changing_the_password_is_picked_up_without_restart_and_signs_everybody_out(self):
        c_pw, c_tok = self.cookie({"password": PW}), self.cookie({"token": self.token})
        self.assertEqual((self.status(c_pw), self.status(c_tok)), (200, 200))
        time.sleep(0.01)
        auth.set_password(self.state, PW2, self.token)
        self.assertEqual((self.status(c_pw), self.status(c_tok)), (401, 401))               # every old cookie is dead
        self.assertEqual(self.login({"password": PW})[0], 401)                                 # old password too
        new = self.cookie({"password": PW2})
        self.assertEqual(self.status(new), 200)
        self.assertEqual(self.status(self.cookie({"token": self.token})), 200)               # the token still works

    def test_setting_the_first_password_and_clearing_it_sign_everybody_out(self):
        auth.clear_password(self.state)
        old = self.cookie({"token": self.token})
        self.assertEqual(self.status(old), 200)
        auth.set_password(self.state, PW, self.token)
        self.assertEqual(self.status(old), 401)
        self.assertEqual(json.loads(self.req("GET", "/api/auth-info")[2]), {"password_enabled": True})
        c = self.cookie({"password": PW})
        auth.clear_password(self.state)
        self.assertEqual(self.status(c), 401)
        self.assertEqual(json.loads(self.req("GET", "/api/auth-info")[2]), {"password_enabled": False})
        self.assertEqual(self.login({"password": PW})[0], 401)
        self.assertEqual(self.status(self.cookie({"token": self.token})), 200)

    def test_rotating_the_token_signs_out_but_leaves_the_password_alone(self):
        c = self.cookie({"password": PW})
        time.sleep(0.01)
        new = vcs.load_or_create_token(self.token_path, rotate=True)
        self.assertEqual(self.status(c), 401)
        self.assertEqual(self.login({"token": self.token})[0], 401)
        self.assertEqual(self.login({"token": new})[0], 200)
        c2 = self.cookie({"password": PW})                                                     # the password survived
        self.assertEqual(self.status(c2), 200)
        self.assertNotEqual(c, c2)

    def test_a_corrupt_password_file_switches_password_login_off_but_not_the_token(self):
        (self.state / auth.PASSWORD_FILE).write_text("scrypt$v=1$n=99999999999,r=8,p=1$AAAA$AAAA\n")
        self.assertEqual(self.login({"password": PW})[0], 401)
        self.assertEqual(json.loads(self.req("GET", "/api/auth-info")[2]), {"password_enabled": False})
        self.assertEqual(self.login({"token": self.token})[0], 200)
        self.assertIsNotNone(self.app.pw_problem)
        auth.set_password(self.state, PW, self.token)                                          # repaired by setting again
        self.assertEqual(self.login({"password": PW})[0], 200)

    def test_loose_permissions_are_tightened_by_the_running_server(self):
        os.chmod(self.state / auth.PASSWORD_FILE, 0o644)
        self.req("GET", "/api/auth-info")                           # same inode/mtime: no reload yet
        (self.state / auth.PASSWORD_FILE).write_text((self.state / auth.PASSWORD_FILE).read_text() + "\n")
        os.chmod(self.state / auth.PASSWORD_FILE, 0o644)
        self.assertEqual(self.login({"password": PW})[0], 200)
        self.assertEqual(stat.S_IMODE((self.state / auth.PASSWORD_FILE).stat().st_mode), 0o600)

    def test_cookie_derivation(self):
        t = "t" * 43
        self.assertNotEqual(vcs.cookie_value_for(t), vcs.cookie_value_for(t, "e" * 32))
        self.assertNotEqual(vcs.cookie_value_for(t, "a" * 32), vcs.cookie_value_for(t, "b" * 32))
        self.assertEqual(vcs.cookie_value_for(t, ""), vcs.cookie_value_for(t))                # no epoch = what v1 issued

    def test_no_password_support_without_a_token_path(self):
        with tempfile.TemporaryDirectory() as td:
            auth.set_password(Path(td), PW)
            app = vcs.App("t" * 43, Path(td))                        # unit-test style App: files in td are ignored
            self.assertFalse(app.password_enabled)


# --------------------------------------------------------------------------- CLI

def run_cli(state: Path, *args, stdin: str | None = None, extra_env=None):
    env = {**os.environ, "AI_TUTOR_STATE_DIR": str(state), "AI_TUTOR_ENV_FILE": os.devnull,
           "PYTHONPATH": str(ROOT / "src"), **(extra_env or {})}
    return subprocess.run([sys.executable, "-m", "ai_tutor", *args], input=stdin, capture_output=True, text=True,
                          env=env, timeout=120, cwd=str(ROOT))


class CliTests(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp(prefix="ai-tutor-cli-test-"))

    def tearDown(self):
        shutil.rmtree(self.state, ignore_errors=True)

    def test_password_stdin_sets_a_hashed_0600_password_and_never_prints_it(self):
        p = run_cli(self.state, "--set-password", "--password-stdin", stdin=PW + "\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn(PW, p.stdout + p.stderr)
        f = self.state / auth.PASSWORD_FILE
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((self.state / auth.EPOCH_FILE).stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((self.state / "voice-call-token").stat().st_mode), 0o600)
        text = f.read_text()
        self.assertTrue(text.startswith("scrypt$v=1$n=32768,r=8,p=1$"))
        self.assertNotIn(PW, text)
        self.assertTrue(auth.verify(auth.read_record(f), PW))
        self.assertIn("signed out", p.stdout)

    def test_refuses_without_a_terminal_unless_password_stdin(self):
        p = run_cli(self.state, "--set-password", stdin=PW + "\n")
        self.assertEqual(p.returncode, 2)
        self.assertIn("not a terminal", p.stderr)
        self.assertIn("--password-stdin", p.stderr)
        self.assertFalse((self.state / auth.PASSWORD_FILE).exists())
        self.assertNotIn(PW, p.stdout + p.stderr)

    def test_policy_applies_to_the_cli_and_nothing_is_written(self):
        for bad in ("short", "", "a" * 30, "Password1234"):
            p = run_cli(self.state, "--set-password", "--password-stdin", stdin=bad + "\n")
            self.assertEqual(p.returncode, 2, bad)
            self.assertIn("error:", p.stderr)
            self.assertFalse((self.state / auth.PASSWORD_FILE).exists())
        self.assertIn("3-4 unrelated words", run_cli(self.state, "--set-password", "--password-stdin", stdin="short\n").stderr)

    def test_the_token_is_refused_as_a_password(self):
        tok = (run_cli(self.state, "--show-link").stdout.strip().split("#t=")[1])
        p = run_cli(self.state, "--set-password", "--password-stdin", stdin=tok + "\n")
        self.assertEqual(p.returncode, 2)
        self.assertNotIn(tok, p.stderr)

    def test_flag_combinations(self):
        self.assertEqual(run_cli(self.state, "--password-stdin").returncode, 2)
        self.assertEqual(run_cli(self.state, "--set-password", "--clear-password").returncode, 2)

    def test_changing_the_password_changes_hash_and_epoch_and_clear_removes_it(self):
        run_cli(self.state, "--set-password", "--password-stdin", stdin=PW + "\n")
        h1, e1 = (self.state / auth.PASSWORD_FILE).read_text(), (self.state / auth.EPOCH_FILE).read_text()
        self.assertEqual(run_cli(self.state, "--set-password", "--password-stdin", stdin=PW2 + "\n").returncode, 0)
        h2, e2 = (self.state / auth.PASSWORD_FILE).read_text(), (self.state / auth.EPOCH_FILE).read_text()
        self.assertNotEqual((h1, e1), (h2, e2))
        self.assertNotEqual(e1, e2)
        p = run_cli(self.state, "--clear-password")
        self.assertEqual(p.returncode, 0)
        self.assertFalse((self.state / auth.PASSWORD_FILE).exists())
        self.assertIn("token link", p.stdout)
        p = run_cli(self.state, "--clear-password")
        self.assertEqual(p.returncode, 0)
        self.assertIn("No password was set", p.stdout)

    def test_rotate_token_does_not_touch_the_password(self):
        run_cli(self.state, "--set-password", "--password-stdin", stdin=PW + "\n")
        before = (self.state / auth.PASSWORD_FILE).read_text(), (self.state / auth.EPOCH_FILE).read_text()
        tok1 = (self.state / "voice-call-token").read_text()
        p = run_cli(self.state, "--rotate-token")
        self.assertEqual(p.returncode, 0)
        self.assertNotEqual(tok1, (self.state / "voice-call-token").read_text())
        self.assertEqual(before, ((self.state / auth.PASSWORD_FILE).read_text(), (self.state / auth.EPOCH_FILE).read_text()))

    def test_show_link_mentions_the_password_on_stderr_only(self):
        p = run_cli(self.state, "--show-link")
        self.assertNotIn("password", p.stderr)
        run_cli(self.state, "--set-password", "--password-stdin", stdin=PW + "\n")
        p = run_cli(self.state, "--show-link")
        self.assertRegex(p.stdout.strip(), r"^http://127\.0\.0\.1:\d+/#t=\S{43}$")        # stdout is still just the link
        self.assertIn("sign in with your password", p.stderr)
        self.assertNotIn(PW, p.stdout + p.stderr)

    def test_interactive_prompt_on_a_real_terminal(self):
        try:
            import pty
        except ImportError:                                           # pragma: no cover
            self.skipTest("no pty module")
        env = {**os.environ, "AI_TUTOR_STATE_DIR": str(self.state), "AI_TUTOR_ENV_FILE": os.devnull,
               "PYTHONPATH": str(ROOT / "src")}
        pid, fd = pty.fork()
        if pid == 0:                                                  # child: the CLI with the pty as controlling terminal
            os.chdir(ROOT)
            os.execve(sys.executable, [sys.executable, "-m", "ai_tutor", "--set-password"], env)
        out = b""

        def read_until(marker: bytes, timeout=60.0):
            nonlocal out
            end = time.time() + timeout
            while marker not in out and time.time() < end:
                if select.select([fd], [], [], 0.2)[0]:
                    try:
                        chunk = os.read(fd, 4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    out += chunk
            return marker in out

        try:
            self.assertTrue(read_until(b"New password:"), out)
            os.write(fd, b"short\r")                                  # refused: asked again
            out = b""
            self.assertTrue(read_until(b"New password:"), out)
            os.write(fd, (PW + "\r").encode())
            out = b""
            self.assertTrue(read_until(b"Repeat it:"), out)
            os.write(fd, (PW + "\r").encode())
            out = b""
            read_until(b"Password set")
            self.assertNotIn(PW.encode(), out)                         # no echo
        finally:
            # wait for the child BEFORE closing the master: closing it hangs up the controlling terminal (SIGHUP)
            status, deadline = None, time.time() + 60.0
            while status is None:
                done, st = os.waitpid(pid, os.WNOHANG)
                if done:
                    status = st
                elif time.time() > deadline:
                    os.kill(pid, 9)
                    _, status = os.waitpid(pid, 0)
                    self.fail(f"the interactive prompt did not finish; output so far: {out!r}")
                else:
                    time.sleep(0.05)
            try:
                os.close(fd)
            except OSError:
                pass
        self.assertEqual(os.waitstatus_to_exitcode(status), 0)
        self.assertTrue(auth.verify(auth.read_record(self.state / auth.PASSWORD_FILE), PW))


class CheckRowTests(unittest.TestCase):
    def test_rows_for_every_state(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            ok, lines = vcs.auth_rows(d)
            self.assertTrue(ok)
            self.assertTrue(any("token: not created yet" in x for x in lines), lines)
            self.assertTrue(any("password sign-in: not set" in x for x in lines), lines)
            vcs.load_or_create_token(d / "voice-call-token")
            auth.set_password(d, PW)
            ok, lines = vcs.auth_rows(d)
            self.assertTrue(ok)
            self.assertTrue(any(x.startswith("ok   access token: present") for x in lines), lines)
            row = [x for x in lines if "password sign-in: configured" in x]
            self.assertEqual(len(row), 1)
            self.assertIn("scrypt N=32768 r=8 p=1 (32 MiB), 16-byte salt", row[0])
            self.assertFalse(any(x.startswith("warn") for x in lines), lines)
            os.chmod(d / auth.PASSWORD_FILE, 0o644)
            ok, lines = vcs.auth_rows(d)
            self.assertTrue(any(x.startswith("warn") and "0644" in x and "0600" in x for x in lines), lines)
            (d / auth.PASSWORD_FILE).write_text("junk\n")
            ok, lines = vcs.auth_rows(d)
            self.assertFalse(ok)
            self.assertTrue(any(x.startswith("FAIL") and "--set-password" in x for x in lines), lines)
            self.assertNotIn(PW, "\n".join(lines))


if __name__ == "__main__":
    unittest.main()
