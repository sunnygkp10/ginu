#!/usr/bin/env python3
"""The Work section end to end, through the doors the browser uses.
This drives the SESSION's own wiring (`Session._work_start`) over a real
StateServer and a real websocket client — not the demo server, not the
Work class directly — because the failure lived exactly in
the wiring: the verbs committed to the vault while the screen never got
the slice. Guards:

  - hello lists the `projects` slice and the work acts + queries
  - `act product_create` acks ok AND a `patch` for `projects` follows
    carrying the product (the screen's whole reason to redraw)
  - artifact_add / project_create / set_active / delete each land and
    each pushes the slice
  - `query work.list` answers with the same estate

Run:  .venv/bin/python scripts/test_work_e2e.py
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
import zlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class Client:
    def __init__(self, port: int):
        from vori.state import ws
        self.ws = ws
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
        self._n = 0

    def send(self, obj: dict) -> None:
        self.sock.sendall(self.ws.encode_text(json.dumps(obj), mask=True))

    def recv(self, timeout: float = 5.0) -> dict | None:
        self.sock.settimeout(timeout)
        try:
            _op, payload = next(self._iter)
            return json.loads(payload.decode())
        except (StopIteration, OSError):
            return None

    def until(self, pred, timeout: float = 5.0) -> dict | None:
        end = time.time() + timeout
        while time.time() < end:
            f = self.recv(max(0.1, end - time.time()))
            if f is None:
                return None
            if pred(f):
                return f
        return None

    def act(self, act_name: str, **params) -> dict:
        self._n += 1
        rid = f"r{self._n}"
        self.send({"type": "act", "act": act_name, "rid": rid, **params})
        f = self.until(lambda m: m.get("type") == "ack" and m.get("rid") == rid)
        return f or {"ok": False, "why": "no ack"}

    def query(self, query_name: str, **params) -> dict:
        self._n += 1
        qid = f"q{self._n}"
        self.send({"type": "query", "id": qid, "name": query_name, "params": params})
        f = self.until(lambda m: m.get("type") == "result" and m.get("id") == qid)
        return f or {"ok": False}

    def patch(self, slice_name: str, timeout: float = 5.0) -> dict | None:
        return self.until(lambda m: m.get("type") == "patch" and m.get("slice") == slice_name, timeout)


def main() -> int:
    import numpy as np

    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        from vori.config import CFG
        from vori.memory.system import MemorySystem
        from vori.session import VoiceSession as Session
        from vori.state import memmeta, runtime
        from vori.state.relay import Relay
        from vori.state.server import StateServer

        # a hermetic encoder, as the demo uses: no model download in a test
        class Bag:
            status = "ready"

            def encode(self, texts):
                out = np.zeros((len(texts), 64))
                for i, t in enumerate(texts):
                    for tok in t.lower().split():
                        out[i, zlib.crc32(tok.encode()) % 64] += 1.0
                return out / (np.linalg.norm(out, axis=1, keepdims=True) + 1e-12)

        real_boot = MemorySystem.boot.__func__

        def boot(cls, **kw):
            kw.setdefault("encoder", Bag())
            kw.setdefault("model_name", "test-bag")
            kw.setdefault("skip_lock", True)
            return real_boot(cls, **kw)
        MemorySystem.boot = classmethod(boot)

        CFG.VAULT = True
        # the artifacts below name a host that doesn't exist; this suite is
        # about the acts and the slice, so nothing here goes near a socket.
        # Verification's own suite is scripts/test_verify.py.
        CFG.VERIFY = False
        # Boot also searches the workdir's parent for sibling repositories.
        # Nest it so artifact_add never scans the machine's shared temp
        # directory (or times out behind unrelated tests' repositories).
        workdir = pathlib.Path(tmp) / "workspace"
        workdir.mkdir()
        CFG.WORKDIR = str(workdir)
        CFG.STATE_STORE = True
        CFG.STATE_DIR = os.path.join(tmp, "state")   # never the real ~/.vori/state
        # memmeta.NOTES_DIR/PRIMERS_DIR are plain module constants, not
        # gated by VORI_HOME above — left alone, reindex() below reads the
        # real ~/.vori/notes and ~/.vori/primers (test_state_memmeta.py
        # patches these the same way for the same reason).
        memmeta.NOTES_DIR = os.path.join(tmp, "notes")
        memmeta.PRIMERS_DIR = os.path.join(tmp, "primers")
        runtime.reset()
        rt = runtime.get()
        w_sess = rt.claim("session")
        # the session claims memory_meta through memmeta BEFORE the vault
        # boots — the exact order that broke
        memmeta.reindex()
        relay = Relay(rt)
        with open(os.path.join(tmp, "index.html"), "w") as f:
            f.write("<title>vori</title>")
        srv = StateServer(rt, relay, port=0, web_root=tmp)

        # the session's own wiring, on a bare Session shell
        from vori import outbound as outbound_mod
        sess = Session.__new__(Session)
        sess._pool = None
        sess._verb_server = None
        sess._review = None
        sess._state_server = srv
        sess._state_session = w_sess
        sess._resume_project = ""
        # `_stream_done(judgement=True)` pushes an announced receipt — the
        # register test below needs a real queue to push it onto, same as
        # a live session has by the time the browser's door is open.
        sess._outbound = outbound_mod.OutboundQueue()
        events = []
        from vori import ui as _ui
        _orig_event = _ui.event
        _ui.event = lambda kind, text, *a, **k: events.append(text)
        try:
            Session._work_start(sess, rt)
        finally:
            _ui.event = _orig_event

        print("the boot")
        check("the vault booted, fully", any("vault:" in e and "partial" not in e for e in events), " | ".join(events))
        check("the session holds the Work handle", sess._work is not None)
        check("the projects pen is claimed", sess._state_projects is not None)
        check("Work can reach the attention slice — a rotted artifact has a "
              "way to be noticed", sess._work.on_attention is not None)
        check("…and re-verification rides the dreamer's pass, not a loop of "
              "its own",
              any(name == "verify-artifacts"
                  for name, _fn in sess._memory.dreamer.chores),
              str([n for n, _ in sess._memory.dreamer.chores]))

        print("the landing (home brief 10r)")
        sess._landing = True
        w_sess.update(lambda d: d.update(landing=True), kind="session_changed")
        Session._leave_landing(sess)
        snap, _v = rt.snapshot("session")
        check("the first door flips landing off in the slice", snap.get("landing") is False)
        check("…and never back on: a second call is a no-op", (Session._leave_landing(sess), sess._landing)[1] is False)

        print("the browser's door")
        c = Client(srv.port)
        c.send({"type": "have", "versions": {}})
        hello = c.until(lambda m: m.get("type") == "hello")
        check("hello arrives", hello is not None)
        root = hello.get("root", {}) if hello else {}
        check("hello lists the projects slice", "projects" in root, str(sorted(root)))
        acts = set(hello.get("acts") or []) if hello else set()
        for a in ("product_create", "project_create", "artifact_add", "artifact_edit",
                  "artifact_delete", "project_edit", "archive", "delete", "set_active",
                  "stage_review", "note_edit", "project_status"):
            check(f"hello advertises {a}", a in acts)
        queries = set(hello.get("queries") or []) if hello else set()
        for q in ("work.list", "work.read", "work.artifact_read", "work.delete_preview",
                  "work.locate", "docs.list", "docs.get"):
            check(f"hello advertises {q}", q in queries)

        print("create a product, watch the slice")
        ack = c.act("product_create", name="billing-core", description="Everything the payments team owns.")
        check("product_create acks ok", ack.get("ok") is True, json.dumps(ack))
        check("…with the slug", (ack.get("data") or {}).get("result") == "billing-core", json.dumps(ack))
        patch = c.patch("projects")
        check("a projects patch follows", patch is not None)
        prods = (patch or {}).get("data", {}).get("products", [])
        check("…carrying the product", any(p.get("slug") == "billing-core" for p in prods), json.dumps(prods)[:200])

        ack = c.act("artifact_add", product="billing-core", kind="repo", identity="git@corp:payments/billing-core")
        check("artifact_add acks ok", ack.get("ok") is True, json.dumps(ack))
        patch = c.patch("projects")
        arts = next((p["artifacts"] for p in (patch or {}).get("data", {}).get("products", []) if p["slug"] == "billing-core"), [])
        check("…and the slice shows the artifact", any(a["identity"] == "git@corp:payments/billing-core" for a in arts))

        ack = c.act("project_create", name="payments retry migration", product="billing-core", problem="Retries double-charge.")
        check("project_create acks ok", ack.get("ok") is True, json.dumps(ack))
        patch = c.patch("projects")
        projs = (patch or {}).get("data", {}).get("projects", [])
        check("…and the slice shows the project", any(p["slug"] == "payments-retry-migration" for p in projs))

        ack = c.act("set_active", project="payments retry")
        check("set_active by name acks ok", ack.get("ok") is True, json.dumps(ack))
        patch = c.patch("projects")
        check("…and the slice carries active", (patch or {}).get("data", {}).get("active") == "payments-retry-migration")

        res = c.query("work.list")
        check("query work.list answers the same estate", res.get("ok") and res["data"]["active"] == "payments-retry-migration"
              and len(res["data"]["products"]) == 1)

        res = c.query("work.locate", paths=[os.getcwd() + "/vori"])
        got = (res.get("data") or {}).get("roots", {}).get(os.getcwd() + "/vori", {})
        check("query work.locate finds the enclosing git root of a path",
              res.get("ok") and got.get("root") == os.path.realpath(os.getcwd()), json.dumps(res)[:200])
        check("…and answers a product name only when Work maps the path", got.get("product") == "")

        print("project outcomes through the browser's door")
        ack = c.act("project_status", slug="payments-retry-migration", status="complete")
        check("complete acks ok", ack.get("ok") is True, json.dumps(ack))
        state = (c.patch("projects") or {}).get("data", {})
        check("…and clears active context in the slice", state.get("active") == "")
        check("…and publishes the explicit outcome", any(
            p["slug"] == "payments-retry-migration" and p["status"] == "complete"
            for p in state.get("projects", [])))
        check("…and removes the project from the product's open count", any(
            p["slug"] == "billing-core" and p["projects_open"] == 0
            for p in state.get("products", [])))
        ack = c.act("project_status", slug="payments-retry-migration", status="active")
        check("reopen acks ok", ack.get("ok") is True, json.dumps(ack))
        state = (c.patch("projects") or {}).get("data", {})
        check("…and restores active work without selecting voice context", state.get("active") == ""
              and any(p["status"] == "active" for p in state.get("projects", [])))

        print("the owned-work register's remove control, through the browser's door")
        from vori import streams as streams_mod
        own = Session._stream_own(sess, "write the beach report", done_when="posted")
        check("a loose stream can be owned directly (setup)", own.get("ok") is True, json.dumps(own))
        own_slug = own["slug"]
        ack = c.act("stream_done", name="write the beach report")
        check("stream_done acks ok", ack.get("ok") is True, json.dumps(ack))
        check("…and it is recorded as the user's click, not the session's judgement",
              ack.get("data", {}).get("judgement") is False and ack.get("data", {}).get("actor") == "user")
        patch = c.patch("projects")
        row = next((s for s in (patch or {}).get("data", {}).get("streams", [])
                    if s.get("slug") == own_slug), None)
        check("…and the projects slice patches with the row now 'done', so the "
              "screen never has to poll for the removal",
              (row or {}).get("state") == "done", str(row))
        found = next((s for s in streams_mod.all() if s.slug == own_slug), None)
        check("…and the record is closed, not removed — 0035 keeps the slug",
              found is not None and found.state == streams_mod.DONE,
              str(found))
        check("…and the session is never told it decided that itself",
              not any("judgement" in i.text for i in sess._outbound.snapshot()))
        ack = c.act("stream_done", name="  ")
        check("…and a blank name refuses instead of closing the active stream",
              ack.get("ok") is False, json.dumps(ack))
        ack = c.act("stream_done", name="no such stream")
        check("closing an unknown name refuses rather than doing nothing quietly",
              ack.get("ok") is False, json.dumps(ack))

        ack = c.act("delete", scope="projects/payments-retry-migration")
        check("delete acks ok", ack.get("ok") is True, json.dumps(ack))
        patch = c.patch("projects")
        check("…and the slice drops it", not any(p["slug"] == "payments-retry-migration"
                                                for p in (patch or {}).get("data", {}).get("projects", [])))
        c.close = getattr(c, "close", None)
        c.sock.close()
        srv.stop() if hasattr(srv, "stop") else None

    print(f"\n  {'all passed' if not FAILED else f'{FAILED} failed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
