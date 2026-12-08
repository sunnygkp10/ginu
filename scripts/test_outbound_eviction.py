#!/usr/bin/env python3
"""Step 11b: the outbound queue's
silent eviction, fixed.

`OutboundQueue.push()` used to trim the queue back to `OUTBOUND_MAX_ITEMS`
by priority/age alone, which could — and, live, did — throw away a
non-expiring `via_model` TASK/REPORT fact just because something cheaper
arrived after it. The fix (`outbound.py`, `push()`): a `via_model` TASK or
REPORT item with `ttl<=0` (so `expires_at == inf`) is never eviction
material; the queue is allowed to grow past `OUTBOUND_MAX_ITEMS` rather than
drop one; everything else evicts expiring-first, oldest-first; and every
eviction that does happen writes a `tasklog` row so a dropped line is a
`grep`, not a mystery.

Pins USER-VISIBLE behaviour: what survives an overfill, what gets spent
first, and that the drop log actually has a row per drop — not the internal
sort key by name.

Run:  .venv/bin/python scripts/test_outbound_eviction.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import outbound, tasklog                                 # noqa: E402
from vori.config import CFG                                        # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def texts(q: outbound.OutboundQueue) -> set[str]:
    return {i.text for i in q.snapshot()}


_tmp = tempfile.mkdtemp(prefix="vori-outbound-eviction-")
old_tasklog_path = tasklog.PATH
old_max = CFG.OUTBOUND_MAX_ITEMS
CFG.OUTBOUND_MAX_ITEMS = 4

try:
    print("\n  fill the queue past OUTBOUND_MAX_ITEMS with a mix: "
          "non-expiring via_model TASK/REPORT facts survive, expiring "
          "items are spent first, and the queue outgrows the cap once "
          "only protected facts are left\n")

    tasklog.PATH = os.path.join(_tmp, "task-log-1.jsonl")
    q = outbound.OutboundQueue()

    # Two non-expiring, via_model TASK/REPORT items — the protected class.
    q.push("the 'alpha' task finished", source=outbound.TASK, tag="alpha",
           via_model=True, ttl=0.0, ref="finished")
    q.push("the 'bravo' worker reports back", source=outbound.REPORT,
           tag="bravo", via_model=True, ttl=0.0, ref="report")

    # Four ordinary expiring items, same source/priority so age alone
    # decides eviction order between them.
    for n in (1, 2, 3, 4):
        q.push(f"expiring filler {n}", source=outbound.BANKED, ttl=100.0)
        time.sleep(0.005)

    check("queue held at the cap through the first two overfilling pushes",
          len(q), CFG.OUTBOUND_MAX_ITEMS)
    check("both protected facts are still here",
          {"the 'alpha' task finished", "the 'bravo' worker reports back"}
          <= texts(q), True)
    check("the two oldest expiring fillers were spent, not the protected "
          "facts", {"expiring filler 1", "expiring filler 2"} & texts(q),
          set())
    check("the two newest expiring fillers survived (nothing left to evict "
          "them yet)", {"expiring filler 3", "expiring filler 4"} <= texts(q),
          True)

    # Two more protected facts. The first still finds an ordinary item to
    # spend; the second finds nothing left to evict at all.
    q.push("the 'charlie' task finished", source=outbound.TASK, tag="charlie",
           via_model=True, ttl=0.0, ref="finished")
    check("third protected fact pushed: an ordinary filler was spent "
          "instead of it", len(q), CFG.OUTBOUND_MAX_ITEMS)
    check("'expiring filler 3' — the oldest survivor — is now gone",
          "expiring filler 3" not in texts(q), True)

    q.push("the 'delta' task finished", source=outbound.TASK, tag="delta",
           via_model=True, ttl=0.0, ref="finished")
    check("fourth protected fact pushed: an ordinary filler was spent "
          "instead of it", len(q), CFG.OUTBOUND_MAX_ITEMS)
    check("'expiring filler 4' — the last ordinary item — is now gone too",
          "expiring filler 4" not in texts(q), True)

    q.push("the 'echo' task finished", source=outbound.TASK, tag="echo",
           via_model=True, ttl=0.0, ref="finished")
    snap = texts(q)
    check("fifth protected fact pushed: nothing ordinary is left to evict, "
          "so the queue is allowed to exceed OUTBOUND_MAX_ITEMS rather "
          "than drop a protected fact", len(q) > CFG.OUTBOUND_MAX_ITEMS,
          True)
    check("all five protected facts survived the overfill",
          {"the 'alpha' task finished", "the 'bravo' worker reports back",
           "the 'charlie' task finished", "the 'delta' task finished",
           "the 'echo' task finished"} <= snap, True)

    rows = [r for r in tasklog.read(path=tasklog.PATH)
            if r.get("kind") == "outbound_evicted"]
    check("every eviction that happened wrote exactly one tasklog row, "
          "and nothing more", len(rows), 4)
    check("the rows name the four fillers actually spent, oldest first — "
          "the order they were really evicted in",
          [r["text"] for r in rows],
          ["expiring filler 1", "expiring filler 2", "expiring filler 3",
           "expiring filler 4"])
    check("...and each row carries the evicted item's source",
          [r["source"] for r in rows], [outbound.BANKED] * 4)

    print("\n  a non-expiring item that is not via_model TASK/REPORT is "
          "still ordinary evictable material: expiring items are always "
          "spent ahead of it, but it is not immune the way a protected "
          "fact is\n")

    tasklog.PATH = os.path.join(_tmp, "task-log-2.jsonl")
    q2 = outbound.OutboundQueue()

    q2.push("filler a", source=outbound.BANKED, ttl=100.0)
    time.sleep(0.005)
    q2.push("filler b", source=outbound.BANKED, ttl=100.0)
    time.sleep(0.005)
    # Non-expiring but via_model=False, and not TASK/REPORT — the narrow
    # protection in `push()` does not cover it.
    q2.push("an unprotected non-expiring line", source=outbound.BANKED,
            via_model=False, ttl=0.0)
    time.sleep(0.005)
    q2.push("filler c", source=outbound.BANKED, ttl=100.0)
    check("queue at the cap, no eviction yet", len(q2), CFG.OUTBOUND_MAX_ITEMS)

    for n in ("d", "e"):
        q2.push(f"filler {n}", source=outbound.BANKED, ttl=100.0)
        time.sleep(0.005)
        check(f"pushing filler {n} spent an expiring filler, not the "
              "unprotected non-expiring line",
              "an unprotected non-expiring line" in texts(q2), True)

    # Now push non-expiring, via_model TASK facts instead of more fillers,
    # so the pool of expiring items actually runs dry rather than being
    # topped up every round.
    for tag in ("p1", "p2", "p3"):
        q2.push(f"the '{tag}' task finished", source=outbound.TASK, tag=tag,
                via_model=True, ttl=0.0, ref="finished")
        time.sleep(0.005)
    check("with only expiring fillers left as evictable material, three "
          "protected pushes have spent all of them",
          {"filler c", "filler d", "filler e"} & texts(q2), set())
    check("the unprotected non-expiring line outlasted every expiring "
          "filler", "an unprotected non-expiring line" in texts(q2), True)

    # One more protected push: now the unprotected non-expiring line is
    # the ONLY evictable item left, and it is not in the protected class.
    q2.push("the 'p4' task finished", source=outbound.TASK, tag="p4",
            via_model=True, ttl=0.0, ref="finished")
    check("once no expiring item remains, the unprotected non-expiring "
          "line is evicted like anything else — protection is narrow, "
          "not 'anything non-expiring'",
          "an unprotected non-expiring line" not in texts(q2), True)
    check("queue held at the cap the entire time", len(q2),
          CFG.OUTBOUND_MAX_ITEMS)

    rows2 = [r for r in tasklog.read(path=tasklog.PATH)
             if r.get("kind") == "outbound_evicted"]
    check("this run's evictions also each wrote a tasklog row", len(rows2),
          6)
    check("...ending with the unprotected line's own drop",
          rows2[-1]["text"], "an unprotected non-expiring line")

finally:
    tasklog.PATH = old_tasklog_path
    CFG.OUTBOUND_MAX_ITEMS = old_max

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
