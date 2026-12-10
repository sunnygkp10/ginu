#!/usr/bin/env python3
"""The state server's per-launch key (vori/state/launch_key.py).

An Origin header proves nothing about a caller that is not a browser, so the
real engine (`engine_marker=True`, what `session.py` builds) wants a secret
on every private route as well. These tests speak raw sockets on a free port
in a scratch home.

Run:  python scripts/test_state_launch_key.py
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Before any import: the upload folder is resolved at import time.
_SCRATCH = tempfile.TemporaryDirectory()
os.environ["VORI_HOME"] = _SCRATCH.name

from vori.config import CFG  # noqa: E402
from vori.state import runtime, ws  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import StateServer  # noqa: E402
from vori.storage import paths  # noqa: E402

WS_KEY = "dGhlIHNhbXBsZSBub25jZQ=="


class Rig:
    def __init__(self, tmp: Path):
        web = tmp / "web"
        web.mkdir(exist_ok=True)
        (web / "index.html").write_text("<title>vori</title>")
        rt = runtime.Runtime()
        self.srv = StateServer(rt, Relay(rt), port=0, web_root=str(web),
                               engine_marker=True)
        self.port = self.srv.port
        self.origin = f"http://127.0.0.1:{self.port}"
        self.ran: list[dict] = []
        self.srv.register_act("probe", lambda p: (self.ran.append(p) or (True, "")))

    def raw(self, method: str, path: str, *headers: str, body: bytes = b"",
            origin: str | None = "own") -> tuple[int, bytes, socket.socket]:
        s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        lines = [f"{method} {path} HTTP/1.1", f"Host: 127.0.0.1:{self.port}", *headers]
        if origin is not None:
            lines.append(f"Origin: {self.origin if origin == 'own' else origin}")
        if body or method == "POST":
            lines.append(f"Content-Length: {len(body)}")
        s.sendall(("\r\n".join(lines) + "\r\n\r\n").encode() + body)
        self.f = s.makefile("rb")
        status = int(self.f.readline().split()[1])
        length = 0
        while (line := self.f.readline()) not in (b"\r\n", b""):
            k, _, v = line.partition(b":")
            if k.lower() == b"content-length":
                length = int(v)
        return status, self.f.read(length) if status != 101 else b"", s

    def status(self, *a, **kw) -> int:
        code, _, s = self.raw(*a, **kw)
        s.close()
        return code

    def upgrade(self, path: str, *headers: str, **kw):
        return self.raw("GET", path, "Upgrade: websocket", "Connection: Upgrade",
                        f"Sec-WebSocket-Key: {WS_KEY}", "Sec-WebSocket-Version: 13",
                        *headers, **kw)

    def post(self, verb: str, obj: dict, **kw) -> dict | None:
        code, body, s = self.raw("POST", f"/key/{verb}", body=json.dumps(obj).encode(), **kw)
        s.close()
        return json.loads(body) if code == 200 else None


def key() -> str:
    return (Path(os.environ["VORI_HOME"]) / "run" / "launch-key").read_text()


PRIVATE = [("GET", "/lease-check?path=/x"), ("GET", "/subagent-check"),
           ("GET", "/scratch-img/" + "0" * 32), ("GET", "/page/x/1"),
           ("POST", "/attach"), ("POST", "/local-audio"),
           ("POST", "/ide-detach?win=w"), ("POST", "/not-a-route")]


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / "run").mkdir()
        was = CFG.STATE_ALLOW_DEV_ORIGIN
        os.environ["VORI_HOME"] = str(self.home)
        CFG.STATE_STORE = True
        CFG.STATE_ALLOW_DEV_ORIGIN = False

        def restore():
            CFG.STATE_ALLOW_DEV_ORIGIN = was
            os.environ["VORI_HOME"] = _SCRATCH.name
        self.addCleanup(restore)
        self.rig = self.launch()

    def launch(self) -> Rig:
        r = Rig(self.home)
        self.addCleanup(r.srv.stop)
        return r

    def ws_status(self, path, *headers, **kw) -> int:
        status, _, s = self.rig.upgrade(path, *headers, **kw)
        s.close()
        return status


class Key(Case):
    def test_a_socket_without_the_key_is_refused(self):
        for path in ("/ws", "/audio"):
            for origin in ("own", "tauri://localhost", None):
                with self.subTest(path=path, origin=origin):
                    self.assertEqual(self.ws_status(path, origin=origin), 401)

    def test_a_private_route_without_the_key_is_refused(self):
        for method, path in PRIVATE:
            for sent in (None, "wrong"):
                with self.subTest(path=path, sent=sent):
                    headers = [f"X-Vori-Key: {sent}"] if sent else []
                    self.assertEqual(self.rig.status(
                        method, path, *headers,
                        body=b"x" if method == "POST" else b""), 401)

    def test_the_key_opens_every_private_route(self):
        for method, path in PRIVATE:
            with self.subTest(path=path):
                self.assertNotIn(self.rig.status(
                    method, path, f"X-Vori-Key: {key()}"), (401, 403))

    def test_a_socket_with_the_key_acts(self):
        for path, headers in (("/ws", [f"X-Vori-Key: {key()}"]), (f"/ws?key={key()}", [])):
            with self.subTest(path=path[:4]):
                self.rig.ran.clear()
                status, _, s = self.rig.upgrade(path, *headers)
                self.assertEqual(status, 101)
                s.sendall(ws.encode_text(json.dumps(
                    {"type": "act", "act": "probe", "rid": path}), mask=True))
                deadline = time.time() + 5
                while not self.rig.ran and time.time() < deadline:
                    time.sleep(0.02)
                s.close()
                self.assertTrue(self.rig.ran)

    def test_the_origin_check_still_applies_with_the_key(self):
        self.assertEqual(self.ws_status(f"/ws?key={key()}", origin="http://evil.example"), 403)

    def test_the_page_and_health_stay_open(self):
        self.assertEqual(self.rig.status("GET", "/", origin=None), 200)
        self.assertEqual(self.rig.status("GET", "/health", origin=None), 200)

    def test_the_key_file_is_the_owners_only_and_goes_with_the_engine(self):
        f = paths.launch_key()
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
        self.rig.srv.stop()
        self.assertFalse(f.exists())

    def test_every_launch_has_its_own_key(self):
        first = key()
        self.rig.srv.stop()
        self.rig = self.launch()
        self.assertNotEqual(key(), first)
        self.assertEqual(self.ws_status(f"/ws?key={first}"), 401)

    def test_an_engine_that_could_not_bind_leaves_the_running_ones_key(self):
        held, rt = key(), runtime.Runtime()
        with self.assertRaises(OSError):
            StateServer(rt, Relay(rt), port=self.rig.port,
                        web_root=str(self.home / "web"), engine_marker=True)
        self.assertEqual(key(), held)


class Denies:
    def check(self, path, lease):
        return False, "under review"


class Hooks(Case):
    """A lane's hooks carry a key good for their own two questions only."""

    def test_it_opens_nothing_else(self):
        from vori.state.launch_key import hook_env
        hk = hook_env(self.rig.srv)["VORI_LEASE_KEY"]
        self.assertNotEqual(hk, key())
        for path in ("/lease-check?path=/x", "/subagent-check"):
            self.assertEqual(self.rig.status("GET", path, f"X-Vori-Key: {hk}", origin=None), 200)
        self.assertEqual(self.ws_status("/ws", f"X-Vori-Key: {hk}"), 401)
        self.assertEqual(self.rig.status("POST", "/local-audio", f"X-Vori-Key: {hk}"), 401)

    def hook(self, name: str, tool_input: dict) -> str:
        from vori.state.launch_key import hook_env
        return subprocess.run(
            [sys.executable, str(ROOT / "vori" / "state" / name)], text=True,
            input=json.dumps({"tool_input": tool_input}), capture_output=True,
            env={**os.environ, **hook_env(self.rig.srv)}, check=True).stdout

    def test_both_hooks_still_deny(self):
        self.rig.srv.lease_table = Denies()
        self.assertIn("under review", self.hook("lease_hook.py", {"file_path": "/x"}))
        self.rig.srv.subagent_check = lambda *a: (False, "no sub-agents")
        self.assertIn("no sub-agents", self.hook("subagent_hook.py", {}))

    def test_a_codex_lane_still_asks(self):
        from vori.codex_bridge import CodexBridge
        from vori.state.launch_key import hook_env
        self.rig.srv.lease_table = Denies()
        fake = type("B", (), {"_env_extra": hook_env(self.rig.srv)})()
        self.assertIs(CodexBridge._lease_allows(fake, "/x"), False)

    def test_a_server_with_no_key_hands_out_only_its_port(self):
        from types import SimpleNamespace
        from vori.state.launch_key import hook_env
        self.assertEqual(hook_env(SimpleNamespace(port=4242)), {"VORI_LEASE_PORT": "4242"})


