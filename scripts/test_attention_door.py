#!/usr/bin/env python3
"""The attention door: what may enter,
how ids resolve, how raises fold.

Run:  python scripts/test_attention_door.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import attention  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def store() -> attention.AttentionStore:
    return attention.AttentionStore(root=os.path.join(tempfile.mkdtemp(), "attention"))


STREAMS = {"scratchpad": "stream", "site": "project"}
LANES = {"run1", "run2"}
RES = attention.Resolver(goal=lambda s: STREAMS.get(s, ""),
                         lane=lambda r: r in LANES)


def raise_(s, action, **kw):
    kw.setdefault("source_kind", "conversation")
    kw.setdefault("resolver", RES)
    return attention.raise_item(s, action=action, **kw)


# -- 1.2 action shape and kinds ------------------------------------------------
s = store()
for text in ("recwire finished", "The scan is complete", "Restart done",
             "Merge failed", "", "x" * 91 + " review"):
    r = raise_(s, text)
    check(f"refused: {text[:30]!r}", (r.ok, bool(r.reason)), (False, True))
check("a refusal names its reason (report shape)",
      "reports what happened" in raise_(s, "Deploy done").reason, True)
check("a refusal names its reason (no verb)",
      "action verb" in raise_(s, "recwire is back").reason, True)
check("a refusal names its reason (too long)",
      "limit is 90" in raise_(s, "Review " + "x" * 90).reason, True)
check("nothing was stored by refusals", s.list(), [])

r = raise_(s, "Review the scan results")
check("R1: 'Review the scan results' is accepted", r.ok, True)
check("accepted item is stored", len(s.list()), 1)
for text, kind in (("Review the research", "review"),
                   ("Approve the spend", "approve"),
                   ("Answer the question from recwire", "answer"),
                   ("Acknowledge the new build", "acknowledge"),
                   ("Book the piano tuner", "do"),
                   ("Restart Ginu to pick up the merge", "do")):
    check(f"verb table: {text!r} -> {kind}", attention.kind_of(text), kind)
try:
    attention.raise_item(s, action="Review x", kind="approve", source_kind="conversation")
    passed_kind = True
except TypeError:
    passed_kind = False
check("kind is derived, a caller cannot pass one", passed_kind, False)

check("an unknown source kind is refused",
      raise_(s, "Review x", source_kind="dreamer").ok, False)
check("a mechanical lane cannot raise",
      raise_(s, "Review x", source_kind="lane", source_id="run1",
             role="mechanical").ok, False)
check("a tests lane cannot raise",
      raise_(s, "Review x", source_kind="lane", source_id="run1",
             role="verify").ok, False)
check("a standard lane may raise",
      raise_(s, "Review y", source_kind="lane", source_id="run1",
             role="standard").ok, True)

# -- 1.3 ids resolve (R6, decision 0035) ----------------------------------------
s = store()
r = raise_(s, "Review the build", goal="nosuchstream")
check("R6: an unknown goal is refused", (r.ok, "nosuchstream" in r.reason), (False, True))
check("a refused goal stores nothing and does not fall back to no goal", s.list(), [])
r = raise_(s, "Review the build", goal="scratchpad")
check("a known stream resolves", (r.ok, r.item.goal_kind, r.item.goal_id),
      (True, "stream", "scratchpad"))
r = raise_(s, "Approve the site copy", goal="site")
check("a known project resolves", (r.ok, r.item.goal_kind), (True, "project"))
check("no resolver at all refuses a named goal",
      attention.raise_item(s, action="Review x", goal="scratchpad",
                           source_kind="conversation").ok, False)
check("an unknown source lane is refused",
      raise_(s, "Review x", source_kind="lane", source_id="ghost").ok, False)
check("a lane source without an id is refused",
      raise_(s, "Review x", source_kind="lane").ok, False)
for _k in ("trigger", "work"):
    check(f"a {_k} source without an id is refused",
          raise_(s, "Review x", source_kind=_k).ok, False)
check("a known lane resolves",
      raise_(s, "Review x2", source_kind="lane", source_id="run2").ok, True)
before = len(s.list())
raise_(s, "Review z", goal="ghost-goal")
check("refusals leave the store untouched", len(s.list()), before)
# ids, not names: the item keeps the slug it was raised with
it = s.list()[0]
check("the stored goal is the slug, which a display rename does not touch",
      (it.goal_id, s.load(it.id).goal_id), ("scratchpad", "scratchpad"))

# -- 1.4 folding and merge (R4) ---------------------------------------------------
s = store()
for n in range(12):
    r = raise_(s, f"Review result {n}", goal="scratchpad",
               source_kind="lane", source_id="run1", why=f"part {n}")
items = s.list(state="open")
check("R4: 12 raises for one goal give 1 item", len(items), 1)
check("R4: ... with 12 parts", len(items[0].parts), 12)
check("the headline names the goal and the count",
      items[0].action, "Review scratchpad: 12 results")
check("a fold reports folded", (r.ok, r.folded), (True, True))
check("a first raise for a goal is not a fold", raise_(s, "Review again", goal="site").folded, False)

s = store()
raise_(s, "Review a", goal="scratchpad")
raise_(s, "Acknowledge b", goal="scratchpad")
raise_(s, "Review c", goal="site")
check("different kind or different goal does not fold", len(s.list()), 3)

s = store()
for text in ("Approve one", "Approve two", "Answer one", "Answer two",
             "Apply one", "Apply two"):
    raise_(s, text, goal="scratchpad")
check("do / answer / approve never fold", len(s.list()), 6)

s = store()
raise_(s, "Review the scratchpad redesign", goal="scratchpad", headline_manual=True)
raise_(s, "Review another", goal="scratchpad")
it = s.list()[0]
check("a headline set by hand is kept when a part folds in",
      (it.action, len(it.parts)), ("Review the scratchpad redesign", 2))

s = store()
raise_(s, "Review a", goal="scratchpad")
it = s.list()[0]
s.save(attention.new_item(action="Review old", kind="review", goal_kind="stream",
                          goal_id="scratchpad", state="done"))
raise_(s, "Review b", goal="scratchpad")
check("a closed item is not folded into", len(s.list(state="open")), 1)
check("... and the open one received the part", len(s.load(it.id).parts), 2)

s = store()
a = raise_(s, "Review a", goal="scratchpad").item
b = raise_(s, "Approve b").item
r = attention.merge(s, b.id, a.id, "same goal")
check("merge moves parts and returns the target", (r.ok, len(r.item.parts)), (True, 2))
check("merge marks the source superseded with a note",
      (s.load(b.id).state, s.load(b.id).closed_by, s.load(b.id).closed_note),
      ("superseded", "conversation", "same goal"))
check("merge refuses itself", attention.merge(s, a.id, a.id).ok, False)
check("merge refuses a closed source", attention.merge(s, b.id, a.id).ok, False)
check("merge refuses a missing id", attention.merge(s, "att_000000000000", a.id).ok, False)

print(f"\n{sum(_results)}/{len(_results)} passed")
sys.exit(0 if all(_results) else 1)
