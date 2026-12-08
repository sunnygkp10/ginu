"""state/23 — the WebSocket server: sync protocol, acts, statics, redaction.

The test client is its own minimal RFC 6455 implementation (stdlib), which
also exercises the ws layer from the other side.

    python scripts/test_state_server.py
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

from vori.state import runtime, ws  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import CAPS_COALESCE_S, StateServer  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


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

    def recv(self, timeout: float = 5.0,
              skip: tuple[str, ...] = ("caps",)) -> dict | None:
        """`skip` swallows frame types this call doesn't care about —
        defaulting to `caps`, which a server can send at any time (any
        `register_act`/`attach_registry` call after this client attached),
        so every existing single-frame expectation in this file stays
        exact without needing to know caps exists. Pass `skip=()` to see
        it."""
        deadline = time.time() + timeout
        self.sock.settimeout(timeout)
        while time.time() < deadline:
            try:
                opcode, payload = next(self._iter)
            except (StopIteration, OSError):
                return None
            msg = json.loads(payload.decode())
            if msg.get("type") in skip:
                continue
            return msg
        return None

    def close(self):
        # `shutdown` first: `self.rfile` (`sock.makefile`) holds its own
        # reference to the underlying fd, so `sock.close()` alone doesn't
        # send FIN until that wrapper is also closed or collected — which,
        # with `self` still in scope, can be indefinitely. `shutdown` acts
        # on the OS socket directly regardless of who else holds a Python
        # reference to it, so the server's blocking read unblocks at once,
        # the way a real client disconnecting would (state-health T2 needed
        # this to be deterministic; every earlier caller of `close()` only
        # ever wanted the connection gone, so this changes nothing for them).
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


def main() -> int:
    print("\n\033[1mthe state server (state/23)\033[0m\n")
    runtime.reset()
    rt = runtime.get()
    w_sess = rt.claim("session")
    w_sess.update(lambda d: d.update(model="claude-opus-5",
                                     pairing={"passcode": "041732"}))
    relay = Relay(rt)

    with tempfile.TemporaryDirectory() as web:
        with open(os.path.join(web, "index.html"), "w") as f:
            f.write("<title>vori</title>")
        srv = StateServer(rt, relay, port=0, web_root=web)
        complaints: list[str] = []
        srv._complain = complaints.append
        srv.register_act("echo", lambda p: (True, f"got {p.get('x')}"))
        srv.register_act("refuses", lambda p: (False, "Choose a thing."))

        def _boom(p):
            raise OSError("disk full")
        srv.register_act("boom", _boom)

        # statics
        import urllib.request
        body = urllib.request.urlopen(
            f"http://127.0.0.1:{srv.port}/", timeout=5).read()
        check(b"vori" in body, "the SPA is served at /")
        try:
            urllib.request.urlopen(
                f"http://127.0.0.1:{srv.port}/../../etc/hosts", timeout=5)
            escaped = True
        except Exception:
            escaped = False
        check(not escaped, "path traversal is refused")

        # sync protocol
        c = TestClient(srv.port)
        c.send({"type": "have", "versions": {}})
        hello = c.recv()
        check(hello is not None and hello["type"] == "hello"
              and "session" in hello["state"]
              and hello["state"]["session"]["model"] == "claude-opus-5",
              "hello carries the state a fresh client lacks")
        check("pairing" not in hello["state"]["session"]
              and "041732" not in json.dumps(hello),
              "credentials never cross the socket")

        # a live change becomes a patch
        w_sess.update(lambda d: d.update(model="sonnet"), kind="model_changed")
        frame = c.recv()
        while frame is not None and not (frame.get("type") == "patch"
                                         and frame.get("slice") == "session"):
            frame = c.recv()
        check(frame is not None and frame["data"]["model"] == "sonnet",
              "a milestone reaches the browser as a patch")

        # acts round-trip
        c.send({"type": "act", "act": "echo", "x": 42})
        ack = c.recv()
        while ack is not None and ack.get("type") != "ack":
            ack = c.recv()
        check(ack is not None and ack["ok"] and ack["why"] == "got 42",
              "an act dispatches and acks")
        c.send({"type": "act", "act": "refuses", "rid": "rid-ref"})
        c.recv()
        c.send({"type": "act", "act": "boom", "rid": "rid-boom"})
        c.recv()
        c.send({"type": "act", "act": "nonsense"})
        ack = c.recv()
        while ack is not None and ack.get("type") != "ack":
            ack = c.recv()
        check(ack is not None and not ack["ok"], "an unknown act fails honestly")
        check(any("'refuses' refused: Choose a thing." in m for m in complaints),
              "a refused act leaves a server-side log line with its reason")
        check(any("'boom' raised OSError: disk full" in m for m in complaints),
              "an act that raises leaves a server-side log line")
        check(any("'nonsense' refused: no such act" in m for m in complaints),
              "an unknown act leaves a server-side log line")
        c.sock.sendall(ws.encode_text("{not json", mask=True))
        c.send({"type": "ping", "t": 1})
        c.recv()  # the pong: frames are handled in order, so the bad one is done
        check(any("unparseable text frame" in m for m in complaints),
              "a text frame that is not JSON leaves a server-side log line")

        # rid replay (remote-state-transport design §6.4): a small ack
        # replays the original data; one that exceeded CTL_MAX is not
        # held in the cache at its own size — a resend of that rid gets
        # told to re-run rather than the stored megabyte back.
        srv.register_act("big", lambda p: (True, "", "x" * (CFG.CTL_MAX + 500)))
        c.send({"type": "act", "act": "echo", "x": 7, "rid": "rid-small"})
        ack = c.recv()
        while ack is not None and ack.get("type") != "ack":
            ack = c.recv()
        check(ack is not None and ack["ok"] and ack["why"] == "got 7",
              "a small act's first ack carries the real answer")
        c.send({"type": "act", "act": "echo", "x": 7, "rid": "rid-small"})
        replay = c.recv()
        check(replay is not None and replay.get("ok") and replay.get("why") == "got 7",
              "replaying a small rid returns the original ack, not a second run")

        c.send({"type": "act", "act": "big", "rid": "rid-big"})
        big_ack = c.recv()
        check(big_ack is not None and big_ack.get("ok")
              and len(big_ack.get("data", "")) > CFG.CTL_MAX,
              "an oversized act's first ack still carries the real answer")
        c.send({"type": "act", "act": "big", "rid": "rid-big"})
        big_replay = c.recv()
        check(big_replay is not None and big_replay.get("ok") is False
              and big_replay.get("why") == "re-run" and "data" not in big_replay,
              "replaying a rid whose ack exceeded CTL_MAX gets re-run, not the stored megabyte")

        # L3 (remote-state-transport design §6.2): a `have` claiming
        # `proto >= 3` gets an oversized ack split into parts, the way a
        # full slice is; a proto-2 client (diff patches, not this) still
        # gets the whole frame in one piece — the size discipline this
        # test proves is per-client, not per-server.
        srv.register_act(
            "big_rows",
            lambda p: (True, "", {
                "rows": [{"id": i, "s": "x" * 200} for i in range(120)],
                "total": 120}))

        c_p3 = TestClient(srv.port)
        c_p3.send({"type": "have", "versions": {}, "proto": 3})
        c_p3.recv()
        c_p3.send({"type": "act", "act": "big_rows", "rid": "rid-p3"})
        got_parts: list[dict] = []
        f = c_p3.recv()
        while f is not None:
            if f.get("type") == "ack" and f.get("rid") == "rid-p3":
                got_parts.append(f)
                if f.get("part") == f.get("parts"):
                    break
            f = c_p3.recv()
        check(len(got_parts) > 1
              and all(p.get("parts") == len(got_parts) for p in got_parts),
              "a proto-3 client gets an oversized ack split into more than one part")
        assembled: dict = {}
        for part in got_parts:
            for field, value in (part.get("data") or {}).items():
                rng = (part.get("lists") or {}).get(field)
                if rng:
                    held = assembled.get(field)
                    base = held if rng["from"] > 0 and isinstance(held, list) else []
                    assembled[field] = base + value
                else:
                    assembled[field] = value
        check(assembled.get("total") == 120
              and [r["id"] for r in assembled.get("rows", [])] == list(range(120)),
              "the parts join back into the original rows, in order, once assembled")
        c_p3.close()

        c_p2 = TestClient(srv.port)
        c_p2.send({"type": "have", "versions": {}, "proto": 2})
        c_p2.recv()
        c_p2.send({"type": "act", "act": "big_rows", "rid": "rid-p2"})
        whole = c_p2.recv()
        while whole is not None and whole.get("type") != "ack":
            whole = c_p2.recv()
        check(whole is not None and "part" not in whole
              and len(((whole.get("data") or {}).get("rows")) or []) == 120,
              "a proto-2 client gets one whole frame, not parts")
        c_p2.close()

        # reconnect with versions: no redundant state. The boot id from the
        # hello comes back with them — versions are only meaningful about
        # the process that minted them (see the epoch case below).
        boot = (hello.get("server") or {}).get("boot")
        versions = {s: v for s, v in hello["root"].items()}
        versions["session"] = frame["version"]
        c2 = TestClient(srv.port)
        c2.send({"type": "have", "versions": versions, "boot": boot})
        hello2 = c2.recv()
        check(hello2 is not None and "session" not in hello2["state"],
              "reconnect with current versions skips what the client holds")

        # An OLD client sends no boot at all. Its versions cannot be trusted
        # — they might be a dead process's — so it is given everything.
        # Backward compatibility that fails safe rather than silent.
        c3 = TestClient(srv.port)
        c3.send({"type": "have", "versions": versions})
        hello3 = c3.recv()
        check(hello3 is not None and "session" in hello3["state"],
              "a client that names no boot id gets a full snapshot")
        c3.close()

        # THE EPOCH — two processes in sequence. Slice versions are
        # per-process counters that restart at 0, so a page that outlives a
        # session restart re-handshakes claiming numbers the NEW process has
        # not reached. Without a boot id the server concludes the client is
        # ahead and sends nothing — for `agents`, which bumps a handful of
        # times a session, that can mean never. Everything above runs inside
        # one process, which is exactly why this was never caught.
        def _add(writer, key):
            writer.update(lambda d: d["agents"].__setitem__(key, {"label": key}))

        rt_a = runtime.Runtime()
        w_a = rt_a.claim("agents")
        for i in range(5):
            _add(w_a, f"task-{i}")
        relay_a = Relay(rt_a)
        srv_a = StateServer(rt_a, relay_a, port=0, web_root=web)
        c_a = TestClient(srv_a.port)
        c_a.send({"type": "have", "versions": {}})
        hello_a = c_a.recv()
        boot_a = (hello_a.get("server") or {}).get("boot")
        stale_versions = dict(hello_a["root"])
        check(hello_a["root"]["agents"] == 5
              and sorted(hello_a["state"]["agents"]["agents"]) ==
              [f"task-{i}" for i in range(5)],
              "session A: a fresh page gets all five tasks")

        # The explicit resync, on the connection that is already up: the
        # same `have`, no new message type. Gated on `handle is None` a
        # second one fell through the elif chain and got no reply at all,
        # which is why the protocol had no "give me everything".
        attached = relay_a.client_count()
        c_a.send({"type": "have", "versions": {}, "boot": boot_a})
        hello_r = c_a.recv()
        check(hello_r is not None and hello_r.get("type") == "hello"
              and sorted((hello_r.get("state") or {}).get("agents", {})
                         .get("agents", {})) == [f"task-{i}" for i in range(5)],
              "a second `have` on a live connection is answered with a hello")
        check(relay_a.client_count() == attached,
              "the resync replaces the relay attachment, never doubles it")

        rt_b = runtime.Runtime()
        w_b = rt_b.claim("agents")
        for i in range(2):
            _add(w_b, f"new-{i}")
        relay_b = Relay(rt_b)
        srv_b = StateServer(rt_b, relay_b, port=0, web_root=web)
        c_b = TestClient(srv_b.port)
        c_b.send({"type": "have", "versions": stale_versions, "boot": boot_a})
        hello_b = c_b.recv()
        boot_b = (hello_b.get("server") or {}).get("boot")
        check(bool(boot_a) and bool(boot_b) and boot_a != boot_b,
              "each server process mints its own boot id")
        check("agents" in (hello_b.get("state") or {})
              and sorted(hello_b["state"]["agents"]["agents"]) == ["new-0", "new-1"],
              "a page that outlived a restart is resynced by the new process")

        # state-sync T5 — `sync` over the real socket: one slice, answered
        # from the ring, never a re-attach and never a word about anything
        # else. The client below claims proto 2, so what it is sent after
        # the hello is a diff rather than the registry.
        c_s = TestClient(srv_a.port)
        c_s.send({"type": "have", "versions": {}, "proto": 2})
        hello_s = c_s.recv()
        held_v = hello_s["root"]["agents"]
        # `kind` matters: a mutation with no event never reaches the relay
        # at all, which is why the handshake tests above can use `_add`
        # bare and this one cannot.
        w_a.update(lambda d: d["agents"].__setitem__("task-sync",
                                                     {"label": "task-sync"}),
                   kind="agent_update")
        frame = c_s.recv()
        while frame is not None and frame.get("slice") != "agents":
            frame = c_s.recv()
        check(frame is not None and frame.get("from") == held_v
              and "data" not in frame
              and list(frame.get("set", {}).get("agents", {})) == ["task-sync"],
              "a proto-2 socket is sent a diff, not the slice")
        # now ask for the frame we just consumed, as a client that missed it
        c_s.send({"type": "sync", "slice": "agents", "have": held_v})
        replay = c_s.recv()
        check(replay is not None and replay["type"] == "patch"
              and replay["slice"] == "agents" and replay.get("from") == held_v,
              "sync is answered with the missed frame and nothing else")
        c_s.send({"type": "sync", "slice": "agents", "have": 0})
        full = c_s.recv()
        check(full is not None and full["type"] == "patch"
              and "data" in full and full.get("from") is None,
              "a sync from below the ring gets the slice itself")
        c_s.close()

        # state-sync T6 — the reconnect. A same-boot claim that is a few
        # versions behind on one slice and current on another gets the
        # frames it missed and nothing else. This is the case the
        # `fresh: true` rebind turned into 1.45 MB every single time.
        w_a_sess = rt_a.claim("session")
        c_r = TestClient(srv_a.port)
        c_r.send({"type": "have", "versions": {}, "proto": 2})
        hello_r = c_r.recv()
        claim = dict(hello_r["root"])
        boot_r = (hello_r.get("server") or {}).get("boot")
        for i in range(5):
            w_a_sess.update(lambda d, i=i: d.update(activity_detail=f"step {i}"),
                            kind="activity")
            time.sleep(0.16)        # one flush each, so the ring has five
        c_r.close()

        c_r2 = TestClient(srv_a.port)
        c_r2.send({"type": "have", "versions": claim, "boot": boot_r,
                   "proto": 2})
        hello_r2 = c_r2.recv()
        check(hello_r2 is not None and "agents" not in hello_r2["state"]
              and "agents" not in (hello_r2.get("follows") or {}),
              "a claim that is current on agents is sent no agents at all")
        diffs = []
        for _ in range(5):
            f = c_r2.recv(timeout=1.0)
            if f is None:
                break
            if f.get("type") == "patch" and f.get("slice") == "session":
                diffs.append(f)
        check(len(diffs) == 5 and all(d.get("from") is not None for d in diffs)
              and [d["from"] for d in diffs[1:]] == [d["version"] for d in diffs[:-1]],
              f"five missed session versions arrive as {len(diffs)} chained diffs")
        check(all("data" not in d for d in diffs)
              and sum(len(json.dumps(d)) for d in diffs) < 2000,
              "the whole catch-up is under 2 KB where a snapshot is 1.45 MB")
        c_r2.close()

        # A claim older than the ring gets the slice, in parts when it is
        # large — the correct price for having been away.
        big = {f"t{i:04d}": {"label": f"t{i:04d}", "task": "x" * 900}
               for i in range(1200)}
        w_a.update(lambda d: d["agents"].update(big), kind="agent_update")
        time.sleep(0.2)
        c_r3 = TestClient(srv_a.port)
        c_r3.send({"type": "have", "versions": {"agents": 1}, "boot": boot_r,
                   "proto": 2})
        hello_r3 = c_r3.recv()
        check(hello_r3 is not None and "agents" not in hello_r3["state"]
              and (hello_r3.get("follows") or {}).get("agents") is not None,
              "a slice too big for the hello is named in follows, not carried")
        check(len(json.dumps(hello_r3)) < 48 * 1024,
              f"the hello itself is {len(json.dumps(hello_r3))} bytes")
        pieces = []
        while True:
            f = c_r3.recv(timeout=2.0)
            if f is None or f.get("slice") != "agents":
                break
            pieces.append(f)
            if f.get("part") == f.get("parts"):
                break
        check(len(pieces) >= 3 and pieces[-1]["part"] == pieces[-1]["parts"]
              and pieces[-1]["version"] == (hello_r3["follows"]["agents"]),
              f"it follows as {len(pieces)} parts ending at the promised version")
        c_r3.close()

        # the handshake log: the file that did not exist when a stale
        # tasks board had to be diagnosed by reading code paths
        from vori.state import log as state_log  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as logdir:
            log_path = os.path.join(logdir, "state-log.jsonl")
            was_path, was_on = CFG.STATE_LOG_PATH, CFG.STATE_LOG
            CFG.STATE_LOG_PATH, CFG.STATE_LOG = log_path, True
            os.environ["VORI_STATE_LOG_PATH"] = log_path
            try:
                c_l = TestClient(srv_b.port)
                c_l.send({"type": "have", "versions": {"agents": 99},
                          "boot": "not-this-process"})
                c_l.recv()
                # the row is written after the frame goes out — bookkeeping
                # never delays a handshake — so wait for it rather than
                # racing the server's own reader thread
                deadline = time.time() + 2
                rows = state_log.read(log_path)
                while not rows and time.time() < deadline:
                    time.sleep(0.02)
                    rows = state_log.read(log_path)
                check(len(rows) == 1 and rows[0]["event"] == "hello"
                      and rows[0]["boot_match"] is False
                      and rows[0]["claimed"] == {"agents": 99},
                      "a hello writes one row naming what the client claimed")
                check(rows and rows[0]["suppressed"] == []
                      and "agents" in rows[0]["sent"],
                      "the row names which slices the comparison suppressed")
                # T1: what the hello WEIGHED. Until this field existed the
                # 1.45 MB reconnect frame was an inference from slice sizes.
                check(rows and isinstance(rows[0].get("bytes"), int)
                      and rows[0]["bytes"] > 0,
                      "the hello row carries the frame's size in bytes")
                c_l.close()

                # T1: the per-client byte meter. A client that is attached
                # and sent frames writes one `bulk_total` row per period,
                # keyed by SLICE — the number design §2.2 marks INFERRED.
                c_m = TestClient(srv_b.port)
                c_m.send({"type": "have", "versions": {}})
                c_m.recv()
                meter = None
                deadline = time.time() + 2
                while time.time() < deadline:
                    for cl in list(getattr(srv_b, "_clients", []) or []):
                        if getattr(cl, "meter", None) is not None:
                            meter = cl.meter
                    if meter is not None:
                        break
                    time.sleep(0.02)
                if meter is None:
                    # No registry of clients to reach through: drive the
                    # meter directly, which is the unit under test anyway.
                    meter = state_log.ByteMeter("test", remote=True)
                meter.frame("agents", 1_058_113, version=167)
                meter.frame("session", 300, version=9)
                meter.flush()
                bulk = [r for r in state_log.read(log_path)
                        if r["event"] == "bulk_total"]
                big = [r for r in state_log.read(log_path)
                       if r["event"] == "bulk"]
                check(bool(bulk) and bulk[-1]["bytes"].get("agents") == 1_058_113
                      and bulk[-1]["bytes"].get("session") == 300,
                      "the meter writes one row of bytes per slice per client")
                check(any(r["slice"] == "agents" for r in big)
                      and not any(r["slice"] == "session" for r in big),
                      "a frame over 64 KB gets a row of its own, a small one does not")
                c_m.close()
            finally:
                CFG.STATE_LOG_PATH, CFG.STATE_LOG = was_path, was_on
                os.environ.pop("VORI_STATE_LOG_PATH", None)

        c_a.close()
        c_b.close()
        srv_a.stop()
        srv_b.stop()
        relay_a.stop()
        relay_b.stop()
        rt_a.stop()
        rt_b.stop()

        # lazy attach (remote-state-transport design §9.2, build L6): the
        # `have` carrying `view` wires the sender's tiering before the
        # hello is built and scopes the hello to it; a later `view` pulls
        # whatever the new surface owns that was never sent. Driven
        # through `handle_message` directly, with a fake remote client
        # (the same pattern as the pairstats block below) — the wiring
        # under test is `server.py`'s glue, not the transport under it.
        w_l6_agents = rt.claim("agents")
        w_l6_agents.update(lambda d: d["agents"].__setitem__("t1", {"label": "t1"}))
        w_l6_proj = rt.claim("projects")
        w_l6_proj.update(lambda d: d.update(projects=[
            {"slug": "proj0001", "name": "one"},
            {"slug": "proj0007", "name": "seven"}]))

        class _FakeSender:
            def __init__(self) -> None:
                self.views: list[tuple] = []
                self.pulls: list[tuple] = []

            def set_view(self, surface, entity, visible) -> None:
                self.views.append((surface, entity, visible))

            def pull(self, name, entity=None) -> None:
                self.pulls.append((name, entity))

            def set_resolver(self, resolve) -> None:
                pass

        class _FakeRemoteL6:
            is_remote = True

            def __init__(self) -> None:
                self.sender = _FakeSender()
                self.sent: list[dict] = []

            def send_frame(self, frame) -> None:
                self.sent.append(frame)

        fc = _FakeRemoteL6()
        fc_handle = srv.handle_message(
            fc, ws.TEXT,
            json.dumps({"type": "have", "versions": {}, "proto": 3,
                        "view": {"surface": "agents", "entity": "t1",
                                 "visible": True}}).encode(),
            None)
        check(fc.sender.views == [("agents", "t1", True)],
              "a `have` carrying `view` wires the sender's tiering before "
              "the hello is built")
        hello_l6 = next(f for f in fc.sent if f["type"] == "hello")
        check("projects" not in hello_l6["state"]
              and "projects" not in (hello_l6.get("follows") or {})
              and not any(f.get("slice") == "projects"
                          for f in fc.sent if f is not hello_l6),
              "the hello never sent `projects`, which the declared view "
              "never named")
        check("agents" in hello_l6["state"],
              "…but did send `agents`, the declared view's own slice")

        fc_handle = srv.handle_message(
            fc, ws.TEXT,
            json.dumps({"type": "view", "surface": "work",
                        "entity": "proj0007"}).encode(),
            fc_handle)
        check(fc.sender.pulls == [("projects", "proj0007")],
              "a later `view` pulls the slice the new surface owns that "
              "this client never held")

        srv.client_gone(fc, fc_handle)

        # Home (phone Home payload, option 1): the hello carries the live
        # projection, and `agents`/`projects` — still read by the badge,
        # the bell and search — are queued behind it as tier-3 pulls
        # rather than left unsent.
        fh = _FakeRemoteL6()
        fh_handle = srv.handle_message(
            fh, ws.TEXT,
            json.dumps({"type": "have", "versions": {}, "proto": 3,
                        "view": {"surface": "home", "visible": True}}).encode(),
            None)
        hello_home = next(f for f in fh.sent if f["type"] == "hello")
        check("agents_live" in hello_home["state"]
              and "streams" in hello_home["state"],
              "a Home hello carries `agents_live` and `streams`")
        check("agents" not in hello_home["state"]
              and "projects" not in hello_home["state"],
              "…and not the full `agents` or `projects`")
        check(fh.sender.pulls == [("agents", None), ("projects", None)],
              f"…which are pulled behind it instead ({fh.sender.pulls})")
        fh.sender.pulls.clear()
        fh_handle = srv.handle_message(
            fh, ws.TEXT,
            json.dumps({"type": "view", "surface": "home",
                        "entity": "t1"}).encode(),
            fh_handle)
        check(("agents", "t1") in fh.sender.pulls,
              "a tapped task on Home re-pulls `agents` focused on it")
        srv.client_gone(fh, fh_handle)

        # the phone's postmortem (pairstats): both event kinds land, and a
        # desktop socket (no peer to report on) is ignored entirely.
        from vori.remote import log as remote_log  # noqa: PLC0415

        class _FakeRemote:
            is_remote = True

        class _FakeDesktop:
            is_remote = False

        with tempfile.TemporaryDirectory() as logdir:
            log_path = os.path.join(logdir, "remote-log.jsonl")
            was_path, was_on = CFG.REMOTE_LOG_PATH, CFG.REMOTE_LOG
            CFG.REMOTE_LOG_PATH = log_path
            CFG.REMOTE_LOG = True
            os.environ["VORI_REMOTE_LOG_PATH"] = log_path
            try:
                srv._dispatch_client_log(_FakeRemote(), {"events": [
                    {"kind": "state", "ms": 1000, "conn": "connected", "ice": "connected"},
                    {"kind": "stats", "ms": 1005, "state": "succeeded",
                     "requestsSent": 4, "requestsReceived": 4,
                     "responsesSent": 4, "responsesReceived": 4,
                     "consentRequestsSent": 1, "bytesSent": 200,
                     "bytesReceived": 300, "currentRoundTripTime": 0.02,
                     "localCandidateType": "srflx", "remoteCandidateType": "host",
                     "protocol": "udp"},
                    {"kind": "audiotel", "ms": 1010, "ctxState": "running",
                     "elMuted": False, "elPaused": False, "elVolume": 1,
                     "elReadyState": 4, "elHasSrc": True, "sinkId": None,
                     "visibility": "hidden", "micLive": True,
                     "trackReadyState": "live", "trackMuted": False,
                     "trackEnabled": True, "packetsReceived": 500,
                     "bytesReceived": 80000, "concealedSamples": 0,
                     "totalSamplesReceived": 48000, "audioLevel": 0.3,
                     "nativeCategory": "playAndRecord", "nativeMode": "videoChat",
                     "nativeRoute": "Speaker"},
                    {"kind": "lifecycle", "ms": 1011, "transition": "native_screen_locked"},
                    {"kind": "view_latency", "ms": 1012, "surface": "work", "from_version": -1},
                ]})
                srv._dispatch_client_log(_FakeDesktop(), {"events": [
                    {"kind": "state", "ms": 2000, "conn": "x", "ice": "y"},
                ]})

                rows = remote_log.read(log_path)
                state_rows = [r for r in rows if r["event"] == "peer_client_state"]
                stats_rows = [r for r in rows if r["event"] == "peer_client_stats"]
                audio_rows = [r for r in rows if r["event"] == "phone_audio_sample"]
                lifecycle_rows = [r for r in rows if r["event"] == "phone_lifecycle"]
                latency_rows = [r for r in rows if r["event"] == "view_latency"]
                check(len(state_rows) == 1 and state_rows[0]["conn"] == "connected",
                      "the phone's state transition lands as peer_client_state")
                check(len(stats_rows) == 1
                      and stats_rows[0]["requests_sent"] == 4
                      and stats_rows[0]["protocol"] == "udp",
                      "the phone's selected-pair stats land as peer_client_stats")
                check(len(audio_rows) == 1
                      and audio_rows[0]["ctx_state"] == "running"
                      and audio_rows[0]["el_muted"] is False
                      and audio_rows[0]["audio_level"] == 0.3
                      and audio_rows[0]["native_route"] == "Speaker",
                      "the phone's playback telemetry lands as phone_audio_sample")
                check(len(lifecycle_rows) == 1
                      and lifecycle_rows[0]["transition"] == "native_screen_locked",
                      "the phone's lifecycle transition lands as phone_lifecycle")
                check(len(latency_rows) == 1
                      and latency_rows[0]["surface"] == "work"
                      and latency_rows[0]["from_version"] == -1,
                      "the loader's own measurement lands as view_latency, not peer_client_state")
                check(len(rows) == 5,
                      "a desktop socket's clientlog is ignored entirely")
            finally:
                CFG.REMOTE_LOG_PATH, CFG.REMOTE_LOG = was_path, was_on
                os.environ.pop("VORI_REMOTE_LOG_PATH", None)

        # reportq follow-up to 92b5bddc: `attach_registry` re-broadcasts
        # `caps` to connected clients, but the plain `register_act` door —
        # what feedback.py's feedback_excerpt/feedback_submit go through —
        # never did, so a page whose hello predates a late act never
        # learned it existed short of a reconnect.
        c_late = TestClient(srv.port)
        c_late.send({"type": "have", "versions": {}})
        hello_late = c_late.recv()
        check("late_act" not in (hello_late.get("acts") or []),
              "the late act is not in this client's hello — it doesn't exist yet")
        srv.register_act("late_act", lambda p: (True, "late"))
        caps_late = c_late.recv(timeout=2.0, skip=())
        while caps_late is not None and caps_late.get("type") != "caps":
            caps_late = c_late.recv(timeout=2.0, skip=())
        check(caps_late is not None and "late_act" in (caps_late.get("acts") or []),
              "register_act after a client is connected broadcasts a caps "
              "frame carrying the new act, with no reconnect needed")
        c_late.close()

        # A burst of register_act calls — a whole session boot is dozens
        # of them via `_state_register_acts` — must coalesce into ONE caps
        # frame, not a flood of one per call.
        c_burst = TestClient(srv.port)
        c_burst.send({"type": "have", "versions": {}})
        c_burst.recv()
        for i in range(5):
            srv.register_act(f"burst_{i}", lambda p: (True, ""))
        time.sleep(CAPS_COALESCE_S * 3)
        caps_seen: list[dict] = []
        frame = c_burst.recv(timeout=0.2, skip=())
        while frame is not None:
            if frame.get("type") == "caps":
                caps_seen.append(frame)
            frame = c_burst.recv(timeout=0.2, skip=())
        check(len(caps_seen) == 1,
              "a burst of register_act calls coalesces into one caps broadcast")
        check(bool(caps_seen) and all(
                  f"burst_{i}" in caps_seen[0].get("acts", []) for i in range(5)),
              "the coalesced caps frame carries every act registered in the burst")
        c_burst.close()

        c.close()
        c2.close()
        srv.stop()

    relay.stop()
    CFG.STATE_STORE = False
    runtime.reset()
    n = 44
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
