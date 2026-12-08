#!/usr/bin/env python3
"""`tasks.outcome`: one status word per task, merge folded in (tasks-board
design §5.3), carried on the wire by `_record_view` and in the card rows.
Run:  python scripts/test_task_outcome_word.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-outcome-word-")

from vori import tasks, workers  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.tasks import TaskRecord  # noqa: E402

CFG.JANITOR_INTEGRATION_BRANCHES = "main"
_results: list[bool] = []


def check(name, got, want):
    ok = got == want
    _results.append(ok)
    print(f"{'  ok' if ok else 'FAIL'}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def rec(status, delivery="", via=""):
    return TaskRecord(label="t", status=status, delivery=delivery,
                      delivery_branch=via)


OPEN = {"queued": "queued", "spawned": "running", "running": "running",
        "idle": "running", "parked": "paused", "blocked": "blocked"}
for st, want in OPEN.items():
    # delivery is irrelevant while open
    check(f"open status {st} -> {want}", tasks.outcome(rec(st, "unmerged")), want)

for st in ("failed", "cancelled", "orphaned"):
    check(f"{st} stays {st} whatever git says",
          tasks.outcome(rec(st, "merged", "main")), st)
check("a ticked reminder is done", tasks.outcome(rec("done")), "done")

FIN = [("unmerged", "", "awaiting_review"),
       ("merged", "main", "merged_main"),
       ("merged", "task/release04", "merged_release"),
       ("merged", "", "merged_main"),
       ("empty", "", "no_changes"),
       ("unknown", "", "finished"),
       ("", "", "finished")]
for d, via, want in FIN:
    check(f"finished + delivery={d!r} via={via!r} -> {want}",
          tasks.outcome(rec("finished", d, via)), want)
check("a dict row (nightwatch's shape) works too",
      tasks.outcome({"status": "finished", "delivery": "merged",
                     "delivery_branch": "task/release04"}), "merged_release")

view = workers._record_view(rec("finished", "merged", "task/release04"), [])
check("_record_view carries outcome", view["outcome"], "merged_release")
check("...and delivery_branch", view["delivery_branch"], "task/release04")
check("card rows carry both",
      {"outcome", "delivery_branch"} <= set(workers.TASK_ROW_FIELDS), True)

print(f"\n  {sum(_results)}/{len(_results)} passed\n")
sys.exit(0 if all(_results) else 1)
