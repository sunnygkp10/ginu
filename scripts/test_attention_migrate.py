#!/usr/bin/env python3
"""The one-time migration to attention items (task 5.1).

Run:  python scripts/test_attention_migrate.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import attention, attention_migrate as mig, tasklog, tasks   # noqa: E402
from vori.config import CFG                                            # noqa: E402

CFG.INCOGNITO = True
tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []
NOW = 2_000_000_000.0
DAY = 86400.0


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def put(store, label, status, age_days=1.0, **over):
    t = NOW - age_days * DAY
    base = dict(label=label, prompt="p", status=status, spawned_at=t - 60,
                pid=4242, terminal_at=t, updated_at=t)
    base.update(over)
    store.save(tasks.TaskRecord(**base))


def fresh():
    store = tasks.TaskStore(root=tempfile.mkdtemp())
    marker = os.path.join(tempfile.mkdtemp(), "m.json")
    return store, marker


# today's fifteen, shaped as the plan's §2.4 describes them: eight finishes
# carrying a follow-up, three failures, four clean finishes
FU = "Fast-forward it into release04"
FOLLOW = ["slideverify", "enginebug", "slidekeys", "kitcsp", "slidemode",
          "recwire", "engineswitch", "filmrebo"]
FAILED = ["animpage3", "verify3", "macrebuild2"]
CLEAN = ["pagecard", "purgepages", "loginfail", "enginepage"]


def fifteen(store, **over):
    for x in FOLLOW:
        put(store, x, tasks.FINISHED, follow_up=FU, **over)
    for x in FAILED:
        put(store, x, tasks.FAILED, **over)
    for x in CLEAN:
        put(store, x, tasks.FINISHED, **over)


print("closed history stays closed; only the open one is offered")
s, m = fresh()
fifteen(s, closed_at=NOW - 3600, closed_note="merged")
put(s, "filmrebo", tasks.FINISHED, follow_up=FU)          # the one left open
r = mig.run(s, marker=m, now=NOW)
check("only filmrebo offered", r["offered"], ["filmrebo"])
check("nothing retired", r["retired"], [])
check("a closed record is untouched", s.load("enginebug").closed_note, "merged")

print("\nall fifteen unread: 11 would have shown, 4 clean finishes would not")
s, m = fresh()
fifteen(s)
r = mig.run(s, marker=m, now=NOW)
check("offered are exactly the bell's eleven",
      sorted(r["offered"]), sorted(FOLLOW + FAILED))
check("a clean finish is not offered", "pagecard" in r["offered"], False)
check("offering closes nothing", s.load("recwire").closed_at, 0.0)
# the conversation step, simulated: raise what is owed, close the rest
ast = attention.AttentionStore(root=os.path.join(tempfile.mkdtemp(), "a"))
attention.raise_item(ast, action="Review the engine-switching research",
                     source_kind="conversation")
attention.raise_item(
    ast, action="Approve the ElevenLabs credit spend for the film music",
    source_kind="conversation")
check("two items for fifteen records", len(ast.list(state="open")) <= 2, True)

print("\nolder unread records are retired with a note; the marker stops a rerun")
s, m = fresh()
put(s, "old", tasks.FINISHED, age_days=9, follow_up=FU)
put(s, "fresh", tasks.FINISHED, age_days=2, follow_up=FU)
put(s, "oldfail", tasks.FAILED, age_days=30)
r = mig.run(s, marker=m, now=NOW)
check("older ones retired", sorted(r["retired"]), ["old", "oldfail"])
check("retired note", s.load("old").closed_note, mig.RETIRED_NOTE)
check("retired record is closed", bool(s.load("old").closed_at), True)
check("recent one offered, not retired", r["offered"], ["fresh"])
check("recent one left open", s.load("fresh").closed_at, 0.0)
before = {x.label: (x.closed_at, x.closed_note) for x in s.all()}
put(s, "later", tasks.FAILED, age_days=40)        # would qualify on a rerun
r2 = mig.run(s, marker=m, now=NOW + 1)
check("second run reports it did not run", r2["ran"], False)
check("second run touches nothing",
      {x.label: (x.closed_at, x.closed_note) for x in s.all()
       if x.label != "later"}, before)
check("a record that qualifies later stays open", s.load("later").closed_at, 0.0)

print("\nrecords the old bell never showed, or someone read, are left alone")
s, m = fresh()
put(s, "read", tasks.FINISHED, age_days=20, follow_up=FU, seen_at=NOW - DAY)
put(s, "clean", tasks.FINISHED, age_days=20)
put(s, "blocked", tasks.BLOCKED, age_days=20, question="which?")
r = mig.run(s, marker=m, now=NOW)
check("nothing offered", r["offered"], [])
check("nothing retired", r["retired"], [])
check("blocked lane untouched", s.load("blocked").closed_at, 0.0)

print("\nthe context line")
check("empty when nothing is owed", mig.offer_line([]), "")
line = mig.offer_line(["a", "b"])
check("names the lanes", "'a', 'b'" in line, True)
check("tells it not to convert follow-ups mechanically",
      "Do not convert follow-up text" in line, True)

n = len(_results)
bad = _results.count(False)
print(f"\n{n - bad}/{n} passed")
sys.exit(1 if bad else 0)
