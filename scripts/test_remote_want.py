#!/usr/bin/env python3
"""`want` / `want_ack` / `features: scoped` / proto 4 (on-demand remote T9).

Driven through `StateServer.handle_message` with fake clients, the pattern
test_state_server.py uses for the lazy-attach glue.

    python scripts/test_remote_want.py
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import time

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)
sys.path.insert(0, ROOT)

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori.remote import priority  # noqa: E402
from vori.state import runtime, ws  # noqa: E402
from vori.state import server as servermod  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import StateServer  # noqa: E402

assert os.path.realpath(servermod.__file__).startswith(os.path.realpath(ROOT))

FAILS: list[str] = []


def check(what, ok):
    print(("  ok  " if ok else "FAIL  ") + what)
    if not ok:
        FAILS.append(what)


class FakeSender:
    def __init__(self):
        self.marks, self.pulls = [], []

    def set_view(self, *a): pass
    def set_resolver(self, r): pass
    def pull(self, name, entity=None): self.pulls.append(name)
    def set_want_tails(self, tails): self.tails = list(tails)
    def tail_prio(self, label): return dict(getattr(self, "tails", [])).get(label)
    def _mark_slice(self, name, have, entity=None): self.marks.append((name, have))


class Phone:
    is_remote = True
    scopable = True

    def __init__(self):
        self.sender = FakeSender()
        self.sent = []

    def send_frame(self, f): self.sent.append(f)

    def acks(self): return [f["seq"] for f in self.sent if f["type"] == "want_ack"]


def say(srv, client, handle, **msg):
    return srv.handle_message(client, ws.TEXT, json.dumps(msg).encode(), handle)


def want(seq, slices=(), tails=(), visible=True):
    return {"type": "want", "seq": seq, "slices": list(slices),
            "tails": list(tails), "visible": visible}


runtime.reset()
rt = runtime.get()
from vori.state import schema  # noqa: E402
writers = {n: rt.claim(n) for n in schema.SLICES}
writers["agents"].update(lambda d: d["agents"].__setitem__("t1", {"label": "t1"}))
writers["projects"].update(lambda d: d.update(projects=[{"slug": "p1", "name": "one"}]))
relay = Relay(rt)
with tempfile.TemporaryDirectory() as web:
    open(os.path.join(web, "index.html"), "w").write("<title>v</title>")
    srv = StateServer(rt, relay, port=0, web_root=web)
    srv._complain = lambda m: None

    def hello(c):
        return next(f for f in c.sent if f["type"] == "hello")

    print("\nflag off (the default): nothing is scoped")
    check("REMOTE_SCOPED_PUSH defaults to false", CFG.REMOTE_SCOPED_PUSH is False)
    c = Phone()
    h = say(srv, c, None, type="have", versions={}, proto=4, view={"surface": "home"})
    check("no `features` advertised", "features" not in hello(c))
    check("old path: background pulled", ("agents" in c.sender.pulls))
    say(srv, c, h, **want(1, ["agents"]))
    check("a want is ignored and not acked", c.acks() == [])
    srv.client_gone(c, h)

    CFG.REMOTE_SCOPED_PUSH = True
    try:
        print("\nflag on: who is scoped")
        c = Phone()
        h = say(srv, c, None, type="have", versions={}, proto=3, view={"surface": "home"})
        check("proto 3 is not scoped", "features" not in hello(c))
        srv.client_gone(c, h)

        class Desktop(Phone):
            is_remote = False
            scopable = False
        d = Desktop()
        h = say(srv, d, None, type="have", versions={}, proto=4)
        check("a non-sender / non-scopable client is never scoped",
              "features" not in hello(d) and "agents" in hello(d)["state"]
              or any(f.get("slice") == "agents" for f in d.sent))
        say(srv, d, h, **want(1, []))
        check("…its want is dropped", d.acks() == [])
        srv.client_gone(d, h)

        class Bare:                       # a carrier without a sender
            is_remote = True
            scopable = True
            sent = []
            def send_frame(self, f): self.sent.append(f)
        b = Bare(); b.sent = []
        h = say(srv, b, None, type="have", versions={}, proto=4)
        check("scopable but no PeerSender: unscoped",
              "features" not in next(f for f in b.sent if f["type"] == "hello"))
        srv.client_gone(b, h)

        print("\nproto 4 hello")
        c = Phone()
        h = say(srv, c, None, type="have", versions={}, proto=4,
                view={"surface": "home"})
        hl = hello(c)
        check("features: [scoped]", hl.get("features") == ["scoped"])
        check("hello carries always-on only (no agents/projects)",
              "agents" not in hl["state"] and "projects" not in hl["state"]
              and "agents_live" in hl["state"] and "session" in hl["state"])
        check("background not pulled for a scoped client", c.sender.pulls == [])
        check("`root` still names every slice", "agents" in hl["root"])

        print("\nwant: apply, ack, ordering")
        say(srv, c, h, **want(5, ["agents"]))
        check("acked", c.acks() == [5])
        check("newly-in-interest slice marked from its cursor (-1: never held)",
              ("agents", -1) in c.sender.marks)
        c.sender.marks.clear()
        say(srv, c, h, **want(5, ["agents"]))
        check("a duplicate is re-acked, not re-applied",
              c.acks() == [5, 5] and c.sender.marks == [])
        say(srv, c, h, **want(4, ["agents", "projects"]))
        check("an out-of-order older want is ignored entirely",
              c.acks() == [5, 5] and c.sender.marks == []
              and relay._clients[h]["interest"] == priority.interest_for(["agents"]))
        say(srv, c, h, **want(7, ["agents", "projects"]))
        check("a newer one applies (seq gap fine)",
              c.acks()[-1] == 7 and c.sender.marks == [("projects", -1)])
        say(srv, c, h, **want(8, ["bogus", 3]))
        check("unknown slice names are never in interest",
              "bogus" not in relay._clients[h]["interest"])
        say(srv, c, h, type="want")
        say(srv, c, h, type="want", seq="x")
        check("malformed wants are ignored", c.acks()[-1] == 8)

        print("\nvisible:false shrinks interest and drops tails")
        say(srv, c, h, **want(9, ["agents"], [{"label": "a", "prio": "focus"}], visible=False))
        it = relay._clients[h]["interest"]
        check("always-on minus machine_channel/streams",
              it == priority.ALWAYS_ON_SLICES - priority.HIDDEN_DROPS)
        check("tails dropped", relay._clients[h]["tails"] == frozenset())
        say(srv, c, h, **want(10, ["agents"], [{"label": "a", "prio": "focus"}]))
        check("visible again restores", "machine_channel" in relay._clients[h]["interest"]
              and relay._clients[h]["tails"] == frozenset({"a"}))
        srv.client_gone(c, h)

        print("\nwant before the attach is held and applied at attach")
        c = Phone()
        h = say(srv, c, None, **want(3, ["projects"]))
        check("no handle yet, nothing acked", h is None and c.acks() == [])
        h = say(srv, c, None, type="have", versions={}, proto=4, view={"surface": "home"})
        check("applied at attach: projects inline/parts, acked",
              c.acks() == [3] and ("projects" in hello(c)["state"]
                                   or "projects" in (hello(c).get("follows") or {})))
        srv.client_gone(c, h)

        print("\nhave.want is applied at attach")
        c = Phone()
        h = say(srv, c, None, type="have", versions={}, proto=4, view={"surface": "home"},
                want=want(11, ["agents"]))
        check("agents in the hello, acked 11",
              c.acks() == [11] and ("agents" in hello(c)["state"]
                                    or "agents" in (hello(c).get("follows") or {})))
        srv.client_gone(c, h)

        print("\nreconnect: an out-of-interest slice is skipped whatever it holds")
        c = Phone()
        v = rt.store.version("projects")
        h = say(srv, c, None, type="have", versions={"projects": v - 1 if v else 0},
                proto=4, boot=srv._boot, view={"surface": "home"})
        check("projects not sent, cursor kept at the claim",
              "projects" not in hello(c)["state"]
              and not any(f.get("slice") == "projects" for f in c.sent)
              and relay._clients[h]["versions"]["projects"] == (v - 1 if v else 0))
        srv.client_gone(c, h)
    finally:
        CFG.REMOTE_SCOPED_PUSH = False
relay.stop()
print()
sys.exit(1 if FAILS else 0)
