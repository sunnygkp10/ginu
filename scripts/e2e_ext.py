#!/usr/bin/env python3
"""e2e harness plumbing: talk to the RUNNING vori the two ways a person can.

Two doors, deliberately kept separate so a disagreement between them shows:

* ``verb`` — a JSON line over ``~/.vori/run/session.sock``, the door
  ``taskctl`` uses. ``VerbServer._dispatch`` stamps it ``origin=VOICE``, so
  this is literally the spoken path, IN-12 checks and all.
* ``act`` / ``query`` — a websocket frame to the state server on 8765, the
  door the browser uses.

Usage:
    e2e_ext.py verb  '<json request>'
    e2e_ext.py act   <name> '<json params>'
    e2e_ext.py query <name> '<json params>'
"""
from __future__ import annotations

import json
import os
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vori import ipc  # noqa: E402


SOCK = os.path.expanduser("~/.vori/run/session.sock")
WS = "ws://127.0.0.1:8765/ws"


def verb(req: dict) -> dict:
    s = ipc.connect(SOCK, timeout=30)
    try:
        s.sendall((json.dumps(req) + "\n").encode())
        return json.loads(s.makefile("r").readline() or "{}")
    finally:
        s.close()


class Client:
    """The browser's own door, spoken the way `scripts/test_state_server.py`
    speaks it — the project's `vori/state/ws.py` framing, no new dependency."""

    def __init__(self, port: int = 8765):
        import base64
        sys.path.insert(0, os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))))
        from vori.state import ws as ws_mod
        self.ws = ws_mod
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=20)
        key = base64.b64encode(os.urandom(16)).decode()
        from vori.storage import paths
        secret = paths.launch_key().read_text(encoding="utf-8")
        self.sock.sendall(
            (f"GET /ws HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: http://127.0.0.1:{port}\r\n"
             f"X-Vori-Key: {secret}\r\n"
             f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
             f"Sec-WebSocket-Key: {key}\r\n"
             f"Sec-WebSocket-Version: 13\r\n\r\n").encode())
        self.rfile = self.sock.makefile("rb")
        status = self.rfile.readline()
        assert b"101" in status, status
        while self.rfile.readline() not in (b"\r\n", b""):
            pass
        self._iter = ws_mod.FrameReader(self.rfile).messages()

    def send(self, obj: dict) -> None:
        self.sock.sendall(self.ws.encode_text(json.dumps(obj), mask=True))

    def recv(self, timeout: float = 20.0):
        self.sock.settimeout(timeout)
        try:
            _op, payload = next(self._iter)
            return json.loads(payload.decode())
        except (StopIteration, OSError, ValueError):
            return None

    def act(self, name: str, params: dict) -> dict:
        mid = f"e2e-{time.time()}"
        self.send({"type": "act", "act": name, "id": mid, **params})
        for _ in range(200):
            msg = self.recv()
            if msg is None:
                break
            if msg.get("type") == "ack" and msg.get("act") == name:
                return msg
        return {"ok": False, "why": "no ack"}

    def query(self, name: str, params: dict) -> dict:
        mid = f"e2e-{time.time()}"
        self.send({"type": "query", "name": name, "id": mid, "params": params})
        for _ in range(200):
            msg = self.recv()
            if msg is None:
                break
            if msg.get("type") == "result" and msg.get("id") == mid:
                return msg
        return {"ok": False, "why": "no result"}

    def hello(self, wait: float = 8.0) -> dict:
        """The `hello` handshake: every slice's snapshot, plus the act and
        query capability lists the server actually serves."""
        self.send({"type": "have", "versions": {}})
        end = time.time() + wait
        while time.time() < end:
            msg = self.recv(timeout=max(0.5, end - time.time()))
            if msg is None:
                break
            if msg.get("type") == "hello":
                return msg
        return {}

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def act(name: str, params: dict) -> dict:
    c = Client()
    try:
        return c.act(name, params)
    finally:
        c.close()


def query(name: str, params: dict) -> dict:
    c = Client()
    try:
        return c.query(name, params)
    finally:
        c.close()


def main() -> int:
    mode = sys.argv[1]
    if mode == "verb":
        out = verb(json.loads(sys.argv[2]))
    elif mode == "act":
        out = act(sys.argv[2], json.loads(sys.argv[3]) if len(sys.argv) > 3 else {})
    elif mode == "query":
        out = query(sys.argv[2], json.loads(sys.argv[3]) if len(sys.argv) > 3 else {})
    else:
        print(__doc__)
        return 2
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
