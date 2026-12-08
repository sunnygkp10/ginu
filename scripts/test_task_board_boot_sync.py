"""boardresync — a browser attached before `WorkerPool` finishes booting must
still end up showing what `taskctl list` shows, with no manual resync.

Reported live: the tasks board rendered empty while the backend genuinely
held 11 queued tasks; clicking "resync" (MachineChip) fixed it. The state
server (`vori/state/server.py`) starts accepting connections in
`Session.start()` well before `WorkerPool()` is constructed — model loads
alone measured ~26s in between (`session.py`'s own comment on the gap). A
browser that reconnects in that window attaches to the relay while `agents`
still sits at its version-0 default.

`WorkerPool.__init__` then seeds the slice from the on-disk registry
(`vori/workers.py`, the `existing = {...}` seed). The store's version bumps
either way — `Store.mutate` always increments — but the relay only learns of
a change from the BUS (`store.py`'s own docstring), and the seed call used to
pass no `kind=`, so `Writer.update` never published anything. An
already-attached client's claimed version stayed behind the store's real one
forever, with nothing to trigger a catch-up patch until some unrelated task
activity happened to touch the slice again — for a queue nobody had run yet,
that could be never. Fixed by giving the seed a `kind=` like every other
writer on this slice.

The assertion below is pinned at the user-visible surface on purpose: what a
real WebSocket client actually receives, compared against `pool.listing()`
(`taskctl list`'s own call), not an internal event-kind check — a green bus
event proves nothing if the relay still forwarded the wrong bytes.

    python scripts/test_task_board_boot_sync.py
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

CFG.WORKER_WORKTREES = False        # no git in this test
CFG.WORKER_PERMISSIONS = False
CFG.STATE_STORE = True

from vori import tasklog, tasks, workers  # noqa: E402

tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")

from vori.state import runtime, ws  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import StateServer  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


class TestClient:
    """Same minimal RFC 6455 client `test_state_server.py` uses."""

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

    def recv(self, timeout: float = 3.0) -> dict | None:
        self.sock.settimeout(timeout)
        try:
            opcode, payload = next(self._iter)
            return json.loads(payload.decode())
        except (StopIteration, OSError):
            return None

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def main() -> int:
    print("\n\033[1mtask board boot sync (boardresync)\033[0m\n")
    with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as web:
        with open(os.path.join(web, "index.html"), "w") as f:
            f.write("<title>vori</title>")

        runtime.reset()
        rt = runtime.get()
        relay = Relay(rt)
        srv = StateServer(rt, relay, port=0, web_root=web)

        store = tasks.TaskStore(root=os.path.join(td, "tasks"))
        for i in range(11):
            store.save(tasks.TaskRecord(label=f"q{i}", status=tasks.QUEUED,
                                        title=f"task {i}"))

        try:
            # the realistic ordering: the browser is already attached to
            # the relay before the pool exists — `session.py` starts the
            # state server long before `WorkerPool()` runs
            c = TestClient(srv.port)
            c.send({"type": "have", "versions": {}})
            hello = c.recv()
            check(hello is not None and hello["state"]["agents"]["agents"] == {},
                  "a client that connects before the pool boots gets an empty hello (expected — nothing exists yet)")

            pool = workers.WorkerPool(on_event=lambda *a: None, store=store)

            # no manual resync: just wait for the relay's ordinary coalesce
            # flush, the same thing a live connection gets for any other
            # task event.
            #
            # `agents` is one of the three slices `vori/state/parts.py`
            # splits, and since PART_MAX came down to 8 KB (0bb7e941) these
            # eleven records arrive as two frames rather than one. So stage
            # them the way a real client does — `connection.ts`'s
            # `this.parts` map, applied once `part` reaches `parts` — and
            # not "whatever was in the first frame", which is a naive client
            # this test is the only one of.
            board: dict = {}
            want = 1
            got = 0
            while got < want:
                frame = c.recv(timeout=2.0)
                if frame is None:
                    break
                if not (frame.get("type") == "patch"
                        and frame.get("slice") == "agents"):
                    continue
                want = frame.get("parts", 1)
                got = frame.get("part", 1)
                board.update(frame.get("data", {}).get("agents", {}))

            board_labels = sorted(board.keys())
            taskctl_labels = sorted(r["label"] for r in pool.listing())
            check(bool(board_labels),
                  "the already-attached client receives a catch-up patch with no manual resync")
            check(board_labels == taskctl_labels and len(taskctl_labels) == 11,
                  f"the board matches taskctl list ({len(board_labels)} of "
                  f"{len(taskctl_labels)} tasks)")
        finally:
            c.close()
            srv.stop()
            relay.stop()
            rt.stop()
            tasks._record_saved.clear()
            tasks.on_record_removed = None
            CFG.STATE_STORE = False
            runtime.reset()

    n = 3
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
