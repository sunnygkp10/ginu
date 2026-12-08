#!/usr/bin/env python3
"""sqc/1 — the query/command registry and its wire (memory spec §9).

Guards:
  - hello lists registered queries; commands appear in `acts`
  - a query dispatches: {"type":"query","id","name","params"} →
    {"type":"result","id","ok":true,"data"}
  - unknown name → not_found; bad params → invalid (field named);
    handler HandlerError code passes through; handler crash → internal;
    slow handler → unavailable after its timeout
  - a command in §9.2 shape ({"type":"act","id","name","params"}) acks
    with the id as rid and replays idempotently on the same id
  - results from pydantic models are dumped to plain data

Run:  .venv/bin/python scripts/test_state_queries.py
"""
from __future__ import annotations

import base64
import json
import os
import pathlib
import socket
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from pydantic import BaseModel  # noqa: E402

from vori.state import runtime, ws  # noqa: E402
from vori.state.registry import HandlerError, Registry  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import StateServer  # noqa: E402

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class TestClient:
    def __init__(self, port: int):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(
            (f"GET /ws HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: http://127.0.0.1:{port}\r\n"
             f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
             f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        self.rfile = self.sock.makefile("rb")
        assert b"101" in self.rfile.readline()
        while self.rfile.readline() not in (b"\r\n", b""):
            pass
        self._iter = ws.FrameReader(self.rfile).messages()

    def send(self, obj: dict) -> None:
        self.sock.sendall(ws.encode_text(json.dumps(obj), mask=True))

    def recv(self, want_type: str | None = None, timeout: float = 12.0) -> dict | None:
        deadline = time.time() + timeout
        self.sock.settimeout(timeout)
        while time.time() < deadline:
            try:
                _, payload = next(self._iter)
            except (StopIteration, OSError):
                return None
            msg = json.loads(payload.decode())
            if want_type is None or msg.get("type") == want_type:
                return msg
        return None


class ReadParams(BaseModel):
    path: str


class ReadResult(BaseModel):
    path: str
    content: str


def main() -> int:
    runtime.reset()
    rt = runtime.get()
    relay = Relay(rt)

    reg = Registry()

    @reg.query("vault.read", params=ReadParams)
    def vault_read(p: ReadParams):
        if p.path == "missing.md":
            raise HandlerError("not_found", f"{p.path} does not exist")
        return ReadResult(path=p.path, content=f"content of {p.path}")

    @reg.query("boom")
    def boom(p):
        raise RuntimeError("kaput")

    @reg.query("slow", timeout=0.3)
    def slow(p):
        time.sleep(2)
        return {}

    calls = {"n": 0}

    @reg.command("memory.forget")
    def forget(p):
        calls["n"] += 1
        return {"forgot": p.get("id")}

    with tempfile.TemporaryDirectory() as web:
        open(os.path.join(web, "index.html"), "w").write("<title>v</title>")
        srv = StateServer(rt, relay, port=0, web_root=web)
        srv.attach_registry(reg)
        try:
            c = TestClient(srv.port)
            c.send({"type": "have", "versions": {}})
            hello = c.recv("hello")

            print("hello capability lists")
            check("queries listed", set(hello.get("queries", [])) ==
                  {"vault.read", "boom", "slow"}, str(hello.get("queries")))
            check("commands ride acts", "memory.forget" in hello.get("acts", []))

            print("query dispatch")
            c.send({"type": "query", "id": "q_1", "name": "vault.read",
                    "params": {"path": "a.md"}})
            r = c.recv("result")
            check("ok result", r["id"] == "q_1" and r["ok"]
                  and r["data"] == {"path": "a.md", "content": "content of a.md"}, str(r))

            c.send({"type": "query", "id": "q_2", "name": "vault.read",
                    "params": {"path": "missing.md"}})
            r = c.recv("result")
            check("handler code passes", not r["ok"] and r["error"]["code"] == "not_found")

            c.send({"type": "query", "id": "q_3", "name": "vault.read", "params": {}})
            r = c.recv("result")
            check("invalid names field", not r["ok"] and r["error"]["code"] == "invalid"
                  and "path" in r["error"]["message"])

            c.send({"type": "query", "id": "q_4", "name": "nope", "params": {}})
            r = c.recv("result")
            check("unknown → not_found", not r["ok"] and r["error"]["code"] == "not_found")

            c.send({"type": "query", "id": "q_5", "name": "boom", "params": {}})
            r = c.recv("result")
            check("crash → internal", not r["ok"] and r["error"]["code"] == "internal"
                  and "kaput" in r["error"]["message"])

            c.send({"type": "query", "id": "q_6", "name": "slow", "params": {}})
            r = c.recv("result")
            check("timeout → unavailable", not r["ok"] and r["error"]["code"] == "unavailable")

            print("command via the act door")
            c.send({"type": "act", "id": "a_1", "name": "memory.forget",
                    "params": {"id": "mem_9"}})
            a = c.recv("ack")
            check("acks with rid", a["ok"] and a.get("rid") == "a_1"
                  and a.get("data") == {"forgot": "mem_9"}, str(a))
            c.send({"type": "act", "id": "a_1", "name": "memory.forget",
                    "params": {"id": "mem_9"}})
            a2 = c.recv("ack")
            check("idempotent by id", a2 == a and calls["n"] == 1,
                  f"calls={calls['n']}")
        finally:
            srv.stop()

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
