#!/usr/bin/env python3
"""Acts over `/ws` need a browser-vouched connection — over a real socket.

A WebSocket client that sends NO Origin header (any local process: a worker
lane, a script) used to be admitted on `/ws` and could send any act, which
walked straight round the lane guards on ext verbs. Now a no-Origin
connection is read-only: it still upgrades and still gets state, but every
`act` (and shell keystroke) is refused with a failed ack and never reaches
a handler. A connection carrying an allowed Origin — the desktop webview,
the page on this port, the dev server under its flag — acts as before.

Run:  python scripts/test_state_act_origin.py
"""
from __future__ import annotations

import base64
import json
import os
import socket
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori.state import runtime, ws  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import StateServer  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


class Client:
    def __init__(self, port: int, origin: str | None):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        key = base64.b64encode(os.urandom(16)).decode()
        lines = [f"GET /ws HTTP/1.1", f"Host: 127.0.0.1:{port}",
                 "Upgrade: websocket", "Connection: Upgrade",
                 f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"]
        if origin is not None:
            lines.append(f"Origin: {origin}")
        self.sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        self.rfile = self.sock.makefile("rb")
        assert b"101" in self.rfile.readline()
        while self.rfile.readline() not in (b"\r\n", b""):
            pass
        self._iter = ws.FrameReader(self.rfile).messages()

    def send(self, obj: dict) -> None:
        self.sock.sendall(ws.encode_text(json.dumps(obj), mask=True))

    def ack(self, act: str, timeout: float = 5.0) -> dict | None:
        deadline = time.time() + timeout
        self.sock.settimeout(timeout)
        while time.time() < deadline:
            try:
                _op, payload = next(self._iter)
            except (StopIteration, OSError):
                return None
            msg = json.loads(payload.decode())
            if msg.get("type") == "ack" and msg.get("act") == act:
                return msg
        return None

    def close(self) -> None:
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.rfile.close()
        self.sock.close()


def main() -> int:
    print("\n\033[1macts over /ws need an Origin\033[0m\n")
    rt = runtime.Runtime()
    relay = Relay(rt)
    ran: list[dict] = []
    with tempfile.TemporaryDirectory() as web:
        with open(os.path.join(web, "index.html"), "w") as f:
            f.write("<title>vori</title>")
        srv = StateServer(rt, relay, port=0, web_root=web)
        srv.register_act("probe_mutation", lambda p: (ran.append(p) or (True, "")))
        port = srv.port
        was = CFG.STATE_ALLOW_DEV_ORIGIN
        CFG.STATE_ALLOW_DEV_ORIGIN = False
        try:
            c = Client(port, origin=None)
            c.send({"type": "act", "act": "probe_mutation", "rid": "a1"})
            a = c.ack("probe_mutation")
            check(not ran, "a no-Origin client's act never reaches its handler")
            check(a is not None and a.get("ok") is False,
                  "...and is answered with a failed ack, not silence")
            check(a is not None and "origin" in str(a.get("why", "")).lower(),
                  "...whose reason names the missing Origin")
            c.send({"type": "act", "act": "probe_mutation", "rid": "a1"})
            c.ack("probe_mutation")
            check(not ran, "...and a replay of the same rid still does not run it")
            c.send({"type": "have", "versions": {}})
            c.send({"type": "ping", "t": 1})
            got = None
            c.sock.settimeout(5)
            for _ in range(50):
                try:
                    _op, payload = next(c._iter)
                except (StopIteration, OSError):
                    break
                m = json.loads(payload.decode())
                if m.get("type") == "pong":
                    got = m
                    break
            check(got is not None, "read-only traffic (have, ping) still works with no Origin")
            c.close()

            for origin in (f"http://127.0.0.1:{port}", f"http://localhost:{port}",
                           "tauri://localhost", "http://tauri.localhost"):
                ran.clear()
                c = Client(port, origin=origin)
                c.send({"type": "act", "act": "probe_mutation", "rid": f"o-{origin}"})
                a = c.ack("probe_mutation")
                check(len(ran) == 1 and a is not None and a.get("ok") is True,
                      f"an act with Origin {origin} runs and is acked ok")
                c.close()

            CFG.STATE_ALLOW_DEV_ORIGIN = True
            ran.clear()
            c = Client(port, origin="http://localhost:5173")
            c.send({"type": "act", "act": "probe_mutation", "rid": "dev1"})
            a = c.ack("probe_mutation")
            check(len(ran) == 1 and a is not None and a.get("ok") is True,
                  "the 5173 dev origin acts under the dev flag")
            c.close()
            CFG.STATE_ALLOW_DEV_ORIGIN = False

            # Remote peers (the phone via the relay) enter through
            # handle_message with their own client object: not a socket,
            # no Origin to speak of, and they must keep acting.
            ran.clear()
            sent: list[dict] = []

            class Peer:
                def send_frame(self, f): sent.append(f)
                def try_send_bytes(self, b): return True
            srv.handle_message(Peer(), ws.TEXT,
                               json.dumps({"type": "act", "act": "probe_mutation",
                                           "rid": "peer1"}).encode(), None)
            check(len(ran) == 1, "a remote peer's act (relay path) still runs")
        finally:
            CFG.STATE_ALLOW_DEV_ORIGIN = was
    print()
    if FAILS:
        print(f"\033[31m{len(FAILS)} failed\033[0m")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(main())
