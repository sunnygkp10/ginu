#!/usr/bin/env python3
"""Panel acts on stored attention items (task 3.3): resolve, drop, snooze,
acknowledge, each served over a real verb server, plus the refusals.

Run:  python scripts/test_attention_acts.py
"""
from __future__ import annotations

import os
import sys
import tempfile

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


def store():
    return attention.AttentionStore(root=os.path.join(tempfile.mkdtemp(), "attention"))


def put(s, action, **kw):
    it = attention.new_item(action=action, kind=attention.kind_of(action),
                            raised_at=NOW - 50, **kw)
    s.save(it)
    return it


s = store()
it = put(s, "Review the scan")
ok, msg = attention.act(s, "resolve", {"id": it.id, "note": "walked it with the user"}, NOW)
b = s.load(it.id)
check("resolve closes the item as done, by the user, with their note",
      (ok, b.state, b.closed_by, b.closed_note), (True, "done", "user", "walked it with the user"))
ok, _ = attention.act(s, "resolve", {"id": it.id}, NOW)
check("resolving a closed item is refused", ok, False)

it = put(s, "Review the offer")
ok, _ = attention.act(s, "resolve", {"id": it.id}, NOW)
b = s.load(it.id)
check("resolve without a note writes a default saying where it came from",
      (ok, b.closed_note), (True, "marked done in the panel"))

it = put(s, "Review the old thing")
ok, _ = attention.act(s, "drop", {"id": it.id}, NOW)
b = s.load(it.id)
check("drop closes as dropped, by the user", (ok, b.state, b.closed_by),
      (True, "dropped", "user"))

it = put(s, "Review the later thing")
ok, _ = attention.act(s, "snooze", {"id": it.id, "until": NOW + 3600}, NOW)
check("snooze hides the item until the time",
      (ok, s.load(it.id).not_before, s.load(it.id).state), (True, NOW + 3600, "open"))
check("a snoozed item is out of the ranked list, back after the time",
      ([i.id for i in attention.ranked(s.list(), NOW) if i.id == it.id],
       [i.id for i in attention.ranked(s.list(), NOW + 3601) if i.id == it.id]),
      ([], [it.id]))
ok, why = attention.act(s, "snooze", {"id": it.id, "until": NOW - 5}, NOW)
check("snoozing to a time in the past is refused", ok, False)
ok, _ = attention.act(s, "snooze", {"id": it.id, "until": "not a time"}, NOW)
check("snoozing to nonsense is refused", ok, False)

it = put(s, "Acknowledge the scan")
ok, _ = attention.act(s, "acknowledge", {"id": it.id}, NOW)
b = s.load(it.id)
check("acknowledge closes an acknowledge item, by the user",
      (ok, b.state, b.closed_by), (True, "done", "user"))
it = put(s, "Review the plan")
ok, why = attention.act(s, "acknowledge", {"id": it.id}, NOW)
check("acknowledge refuses an item that is not an acknowledgement",
      (ok, s.load(it.id).state, "resolve" in why), (False, "open", True))

it = put(s, "Acknowledge the closed one")
attention.act(s, "drop", {"id": it.id, "note": "gone"}, NOW)
ok, why = attention.act(s, "acknowledge", {"id": it.id}, NOW)
check("acknowledging a closed item is refused and leaves it closed",
      (ok, "already dropped" in why, s.load(it.id).state), (False, True, "dropped"))
ok, why = attention.act(s, "snooze", {"id": it.id, "until": NOW + 3600}, NOW)
check("snoozing a closed item is refused and leaves it unsnoozed",
      (ok, "already dropped" in why, s.load(it.id).not_before), (False, True, 0.0))

ok, why = attention.act(s, "resolve", {"id": "perm:agent:12"}, NOW)
check("a live gate id is refused, pointing at its own gate",
      (ok, "own gate" in why), (False, True))
ok, _ = attention.act(s, "resolve", {"id": "att_000000000000"}, NOW)
check("an id that resolves to nothing is refused", ok, False)
ok, _ = attention.act(s, "bogus", {"id": put(s, "Review x").id}, NOW)
check("an unknown act is refused", ok, False)

# seen stamping
s2 = store()
a = put(s2, "Acknowledge the scan", ref="scanlane")
r = put(s2, "Review the scan", ref="scanlane")
o = put(s2, "Review other", ref="other")
n = attention.mark_seen_ref(s2, "scanlane", NOW)
check("opening a ref stamps every open item pointing there",
      (n, bool(s2.load(a.id).seen_at), bool(s2.load(r.id).seen_at),
       bool(s2.load(o.id).seen_at)), (2, True, True, False))
attention.sweep(s2, attention.Evidence(), NOW)
check("after opening, only the acknowledge closes (D5)",
      (s2.load(a.id).state, s2.load(r.id).state), ("done", "open"))

# the acts are registered on a real verb server by the session
import re
src = open(os.path.join(os.path.dirname(__file__), "..", "vori", "session.py")).read()
check("session source wires all four attention_ acts (a grep, not a boot)",
      all(re.search(r'register_act\(\s*"attention_%s"' % n, src)
          for n in ("resolve", "drop", "snooze", "acknowledge")), True)

print(f"\n{sum(_results)}/{len(_results)} passed")
sys.exit(0 if all(_results) else 1)
