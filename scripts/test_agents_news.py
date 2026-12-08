#!/usr/bin/env python3
"""`agents_news`: the bell's projection (on-demand remote design T6).

Run:  python scripts/test_agents_news.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("VORI_HOME", tempfile.mkdtemp())

from vori import tasklog, tasks, workers                     # noqa: E402
from vori.state import runtime as state_runtime               # noqa: E402
from vori.state import schema                                 # noqa: E402

tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")
_results: list[bool] = []


def check(name, ok):
    _results.append(bool(ok))
    print(("  ok  " if ok else "FAIL  ") + name)


state_runtime.reset()
store = tasks.TaskStore(root=tempfile.mkdtemp())
store.save(tasks.TaskRecord(label="blk", prompt="x", spawned_at=1.0,
                            status=tasks.BLOCKED, question="may I?",
                            blocked_since=5.0))
store.save(tasks.TaskRecord(label="fail", prompt="x", spawned_at=1.0,
                            status=tasks.FAILED))
store.save(tasks.TaskRecord(label="clean", prompt="x", spawned_at=1.0,
                            status=tasks.FINISHED))
store.save(tasks.TaskRecord(label="run", prompt="x", spawned_at=1.0,
                            status=tasks.RUNNING))
pool = workers.WorkerPool(on_event=lambda *a: None, store=store)
rt = state_runtime.get()


def news():
    return rt.snapshot("agents_news")[0]["agents"]


def full():
    return rt.snapshot("agents")[0]["agents"]


check("registered in SLICES", "agents_news" in schema.SLICES)
check("seed holds exactly the blocked lanes", sorted(news()) == ["blk"])
check("a failed lane is needs_you on the registry but never in the bell slice",
      full()["fail"]["needs_you"] is True and "fail" not in news())
check("rows carry only the fields the bell reads",
      set(news()["blk"]) <= set(schema.NEWS_FIELDS)
      and news()["blk"]["question"] == "may I?")

# a needs_you flip off removes it in the same update
rec = store.load("blk")
rec.status = tasks.RUNNING
store.save(rec)
check("a needs_you flip off drops the row", "blk" not in news())

rec = store.load("run")
rec.status = tasks.BLOCKED
store.save(rec)
check("a flip on adds it", "run" in news())

v = rt.store.version("agents_news")
rec = store.load("clean")
rec.summary = "s"
store.save(rec)
check("a never-bell record costs the projection nothing",
      rt.store.version("agents_news") == v)

rec = store.load("run")
rec.question = "again?"
store.save(rec)
check("an update to a held row reaches it", news()["run"]["question"] == "again?")

store.remove("fail")
check("a removal drops it", "fail" not in news() and "fail" not in full())
check("never disagrees with agents",
      sorted(news()) == sorted(k for k, v in full().items()
                               if v["needs_you"] and v["status"] == "blocked"))

# size, for the record
big = {f"t{i}": {"label": f"t{i}", "run_id": "r" * 12, "spawned_at": 1.7e9,
                 "title": "a task title of ordinary length here", "status": "failed",
                 "terminal_at": 1.7e9, "updated_at": 1.7e9, "seen_at": 0.0,
                 "closed_at": 0.0, "needs_you": True, "question": "",
                 "blocked_since": 0.0} for i in range(231)}
print("  231 slim rows ≈", len(json.dumps(big)), "bytes")

sys.exit(0 if all(_results) else 1)
