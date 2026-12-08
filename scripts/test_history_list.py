#!/usr/bin/env python3
"""T2.1: History's query must not exclude ticked `done` reminders.

`TaskStore.archived_list()` (`tasks.py:588`) requires `status != DONE` —
correct for the Archive tab, which promises runs and a ticked `me`
reminder never ran (`scripts/test_task_archive.py`'s own assertion). But
that exclusion also means `/agents?tab=archive` can never show a ticked
reminder, which is the six-record gap the design (§6, §8.1) calls out.

`TaskStore.history_list()` is the fix: a second query, not a relaxed
`archived_list()`, so the Archive tab's contract is untouched. Proven here
by first showing the OLD query (`archived_list()`) still drops the
record — the red half, checked against the query itself rather than a
reverted checkout — then that the NEW query (`history_list()`) includes
it.

Run:  .venv/bin/python scripts/test_history_list.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["VORI_TASK_LOG_PATH"] = os.path.join(tempfile.mkdtemp(),
                                                "task-log.jsonl")

from vori import tasks  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def fresh_store() -> tasks.TaskStore:
    return tasks.TaskStore(root=tempfile.mkdtemp())


print("\n  (1) the old query is the bug — red half\n")

store = fresh_store()
store.save(tasks.TaskRecord(label="reminder", status=tasks.DONE,
                            executor="me", queued_at=1.0, done_at=2.0,
                            title="ticked reminder"))
check("archived_list() (the old, still-correct-for-Archive query) drops it",
      any(r.label == "reminder" for r in store.archived_list()), False)


print("\n  (2) history_list() includes it — the fix\n")

check("history_list() surfaces the same ticked reminder",
      any(r.label == "reminder" for r in store.history_list()), True)


print("\n  (3) history_list() still carries every ordinary closed run\n")

store2 = fresh_store()
store2.save(tasks.TaskRecord(label="build", status=tasks.FINISHED,
                             pid=1, spawned_at=1.0, run_id="build@1"))
store2.archive("build")
store2.save(tasks.TaskRecord(label="build", status=tasks.FINISHED,
                             pid=2, spawned_at=2.0, run_id="build@2"))
store2.save(tasks.TaskRecord(label="reminder", status=tasks.DONE,
                             executor="me", queued_at=1.0, done_at=3.0))
store2.save(tasks.TaskRecord(label="still-queued", status=tasks.QUEUED,
                             executor="me", queued_at=1.0))

labels = sorted(r.label for r in store2.history_list())
check("archived run, live-closed run, and the reminder all show; "
      "the untouched queue entry does not",
      labels, ["build", "build", "reminder"])


print("\n  (4) dedup by run_id still holds, same as archived_list()\n")

store3 = fresh_store()
store3.save(tasks.TaskRecord(label="ship", status=tasks.FINISHED,
                             run_id="ship@1", spawned_at=1.0))
store3.archive("ship")
store3.save(tasks.TaskRecord(label="ship", status=tasks.FINISHED,
                             run_id="ship@1", spawned_at=1.0))
check("a record already counted via archived() is not double-counted",
      sum(1 for r in store3.history_list() if r.run_id == "ship@1"), 1)


print("\n  (5) B5: the status filter, applied to the views History carries\n")

from vori import workers  # noqa: E402

os.environ.setdefault("VORI_HOME", tempfile.mkdtemp())
_mk = [
    ("aw", dict(status=tasks.FINISHED, delivery="unmerged")),
    ("mm", dict(status=tasks.FINISHED, delivery="merged", delivery_branch="main")),
    ("mr", dict(status=tasks.FINISHED, delivery="merged",
                delivery_branch="task/release04")),
    ("fx", dict(status=tasks.FAILED)),
    ("or", dict(status=tasks.ORPHANED)),
    ("cx", dict(status=tasks.CANCELLED)),
    ("rm", dict(status=tasks.DONE, executor="me")),
    ("nc", dict(status=tasks.FINISHED, delivery="empty")),
]
views = [workers._record_view(tasks.TaskRecord(label=l, **kw), []) for l, kw in _mk]


def labels(status):
    return sorted(v["label"] for v in tasks.filter_history(views, status))


check("rows carry the outcome word",
      {v["label"]: v["outcome"] for v in views}["mr"], "merged_release")
check("no status: everything", len(tasks.filter_history(views, "")), len(views))
check("awaiting_review", labels("awaiting_review"), ["aw"])
check("merged covers main and release", labels("merged"), ["mm", "mr"])
check("failed covers failed and orphaned, not cancelled", labels("failed"), ["fx", "or"])
check("reminders", labels("reminders"), ["rm"])
check("a comma list unions", labels("awaiting_review,reminders"), ["aw", "rm"])
try:
    tasks.filter_history(views, "bogus")
    check("an unknown status refuses, it does not widen", True, False)
except ValueError:
    check("an unknown status refuses, it does not widen", True, True)

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
