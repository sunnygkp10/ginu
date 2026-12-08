#!/usr/bin/env python3
"""Expiry and the close log (R9, task 3.4):
acknowledgements expire after 7 days, nothing else does, and every close,
drop, expiry and merge leaves a log row saying who and why.

Run:  python scripts/test_attention_expiry.py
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
DAY = 86400.0


def put(s, action, age_days, **kw):
    it = attention.new_item(action=action, kind=attention.kind_of(action),
                            raised_at=NOW - age_days * DAY, **kw)
    s.save(it)
    return it


def rows_for(item):
    return [r for r in tasklog.read(item.id)]


s = attention.AttentionStore(root=os.path.join(tempfile.mkdtemp(), "attention"))
ack8 = put(s, "Acknowledge the scan", 8, source_kind="lane", source_id="r@1")
ack6 = put(s, "Acknowledge the other scan", 6)
rev30 = put(s, "Review the engine research", 30)
do30 = put(s, "Book the piano tuner", 30)

closed = attention.sweep(s, attention.Evidence(), NOW)
check("only the 8-day-old acknowledgement was closed",
      [c.id for c in closed], [ack8.id])
b = s.load(ack8.id)
check("it is expired, closed by auto, with a reason",
      (b.state, b.closed_by, "7 days" in b.closed_note), ("expired", "auto", True))
check("a 6-day-old acknowledgement is still there", s.load(ack6.id).state, "open")
check("a 30-day-old review is still there", s.load(rev30.id).state, "open")
check("a 30-day-old do item is still there", s.load(do30.id).state, "open")
check("the expired item is gone from the ranked list",
      ack8.id in [i.id for i in attention.ranked(s.list(), NOW)], False)
r = rows_for(ack8)
check("the expiry left exactly one log row saying who and why",
      [(x["to"], x["by"], bool(x["reason"]), x["source"]) for x in r],
      [("attention_item_expired", "auto", True, "lane")])

# every other way out leaves a row too
a = put(s, "Review a", 1); b2 = put(s, "Review b", 1)
c = put(s, "Review c", 1)
attention.act(s, "resolve", {"id": a.id, "note": "the user walked it"}, NOW)
attention.act(s, "drop", {"id": b2.id}, NOW)
attention.handle({"action": "resolve", "id": c.id, "note": "said so"}, s)
e = put(s, "Review e", 1); f = put(s, "Review f", 1)
attention.merge(s, e.id, f.id, "same thing")
for label, it, want in (("panel resolve", a, ("attention_item_done", "user")),
                        ("panel drop", b2, ("attention_item_dropped", "user")),
                        ("conversation resolve", c, ("attention_item_done", "conversation")),
                        ("merge of two items", e, ("attention_item_superseded", "conversation"))):
    got = [(x["to"], x["by"]) for x in rows_for(it)]
    check(f"{label} leaves one log row with who", got, [want])
check("every logged close carries a reason",
      all(x.get("reason") for x in tasklog.read() if str(x.get("to", "")).startswith("attention_item_")),
      True)
check("an acknowledge that never expired writes no row",
      rows_for(ack6), [])

print(f"\n{sum(_results)}/{len(_results)} passed")
sys.exit(0 if all(_results) else 1)
