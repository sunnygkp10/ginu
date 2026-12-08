"""Shell step 8 — the verbs (side-navigation design.md §3): `shell.create`,
`.close`, `.rename`, `.group`, `.reorder` as registry commands, `shell.capture`
as a query, and `shell.attach` / `.detach` / `.resize` as client acts — all
driven through a real WebSocket client with no browser and no UI, against a
real `ShellManager` and real tmux.

    python scripts/test_shell_verbs.py
"""

from __future__ import annotations

import base64
import json
import os
import pathlib
import queue
import socket
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True
# A private tmux socket, not the shared default one (a shared server is unsafe:
# `reg.reconcile()` (triggered by `shell.create`) adopts any
# unrecognised `vori-*` session it sees, and this test's own cleanup used to
# kill everything IN the registry rather than everything IT created. On the
# shared socket that adopted-then-killed session could be the user's real
# shell. On a private per-run socket there is nothing else on it to adopt.
# `private_socket()` also arms the watchdog that kills this server if the run
# is `kill -9`'d before the `finally` can run (scripts/tmux_testkit.py).
from tmux_testkit import private_socket, release  # noqa: E402

SOCK = private_socket()

from vori import commands  # noqa: E402
from vori.state import runtime, ws  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.registry import Registry  # noqa: E402
from vori.state.server import SHELL_FRAME_VERSION, SHELL_INPUT, StateServer  # noqa: E402
from vori.shell import registry as shell_registry  # noqa: E402
from vori.shell import tmux  # noqa: E402
from vori.shell import verbs as shell_verbs  # noqa: E402
from vori.shell.manager import ShellManager  # noqa: E402

FAILS: list[str] = []
CHECKS = [0]


def check(ok: bool, what: str, detail: str = "") -> None:
    CHECKS[0] += 1
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f"   \033[2m{detail}\033[0m" if detail else ""))
    if not ok:
        FAILS.append(what)


def section(title: str) -> None:
    print(f"\n\033[1m{title}\033[0m")


def shell_frame(kind: int, shell_id: str, payload: bytes) -> bytes:
    idb = shell_id.encode()
    return bytes([SHELL_FRAME_VERSION, kind, len(idb)]) + idb + payload


