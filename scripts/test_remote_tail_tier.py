#!/usr/bin/env python3
"""Tail tiering and the subscription cap, from `want` (on-demand remote T10).

    python scripts/test_remote_tail_tier.py
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)
sys.path.insert(0, ROOT)

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori.remote import priority, sender as sendermod  # noqa: E402
from vori.remote.sender import PeerSender  # noqa: E402
from vori.state import runtime, schema, ws  # noqa: E402
from vori.state import server as servermod  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import StateServer  # noqa: E402

for m in (priority, sendermod, servermod):
    assert os.path.realpath(m.__file__).startswith(os.path.realpath(ROOT))

FAILS: list[str] = []


def check(what, ok):
    print(("  ok  " if ok else "FAIL  ") + what)
    if not ok:
        FAILS.append(what)


print("\ntrim_tails: focus first, cap 3")
check("REMOTE_TAIL_SUBS_MAX is 3", CFG.REMOTE_TAIL_SUBS_MAX == 3)
tails = [("n1", "prefetch"), ("f", "focus"), ("n2", "prefetch"),
         ("n3", "prefetch"), ("n4", "prefetch")]
kept, dropped = priority.trim_tails(tails)
check("focus kept first, then prefetch in listed order",
      kept == [("f", "focus"), ("n1", "prefetch"), ("n2", "prefetch")]
      and dropped == ["n3", "n4"])
kept, dropped = priority.trim_tails([("a", "focus")] * 2 + [("b", "prefetch")])
check("duplicates count once", kept == [("a", "focus"), ("b", "prefetch")] and not dropped)
kept, dropped = priority.trim_tails([(f"f{i}", "focus") for i in range(5)])
check("five focus entries still cap at 3", len(kept) == 3 and len(dropped) == 2)

print("\nsender: a tail's tier comes from the want, not view.entity")


def new_sender():
    clock = [0.0]
    sent: list[dict] = []
    s = PeerSender(send_bulk=lambda f: sent.append(f) or True,
                   clock=lambda: clock[0])
    return s, sent, clock


def tail(label, line="x"):
    return {"type": "stream", "kind": "tail", "payload": {"label": label, "line": line}}


s, sent, clock = new_sender()
s.set_view("agents", "viewlabel", True)
check("unscoped: view.entity decides (unchanged)",
      s._tier({"tail_label": "viewlabel"}) == 2 and s._tier({"tail_label": "other"}) == 3)
s.set_want_tails([("foc", "focus"), ("pre", "prefetch")])
check("scoped: focus is tier 2, prefetch tier 3, ignoring view.entity",
      s._tier({"tail_label": "foc"}) == 2 and s._tier({"tail_label": "pre"}) == 3
      and s._tier({"tail_label": "viewlabel"}) == 3)

print("\nsender: prefetch tail starves into promotion; unscoped tails untouched")
s, sent, clock = new_sender()
s.set_view("home", None, True)
s.submit({"type": "patch", "slice": "session", "version": 1, "data": {"t": "w" * 600_000}})
s.set_want_tails([("pre", "prefetch")])
s.submit(tail("pre"))
item = next((it for it in s._bulk if it.get("tail_label") == "pre"), None)
check("scoped tail is queued and carries marked_at",
      item is not None and "marked_at" in item)
clock[0] += CFG.REMOTE_TIER3_STARVE_S + 1
check("…and is promoted to tier 2 after the starvation window",
      item is not None and s._starved(item, clock[0]))
s2, _, _ = new_sender()
s2.submit(tail("u"))
it2 = [it for it in s2._bulk if it.get("tail_label") == "u"]
check("unscoped tail item gets no marked_at", not it2 or "marked_at" not in it2[0])

print("\nsender: dropping a label from the want drops its queued tails")
s, sent, clock = new_sender()
s.set_view("home", None, True)
s.submit({"type": "patch", "slice": "session", "version": 1, "data": {"t": "w" * 600_000}})
s.set_want_tails([("a", "focus"), ("b", "prefetch")])
s.submit(tail("a")); s.submit(tail("b"))
check("both queued behind a closed window",
      {it.get("tail_label") for it in s._bulk} >= {"a", "b"})
s.set_want_tails([("a", "focus")])
check("b's queued lines are gone, a's stay",
      {it.get("tail_label") for it in s._bulk if it.get("tail_label")} == {"a"})

print("\nsender: explicit-tier frames (agent.tail reply for a prefetch)")
s, sent, clock = new_sender()
s.set_view("home", None, True)
s.submit({"type": "patch", "slice": "session", "version": 1, "data": {"t": "w" * 600_000}})
big = {"type": "result", "id": "q", "ok": True, "data": {"lines": ["l" * 100] * 400}}
s.submit(dict(big), 3)
s.submit(dict(big, id="q2"))
tiers = [s._tier(it) for it in s._bulk if it.get("frame", {}).get("type") == "result"]
check("prefetch reply is tier 3, an ordinary big reply stays 2",
      sorted(tiers) == [2, 3] or tiers == [3, 2] or tiers == [2, 3])
s.submit(dict(big, id="q3"), 3)
r3 = next(it for it in s._bulk if it.get("frame", {}).get("id") == "q3")
clock[0] += CFG.REMOTE_TIER3_STARVE_S + 1
check("a tier-3 reply is promoted to 2 after the starvation window",
      s._starved(r3, clock[0]))

print("\nserver: want trims to the cap, logs want_trimmed, replies take the prio")
CFG.REMOTE_SCOPED_PUSH = True
logged: list[tuple] = []
from vori.remote import log as remote_log  # noqa: E402
orig = remote_log.event
remote_log.event = lambda what, **kw: logged.append((what, kw))
try:
    runtime.reset()
    rt = runtime.get()
    for n in schema.SLICES:
        rt.claim(n)
    relay = Relay(rt)
    with tempfile.TemporaryDirectory() as web:
        open(os.path.join(web, "index.html"), "w").write("<title>v</title>")
        srv = StateServer(rt, relay, port=0, web_root=web)
        srv._complain = lambda m: None

        class Reg:
            queries = {"agent.tail": 1}
            def run_query(self, name, params): return {"lines": ["a"], "label": params.get("label")}
        srv._registry = Reg()

        class FS:
            tails = []
            def set_view(self, *a): pass
            def set_resolver(self, r): pass
            def pull(self, *a, **k): pass
            def _mark_slice(self, *a, **k): pass
            def set_want_tails(self, t): self.tails = list(t)
            def tail_prio(self, label): return dict(self.tails).get(label)

        class Phone:
            is_remote = True
            scopable = True
            def __init__(self):
                self.sender, self.sent, self.tiers = FS(), [], []
            def send_frame(self, f, tier=None):
                self.sent.append(f); self.tiers.append(tier)

        def say(c, h, **m):
            return srv.handle_message(c, ws.TEXT, json.dumps(m).encode(), h)

        c = Phone()
        h = say(c, None, type="have", versions={}, proto=4, view={"surface": "agents"})
        say(c, h, type="want", seq=1, slices=["agents_live"], visible=True,
            tails=[{"label": "n1", "prio": "prefetch"}, {"label": "f", "prio": "focus"},
                   {"label": "n2", "prio": "prefetch"}, {"label": "n3", "prio": "prefetch"}])
        check("sender told the trimmed set, focus first",
              c.sender.tails == [("f", "focus"), ("n1", "prefetch"), ("n2", "prefetch")])
        check("relay forwards only those labels",
              relay._clients[h]["tails"] == frozenset({"f", "n1", "n2"}))
        check("want_trimmed logged", any(w == "want_trimmed" and k["dropped"] == 1
                                         for w, k in logged))
        c.sent.clear(); c.tiers.clear()
        say(c, h, type="query", id="a", name="agent.tail", params={"label": "n1"})
        say(c, h, type="query", id="b", name="agent.tail", params={"label": "f"})
        say(c, h, type="query", id="c", name="agent.tail", params={"label": "zz"})
        tmap = {f["id"]: t for f, t in zip(c.sent, c.tiers)}
        check("prefetch reply tier 3, focus reply tier 2, unwanted label default",
              tmap == {"a": 3, "b": 2, "c": None})
        srv.client_gone(c, h)

        # an unscoped client's reply is passed no tier at all
        calls = []
        class Plain:
            is_remote = True
            def send_frame(self, f, **kw): calls.append(kw)
        pc = Plain()
        ph = say(pc, None, type="have", versions={}, proto=4)
        say(pc, ph, type="query", id="a", name="agent.tail", params={"label": "n1"})
        check("unscoped reply carries no tier kwarg", calls and calls[-1] == {})
        srv.client_gone(pc, ph)
    relay.stop()
finally:
    remote_log.event = orig
    CFG.REMOTE_SCOPED_PUSH = False
print()
sys.exit(1 if FAILS else 0)
