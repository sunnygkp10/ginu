#!/usr/bin/env python3
"""Relay interest (on-demand remote design T8): a scoped client's slice and
tail-label set, honoured by flush and by attach_for_hello.

    python scripts/test_relay_interest.py
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import time

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)
sys.path.insert(0, ROOT)

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori.state import relay as relaymod  # noqa: E402
from vori.state import runtime  # noqa: E402
from vori.state.diff import apply as apply_diff  # noqa: E402
from vori.state.relay import Relay  # noqa: E402

assert os.path.realpath(relaymod.__file__).startswith(os.path.realpath(ROOT)), \
    "tested the wrong checkout"

FAILS: list[str] = []


def check(what, ok):
    print(("  ok  " if ok else "FAIL  ") + what)
    if not ok:
        FAILS.append(what)


def settle(relay):
    time.sleep(0.35)


def bump(w, n, text=None):
    w.update(lambda d: d["agents"].__setitem__("x", {"label": "x", "n": n, "t": text or ""}),
             kind="agent_update")


def fresh():
    rt = runtime.Runtime()
    return rt, rt.claim("agents"), rt.claim("agents_live"), Relay(rt)


def patches(frames, name):
    return [f for f in frames if f.get("type") == "patch" and f.get("slice") == name]


print("\ninterest: flush skips out-of-interest slices, cursor stays")
rt, wa, wl, relay = fresh()
got: list[dict] = []
bump(wa, 1)
# a heavy record, so a one-record diff is cheaper than the slice
wa.update(lambda d: d["agents"].__setitem__("pad", {"label": "pad", "t": "p" * 6000}),
          kind="agent_update")
h, state, follows, frames = relay.attach_for_hello(got.append, {}, proto=2)
cur = relay._clients[h]["versions"]["agents"]
check("agents is in the first hello", "agents" in state)
behind = relay.set_interest(h, frozenset({"agents_live"}), frozenset())
check("narrowing reports nothing newly in interest", behind == {})
bump(wa, 2)
settle(relay)
check("no agents frame while out of interest", not patches(got, "agents"))
check("cursor did not move", relay._clients[h]["versions"]["agents"] == cur)

print("\nre-subscribe within the ring: the diff")
behind = relay.set_interest(h, frozenset({"agents", "agents_live"}), frozenset())
check("agents is reported behind", list(behind) == ["agents"])
fr = relay.frames_for(h, "agents", relay._clients[h]["versions"]["agents"])
check("caught up by a diff (has `from`)",
      len(fr) >= 1 and all("from" in f for f in fr))
held = state["agents"]
for f in fr:
    held = apply_diff(held, f)
check("applied diff equals the slice", held == rt.snapshot("agents")[0])

print("\nre-subscribe after the ring evicted the boundary: the whole slice")
relaymod.RING_MAX_ENTRIES = 2
rt, wa, wl, relay = fresh()
got = []
bump(wa, 1)
h, state, _f, _fr = relay.attach_for_hello(got.append, {}, proto=2)
relay.set_interest(h, frozenset(), frozenset())
for i in range(2, 9):
    bump(wa, i)
    settle(relay)
check("still nothing sent", not patches(got, "agents"))
behind = relay.set_interest(h, frozenset({"agents"}), frozenset())
fr = relay.frames_for(h, "agents", relay._clients[h]["versions"]["agents"])
check("whole slice, no `from`", fr and all("from" not in f for f in fr))
check("cursor now at head",
      relay._clients[h]["versions"]["agents"] == rt.store.version("agents"))
relaymod.RING_MAX_ENTRIES = 128

print("\nattach_for_hello(interest=): skipped whatever held is")
rt, wa, wl, relay = fresh()
bump(wa, 1)
head = rt.store.version("agents")
for held in (-1, head - 1 if head > 0 else -1):
    h, state, follows, frames = relay.attach_for_hello(
        lambda f: None, {"agents": held}, proto=2,
        interest=frozenset({"agents_live"}))
    check(f"agents (held={held}) neither inline, nor in follows, nor frames",
          "agents" not in state and "agents" not in follows
          and not patches(frames, "agents"))
    check("cursor stays at the claim",
          relay._clients[h]["versions"]["agents"] == held)

print("\ntail streams filtered by label")
rt, wa, wl, relay = fresh()
a, b, c = [], [], []
ha, *_ = relay.attach_for_hello(a.append, {}, proto=2)
hb, *_ = relay.attach_for_hello(b.append, {}, proto=2, tails=frozenset({"keep"}))
hc, *_ = relay.attach_for_hello(c.append, {}, proto=2)
relay.set_interest(hc, None, frozenset())
for lab in ("keep", "drop"):
    relay.publish_stream("tail", {"label": lab, "line": "x"})
relay.publish_stream("level", {"v": 1})
settle(relay)
labs = lambda fs: sorted(f["payload"].get("label", "-") for f in fs if f["type"] == "stream")
check("unscoped gets every tail", labs(a) == ["-", "drop", "keep"])
check("scoped gets its label and non-tail streams", labs(b) == ["-", "keep"])
check("empty tails gets no tail", labs(c) == ["-"])

print("\nNone interest is byte-identical to today")
rt, wa, wl, relay = fresh()
x, y = [], []
bump(wa, 1)
hx, *_ = relay.attach_for_hello(x.append, {}, proto=2)
hy, *_ = relay.attach_for_hello(y.append, {}, proto=2)
relay.set_interest(hy, frozenset({"agents"}), None)
relay.set_interest(hy, None, None)
for i in range(2, 5):
    bump(wa, i)
    relay.publish_stream("tail", {"label": "q", "line": str(i)})
    settle(relay)
check("frames identical", json.dumps(x, sort_keys=True) == json.dumps(y, sort_keys=True)
      and len(x) > 0)

print()
sys.exit(1 if FAILS else 0)
