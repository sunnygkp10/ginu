"""Shell step 5 — binary transport, server side (side-navigation design.md
§3): `_Client.try_send_bytes`, the BINARY branch in `_serve_ws`,
`register_client_act`, and `"shell"` in the hello streams list.

The test client extends the same minimal RFC 6455 implementation
`test_state_server.py` uses, adding raw binary send/recv on top.

    python scripts/test_shell_transport.py
"""

from __future__ import annotations

import base64
import json
import os
import pathlib
import socket
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori.state import runtime, ws  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import (SHELL_INPUT, SHELL_OUTPUT,  # noqa: E402
                               SHELL_FRAME_VERSION, StateServer)

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def shell_frame(kind: int, shell_id: str, payload: bytes) -> bytes:
    id_bytes = shell_id.encode()
    return bytes([SHELL_FRAME_VERSION, kind, len(id_bytes)]) + id_bytes + payload


class TestClient:
    def __init__(self, port: int):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(
            (f"GET /ws HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: http://127.0.0.1:{port}\r\n"
             f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
             f"Sec-WebSocket-Key: {key}\r\n"
             f"Sec-WebSocket-Version: 13\r\n\r\n").encode())
        self.rfile = self.sock.makefile("rb")
        status = self.rfile.readline()
        assert b"101" in status, status
        while self.rfile.readline() not in (b"\r\n", b""):
            pass
        self.reader = ws.FrameReader(self.rfile)
        self._iter = self.reader.messages()

    def send(self, obj: dict) -> None:
        self.sock.sendall(ws.encode_text(json.dumps(obj), mask=True))

    def send_binary(self, payload: bytes) -> None:
        self.sock.sendall(ws.encode_frame(payload, ws.BINARY, mask=True))

    def recv(self, timeout: float = 5.0):
        """Returns (opcode, parsed) — parsed is a dict for TEXT, raw bytes
        for BINARY."""
        self.sock.settimeout(timeout)
        try:
            opcode, payload = next(self._iter)
        except (StopIteration, OSError):
            return None
        if opcode == ws.BINARY:
            return opcode, payload
        return opcode, json.loads(payload.decode())

    def recv_json(self, timeout: float = 5.0) -> dict | None:
        r = self.recv(timeout)
        return r[1] if r is not None else None

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def main() -> int:
    print("\n\033[1mshell binary transport, server side (design.md §3)\033[0m\n")
    runtime.reset()
    rt = runtime.get()
    relay = Relay(rt)

    with tempfile.TemporaryDirectory() as web:
        with open(os.path.join(web, "index.html"), "w") as f:
            f.write("<title>vori</title>")
        srv = StateServer(rt, relay, port=0, web_root=web)

        # hello advertises the shell stream
        c = TestClient(srv.port)
        c.send({"type": "have", "versions": {}})
        hello = c.recv_json()
        check(hello is not None and "shell" in hello.get("streams", []),
              '"shell" is in the hello streams list')

        # register_client_act: handler sees the _Client, not just params
        seen = {}

        def on_attach(client, params):
            seen["client"] = client
            seen["params"] = params
            return True, "", {"cols": params.get("cols")}

        srv.register_client_act("shell.attach", on_attach)
        c.send({"type": "act", "act": "shell.attach", "rid": "r1",
               "id": "sh1", "cols": 80, "rows": 24})
        ack = c.recv_json()
        while ack is not None and ack.get("type") != "ack":
            ack = c.recv_json()
        check(ack is not None and ack["ok"] and ack["data"]["cols"] == 80,
              "a client act dispatches through register_client_act")
        check("client" in seen and seen["params"]["id"] == "sh1",
              "the client-act handler receives the _Client and the params")

        # a plain register_act still works alongside client acts
        srv.register_act("echo", lambda p: (True, f"got {p.get('x')}"))
        c.send({"type": "act", "act": "echo", "x": 7})
        ack = c.recv_json()
        while ack is not None and ack.get("type") != "ack":
            ack = c.recv_json()
        check(ack is not None and ack["ok"] and ack["why"] == "got 7",
              "an ordinary act still dispatches through register_act")

        # inbound BINARY: register_binary_handler sees kind/id/payload
        binary_seen = {}

        def on_binary(client, kind, shell_id, body):
            binary_seen["kind"] = kind
            binary_seen["shell_id"] = shell_id
            binary_seen["body"] = body

        srv.register_binary_handler(on_binary)
        c.send_binary(shell_frame(SHELL_INPUT, "sh1", b"echo hi\n"))
        # binary handling has no reply; poll the dict briefly instead of a
        # fixed sleep — the writer/reader threads are already synchronous
        # with respect to this single-threaded client's next send below.
        c.send({"type": "act", "act": "echo", "x": 1})
        ack = c.recv_json()
        while ack is not None and ack.get("type") != "ack":
            ack = c.recv_json()
        check(binary_seen.get("shell_id") == "sh1"
              and binary_seen.get("kind") == SHELL_INPUT
              and binary_seen.get("body") == b"echo hi\n",
              "an inbound BINARY frame is parsed and routed by shell id")

        # outbound: try_send_bytes enqueues a real BINARY frame the client
        # decodes back to the same bytes. Reach the live _Client via the
        # client-act handler's own capture, above — try_send_bytes lives
        # on _Client, not on the server.
        client_obj = seen["client"]
        payload = shell_frame(SHELL_OUTPUT, "sh1", b"hello from pty")
        ok = client_obj.try_send_bytes(payload)
        check(ok, "try_send_bytes reports success on a healthy queue")
        got = c.recv(timeout=5.0)
        check(got is not None and got[0] == ws.BINARY and got[1] == payload,
              "the client receives the exact BINARY frame")

        c.close()
        srv.stop()

    relay.stop()
    CFG.STATE_STORE = False
    runtime.reset()
    n = 7
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
