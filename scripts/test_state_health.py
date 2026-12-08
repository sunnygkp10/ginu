"""`/health` and client identity (design.md §2.5, T2) — over a real socket,
the way the design's own test line asks for.

Before this landed, nothing on the state server answered `/health` at all:
the desktop supervisor's attach check accepted any `GET /` 200
(`supervisor.rs:546-559`, a named gap this closes for T6), and there was no
way to tell a plain browser tab apart from the VS Code extension the design
introduces. This file pins down the JSON shape, the client-by-kind counts
(driven by an optional `client` field on `have`), and the seams T9's
`IdeWorker` and the dreamer wiring fill in later — each left honestly at
its zero/false default until something wires it.

Run:  python scripts/test_state_health.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori.state import runtime, ws  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import CLIENT_KINDS, StateServer  # noqa: E402

# The shared raw-socket WS test client (RFC 6455 handshake, `have`/`hello`
# helpers) — reused rather than reimplemented, the way `test_remote_paint.py`
# reuses `test_remote_takeover`'s rig.
from test_state_server import TestClient  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def _health(port: int) -> dict:
    body = urllib.request.urlopen(
        f"http://127.0.0.1:{port}/health", timeout=5).read()
    return json.loads(body)


def _raw_get(port: int, path: str, *, origin: str | None = None) -> int:
    import socket
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    lines = [f"GET {path} HTTP/1.1", f"Host: 127.0.0.1:{port}",
             "Connection: close"]
    if origin is not None:
        lines.append(f"Origin: {origin}")
    sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
    rfile = sock.makefile("rb")
    status_line = rfile.readline()
    code = int(status_line.split(b" ")[1])
    sock.close()
    return code


def _wait_until(predicate, timeout: float = 3.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def main() -> int:
    print("\n\033[1m/health and client identity (design.md §2.5, T2)\033[0m\n")

    runtime.reset()
    rt = runtime.get()
    relay = Relay(rt)

    with tempfile.TemporaryDirectory() as web:
        with open(os.path.join(web, "index.html"), "w") as f:
            f.write("<title>vori</title>")
        srv = StateServer(rt, relay, port=0, web_root=web)
        port = srv.port

        # -- the shape, with nobody connected --------------------------------

        body = _health(port)
        check(body.get("app") == "vori",
              "the body carries app:'vori' "
              "(mutation: drop the 'app' key from _health_body, or change "
              "its value)")
        check(set(body.get("clients") or {}) == set(CLIENT_KINDS),
              "clients has exactly the four kinds, all zero with nobody "
              "connected (mutation: forget to zero-init a kind, or leak an "
              "arbitrary declared kind string as a new key)")
        check(all(v == 0 for v in body["clients"].values()),
              "every client count starts at zero "
              "(mutation: seed a count as though a client were already "
              "attached)")
        check(body.get("ide") == {"tabs": 0, "live": 0, "busy": 0,
                                  "subagents": 0},
              "ide:{tabs,live,busy,subagents} is the honest zero before "
              "T9's IdeWorker exists — a clean seam, not fake data "
              "(mutation: hardcode a non-zero ide field)")
        check(body.get("lanes_live") == 0,
              "lanes_live is zero before any worker pool is wired "
              "(mutation: hardcode a non-zero lanes_live)")
        check(body.get("dreamer_pending") is False,
              "dreamer_pending is False before anything wires "
              "dreamer_pending_fn (mutation: default it to True)")
        check(isinstance(body.get("pid"), int) and body["pid"] == os.getpid(),
              "pid is this process's real pid "
              "(mutation: drop the 'pid' key, or send a constant)")
        check(body.get("version") and body.get("boot"),
              "version and boot are non-empty "
              "(mutation: drop either key from _health_body)")

        # -- /health is deliberately ungated (unlike /ws, /audio, /attach, "
        # "/lease-check) ------------------------------------------------------

        code = _raw_get(port, "/health", origin="https://evil.example")
        check(code == 200,
              "/health answers an evil Origin with 200, not 403 — it has to "
              "answer before either side trusts the other "
              "(mutation: add '/health' to ORIGIN_GATED_ROUTES)")

        # -- two fake clients: one declares 'vscode', one declares nothing --

        c_vscode = TestClient(port)
        c_vscode.send({"type": "have", "versions": {},
                       "client": {"kind": "vscode"}})
        hello_v = c_vscode.recv()
        check(hello_v is not None and hello_v.get("type") == "hello",
              "the declaring client still gets an ordinary hello")

        c_plain = TestClient(port)
        c_plain.send({"type": "have", "versions": {}})
        hello_p = c_plain.recv()
        check(hello_p is not None and hello_p.get("type") == "hello",
              "the non-declaring client still gets an ordinary hello")

        body = _health(port)
        check(body["clients"]["vscode"] == 1,
              "a client whose have.client.kind is 'vscode' counts as one "
              "vscode client "
              "(mutation: ignore the 'client' field on have entirely)")
        check(body["clients"]["browser"] == 1,
              "a client that declares nothing counts as one browser client "
              "(mutation: default an undeclared client to some other kind, "
              "or to none at all)")
        check(body["clients"]["window"] == 0 and body["clients"]["phone"] == 0,
              "the other two kinds stay at zero — nothing miscounted into "
              "them (mutation: a classification bug that double-counts "
              "into an unrelated kind)")

        # a client naming a kind outside the known four is not trusted with
        # a new key, and is not silently dropped either — it's "browser",
        # the same as declaring nothing
        c_garbage = TestClient(port)
        c_garbage.send({"type": "have", "versions": {},
                        "client": {"kind": "spyware"}})
        c_garbage.recv()
        body = _health(port)
        check(body["clients"]["browser"] == 2
              and set(body["clients"]) == set(CLIENT_KINDS),
              "an unrecognised declared kind falls back to 'browser' rather "
              "than adding a new key to the response "
              "(mutation: pass an unrecognised kind through verbatim)")
        c_garbage.close()
        check(_wait_until(lambda: _health(port)["clients"]["browser"] == 1),
              "closing that connection decrements 'browser' back down "
              "(mutation: client_gone doesn't clear the kind, leaking a "
              "count for every dropped connection)")

        # -- resync (a second `have` on the same connection) must not "
        # "double-count -------------------------------------------------------

        c_vscode.send({"type": "have", "versions": {},
                       "client": {"kind": "vscode"}})
        c_vscode.recv()
        body = _health(port)
        check(body["clients"]["vscode"] == 1,
              "re-`have`-ing the same connection (a resync) still counts "
              "as one, not two "
              "(mutation: key the count by something other than the "
              "connection's own identity, e.g. append to a list)")

        # -- a client leaving decrements its count ---------------------------

        c_vscode.close()
        check(_wait_until(lambda: _health(port)["clients"]["vscode"] == 0),
              "the vscode client leaving brings its count back to zero "
              "(mutation: drop the client_gone cleanup, or key it "
              "differently than the have handler did)")
        c_plain.close()
        check(_wait_until(lambda: _health(port)["clients"]["browser"] == 0),
              "the last client leaving brings every count back to zero "
              "(mutation: same as above, for the 'browser' bookkeeping "
              "path)")

        # -- a phone (a remote peer) is told apart by transport, never by "
        # "what it claims ------------------------------------------------------
        #
        # No real WebRTC peer is spun up here — that's `remote/` territory.
        # `handle_message` is the one place both transports (the WS loop
        # and `attach_remote_peer`) converge, so calling it directly with a
        # stand-in that only sets `is_remote = True` exercises the exact
        # branch a real phone connection would take, without dragging in
        # aiortc.
        class _FakeRemote:
            is_remote = True

            def send_frame(self, frame: dict) -> None:
                pass

        fake = _FakeRemote()
        payload = json.dumps({"type": "have", "versions": {},
                              "client": {"kind": "vscode"}}).encode()
        handle = srv.handle_message(fake, ws.TEXT, payload)
        body = _health(port)
        check(body["clients"]["phone"] == 1 and body["clients"]["vscode"] == 0,
              "a remote peer counts as 'phone' even if it declares another "
              "kind — transport wins over the claim "
              "(mutation: classify by the declared kind before checking "
              "is_remote)")
        srv.client_gone(fake, handle)
        check(_wait_until(lambda: _health(port)["clients"]["phone"] == 0),
              "the phone client_gone cleanup clears its count the same way "
              "a dropped socket does")

        # -- the seams: ide, lanes_live, dreamer_pending, and graceful "
        # "degradation ----------------------------------------------------------

        srv.ide_stats_fn = lambda: {"tabs": 3, "live": 2, "busy": 1,
                                    "subagents": 4}
        body = _health(port)
        check(body["ide"] == {"tabs": 3, "live": 2, "busy": 1, "subagents": 4},
              "a wired ide_stats_fn's numbers pass straight through — the "
              "seam is real, not a fixed shape that ignores its callback "
              "(mutation: _ide_stats always returning the zero default)")

        srv.ide_stats_fn = lambda: {"tabs": "bad"}
        body = _health(port)
        check(body["ide"] == {"tabs": 0, "live": 0, "busy": 0, "subagents": 0},
              "a malformed ide_stats_fn result degrades to the honest zero, "
              "not a half-populated or raising response "
              "(mutation: trust the callback's shape without validating it)")

        def _boom():
            raise RuntimeError("boom")
        srv.ide_stats_fn = _boom
        srv.lanes_live_fn = _boom
        srv.dreamer_pending_fn = _boom
        body = _health(port)
        check(body["ide"] == {"tabs": 0, "live": 0, "busy": 0, "subagents": 0}
              and body["lanes_live"] == 0 and body["dreamer_pending"] is False,
              "/health never raises when a seam's source throws — every "
              "field degrades to its honest default instead "
              "(mutation: drop the try/except around a seam call)")

        srv.ide_stats_fn = None
        srv.lanes_live_fn = lambda: 5
        srv.dreamer_pending_fn = lambda: True
        body = _health(port)
        check(body["lanes_live"] == 5,
              "a wired lanes_live_fn's count passes through "
              "(mutation: ignore lanes_live_fn and always report 0)")
        check(body["dreamer_pending"] is True,
              "a wired dreamer_pending_fn's answer passes through "
              "(mutation: ignore dreamer_pending_fn and always report "
              "False)")

        srv.stop()

    relay.stop()
    CFG.STATE_STORE = False
    runtime.reset()

    n = 27
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
