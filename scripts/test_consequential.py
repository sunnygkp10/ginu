#!/usr/bin/env python3
"""Memory design §2 — the registry's own notion of consequence.

The plain registry (`vori.state.registry`) gets its OWN table of
consequential acts, feeding the SAME permission gate `vori/commands.py`
already uses for session commands. `dreamer.run` does not move onto the
slash-command channel; it just gets read by a second table.

Guards:
  - `commands.CONSEQUENTIAL_ACTS` names `dreamer.run` and nothing else
    today; `act_is_consequential` is opt-in (unlisted → False), the
    inverse of `TIERS`' unlisted-is-CONSEQUENTIAL rule
  - `taskctl_act_name` maps `taskctl memory <action>` onto the registry
    act it reaches, literally, reading only the tokens after the module
    name
  - the assistant's door: `permissions.classify` ASKs for
    `taskctl memory dreamer` and stays FREE for every other memory action
    (`taskctl memory read` names it)
  - the browser's door: `StateServer._command_adapter` refuses an
    unconfirmed consequential act and runs a confirmed one, popping
    `confirm` before the handler ever sees it

Run:  python scripts/test_consequential.py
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

from vori import commands, permissions  # noqa: E402
from vori.state import runtime, ws  # noqa: E402
from vori.state.registry import Registry  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import StateServer  # noqa: E402

FAILED = 0
WS = "/tmp/does-not-matter"


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def tier(line: str):
    return permissions.classify("Bash", {"command": line}, WS)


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

    def recv(self, want_type: str | None = None, timeout: float = 5.0) -> dict | None:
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


def main() -> int:
    print("\nthe consequence table (commands.py)")
    check("dreamer.run and shell.close are the consequential acts today",
          commands.CONSEQUENTIAL_ACTS == frozenset({"dreamer.run", "shell.close"}),
          str(commands.CONSEQUENTIAL_ACTS))
    check("dreamer.run classifies consequential",
          commands.act_is_consequential("dreamer.run"))
    check("unlisted acts are free — opt-in, the inverse of TIERS",
          not commands.act_is_consequential("memory.forget"))
    check("an act nobody registered is also free, not asked",
          not commands.act_is_consequential("something.new"))

    print("\ntaskctl_act_name — literal, tokens after the module name only")
    check("memory dreamer -> dreamer.run",
          commands.taskctl_act_name(
              "python -m vori.taskctl memory dreamer".split()) == "dreamer.run")
    check("memory read -> memory.note",
          commands.taskctl_act_name(
              "python -m vori.taskctl memory read mem_1".split()) == "memory.note")
    check("memory forget -> memory.forget",
          commands.taskctl_act_name(
              "python -m vori.taskctl memory forget mem_1".split()) == "memory.forget")
    check("a bare `taskctl` on PATH reads the same way",
          commands.taskctl_act_name("taskctl memory dreamer".split()) == "dreamer.run")
    check("not a `memory` invocation at all -> None",
          commands.taskctl_act_name("python -m vori.taskctl list".split()) is None)
    check("no taskctl in the line at all -> None",
          commands.taskctl_act_name("git push origin main".split()) is None)

    print("\nthe assistant's door: permissions._classify_segment")
    d = tier("python -m vori.taskctl memory dreamer")
    check("`taskctl memory dreamer` classifies ASK", d.tier == permissions.ASK, str(d))
    check("it says what it is, in words the user can answer",
          d.obj == "run dreamer.run — it rewrites memory")
    check("its class is not grantable — no standing yes for a memory rewrite",
          d.action_class not in permissions.GRANTABLE)
    d = tier("python -m vori.taskctl memory read mem_1")
    check("`taskctl memory read` classifies FREE", d.tier == permissions.FREE, str(d))
    d = tier("python -m vori.taskctl memory forget mem_1")
    check("`taskctl memory forget` is FREE too — no fall-through to a bare NOTIFY",
          d.tier == permissions.FREE, str(d))
    d = tier("python -m vori.taskctl memory confirm mem_1 && git push origin main")
    check("the strongest segment still wins in a compound line",
          d.tier == permissions.ASK and d.action_class == "push")

    print("\nthe browser's door: StateServer._command_adapter")
    runtime.reset()
    rt = runtime.get()
    relay = Relay(rt)
    reg = Registry()
    calls: list[dict] = []

    @reg.command("dreamer.run")
    def dreamer_run(p):
        calls.append(dict(p))
        return {"status": "started"}

    with tempfile.TemporaryDirectory() as web:
        open(os.path.join(web, "index.html"), "w").write("<title>v</title>")
        srv = StateServer(rt, relay, port=0, web_root=web)
        srv.attach_registry(reg)
        try:
            c = TestClient(srv.port)
            c.send({"type": "have", "versions": {}})
            c.recv("hello")

            c.send({"type": "act", "id": "a_1", "name": "dreamer.run",
                    "params": {}})
            a = c.recv("ack")
            check("unconfirmed dreamer.run over the socket is refused",
                  a["ok"] is False and "confirm" in a["why"], str(a))
            check("and the handler never ran", calls == [])

            c.send({"type": "act", "id": "a_2", "name": "dreamer.run",
                    "params": {"confirm": True}})
            a = c.recv("ack")
            check("a confirmed dreamer.run runs",
                  a["ok"] is True and a["data"] == {"status": "started"}, str(a))
            check("the handler ran exactly once", len(calls) == 1)
            check("`confirm` never reaches the command's params",
                  "confirm" not in calls[0], str(calls))
        finally:
            srv.stop()

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
