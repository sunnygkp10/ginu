#!/usr/bin/env python3
"""The bell holds only what needs the user — a routine finish never reaches it.

    python scripts/test_bell_needs_you.py

`tasks.needs_you` is the one rule, and `_record_view` is the one wire
boundary that stamps it onto every browser-visible record as `needs_you`.
The bell admits a task record on that flag and nothing else, so these two
are where "a finished task produces no bell entry" is decided.

The refusals come first because they are the point of the change: a clean
finish, a bare cancel and a ticked reminder must all come back False, on
the predicate AND on the wire. The admissions are checked too, so the rule
can't pass by refusing everything.
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["VORI_TASK_LOG_PATH"] = os.path.join(tempfile.mkdtemp(),
                                                "task-log.jsonl")

from vori import tasks, workers                                    # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def rec(status: str, **over) -> tasks.TaskRecord:
    # a record that genuinely ran: spawned_at + pid, so `was_never_born`
    # is false unless a test sets it up to be true
    base = dict(label="t1", prompt="do it", status=status,
                spawned_at=1000.0, pid=4242)
    base.update(over)
    return tasks.TaskRecord(**base)


def both(name: str, r: tasks.TaskRecord, want: bool) -> None:
    check(f"{name}: needs_you", tasks.needs_you(r), want)
    check(f"{name}: wire carries needs_you={want}",
          workers._record_view(r, []).get("needs_you"), want)


print("refusals — none of these may reach the bell")
both("a clean finish", rec(tasks.FINISHED, commits=3), False)
both("a clean finish, unread", rec(tasks.FINISHED, seen_at=0.0), False)
both("a bare cancel", rec(tasks.CANCELLED), False)
both("a ticked reminder (done)", rec(tasks.DONE, pid=0, spawned_at=0.0,
                                      queued_at=900.0), False)
both("a failure that never ran (cancelled out of the queue)",
     rec(tasks.FAILED, pid=0, spawned_at=0.0, queued_at=900.0), False)
both("running", rec(tasks.RUNNING), False)
both("queued", rec(tasks.QUEUED, pid=0, spawned_at=0.0, queued_at=900.0),
     False)

print("admissions — these genuinely need the user")
both("blocked on a question in words",
     rec(tasks.BLOCKED, question="Which branch should I target?"), True)
both("blocked on a permission",
     rec(tasks.BLOCKED, question="permission to push"), True)
both("failed", rec(tasks.FAILED, result="boom"), True)
both("orphaned", rec(tasks.ORPHANED), True)
both("a finish with a FOLLOW-UP",
     rec(tasks.FINISHED, follow_up="decide whether to drop task/x"), True)
both("a finish with uncommitted files", rec(tasks.FINISHED, dirty_files=2),
     True)
both("a cancel that left files on disk", rec(tasks.CANCELLED, dirty_files=1),
     True)

print("the bell is not the attention queue")
# the spoken queue still admits every terminal task (rank, don't filter);
# the bell's rule is narrower on purpose, and must not have widened it
clean = rec(tasks.FINISHED)
check("a clean finish is still in the spoken attention queue",
      tasks.in_attention_queue(clean), True)
check("...and still not on the bell", tasks.needs_you(clean), False)

n_fail = _results.count(False)
print(f"\n{len(_results) - n_fail}/{len(_results)} passed")
sys.exit(1 if n_fail else 0)
