#!/usr/bin/env python3
"""Extensions, end to end, through the doors a person actually uses.

This drives the SESSION's own wiring (`Session._work_start`) over a real
StateServer and a real websocket client — modelled on
`scripts/test_work_e2e.py`, and here for the same reason it is: the whole
class of bug being fixed is that the area `register()` functions were
called by *tests* and by nothing else, so the suite was green while a real
boot had an empty index and empty screens. A unit test that calls
`boot.wire()` itself would reproduce exactly that mistake. Nothing below
calls `wire()`, `register()` or `register_area` — the session does, or the
checks fail.

What it pins, all of it user-visible:

  - `ext list` (the model's door, `Session._ext_verb`) answers with the
    six system agents after boot, and `ext show` finds one
  - `hello` carries the `extensions` slice, populated: agent rows, and
    per-kind counts from six different areas at once
  - `ext_activity` is served too — the second slice, claimed and written
  - creating a surface through `ext surface create` pushes an `extensions`
    patch carrying it, so the screen follows the vault instead of showing
    the state of boot
  - `CFG.TRIGGERS` decides the beat: the session starts the engine, and it
    is the process's one engine

Run:  .venv/bin/python scripts/test_extensions_boot_e2e.py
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

    def recv(self, timeout: float = 5.0) -> dict | None:
        self.sock.settimeout(timeout)
        try:
            _op, payload = next(self._iter)
            return json.loads(payload.decode())
        except (StopIteration, OSError):
            return None

    def send(self, obj: dict) -> None:
        self.sock.sendall(self.ws.encode_text(json.dumps(obj), mask=True))

    def until(self, pred, timeout: float = 5.0) -> dict | None:
        end = time.time() + timeout
        while time.time() < end:
            f = self.recv(max(0.1, end - time.time()))
            if f is None:
                return None
            if pred(f):
                return f
        return None

    def patch(self, slice_name: str, timeout: float = 5.0) -> dict | None:
        first = self.until(
            lambda m: m.get("type") == "patch" and m.get("slice") == slice_name,
            timeout)
        if not first or "parts" not in first:
            return first
        # A slice over the frame limit arrives in parts (state/parts.py):
        # level-1 maps split by key and lists by position. Join them the way
        # the client does, so a check reads the whole slice, not part 1.
        data = dict(first["data"])
        for _ in range(first["parts"] - 1):
            nxt = self.until(
                lambda m: m.get("type") == "patch" and m.get("slice") == slice_name
                and m.get("version") == first["version"], timeout)
            if nxt is None:
                return None
            for key, value in nxt["data"].items():
                if isinstance(value, dict) and isinstance(data.get(key), dict):
                    data[key] = {**data[key], **value}
                elif isinstance(value, list) and isinstance(data.get(key), list):
                    data[key] = data[key] + value
                else:
                    data[key] = value
        return {**first, "data": data}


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
            kw.setdefault("seed", False)
            return real_boot(cls, **kw)
        MemorySystem.boot = classmethod(boot)

        CFG.VAULT = True
        CFG.VERIFY = False
        CFG.WORKDIR = tmp
        CFG.STATE_STORE = True
        CFG.STATE_DIR = os.path.join(tmp, "state")   # never the real ~/.vori/state
        # On for the boot below, so the session's own `start_triggers()` is
        # the thing under test — then stopped immediately, before anything
        # here creates a trigger definition. No tick is 20s away from a
        # test that runs in two.
        CFG.TRIGGERS = True
        memmeta.NOTES_DIR = os.path.join(tmp, "notes")
        memmeta.PRIMERS_DIR = os.path.join(tmp, "primers")
        runtime.reset()
        rt = runtime.get()
        w_sess = rt.claim("session")
        memmeta.reindex()
        relay = Relay(rt)
        with open(os.path.join(tmp, "index.html"), "w") as f:
            f.write("<title>vori</title>")
        srv = StateServer(rt, relay, port=0, web_root=tmp)

        sess = Session.__new__(Session)
        sess._pool = None
        sess._verb_server = None
        sess._review = None
        sess._state_server = srv
        sess._state_session = w_sess
        sess._resume_project = ""
        events = []
        from vori import ui as _ui
        _orig_event = _ui.event
        _ui.event = lambda kind, text, *a, **k: events.append(text)
        try:
            Session._work_start(sess, rt)
        finally:
            _ui.event = _orig_event

        from vori import triggers as engine
        from vori.extensions import boot as ext_boot

        print("the boot")
        check("the vault booted, fully",
              any("vault:" in e and "partial" not in e for e in events),
              " | ".join(events))
        check("the session holds the extensions handle", sess._extensions is not None)
        check("…and nothing refused to register",
              sess._extensions is not None and not sess._extensions.failed,
              str(getattr(sess._extensions, "failed", None)))
        check("…and every area in the boot list registered",
              sess._extensions is not None
              and sess._extensions.registered == ext_boot.AREA_MODULES,
              str(getattr(sess._extensions, "registered", None)))

        print("\nthe trigger beat — the session's decision, on CFG.TRIGGERS")
        check("the session started the engine",
              sess._extensions is not None and sess._extensions.engine is not None)
        check("…and it is the process's one engine",
              engine.engine() is not None
              and engine.engine() is sess._extensions.engine)
        check("…and its thread is alive",
              engine.engine() is not None and engine.engine().alive())
        ext_boot.stop_triggers()
        check("stopping it is the session's teardown path, and it joins",
              engine.engine() is None)

        print("\nthe model's door — `ext list` / `ext show`")
        listed = Session._ext_verb(sess, {"action": "list"})
        check("ext list answers ok", listed.get("ok") is True, json.dumps(listed)[:200])
        items = listed.get("items") or []
        check("…with items at all — this is the whole bug: an unassembled "
              "session answered with an empty list", bool(items),
              json.dumps(listed)[:200])
        agents = [i for i in items if i.get("kind") == "agent"]
        check("…including the vault's six system agents", len(agents) == 6,
              str([i.get("slug") for i in agents]))
        kinds_seen = {i.get("kind") for i in items}
        check("…and the vocabulary example the skeleton seeds, so more than "
              "one area is answering", "vocab" in kinds_seen, str(sorted(kinds_seen)))
        one = sorted(a["slug"] for a in agents)[0] if agents else ""
        shown = Session._ext_verb(sess, {"action": "show", "ref": f"agent:{one}"})
        check(f"ext show agent:{one} finds it", shown.get("ok") is True,
              json.dumps(shown)[:200])
        check("…and it is the same item", (shown.get("item") or {}).get("slug") == one,
              json.dumps(shown)[:200])
        filtered = Session._ext_verb(sess, {"action": "list", "kind": "surface"})
        check("ext list --kind surface is a real (empty) answer, not a "
              "missing kind", filtered.get("ok") is True and filtered.get("items") == [],
              json.dumps(filtered)[:200])

        print("\nthe browser's door — the extensions slice over the socket")
        c = Client(srv.port)
        c.send({"type": "have", "versions": {}})
        hello = c.until(lambda m: m.get("type") == "hello")
        # Snapshot the index's own cost in the same instant the hello is
        # captured. Waiting until B5 below calls this: the checks between
        # here and there take real wall-clock time, and the vault is live
        # under them — `index.counts()` is a view that re-reads it every
        # call (see index.py's `register_kind`), so a snapshot taken later
        # would be comparing the hello against a vault that had moved on,
        # not against what the hello actually saw.
        from vori.extensions import index as ext_index_mod
        expected_at_hello = ext_index_mod.counts()
        check("hello arrives", hello is not None)
        root = hello.get("root", {}) if hello else {}
        check("hello carries the extensions slice", "extensions" in root,
              str(sorted(root)))
        check("…and ext_activity, the second one", "ext_activity" in root,
              str(sorted(root)))
        ext = (hello.get("state") or {}).get("extensions") or {} if hello else {}
        if not ext and hello and "extensions" in (hello.get("follows") or {}):
            # Over the frame limit, so it rides BEHIND the hello in parts
            # (state/parts.py) and `follows` names it; join them.
            ext = (c.patch("extensions") or {}).get("data") or {}
        check("the slice carries the agent rows — this is the Agents screen "
              "not being empty", len(ext.get("agents") or []) == 6,
              json.dumps(ext.get("agents"))[:200])
        row = (ext.get("agents") or [{}])[0]
        for key in ("kind", "slug", "name", "use_when", "enabled", "products",
                    "system", "source", "modified", "update_available",
                    "auto_update", "updated_at"):
            check(f"…a row carries {key}", key in row, str(sorted(row)))
        counts = ext.get("counts") or {}
        check("counts is merged across the areas, not one area's",
              {"agent", "workflow", "surface", "integration", "trigger",
               "skill"} <= set(counts), json.dumps(counts))
        check("…and the agent count is real", counts.get("agent") == 6,
              json.dumps(counts))
        print("\nB5 — the assembled index's own cost reaches the wire, not just each "
              "area's row count")
        check("index_chars is on the counts map, matching index.counts() "
              "at the same moment",
              counts.get("index_chars") == expected_at_hello["index_chars"],
              json.dumps(counts))
        check("…rows_chars too",
              counts.get("rows_chars") == expected_at_hello["rows_chars"],
              json.dumps(counts))
        check("…and capped, so a capped index is never silently capped",
              counts.get("capped") == expected_at_hello["capped"],
              json.dumps(counts))
        # What made the three above red for months, and the reason it was
        # never a compose-ordering bug: `_work_start` seeds system triggers
        # (the dreamer's two, the update check's one) AFTER `wire()` has
        # published, writing the files itself and committing them straight
        # through git — so the writer's post-commit hook never fired and
        # the slice kept boot's body while `index.counts()` had moved on.
        on_wire = [t.get("slug") for t in (ext.get("triggers") or [])]
        in_vault = [t.get("slug") for t in ext_index_mod.list("trigger")]
        check("…and every trigger seeded after wire() is on the wire too — "
              "a bootstrap-exception write must re-publish itself",
              sorted(on_wire) == sorted(in_vault)
              and counts.get("trigger") == len(in_vault),
              f"wire={sorted(on_wire)} vault={sorted(in_vault)} "
              f"count={counts.get('trigger')}")
        check("the vocabulary area contributed too",
              bool((ext.get("vocabulary") or {}).get("entries")),
              json.dumps(ext.get("vocabulary"))[:200])

        print("\nthe slice follows the vault, not the state of boot")
        made = Session._ext_verb(sess, {
            "action": "surface-create",
            "fields": {"name": "Ticket Report",
                       "use_when": "reporting on several tickets at once"}})
        check("ext surface create acks ok", made.get("ok") is True,
              json.dumps(made)[:300])
        patch = c.patch("extensions")
        check("an extensions patch follows the commit", patch is not None)
        body = (patch or {}).get("data", {})
        surfaces = body.get("surfaces") or []
        check("…carrying the new surface",
              any(s.get("slug") == "ticket-report" for s in surfaces),
              json.dumps(surfaces)[:200])
        check("…and the recount", (body.get("counts") or {}).get("surface") == 1,
              json.dumps(body.get("counts")))
        moved = ext_index_mod.counts()
        after_counts = body.get("counts") or {}
        check("…and index_chars still rides along on a later refresh, not "
              "just at boot", after_counts.get("index_chars"),
              json.dumps(after_counts))
        # The staleness guard. A truthy `index_chars` stays truthy when the
        # number is a pass behind, so it can never go red on the bug it is
        # named for. These two can: the new surface is a routable row, so
        # the cost MUST have grown, and it must be the cost of the index
        # this pass composed — not the one before it.
        check("…and it MOVED — a cost one pass behind would still be the "
              "boot number",
              isinstance(after_counts.get("index_chars"), int)
              and after_counts["index_chars"] > counts.get("index_chars", 0)
              and after_counts.get("rows_chars", 0) > counts.get("rows_chars", 0),
              f"boot={counts.get('index_chars')}/{counts.get('rows_chars')} "
              f"now={after_counts.get('index_chars')}/"
              f"{after_counts.get('rows_chars')}")
        check("…and it is this pass's index, measured exactly",
              after_counts.get("index_chars") == moved["index_chars"]
              and after_counts.get("rows_chars") == moved["rows_chars"]
              and after_counts.get("capped") == moved["capped"],
              f"wire={json.dumps(after_counts)} live={json.dumps(moved)}")
        check("…while the agents are still there — a refresh recomposes "
              "every area, it does not replace the body with one of them",
              len(body.get("agents") or []) == 6,
              str(len(body.get("agents") or [])))
        after = Session._ext_verb(sess, {"action": "list", "kind": "surface"})
        check("and `ext list --kind surface` now finds it",
              any(i.get("slug") == "ticket-report"
                  for i in (after.get("items") or [])),
              json.dumps(after)[:200])

        print("\nthe model's REAL door — the same verbs over the socket")
        # Everything above called `Session._ext_verb` as a bare method,
        # which is why this file was green through a session where the
        # verb was never hung on the socket at all. `_work_start` runs
        # before `_start_workers` builds the `VerbServer`, so its
        # `if self._verb_server is not None` guard was always false in
        # production and `taskctl ext …` answered "extensions are not open
        # this session" in every shipped build. Below is the production
        # order, and then a real JSON line over a real unix socket.
        check("with no socket yet, _work_start could not wire ext — this is "
              "the production order, and the reason a second call exists",
              sess._verb_server is None)

        from vori import ipc, workers as workers_mod
        scratch_sock = os.path.join(tmp, "run", "session.sock")
        # NEVER the real ~/.vori/run/session.sock: `VerbServer.start()`
        # unlinks the path it binds, and the live session owns that one.
        orig_sock, workers_mod.SOCKET_PATH = workers_mod.SOCKET_PATH, scratch_sock
        vs = workers_mod.VerbServer(None)
        try:
            sess._verb_server = vs               # what _start_workers builds
            Session._wire_vault_verbs(sess)      # what run() does right after
            vs.start()
            s = ipc.connect(scratch_sock, timeout=5)
            s.sendall(json.dumps({"verb": "ext", "action": "list"}).encode() + b"\n")
            raw = s.makefile("r").readline()
            s.close()
            reply = json.loads(raw or "{}")
        finally:
            vs.stop()
            workers_mod.SOCKET_PATH = orig_sock
        check("`ext list` over the socket answers ok", reply.get("ok") is True,
              json.dumps(reply)[:300])
        check("…with the vault's items on it, not an empty list",
              len([i for i in (reply.get("items") or [])
                   if i.get("kind") == "agent"]) == 6,
              json.dumps(reply)[:300])

        print("\n…and the boot actually makes that second call")
        # The check above proves the wiring works when called; this one
        # proves the boot calls it, and calls it AFTER the pool exists.
        # Without it, deleting the call from `run()` leaves this file green
        # while the socket goes dead again.
        import inspect
        src = inspect.getsource(Session.start)
        starts = src.find("self._start_workers()")
        wires = src.find("self._wire_vault_verbs()")
        check("start() wires the vault verbs", wires != -1)
        check("…after _start_workers, which is the whole fix",
              starts != -1 and wires > starts, f"start={starts} wire={wires}")

        CFG.TRIGGERS = False

    print(f"\n{'FAILED' if FAILED else 'all good'}"
          + (f" — {FAILED} check(s)" if FAILED else ""))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