class TestClient:
    """The same minimal RFC 6455 client `test_shell_transport.py` uses,
    plus a `query` door and a helper that waits for one specific reply
    while quietly banking everything else (binary output frames, acks for
    other rids) that arrives in between.

    Reading happens on its own thread with the socket left BLOCKING, and
    every frame lands on a queue. A socket-level `settimeout` looked
    simpler, but `FrameReader.messages()` is a generator: a timeout fires
    as an exception INSIDE it, and a generator that raises is exhausted
    for good — every read after the first timeout would silently return
    nothing instead of the ack that is sitting right there unread. A
    background thread with an unbounded blocking read sidesteps the whole
    class of bug; only `queue.get`'s wait is timed."""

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
        self.sock.settimeout(None)     # blocking from here on — the reader thread owns it
        self.reader = ws.FrameReader(self.rfile)
        self.binary: list[bytes] = []
        self._q: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._pump, daemon=True)
        self._thread.start()

    def _pump(self) -> None:
        try:
            for opcode, payload in self.reader.messages():
                self._q.put((opcode, payload))
        except OSError:
            pass
        self._q.put(None)    # sentinel: the connection ended

    def send(self, obj: dict) -> None:
        self.sock.sendall(ws.encode_text(json.dumps(obj), mask=True))

    def send_binary(self, payload: bytes) -> None:
        self.sock.sendall(ws.encode_frame(payload, ws.BINARY, mask=True))

    def wait_for(self, pred, timeout: float = 5.0):
        """Read frames until one JSON message satisfies `pred`, banking
        binary frames along the way. Returns that message, or None."""
        end = time.time() + timeout
        while True:
            remaining = end - time.time()
            if remaining <= 0:
                return None
            try:
                item = self._q.get(timeout=remaining)
            except queue.Empty:
                return None
            if item is None:
                return None
            opcode, payload = item
            if opcode == ws.BINARY:
                self.binary.append(payload)
                continue
            msg = json.loads(payload.decode())
            if pred(msg):
                return msg

    def act(self, act: str, rid: str, timeout: float = 5.0, **params) -> dict | None:
        self.send({"type": "act", "act": act, "rid": rid, **params})
        return self.wait_for(lambda m: m.get("type") == "ack" and m.get("rid") == rid,
                             timeout)

    def query(self, name: str, qid: str, timeout: float = 5.0, **params) -> dict | None:
        self.send({"type": "query", "id": qid, "name": name, "params": params})
        return self.wait_for(lambda m: m.get("type") == "result" and m.get("id") == qid,
                             timeout)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def main() -> int:  # noqa: C901 — one long scenario, read top to bottom
    print("\n\033[1mshell verbs — create/close/rename/group/reorder/capture/"
          "attach/detach/resize (design.md §3, step 8)\033[0m\n")
    pre = tmux.preflight()
    if not pre.ok:
        print(f"\n  tmux unavailable: {pre.hint}\n")
        return 1

    runtime.reset()
    rt = runtime.get()
    relay = Relay(rt)
    tmp = tempfile.mkdtemp(prefix="shellverbs-")
    workdir = os.path.join(tmp, "work")
    os.makedirs(workdir, exist_ok=True)
    reg = shell_registry.Registry(path=os.path.join(tmp, "shells.json"))
    mgr = ShellManager(registry=reg,
                       complain=lambda m: print(f"    \033[2m{m}\033[0m"))
    mgr.sync()
    # Track only the slugs THIS test creates, not whatever ends up in `reg`
    # by the time cleanup runs — `reconcile()` (via shell.create -> mgr.sync)
    # adopts any unrecognised `vori-*` session into `reg`, and killing
    # everything in the registry killed adopted sessions too, which on the
    # shared socket meant someone else's live shell (see TMUX_SOCKET above).
    created_slugs: list[str] = []

    with tempfile.TemporaryDirectory() as web:
        with open(os.path.join(web, "index.html"), "w") as f:
            f.write("<title>vori</title>")
        srv = StateServer(rt, relay, port=0, web_root=web)
        state_reg = Registry()
        shell_verbs.register(state_reg, mgr)
        srv.attach_registry(state_reg)
        shell_verbs.register_client_acts(srv, mgr)

        c = TestClient(srv.port)
        c.send({"type": "have", "versions": {}})
        hello = c.wait_for(lambda m: m.get("type") == "hello")
        check(hello is not None and "shell.create" in hello.get("acts", []),
              "shell.create is advertised as an act (attach_registry)")
        for client_act in ("shell.attach", "shell.detach", "shell.resize"):
            check(client_act in hello.get("acts", []),
                  f"{client_act} is advertised in hello.acts (client act)")
        # The web's shared list (verify-shell.mjs and the vitest scan use it):
        # every act in it must be in the real hello, so a fixture can never
        # grant an act the server does not advertise.
        listed = json.loads((pathlib.Path(__file__).resolve().parent.parent
                             / "vori-web/src/screens/shell/advertisedActs.json"
                             ).read_text())
        missing = [a for a in listed if a not in hello.get("acts", [])]
        check(not missing, "every act in advertisedActs.json is in the real hello",
              str(missing))

        try:
            # ---- consequence classification ------------------------------
            section("consequence: shell.close is gated, the rest are free")
            check(commands.act_is_consequential("shell.close"),
                  "shell.close is in CONSEQUENTIAL_ACTS")
            for free in ("shell.create", "shell.rename", "shell.group",
                        "shell.group_create", "shell.reorder"):
                check(not commands.act_is_consequential(free),
                      f"{free} is FREE — reversible rows in shells.json")

            # ---- create ----------------------------------------------------
            section("shell.create — a registry command, reachable as an act")
            ack = c.act("shell.create", "r1", cwd=workdir, name="alpha")
            check(ack is not None and ack["ok"], "shell.create acks ok",
                  str(ack))
            sid = ack["data"]["id"] if ack and ack["ok"] else ""
            check(bool(sid) and reg.get_shell(sid) is not None,
                  "the shell is a real record in the registry", sid)
            rec = reg.get_shell(sid)
            if rec is not None:
                created_slugs.append(tmux.slug_of(rec.tmux_session))
            check(rec is not None and tmux.has_session(tmux.slug_of(rec.tmux_session)),
                  "and a real tmux session exists for it")
            check(rec is not None and rec.name == "alpha", "the given name stuck")
            check(rec is not None and rec.cwd == workdir, "created at the given cwd",
                  str(rec and rec.cwd))

            # ---- capture (query) -------------------------------------------
            section("shell.capture — a query, not an act")
            qr = c.query("shell.capture", "q1", id=sid)
            check(qr is not None and qr["ok"], "shell.capture returns ok", str(qr))
            check(qr is not None and isinstance(qr.get("data", {}).get("text"), str),
                  "capture returns pane text")

            # ---- rename ------------------------------------------------------
            section("shell.rename")
            ack = c.act("shell.rename", "r2", id=sid, name="renamed")
            check(ack is not None and ack["ok"], "shell.rename acks ok", str(ack))
            check(reg.get_shell(sid).name == "renamed", "the record is renamed")

            # ---- group: finds an existing group, refuses an unknown one -------
            section("shell.group — finds an existing group by name, refuses a miss")
            gc = c.act("shell.group_create", "r3pre", name="work")
            check(gc is not None and gc["ok"], "shell.group_create makes 'work'", str(gc))
            gid_pre = gc["data"]["id"] if gc and gc["ok"] else ""
            ack = c.act("shell.group", "r3", id=sid, group="Work")  # case-insensitive
            check(ack is not None and ack["ok"], "shell.group acks ok", str(ack))
            gid1 = ack["data"]["group"] if ack else ""
            check(bool(gid1) and gid1 == gid_pre,
                  "the existing group is found case-insensitively, not duplicated",
                  f"{gid1} == {gid_pre}")
            ack = c.act("shell.group", "r4", id=sid, group="work")  # repeat, still no dupe
            gid2 = ack["data"]["group"] if ack else ""
            check(gid1 == gid2, "the same group is reused rather than duplicated",
                  f"{gid1} == {gid2}")
            check(len(reg.list_groups()) == 1, "still exactly one group",
                  str(len(reg.list_groups())))
            ack = c.act("shell.group", "r5", id=sid, group="")
            check(ack is not None and ack["ok"] and ack["data"]["group"] == "",
                  "an empty group name ungroups")
            ack = c.act("shell.group", "r5x", id=sid, group="ghost-town")
            check(ack is not None and not ack["ok"],
                  "a name matching no group is refused, not auto-created", str(ack))
            check(ack is not None and not ack["ok"]
                  and "ghost-town" in ack["why"] and "work" in ack["why"],
                  "the refusal names the group that was typed and the known groups",
                  str(ack and ack.get("why")))

            # ---- group_create: a group with nothing in it yet -----------------
            section("shell.group_create — an empty group, no shell required")
            ack = c.act("shell.group_create", "r5b", name="solo")
            check(ack is not None and ack["ok"], "shell.group_create acks ok", str(ack))
            gid3 = ack["data"]["id"] if ack else ""
            check(bool(gid3) and reg.get_group(gid3) is not None
                  and reg.get_group(gid3).name == "solo",
                  "the group exists with no shells pointing at it", gid3)
            ack = c.act("shell.group_create", "r5c", name="Solo")  # case-insensitive
            check(ack is not None and ack["data"]["id"] == gid3,
                  "a repeat by name (any case) reuses it rather than duplicating")
            ack = c.act("shell.group_create", "r5d", name="  ")
            check(ack is not None and not ack["ok"], "a blank name is refused", str(ack))

            # ---- a second shell, then reorder ---------------------------------
            section("shell.reorder")
            ack2 = c.act("shell.create", "r6", cwd=workdir, name="beta")
            sid2 = ack2["data"]["id"] if ack2 and ack2["ok"] else ""
            check(bool(sid2), "a second shell was created")
            if sid2:
                created_slugs.append(tmux.slug_of(reg.get_shell(sid2).tmux_session))
            before = [r.id for r in sorted(reg.list_shells(), key=lambda r: r.sort_key)]
            check(before == [sid, sid2], "created in order", str(before))
            ack = c.act("shell.reorder", "r7", ids=[sid2, sid])
            check(ack is not None and ack["ok"], "shell.reorder acks ok", str(ack))
            after = [r.id for r in sorted(reg.list_shells(), key=lambda r: r.sort_key)]
            check(after == [sid2, sid], "the new order took", str(after))

            # ---- the cap -------------------------------------------------------
            section("shell.create refuses past the cap (assumption 10)")
            old_max = CFG.SHELL_MAX
            CFG.SHELL_MAX = 2
            ack = c.act("shell.create", "r8", cwd=workdir, name="one-too-many")
            check(ack is not None and not ack["ok"] and "cap" in ack["why"],
                  "creation past the cap is refused with the reason", str(ack))
            CFG.SHELL_MAX = old_max

            section("a dead record does not count toward the cap")
            running_now = sum(1 for r in reg.list_shells() if r.status == "running")
            ghost = reg.add_shell(name="ghost", tmux_session="vori-ghost-nosuch",
                                  cwd=workdir)
            reg._update_shell(ghost.id, lambda r: setattr(r, "status", "dead"))
            CFG.SHELL_MAX = running_now + 1
            ack = c.act("shell.create", "r8b", cwd=workdir, name="room-for-one")
            check(ack is not None and ack["ok"],
                  "creation succeeds when the only thing over the cap is a dead record",
                  str(ack))
            CFG.SHELL_MAX = old_max
            if ack and ack["ok"]:
                extra = reg.get_shell(ack["data"]["id"])
                if extra is not None:
                    created_slugs.append(tmux.slug_of(extra.tmux_session))
                c.act("shell.close", "r8c", id=ack["data"]["id"], confirm=True)
            reg.remove_shell(ghost.id)

            # ---- attach / binary echo / detach ----------------------------------
            section("shell.attach / keystrokes / shell.detach — client acts")
            ack = c.act("shell.attach", "r9", id=sid, cols=80, rows=24)
            check(ack is not None and ack["ok"], "shell.attach acks ok", str(ack))
            time.sleep(0.3)   # let the attach land before typing
            c.send_binary(shell_frame(SHELL_INPUT, sid, b"echo verbs-work\n"))
            got_echo = False
            end = time.time() + 8.0
            while time.time() < end and not got_echo:
                c.wait_for(lambda m: False, 0.3)
                got_echo = any(b"verbs-work" in p for p in c.binary)
            check(got_echo, "a keystroke sent as a binary frame comes back out "
                            "the pty as real output")
            ack = c.act("shell.detach", "r10", id=sid)
            check(ack is not None and ack["ok"], "shell.detach acks ok", str(ack))
            check(mgr.sync() and mgr.attachment_count() == 0,
                  "the manager shows nothing attached after detach")
            check(tmux.has_session(tmux.slug_of(reg.get_shell(sid).tmux_session)),
                  "and the tmux session survives the detach")

            # ---- resize (client act) --------------------------------------------
            section("shell.resize — a client act, coalesced by the manager")
            ack = c.act("shell.attach", "r11", id=sid, cols=80, rows=24)
            check(ack is not None and ack["ok"], "re-attached for the resize check")
            ack = c.act("shell.resize", "r12", id=sid, cols=100, rows=32)
            check(ack is not None and ack["ok"], "shell.resize acks ok", str(ack))
            mgr.sync()

            def geom() -> str:
                for s in tmux.list_sessions():
                    if s.name == reg.get_shell(sid).tmux_session:
                        return f"{s.cols}x{s.rows}"
                return "?"
            deadline = time.time() + 3.0
            while time.time() < deadline and geom() != "100x32":
                time.sleep(0.1)
            check(geom() == "100x32", "tmux's window actually resized", geom())
            c.act("shell.detach", "r13", id=sid)

            # ---- close: gated, then confirmed ------------------------------------
            section("shell.close needs confirmation, then kills the session")
            slug = tmux.slug_of(reg.get_shell(sid).tmux_session)
            ack = c.act("shell.close", "r14", id=sid)
            check(ack is not None and not ack["ok"]
                  and "needs_confirmation" in ack["why"],
                  "an unconfirmed close is refused", str(ack))
            check(tmux.has_session(slug), "the session is untouched by the refusal")
            ack = c.act("shell.close", "r15", id=sid, confirm=True)
            check(ack is not None and ack["ok"], "a confirmed close acks ok", str(ack))
            check(not tmux.has_session(slug), "the tmux session is actually gone")
            check(reg.get_shell(sid) is None,
                  "the record is removed (a deliberate close, not a crash)")

            # ---- errors on a shell that no longer exists ---------------------------
            section("verbs on a gone id fail cleanly, not silently")
            ack = c.act("shell.rename", "r16", id=sid, name="ghost")
            check(ack is not None and not ack["ok"] and "not_found" in ack["why"],
                  "rename on a removed shell reports not_found", str(ack))
            qr = c.query("shell.capture", "q2", id=sid)
            check(qr is not None and not qr["ok"]
                  and qr["error"]["code"] == "not_found",
                  "capture on a removed shell reports not_found", str(qr))

        finally:
            c.close()
            srv.stop()
            try:
                mgr.shutdown()
            except Exception:
                pass
            for slug in created_slugs:
                try:
                    tmux.kill(slug)
                except Exception:
                    pass

    relay.stop()
    release(SOCK)          # server, socket file and watchdog, deterministically
    CFG.STATE_STORE = False
    runtime.reset()
    n = CHECKS[0]
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    for f in FAILS:
        print(f"    \033[31m✗\033[0m {f}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