class Tab(Case):
    """A browser tab, which cannot read the key file."""

    def opened(self, path="/agents") -> tuple[dict | None, list[str]]:
        urls: list[str] = []
        lk = self.rig.srv.launch_key
        lk._opener, lk._last_open = urls.append, float("-inf")
        got = self.rig.post("open", {"path": path})
        deadline = time.time() + 3
        while got and not urls and time.time() < deadline:
            time.sleep(0.01)
        return got, urls

    def test_it_gets_the_key_through_the_persons_own_browser(self):
        got, urls = self.opened()
        self.assertEqual(got, {"ok": True}, "the answer itself carries no secret")
        base, _, code = urls[0].partition("#code=")
        self.assertEqual(base, f"{self.rig.origin}/agents")
        self.assertEqual(self.rig.post("claim", {"code": code})["key"], key())
        self.assertIsNone(self.rig.post("claim", {"code": code}), "a code works once")
        self.assertIsNone(self.rig.post("open", {"path": "/"}), "and opens are rationed")

    def test_the_opened_address_is_always_our_own_page(self):
        for path in ("//evil.example/", "http://evil.example/", "/a#b", "/a\nb", "/a\\b"):
            with self.subTest(path=path):
                _, urls = self.opened(path)
                self.assertTrue(urls[0].startswith(f"{self.rig.origin}/#code="), urls)

    def test_a_guess_claims_nothing(self):
        self.assertIsNone(self.rig.post("claim", {"code": "x", "key": "y"}))
        self.assertIsNone(self.rig.post("claim", {}))

    def test_only_our_own_page_may_ask(self):
        for verb in ("open", "claim", "nonce", "resume"):
            for origin in ("http://evil.example", None):
                with self.subTest(verb=verb, origin=origin):
                    self.assertIsNone(self.rig.post(verb, {"key": key()}, origin=origin))

    def test_one_that_outlives_a_restart_gets_the_next_key(self):
        held = self.rig.post("claim", {"key": key()})
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(paths.browser_passes().stat().st_mode), 0o600)
        self.rig.srv.stop()
        r = self.rig = self.launch()

        def resume(nonce, mac):
            return r.post("resume", {"id": held["id"], "nonce": nonce, "mac": mac})

        def proof(nonce):
            return hmac.new(held["secret"].encode(), nonce.encode(), hashlib.sha256).hexdigest()

        nonce = r.post("nonce", {})["nonce"]
        self.assertIsNone(resume(nonce, "0" * 64))
        nonce = r.post("nonce", {})["nonce"]
        self.assertEqual(resume(nonce, proof(nonce))["key"], key())
        self.assertIsNone(resume(nonce, proof(nonce)), "a nonce works once")
        self.assertIsNone(resume("mine", proof("mine")))


if __name__ == "__main__":
    unittest.main()
