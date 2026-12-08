#!/usr/bin/env python3
"""The sweep (task 3.1): one test per row of
the done-condition table, each with the unmet case beside it.

Run:  python scripts/test_attention_sweep.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from types import SimpleNamespace as NS

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import attention, tasklog  # noqa: E402

tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


NOW = 1_800_000_000.0
DAY = 86400.0


def store():
    return attention.AttentionStore(root=os.path.join(tempfile.mkdtemp(), "attention"))


def put(s, action="Review the thing", done_when="manual", raised=NOW - 100, **kw):
    it = attention.new_item(action=action, kind=attention.kind_of(action),
                            done_when=done_when, raised_at=raised, **kw)
    s.save(it)
    return it


def sweep_one(it, s, ev, now=NOW):
    closed = attention.sweep(s, ev, now)
    back = s.load(it.id)
    return back, [c.id for c in closed]


LANES: dict = {}
EV = attention.Evidence(
    lane=lambda label: LANES.get(label),
    gate_pending=lambda req: req in GATES,
    stream_state=lambda slug: STREAMS.get(slug, ""),
    check_ok=lambda key: key in OK)
GATES: set = set()
STREAMS: dict = {}
OK: set = set()

# merged:<label>
s = store(); it = put(s, done_when="merged:wiring")
LANES["wiring"] = NS(status="finished", delivery="unmerged", spawned_at=NOW)
back, _ = sweep_one(it, s, EV)
check("merged: stays open while the branch is unmerged", back.state, "open")
LANES["wiring"].delivery = "merged"
back, ids = sweep_one(it, s, EV)
check("merged: closes when the delivery verdict is merged",
      (back.state, back.closed_by, ids), ("done", "auto", [it.id]))
check("the close note says what was observed", "merged" in back.closed_note, True)

# answered:<label>
s = store(); it = put(s, "Answer the question", done_when="answered:ask")
LANES["ask"] = NS(status="blocked", delivery="", spawned_at=NOW)
back, _ = sweep_one(it, s, EV)
check("answered: stays open while the lane is blocked", back.state, "open")
LANES["ask"].status = "running"
back, _ = sweep_one(it, s, EV)
check("answered: closes when the lane leaves blocked", back.state, "done")
s = store(); it = put(s, "Answer the question", done_when="answered:ghost")
back, _ = sweep_one(it, s, EV)
check("answered: a lane that cannot be found closes nothing", back.state, "open")

# gate:<request>
s = store(); it = put(s, "Approve the delete", done_when="gate:g1")
GATES.add("g1")
back, _ = sweep_one(it, s, EV)
check("gate: stays open while the gate is parked", back.state, "open")
GATES.clear()
back, _ = sweep_one(it, s, EV)
check("gate: closes when the gate resolves", back.state, "done")

# task_done:<label>
s = store(); it = put(s, "Book the piano tuner", done_when="task_done:job")
LANES["job"] = NS(status="queued", delivery="", spawned_at=NOW)
back, _ = sweep_one(it, s, EV)
check("task_done: stays open while queued", back.state, "open")
LANES["job"].status = "done"
back, _ = sweep_one(it, s, EV)
check("task_done: closes when the reminder is ticked", back.state, "done")

# stream_done:<slug>
s = store(); it = put(s, done_when="stream_done:scan")
STREAMS["scan"] = "owned"
back, _ = sweep_one(it, s, EV)
check("stream_done: stays open while the stream is owned", back.state, "open")
STREAMS["scan"] = "done"
back, _ = sweep_one(it, s, EV)
check("stream_done: closes when the stream is marked done", back.state, "done")

# superseded:<label>
s = store(); it = put(s, "Fix the build", done_when="superseded:build")
LANES["build"] = NS(status="finished", delivery="", spawned_at=NOW - 500)
back, _ = sweep_one(it, s, EV)
check("superseded: an older run finishing does not count", back.state, "open")
LANES["build"] = NS(status="failed", delivery="", spawned_at=NOW + 5)
back, _ = sweep_one(it, s, EV)
check("superseded: a later run that failed does not count", back.state, "open")
LANES["build"] = NS(status="finished", delivery="", spawned_at=NOW + 5)
back, _ = sweep_one(it, s, EV)
check("superseded: a later run that finished closes it as superseded",
      back.state, "superseded")

# check_ok:<key>
s = store(); it = put(s, "Fix the artifact", done_when="check_ok:art")
back, _ = sweep_one(it, s, EV)
check("check_ok: stays open while the check fails", back.state, "open")
OK.add("art")
back, _ = sweep_one(it, s, EV)
check("check_ok: closes when the check passes again", back.state, "done")

# expires:<time>
s = store(); it = put(s, "Review the offer", done_when=f"expires:{NOW + 10}")
back, _ = sweep_one(it, s, EV)
check("expires: stays open before the time", back.state, "open")
back, _ = sweep_one(it, s, EV, now=NOW + 11)
check("expires: becomes expired after the time", back.state, "expired")

# opened (acknowledge default)
s = store(); it = put(s, "Acknowledge the scan")
check("an acknowledge item's default condition is opened",
      attention.effective_done_when(it), "opened")
back, _ = sweep_one(it, s, EV)
check("opened: stays open until the user opens it", back.state, "open")
it.seen_at = NOW - 5; s.save(it)
back, _ = sweep_one(it, s, EV)
check("opened: closes an acknowledge once seen", back.state, "done")
s = store(); it = put(s, "Review the scan", done_when="opened")
it.seen_at = NOW - 5; s.save(it)
back, _ = sweep_one(it, s, EV)
check("opened: a review that was opened is only seen, never closed",
      back.state, "open")

# manual
s = store(); it = put(s, "Decide on the spend")
back, _ = sweep_one(it, s, EV, now=NOW + 365 * DAY)
check("manual: never closes by itself, however old", back.state, "open")

# live gates are not stored and never swept; closed items are not re-closed
s = store(); it = put(s, "Approve x", done_when="gate:gone", facts={"live": True})
back, _ = sweep_one(it, s, EV)
check("a live-adapted item is skipped by the sweep", back.state, "open")
s = store(); it = put(s, "Approve x", done_when="gate:gone")
sweep_one(it, s, EV)
again = attention.sweep(s, EV, NOW)
check("a closed item is not closed twice", again, [])

print(f"\n{sum(_results)}/{len(_results)} passed")
sys.exit(0 if all(_results) else 1)
