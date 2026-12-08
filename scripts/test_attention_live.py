#!/usr/bin/env python3
"""Adapters from live gates to the attention item shape
(task 2.6): each produces the right kind
and exit, and none is written to the item store.

Run:  python scripts/test_attention_live.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import attention, attention_live as live  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


ASK = {"agent": "recwire", "action_class": "shell", "obj": "run rm -rf build",
       "irreversible": True, "asked_at": 1000}
i = live.permission(ASK)
check("permission ask: approve, exit is the gate, irreversible and blocking carried",
      (i.kind, i.done_when, i.facts.get("irreversible"), i.facts.get("blocking"),
       i.action, i.id),
      ("approve", "gate:recwire:1000", True, 1, "Approve run rm -rf build",
       "perm:recwire:1000"))
check("permission ask with no string obj falls back to its action class",
      live.permission({"agent": "a", "action_class": "network", "obj": None,
                       "asked_at": 5}).action, "Approve network")

c = live.consent({"label": "recwire", "obj": "send the email"})
check("consent: an answer item whose exit is the consent gate",
      (c.kind, c.done_when, c.id), ("answer", "gate:consent:recwire", "consent:recwire"))
check("no consent pending adapts to nothing",
      (live.consent({}), live.consent(None)), (None, None))

B = {"label": "scan", "status": "blocked", "needs_you": True,
     "question": "which repo?", "blocked_since": 50, "run_id": "scan@1",
     "dependents": 2}
b = live.blocked(B)
check("blocked lane: answer item, exit is leaving the blocked state, dependents counted",
      (b.kind, b.done_when, b.facts["blocking"], b.source_id, b.action),
      ("answer", "answered:scan", 3, "scan@1", "Answer scan: which repo?"))
check("a lane that is not blocked, or not owed to the user, adapts to nothing",
      (live.blocked({**B, "status": "running"}),
       live.blocked({**B, "needs_you": False})), (None, None))

w = live.work_flag({"text": "long", "tag": "work:site:hero", "ref": "/work/products/site",
                    "product": "Site", "artifact": "hero page",
                    "reason": "404", "queued_at": 9.0})
check("work flag: a do item whose exit is the check passing again",
      (w.kind, w.done_when, w.action, w.why, w.source_kind),
      ("do", "check_ok:work:site:hero", "Fix hero page or take it off Site", "404", "work"))

t = live.failing_trigger({"slug": "digest", "status": "error",
                          "consecutive_errors": 3, "last_fired_at": 7})
check("failing trigger: do item, exit is the trigger passing again, count in the why",
      (t.kind, t.done_when, t.why, t.source_kind, t.source_id),
      ("do", "check_ok:trigger:digest", "it has failed 3 times in a row",
       "trigger", "digest"))
check("a healthy trigger adapts to nothing",
      live.failing_trigger({"slug": "digest", "status": "ok"}), None)

n = live.notice({"id": "n1", "title": "Maintenance tonight", "body": "10pm",
                 "ends": "2026-11-16T00:00:00Z"})
check("notice: acknowledge item that expires when the notice ends",
      (n.kind, n.done_when, n.id), ("acknowledge", "expires:2026-11-16T00:00:00Z", "notice:n1"))

check("every adapted headline passes the door's own shape check",
      [attention.check_shape(x.action) for x in (i, c, b, w, t, n)], [""] * 6)
long = live.permission({"agent": "a", "obj": "x" * 300, "asked_at": 1})
check("a very long object is cut to the headline limit",
      len(long.action) <= attention.MAX_ACTION, True)

items = live.live_items(asks=[ASK], pending_consent={"label": "x", "obj": "y"},
                        agents=[B, {**B, "label": "recwire"}], work=[],
                        triggers=[{"slug": "d", "status": "error",
                                   "consecutive_errors": 1}], notices=[])
check("a lane whose block is a pending ask is not shown twice",
      sorted(x.id for x in items),
      ["blocked:scan", "consent:x", "perm:recwire:1000", "trigger:d"])
order = [x.id for x in attention.ranked(items, now=2000.0)]
check("ranked puts the irreversible approval first and the trigger last",
      (order[0], order[-1]), ("perm:recwire:1000", "trigger:d"))

_saves: list = []
_orig_save = attention.AttentionStore.save
attention.AttentionStore.save = lambda self, item: _saves.append(item.id)
try:
    live.live_items(asks=[ASK], agents=[B], pending_consent={"label": "x"})
finally:
    attention.AttentionStore.save = _orig_save
check("adapting never calls the item store's save", _saves, [])

print()
print(f"{sum(_results)}/{len(_results)} passed")
sys.exit(0 if all(_results) else 1)
