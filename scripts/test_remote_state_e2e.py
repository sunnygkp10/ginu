#!/usr/bin/env python3
"""remote-web-ui task 6: the state protocol rides the peer connection.

The whole Mac-side stack in one process, the way test_remote_rtc.py does
it — FakeServer for EC2, a FakePhone for the browser, the real
RemoteController and MacPeer between them — but with REMOTE_STATE_CLIENT on
and a real StateServer wired in, and a phone that speaks vori-web's state
protocol instead of the frame protocol: it sends no hello, it sends `have`.
What must be true, over the data channel and never ws://localhost:

- `have` → `hello` with a real snapshot, the capability lists, the server
  info — and NO frame-mode hello ever reaches the phone;
- an `act` round-trips an `ack`, and the slice patch it causes arrives;
- a `query` round-trips a `result`; a `ping` a `pong`;
- the same server's own WebSocket door still answers — one server, two
  transports;
- ending the session closes the channel and detaches the relay (the
  client-gone hook fires exactly once).

Run:  uv run scripts/test_remote_state_e2e.py
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fake_phone import FakePhone  # noqa: E402
from fake_remote_server import FakeServer  # noqa: E402

from vori.config import CFG  # noqa: E402
from vori.remote.controller import RemoteController  # noqa: E402
from vori.state import fixtures, runtime, schema  # noqa: E402
from vori.state.registry import Registry  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import StateServer  # noqa: E402

GREEN, RED, BOLD, OFF = "\033[32m", "\033[31m", "\033[1m", "\033[0m"


def check(fails: list, cond: bool, good: str, wrong: str) -> bool:
    if cond:
        print(f"  {GREEN}✓{OFF} {good}")
    else:
        fails.append(wrong)
        print(f"  {RED}✗{OFF} {wrong}")
    return cond


def wait_for(cond, timeout: float = 15.0, step: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(step)
    return cond()


class PhoneLoop:
    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, name="fake-phone", daemon=True).start()

    def run(self, coro, timeout: float = 20.0):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def call(self, fn, *args) -> None:
        self.loop.call_soon_threadsafe(fn, *args)

    def stop(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)


class StatePhone(FakePhone):
    """vori-web's dialect: nothing on open, then `have`. Everything the
    Mac sends back is JSON and lands in `received` like the frame dialect."""

    def send_hello(self) -> None:
        pass


def _write_secret(td: str, value: str) -> str:
    path = os.path.join(td, "remote-secret")
    with open(path, "w") as fh:
        fh.write(value)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    return path


def _state_server(gone: list) -> tuple[StateServer, dict]:
    """A real state server over fixture slices, one act and one query."""
    CFG.STATE_STORE = True          # the runtime is the store; no store, no server
    runtime.reset()
    rt = runtime.get()
    writers = {name: rt.claim(name) for name in schema.SLICES}
    for name, make in fixtures.ALL.items():
        data = schema.to_json(make())
        data.pop("schema_version", None)
        writers[name].update(lambda d, _data=data: d.update(_data))
    srv = StateServer(rt, Relay(rt), port=0)

    def echo(p):
        # a real slice change, so the phone sees a patch follow its ack
        writers["session"].update(lambda d: d.update(activity="thinking"),
                                  kind="session_changed")
        return True, "echoed", {"got": p.get("x")}

    srv.register_act("echo", echo)
    reg = Registry()
    reg.query("t.answer")(lambda _p: {"answer": 42})
    srv.attach_registry(reg)
    srv.register_client_gone(lambda client: gone.append(client))
    return srv, writers


def _ws_hello(port: int) -> dict | None:
    """The localhost door, raw: one have, read the hello."""
    from vori.state import ws
    import base64
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    key = base64.b64encode(os.urandom(16)).decode()
    # a real Host — the placeholder "x" this used to send is refused by
    # the Origin/Host allowlist (design.md §8, T1)
    s.sendall((f"GET /ws HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: http://127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        buf += s.recv(4096)
    # a client frame must be masked (RFC 6455 §5.3); encode_text can
    s.sendall(ws.encode_text(json.dumps({"type": "have", "versions": {}}), mask=True))
    reader = ws.FrameReader(s.makefile("rb"))
    for opcode, payload in reader.messages():
        if opcode == ws.TEXT:
            msg = json.loads(payload)
            if msg.get("type") == "hello":
                s.close()
                return msg
    return None


def main() -> int:
    fails: list = []
    SECRET = "state-e2e-secret"
    check(fails, CFG.REMOTE_STATE_CLIENT is True,
          "the state dialect is the Mac's default ("
          "config.py) — vori-web is the only phone client that reaches "
          "production, and a real pairing timed out waiting for a `hello` "
          "it was never going to send",
          f"CFG.REMOTE_STATE_CLIENT default is {CFG.REMOTE_STATE_CLIENT!r}, "
          "not True — the fix for the pairing timeout regressed")
    CFG.REMOTE_STATE_CLIENT = True
    gone: list = []
    with tempfile.TemporaryDirectory() as td:
        secret_path = _write_secret(td, SECRET)
        srv, writers = _state_server(gone)
        with FakeServer(secret=SECRET).start() as fake:
            print(f"\n{BOLD}the state dialect over the peer connection{OFF}\n")
            connected: list = []
            controller = RemoteController(
                base_url=fake.base_url, secret_path=secret_path, offer_poll_s=0.2)
            controller.state_server = srv
            controller.on_peer_connected = lambda peer: connected.append(peer)
            result = controller.open(2700)
            check(fails, result.ok, "the Mac registers a session",
                  f"open() failed: {result.message}")

            phone = PhoneLoop()
            fp = StatePhone(fake.base_url)
            phone.run(fp.connect(
                token=result.pairing.token, passcode=result.pairing.passcode,
                answer_poll_interval_s=0.2, answer_giveup_s=15.0))
            check(fails, wait_for(lambda: connected),
                  "the channel opened and the Mac counts the phone connected with no hello",
                  "the Mac never reported a connected peer")
            check(fails, connected and connected[0].state_mode,
                  "…in the state dialect", "the peer is in frame mode")
            time.sleep(0.5)
            check(fails, not any(m.get("role") == "mac" for m in fp.received),
                  "no frame-mode hello was sent at the phone",
                  f"a frame-mode hello arrived: {fp.received}")

            phone.call(fp.send, {"type": "have", "versions": {}})
            check(fails, wait_for(lambda: any(m.get("type") == "hello" for m in fp.received)),
                  "have → hello arrived over the data channel",
                  f"no hello; received: {fp.received}")
            hello = next((m for m in fp.received if m.get("type") == "hello"), {})
            check(fails, "session" in hello.get("state", {}) and "echo" in hello.get("acts", [])
                  and "t.answer" in hello.get("queries", []) and hello.get("server", {}).get("machine"),
                  "…with a real snapshot, the act and query lists, and the server info",
                  f"hello = {json.dumps(hello)[:300]}")

            phone.call(fp.send, {"type": "ping", "t": 7})
            phone.call(fp.send, {"type": "query", "id": "q1", "name": "t.answer", "params": {}})
            phone.call(fp.send, {"type": "act", "act": "echo", "rid": "r1", "x": "hi"})
            check(fails, wait_for(lambda: any(m.get("type") == "pong" and m.get("t") == 7
                                              for m in fp.received)),
                  "ping → pong", "no pong")
            check(fails, wait_for(lambda: any(m.get("type") == "result" and m.get("id") == "q1"
                                              and (m.get("data") or {}).get("answer") == 42
                                              for m in fp.received)),
                  "query → result with the handler's answer",
                  f"no result; received: {[m.get('type') for m in fp.received]}")
            check(fails, wait_for(lambda: any(m.get("type") == "ack" and m.get("rid") == "r1"
                                              and m.get("ok") and (m.get("data") or {}).get("got") == "hi"
                                              for m in fp.received)),
                  "act → ack with the handler's data",
                  f"no ack; received: {[m.get('type') for m in fp.received]}")
            check(fails, wait_for(lambda: any(m.get("type") == "patch" and m.get("slice") == "session"
                                              for m in fp.received)),
                  "…and the slice patch the act caused followed it through the relay",
                  "no session patch reached the phone")

            local = _ws_hello(srv.port)
            check(fails, local is not None and "echo" in local.get("acts", []),
                  "the same server's localhost WebSocket door still answers — one server, two transports",
                  f"localhost hello: {local}")

            off = controller.off()
            check(fails, off.ok, "off() ends the session cleanly with a state peer attached",
                  f"off() -> {off!r}")
            check(fails, wait_for(lambda: len(gone) == 1),
                  "the client-gone hook fired exactly once for the peer (relay detached, no pty left)",
                  f"gone fired {len(gone)} times")
            check(fails, wait_for(lambda: fp._dc is not None and fp._dc.readyState != "open"),
                  "…and the phone's channel is closed", "the channel stayed open")
            controller.stop()
            phone.run(fp.close())
            phone.stop()

    print(f"\n{BOLD}summary{OFF}")
    if fails:
        for f in fails:
            print(f"  {RED}✗{OFF} {f}")
        return 1
    print(f"  {BOLD}the real app's protocol, over the real transport, past no middleman{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
