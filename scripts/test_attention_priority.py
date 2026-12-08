#!/usr/bin/env python3
"""Attention priority: facts in,
order out, regardless of arrival order.

Run:  python scripts/test_attention_priority.py
"""
from __future__ import annotations

import itertools
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import attention, policy  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


# local noon, so "today" and "tomorrow" are unambiguous
t = time.localtime()
NOW = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 12, 0, 0, 0, 0, -1))
H = 3600.0


def mk(action, kind, raised, **kw):
    facts = kw.pop("facts", {})
    return attention.new_item(action=action, kind=kind, raised_at=raised,
                              facts=facts, **kw)


irrev = mk("Approve the delete", "approve", 5, facts={"irreversible": True})
blocked = mk("Answer the question", "answer", 4, facts={"blocking": 1})
due_today = mk("Book the piano tuner", "do", 3, due_at=NOW + 2 * H)
review = mk("Review the scan", "review", 2)
ack = mk("Acknowledge the build", "acknowledge", 1)
WANT = ["Approve the delete", "Answer the question", "Book the piano tuner",
        "Review the scan", "Acknowledge the build"]

orders = list(itertools.permutations([irrev, blocked, due_today, review, ack]))
check("R7: every one of the 120 arrival orders ranks the same",
      {tuple(i.action for i in attention.ranked(list(o), NOW)) for o in orders},
      {tuple(WANT)})

# bands, table driven: (case, expected earlier-than)
CASES = [
    ("irreversible approval before a plain approval",
     dict(kind="approve", irreversible=True), dict(kind="approve")),
    ("a blocked question before a due-today reminder",
     dict(kind="answer"), dict(kind="do", due_at=NOW + H)),
    ("due today before an undated do",
     dict(kind="do", due_at=NOW + H), dict(kind="do")),
    ("overdue counts as due today",
     dict(kind="do", due_at=NOW - 5 * H), dict(kind="do")),
    ("a do due later today before a review holding unmerged work",
     dict(kind="do", due_at=NOW + H), dict(kind="review", unmerged_work=True)),
    ("a do due tomorrow is not band 3",
     dict(kind="review", unmerged_work=True), dict(kind="do", due_at=NOW + 30 * H)),
    ("a review holding unmerged work before a plain review",
     dict(kind="review", unmerged_work=True), dict(kind="review")),
    ("a plain review before an acknowledgement",
     dict(kind="review"), dict(kind="acknowledge")),
    ("more lanes waiting sorts higher",
     dict(kind="answer", blocking=3), dict(kind="answer", blocking=1)),
    ("earlier due first inside a band",
     dict(kind="do", due_at=NOW + H), dict(kind="do", due_at=NOW + 2 * H)),
    ("older first inside a band",
     dict(kind="review", raised_at=1.0), dict(kind="review", raised_at=2.0)),
]
for name, a, b in CASES:
    ka = policy.attention_priority(now=NOW, **a)
    kb = policy.attention_priority(now=NOW, **b)
    check(name, ka < kb, True)

check("a do with a due time sorts before one without, in the same band",
      policy.attention_priority(kind="do", due_at=NOW + 40 * H, now=NOW)
      < policy.attention_priority(kind="do", now=NOW), True)

# visibility
snoozed = mk("Review later", "review", 1, not_before=NOW + H)
done = mk("Review old", "review", 1, state="done")
check("ranked hides snoozed and closed items",
      [i.action for i in attention.ranked([snoozed, done, review], NOW)],
      ["Review the scan"])
check("a snoozed item returns once its time passes",
      [i.action for i in attention.ranked([snoozed], NOW + 2 * H)],
      ["Review later"])
check("no producer passes a priority: new_item has no such field",
      hasattr(attention.new_item(action="Review x"), "priority"), False)

print(f"\n{sum(_results)}/{len(_results)} passed")
sys.exit(0 if all(_results) else 1)
