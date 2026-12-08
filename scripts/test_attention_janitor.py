#!/usr/bin/env python3
"""The janitor's safety net: stranded
unmerged work yields exactly one item per goal after the grace window, and
nothing else the janitor sees reaches the user.

Run:  python scripts/test_attention_janitor.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from types import SimpleNamespace as NS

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


NOW = 1_800_000_000.0
H = 3600.0
LIVE = {"running", "blocked"}
RES = attention.Resolver(goal=lambda s: "stream" if s == "scratchpad" else "")


def store():
    return attention.AttentionStore(root=os.path.join(tempfile.mkdtemp(), "attention"))


def rec(label, *, status="failed", delivery="unmerged", age_h=25, goal="",
        spawned=100.0, closed_at=0.0, kind=""):
    return NS(label=label, run_id=f"{label}@1", status=status, delivery=delivery,
              delivery_note="2 commits not on main", terminal_at=NOW - age_h * H,
              done_at=0.0, updated_at=NOW - age_h * H, spawned_at=spawned,
              closed_at=closed_at, kind=kind, goal=goal)


def run(s, recs, **kw):
    return attention.raise_stranded(s, recs, goal_of=lambda r: r.goal,
                                    live_states=LIVE, resolver=RES, now=NOW, **kw)


s = store()
run(s, [rec("a")])
items = s.list()
check("a failed lane with unmerged commits, 25h old, no successor: exactly one item",
      (len(items), items[0].source_kind, items[0].kind, items[0].goal_id,
       items[0].action),
      (1, "janitor", "answer", "", "Decide: merge or drop 1 unmerged branch"))
run(s, [rec("a")])
check("a second pass adds nothing (an open item covers it): still one item, one part",
      (len(s.list()), len(s.list()[0].parts)), (1, 1))

for name, r in (("inside the 24h grace", rec("a", age_h=23)),
                ("delivery merged", rec("a", delivery="merged")),
                ("delivery empty", rec("a", delivery="empty")),
                ("closed by the conversation", rec("a", closed_at=NOW - H)),
                ("an ide tab lane", rec("a", kind="ide"))):
    s = store()
    run(s, [r])
    check(f"no item when: {name}", len(s.list()), 0)

s = store()
run(s, [rec("a", spawned=100.0), rec("a2", status="running", delivery="", spawned=200.0,
                                     goal="")])
check("an unrelated live lane does not hold back a goalless stray",
      len(s.list()), 1)

s = store()
run(s, [rec("a", spawned=100.0), rec("a", spawned=200.0, status="running", delivery="")])
check("no item when a later run under the same label is live (successor)",
      len(s.list()), 0)

s = store()
run(s, [rec("a", goal="scratchpad", spawned=100.0),
        rec("b", goal="scratchpad", status="finished", delivery="merged", spawned=200.0)])
check("no item when a later lane on the same goal merged (successor)",
      len(s.list()), 0)

s = store()
run(s, [rec("a", goal="scratchpad", spawned=300.0),
        rec("b", goal="scratchpad", status="running", delivery="", spawned=100.0)])
check("no item while a sibling on the same goal is still live",
      len(s.list()), 0)

s = store()
run(s, [rec(x, goal="scratchpad") for x in "abc"])
items = s.list()
check("three stranded lanes on one goal: one item with three parts",
      (len(items), len(items[0].parts), items[0].goal_id, items[0].action),
      (1, 3, "scratchpad",
       "Decide: merge or drop 3 unmerged branches for scratchpad"))
run(s, [rec(x, goal="scratchpad") for x in "abcd"])
items = s.list()
check("a later stray on that goal folds into the same item, not a second",
      (len(items), len(items[0].parts)), (1, 4))

s = store()
run(s, [rec("a", goal="gone-stream")])
check("a goal that no longer resolves falls back to no goal, still visible",
      [(i.goal_id, i.goal_kind) for i in s.list()], [("", "")])

s = store()
s.save(attention.new_item(action="Review x", kind="review", source_kind="conversation",
                          parts=[{"source_id": "a@1", "action": "Review x",
                                  "why": "", "ref": "", "at": NOW}]))
run(s, [rec("a")])
check("no janitor item when an open item already covers the lane",
      [i.source_kind for i in s.list()], ["conversation"])

# A janitor item closes itself once its branches stop being stranded.
s = store()
run(s, [rec(x, goal="scratchpad") for x in "abc"])
item_id = s.list()[0].id
settled = [rec("a", goal="scratchpad", closed_at=NOW + H),
           rec("b", goal="scratchpad", delivery="merged"),
           rec("c", goal="scratchpad")]
attention.sweep(s, attention.Evidence(lane=lambda l: next(r for r in settled if r.label == l)),
                now=NOW + 2 * H)
it = s.load(item_id)
check("sweep drops parts whose lane was closed or merged; the item stays open for the rest",
      (it.state, [p["source_id"] for p in it.parts], it.action),
      ("open", ["c@1"], "Decide: merge or drop 1 unmerged branch for scratchpad"))
settled[2].delivery = "merged"
closed = attention.sweep(s, attention.Evidence(lane=lambda l: next(r for r in settled if r.label == l)),
                         now=NOW + 3 * H)
check("when no parts remain the janitor item resolves itself, by auto",
      ([i.id for i in closed], s.list(state="open"), closed[0].state, closed[0].closed_by),
      ([item_id], [], "done", "auto"))

s = store()
run(s, [rec("a")])
attention.sweep(s, attention.Evidence(lane=lambda l: rec("a")), now=NOW + H)
check("a part whose lane is still unmerged keeps the item open and untouched",
      [(i.state, len(i.parts)) for i in s.list()], [("open", 1)])

from vori import janitor  # noqa: E402
import inspect  # noqa: E402
check("the janitor's pass calls the net after refreshing delivery",
      inspect.getsource(janitor.run_once).index("refresh_delivery")
      < inspect.getsource(janitor.run_once).index("raise_stranded_work"), True)

print()
print(f"{sum(_results)}/{len(_results)} passed")
sys.exit(0 if all(_results) else 1)
