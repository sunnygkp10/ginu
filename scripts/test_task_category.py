#!/usr/bin/env python3
"""Task category tags (tasks-board design, Phase E): the janitor tags, a
person's tag always wins, low confidence leaves a task untagged, nothing is
asked twice, and the filters narrow `tasks.page` and `history_list`.
Run:  python scripts/test_task_category.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-cat-")

from vori import janitor, tasklog, tasks, workers  # noqa: E402

tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")
_results: list[bool] = []


def check(name, got, want):
    ok = got == want
    _results.append(ok)
    print(f"{'  ok' if ok else 'FAIL'}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


store = tasks.TaskStore(tempfile.mkdtemp(prefix="vori-cat-store-"))
pool = workers.WorkerPool(on_event=lambda *a: None, store=store)
for label in ("a", "b", "c", "d"):
    store.save(tasks.TaskRecord(label=label, status="queued", title=label,
                                prompt=f"brief {label}", executor="me"))

replies = {"brief a": '{"category": "personal", "confidence": 0.9}',
           "brief b": 'Sure! {"category": "Ginu", "confidence": 0.3}',
           "brief c": '{"category": "Banana", "confidence": 0.99}'}
asked: list[str] = []


def ask(prompt):
    asked.append(prompt)
    for k, v in replies.items():
        if k in prompt:
            return v
    return "no idea"


store.set_category("d", "Work")          # a person got there first
out = janitor.classify_tasks(store, ask=ask)
check("a confident reply tags (case-insensitive match)",
      (store.load("a").category, store.load("a").category_by),
      ("Personal", "auto"))
check("low confidence leaves it untagged", store.load("b").category, "")
check("a category outside the list leaves it untagged",
      store.load("c").category, "")
check("a person's tag is never asked about or overwritten",
      (store.load("d").category, len(asked)), ("Work", 3))
check("counts", (out["tagged"], out["left"], out["failed"]), (1, 2, 0))

asked.clear()
janitor.classify_tasks(store, ask=ask)
check("nothing is asked twice", asked, [])

store.save(tasks.TaskRecord(label="e", status="queued", title="e",
                            prompt="brief e", executor="me"))
out = janitor.classify_tasks(store, ask=lambda p: None)
check("a failed call is not stamped, and ends the pass",
      (out["failed"], store.load("e").category_checked_at), (1, 0.0))
out = janitor.classify_tasks(store, ask=lambda p: '{"category":"Ginu","confidence":0.8}')
check("...so it is retried", store.load("e").category, "Ginu")

# a person's change wins over a later automatic one, and clears
ok, _ = pool.set_category("a", "Ginu")
check("user change", (ok, store.load("a").category, store.load("a").category_by),
      (True, "Ginu", "user"))
check("an unknown category refuses", pool.set_category("a", "Banana")[0], False)
pool.set_category("a", "")
check("clearing is a user choice too",
      (store.load("a").category, store.load("a").category_by), ("", "user"))
store.load("a").category_checked_at = 0
rec = store.load("a"); rec.category_checked_at = 0; store.save(rec, touch=False)
janitor.classify_tasks(store, ask=lambda p: '{"category":"Work","confidence":1}')
check("the janitor never overwrites a user's clear", store.load("a").category, "")

# the limit
for i in range(8):
    store.save(tasks.TaskRecord(label=f"m{i}", status="queued", title="m",
                                prompt="m", executor="me"))
out = janitor.classify_tasks(store, limit=3,
                             ask=lambda p: '{"category":"Work","confidence":1}')
check("at most `limit` per pass", out["tagged"], 3)

# filters
page = pool.tasks_page(0, 100, {"category": "Work"})
check("tasks.page filters by category",
      {r["label"] for r in page["rows"]} <= {"d"} | {f"m{i}" for i in range(8)}, True)
page = pool.tasks_page(0, 100, {"category": "none"})
check("...and `none` means untagged",
      all(not r.get("category") for r in page["rows"]), True)
check("the page carries the list", page["categories"], ["Personal", "Work", "Ginu"])
views = [{"category": "Work"}, {"category": ""}, {"category": "Ginu"}]
check("history filter", len(tasks.filter_category(views, "Work,none")), 2)
check("no filter keeps all", len(tasks.filter_category(views, "")), 3)

bad = _results.count(False)
print(f"\n{len(_results) - bad}/{len(_results)} passed")
sys.exit(1 if bad else 0)
