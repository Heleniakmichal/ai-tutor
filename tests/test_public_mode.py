#!/usr/bin/env python3
"""Tests for public mode (AI_TUTOR_PUBLIC_MODE=cloudflare, docs/adr/0007): the server behind a Cloudflare Tunnel.

Real: HTTP server on an ephemeral 127.0.0.1 port. Faked: speech engines and the agent.

Run:  .venv/bin/python -m unittest tests/test_public_mode.py -v
"""
from __future__ import annotations

import http.client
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
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hermetic  # noqa: E402,F401  (neutral environment first, see tests/hermetic.py)

from ai_tutor import auth  # noqa: E402
from ai_tutor import server as vcs  # noqa: E402

TOKEN = "t" * 43
PASSWORD = "plum harbor violin seven"
HOST = "tutor.example.net"
ORIGIN = "https://" + HOST
RECORD = auth.hash_password(PASSWORD, n=2 ** 10)      # a cheap KDF: these tests are about who may try, not how long


def fake_agent(text, mode, ping=None):
    yield f"You said {text}."


class PublicCase(unittest.TestCase):
    def setUp(self):
        for name, value in (("PUBLIC_MODE", "cloudflare"), ("PUBLIC_HOST", HOST)):
            patcher = mock.patch.object(vcs, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.state = Path(tempfile.mkdtemp(prefix="ai-tutor-test-"))
        self.addCleanup(shutil.rmtree, self.state, True)
        (self.state / "voice-call-token").write_text(TOKEN + "\n")
        (self.state / auth.PASSWORD_FILE).write_text(RECORD.line() + "\n")
        os.chmod(self.state / auth.PASSWORD_FILE, 0o600)
        self.app = vcs.App(TOKEN, self.state, stt=lambda p: {"text": "hello there friend", "seconds": 1.0},
                           tts=lambda text: (b"RIFF", 0.1), agent=fake_agent, token_path=self.state / "voice-call-token")
        self.srv = vcs.make_server(self.app, 0)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def req(self, method, path, body=None, headers=None, ip="203.0.113.7", origin=ORIGIN):
        """A request as cloudflared forwards it."""
        h = {"Host": HOST}
        if ip:
            h["CF-Connecting-IP"] = ip
        if origin and method == "POST":
            h["Origin"] = origin
        h.update(headers or {})
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, r, data

    def login(self, payload, **kw):
        return self.req("POST", "/auth/exchange", body=json.dumps(payload), **kw)

    @staticmethod
    def cookies(resp) -> dict:
        return {v.split("=", 1)[0]: v for k, v in resp.getheaders() if k.lower() == "set-cookie"}

    @staticmethod
    def pair(cookie: str) -> str:
        return cookie.split(";")[0]


class UnauthenticatedSurfaceTests(PublicCase):
    def test_only_the_sign_in_page_and_the_exchange_are_open(self):
        for method, path in [("GET", "/"), ("GET", "/app.js"), ("GET", "/api/status"), ("GET", "/api/auth-info"),
                             ("GET", "/api/conversation"), ("POST", "/api/login"), ("POST", "/api/turn"),
                             ("POST", "/api/admin/restart"), ("PUT", "/x"), ("OPTIONS", "/api/turn")]:
            with self.subTest(method=method, path=path):
                body = b"{}" if method in ("POST", "PUT") else None
                self.assertEqual(self.req(method, path, body=body)[0], 401)
        st, _, data = self.req("GET", "/", headers={"Accept": "text/html"})
        self.assertEqual(st, 401)
        self.assertIn(b"/auth/exchange", data)

    def test_an_unknown_host_is_refused(self):
        self.assertEqual(self.req("GET", "/", headers={"Host": "evil.example"})[0], 421)

    def test_security_headers_and_one_request_per_connection(self):
        for headers in ({}, {"Authorization": f"Bearer {TOKEN}"}):
            _, r, _ = self.req("GET", "/api/status", headers=headers)
            self.assertEqual(r.getheader("Strict-Transport-Security"), "max-age=31536000")
            self.assertEqual(r.getheader("Cache-Control"), "no-store, no-transform")
            self.assertEqual(r.getheader("Cross-Origin-Resource-Policy"), "same-origin")
            self.assertIn("noindex", r.getheader("X-Robots-Tag"))
            self.assertEqual(r.getheader("Connection"), "close")

    def test_bytes_left_over_from_a_request_are_never_read_as_another_one(self):
        inner = f"GET /smuggled HTTP/1.1\r\nHost: {HOST}\r\n\r\n".encode()
        for method, extra in (("PUT", ""), ("GET", ""), ("POST", f"Authorization: Bearer {TOKEN}\r\n")):
            path = "/api/reset" if method == "POST" else "/x"
            length = 0 if method == "POST" else len(inner)
            with self.subTest(method=method), socket.create_connection(("127.0.0.1", self.port), timeout=10) as s:
                s.sendall(f"{method} {path} HTTP/1.1\r\nHost: {HOST}\r\n{extra}Content-Length: {length}\r\n\r\n".encode()
                          + inner)
                got = b""
                try:
                    while chunk := s.recv(65536):
                        got += chunk
                except ConnectionResetError:
                    pass
                self.assertEqual(got.count(b"HTTP/1.1 "), 1, got)


class OriginAndCookieTests(PublicCase):
    def test_a_post_needs_an_https_origin_of_this_host(self):
        for origin in (None, "null", "http://" + HOST, "https://evil.example", "https://sub." + HOST):
            with self.subTest(origin=origin):
                self.assertEqual(self.login({"token": TOKEN}, origin=origin)[0], 403)
        self.assertEqual(self.login({"token": TOKEN})[0], 200)
        _, r, _ = self.login({"token": TOKEN})
        cookie = self.pair(self.cookies(r)[vcs.PUBLIC_COOKIE_NAME])
        for origin, want in ((None, 403), ("https://evil.example", 403), (ORIGIN, 200)):
            with self.subTest(with_cookie=origin):
                self.assertEqual(self.req("POST", "/api/reset", body=b"", headers={"Cookie": cookie}, origin=origin)[0], want)

    def test_plain_http_is_sent_to_https_and_accepts_nothing(self):
        plain = {"X-Forwarded-Proto": "http"}
        for path in ("/", "/app.js", "//evil.example/x"):
            st, r, _ = self.req("GET", path, headers={**plain, "Accept": "text/html"})
            self.assertEqual((st, r.getheader("Location")), (308, ORIGIN + "/"))
        st, r, _ = self.login({"password": PASSWORD}, headers=plain)
        self.assertEqual((st, r.getheader("Set-Cookie")), (403, None))
        self.assertEqual(self.login({"token": TOKEN}, headers={"X-Forwarded-Proto": "https"})[0], 200)

    def test_a_script_with_the_token_needs_no_origin(self):
        st, _, _ = self.req("POST", "/api/reset", body=b"", headers={"Authorization": f"Bearer {TOKEN}"}, origin=None)
        self.assertEqual(st, 200)

    def test_cookies_are_host_prefixed_and_secure(self):
        for host, origin in ((HOST, ORIGIN), ("127.0.0.1", "http://127.0.0.1")):
            _, r, _ = self.login({"password": PASSWORD}, headers={"Host": host}, origin=origin)
            cookies = self.cookies(r)
            self.assertEqual(set(cookies), {vcs.PUBLIC_COOKIE_NAME, vcs.DEVICE_COOKIE_NAME})
            for c in cookies.values():
                for flag in ("Path=/", "HttpOnly", "Secure", "SameSite="):
                    self.assertIn(flag, c)
                self.assertNotIn("Domain", c)

    def test_a_cookie_of_the_private_setup_does_not_work(self):
        private = vcs.cookie_value_for(TOKEN)
        for name in (vcs.COOKIE_NAME, vcs.PUBLIC_COOKIE_NAME):
            self.assertEqual(self.req("GET", "/api/status", headers={"Cookie": f"{name}={private}"})[0], 401)

    def test_the_device_cookie_gives_no_access(self):
        device = f"{vcs.DEVICE_COOKIE_NAME}={self.app.device_cookie()}"
        self.assertEqual(self.req("GET", "/api/status", headers={"Cookie": device})[0], 401)


class ClientAddressTests(PublicCase):
    def hint(self, headers, peer="127.0.0.1"):
        handler = vcs.Handler.__new__(vcs.Handler)
        handler.headers, handler.client_address = headers, (peer, 1)
        return handler._client_hint()

    def test_the_address_comes_from_cloudflare_only(self):
        spoof = {"Tailscale-User-Login": "owner@example.com", "X-Forwarded-For": "198.51.100.1"}
        self.assertEqual(self.hint(spoof), "")
        self.assertEqual(self.hint({**spoof, "CF-Connecting-IP": "203.0.113.9"}), "203.0.113.9")
        self.assertEqual(self.hint({"CF-Connecting-IP": "not an address"}), "")

    def test_not_from_a_peer_that_is_not_this_machine(self):
        self.assertEqual(self.hint({"CF-Connecting-IP": "203.0.113.9"}, peer="10.0.0.5"), "")

    def test_ipv6_counts_by_64(self):
        a = self.hint({"CF-Connecting-IP": "2001:db8:1:2::1"})
        self.assertEqual(a, self.hint({"CF-Connecting-IP": "2001:db8:1:2:ffff:ffff:ffff:ffff"}))
        self.assertNotEqual(a, self.hint({"CF-Connecting-IP": "2001:db8:1:3::1"}))
        self.assertEqual(self.hint({"CF-Connecting-IP": "::ffff:203.0.113.9"}), "203.0.113.9")

    def test_private_mode_ignores_the_header(self):
        with mock.patch.object(vcs, "PUBLIC_MODE", ""):
            self.assertEqual(self.hint({"CF-Connecting-IP": "203.0.113.9"}), "")

    def test_a_tailscale_header_does_not_change_whose_transcript_it_is(self):
        auth_header = {"Authorization": f"Bearer {TOKEN}"}
        users = {json.loads(self.req("GET", "/api/conversation", headers={**auth_header, **extra})[2])["user"]
                 for extra in ({}, {"Tailscale-User-Login": "somebody@example.com"})}
        self.assertEqual(len(users), 1)


class LockoutTests(PublicCase):
    WRONG = {"password": "wrong wrong wrong"}

    def flood(self):
        """Strangers from many addresses, until the ceiling over all of them is closed."""
        for i in range(vcs.PUBLIC_PW_GLOBAL_FREE):
            self.assertEqual(self.login(self.WRONG, ip=f"198.51.100.{i}")[0], 401, i)
        self.assertEqual(self.login(self.WRONG, ip="198.51.100.200")[0], 429)

    def test_one_address_is_locked_without_locking_another(self):
        for _ in range(auth.BUCKET_FREE_FAILS):
            self.assertEqual(self.login(self.WRONG, ip="198.51.100.1")[0], 401)
        self.assertEqual(self.login({"password": PASSWORD}, ip="198.51.100.1")[0], 429)
        self.assertEqual(self.login({"password": PASSWORD}, ip="203.0.113.7")[0], 200)

    def test_a_browser_that_signed_in_before_is_not_locked_out_by_strangers(self):
        _, r, _ = self.login({"password": PASSWORD})
        device = self.pair(self.cookies(r)[vcs.DEVICE_COOKIE_NAME])
        self.flood()
        self.assertEqual(self.login({"password": PASSWORD})[0], 429)                      # an unknown browser waits
        st, r, _ = self.login({"password": PASSWORD}, headers={"Cookie": device})
        self.assertEqual(st, 200)
        self.assertEqual(self.pair(self.cookies(r)[vcs.DEVICE_COOKIE_NAME]), device)      # the same device stays

    def test_a_known_browser_still_has_its_own_limit(self):
        _, r, _ = self.login({"password": PASSWORD})
        device = self.pair(self.cookies(r)[vcs.DEVICE_COOKIE_NAME])
        for i in range(auth.BUCKET_FREE_FAILS):
            self.assertEqual(self.login(self.WRONG, headers={"Cookie": device}, ip=f"198.51.100.{i}")[0], 401)
        self.assertEqual(self.login({"password": PASSWORD}, headers={"Cookie": device})[0], 429)

    def test_a_made_up_or_outdated_device_cookie_is_not_known(self):
        value = self.app.device_cookie()
        self.assertTrue(self.app.known_device(f"{vcs.DEVICE_COOKIE_NAME}={value}"))
        self.assertFalse(self.app.known_device(f"{vcs.DEVICE_COOKIE_NAME}={'a' * 32}.{'b' * 64}"))
        self.app.epoch = "f" * 32                       # what a password change does
        self.assertFalse(self.app.known_device(f"{vcs.DEVICE_COOKIE_NAME}={value}"))

    def test_bad_tokens_from_strangers_lock_neither_the_page_nor_others(self):
        for i in range(vcs.AUTH_FAIL_GLOBAL_LIMIT + 5):
            self.req("GET", "/api/status", headers={"Authorization": "Bearer bad"}, ip=f"198.51.{i}.1")
        self.assertEqual(self.req("GET", "/api/status", headers={"Authorization": "Bearer bad"})[0], 401)
        for _ in range(vcs.AUTH_FAIL_LIMIT):
            self.req("GET", "/api/status", headers={"Authorization": "Bearer bad"})
        self.assertEqual(self.req("GET", "/api/status", headers={"Authorization": "Bearer bad"})[0], 429)
        self.assertEqual(self.req("GET", "/", headers={"Accept": "text/html"})[0], 401)    # the page is still shown
        self.assertEqual(self.req("GET", "/api/status", headers={"Authorization": f"Bearer {TOKEN}"})[0], 200)
        self.assertEqual(self.login({"token": TOKEN})[0], 200)


class RestartAndDeadlineTests(PublicCase):
    def test_no_restart_from_the_page(self):
        with mock.patch.dict(os.environ, {"INVOCATION_ID": "x"}):
            st, _, data = self.req("POST", "/api/admin/restart", body=b"", headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(st, 409)
        self.assertIn(b"switched off", data)
        self.assertFalse(self.app.restarting)
        _, _, page = self.req("GET", "/", headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertIn(b'id="restartBtn" class="link" hidden', page)

    def drip(self, first: bytes) -> float:
        """Send `first`, then one byte at a time, far inside the socket timeout. -> seconds until the server gave up."""
        t0 = time.monotonic()
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as s:
            s.sendall(first)
            s.settimeout(0.1)
            while time.monotonic() - t0 < 8:
                try:
                    s.sendall(b"a")
                    if not s.recv(65536):
                        break
                except TimeoutError:
                    continue
                except socket.timeout:      # (Python 3.9 and older)
                    continue
                except OSError:
                    break
        return time.monotonic() - t0

    def test_a_slow_request_is_cut_off(self):
        head = f"POST /auth/exchange HTTP/1.1\r\nHost: {HOST}\r\nOrigin: {ORIGIN}\r\nContent-Length: 500\r\n"
        with mock.patch.object(vcs, "HEAD_DEADLINE_S", 0.6), mock.patch.object(vcs, "ANON_BODY_DEADLINE_S", 0.6):
            self.assertLess(self.drip((head + "X-Slow: ").encode()), 4)          # headers that never end
            self.assertLess(self.drip((head + "\r\n{").encode()), 4)             # a body that never ends
        self.assertEqual(self.login({"token": TOKEN})[0], 200)


class HostileInputTests(PublicCase):
    def test_slow_sign_ins_cannot_take_all_the_connections(self):
        for _ in range(vcs.ANON_BODIES_PER_CLIENT):
            self.assertTrue(self.app.anon_body_start("203.0.113.7"))
        self.assertEqual(self.login({"token": TOKEN})[0], 429)
        self.assertEqual(self.login({"token": TOKEN}, ip="203.0.113.8")[0], 200)
        for i in range(vcs.ANON_BODIES_MAX - vcs.ANON_BODIES_PER_CLIENT):
            self.assertTrue(self.app.anon_body_start(f"198.51.100.{i}"))
        self.assertEqual(self.login({"token": TOKEN}, ip="203.0.113.8")[0], 429)
        self.assertEqual(self.req("GET", "/api/status", headers={"Authorization": f"Bearer {TOKEN}"})[0], 200)

    def test_a_finished_sign_in_gives_its_place_back(self):
        for _ in range(vcs.ANON_BODIES_PER_CLIENT + 2):
            self.assertEqual(self.login({"token": TOKEN})[0], 200)
        self.assertEqual(self.app._anon_bodies, {})

    def test_broken_values_get_a_plain_answer(self):
        for body in (b'{"token": "\\ud800"}', b'{"password": "\\ud800 and more text"}'):
            self.assertEqual(self.req("POST", "/auth/exchange", body=body)[0], 401)
        self.assertEqual(self.login({"token": TOKEN}, origin="https://[")[0], 403)
        self.assertEqual(self.req("GET", "//[")[0], 401)

    def test_an_empty_authorization_header_does_not_skip_the_origin_check(self):
        _, r, _ = self.login({"token": TOKEN})
        cookie = self.pair(self.cookies(r)[vcs.PUBLIC_COOKIE_NAME])
        st, _, _ = self.req("POST", "/api/reset", body=b"", headers={"Cookie": cookie, "Authorization": ""}, origin=None)
        self.assertEqual(st, 403)


class ConfigTests(unittest.TestCase):
    def problems(self, **env) -> str:
        clean = {k: v for k, v in os.environ.items() if not k.startswith("AI_TUTOR_")}
        clean.update(env, AI_TUTOR_ENV_FILE=os.devnull, PYTHONPATH=str(ROOT / "src"))
        return subprocess.run([sys.executable, "-m", "ai_tutor.config"], env=clean, capture_output=True, text=True).stderr

    def test_public_mode_refuses_to_start_half_configured(self):
        ok = {"AI_TUTOR_PUBLIC_MODE": "cloudflare", "AI_TUTOR_PUBLIC_HOST": HOST, "AI_TUTOR_AGENT": "api"}
        self.assertEqual(self.problems(**ok), "")
        self.assertIn("unknown", self.problems(AI_TUTOR_PUBLIC_MODE="cloudfare"))
        self.assertIn("AI_TUTOR_PUBLIC_HOST", self.problems(**{**ok, "AI_TUTOR_PUBLIC_HOST": ""}))
        self.assertIn("AI_TUTOR_AGENT=api", self.problems(**{**ok, "AI_TUTOR_AGENT": ""}))


if __name__ == "__main__":
    unittest.main()
