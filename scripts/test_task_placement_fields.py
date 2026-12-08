#!/usr/bin/env python3
"""workspace-boundaries T3 — TaskRecord placement fields.

Guards:
  - a record JSON written before the fields existed loads, takes "" for
    every one, and round-trips through save/load
  - set values persist
  - `taskctl query` (WorkerPool.query, the dict the verb prints) carries
    `store` and the other placement fields

Run:  python scripts/test_task_placement_fields.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["VORI_TASK_LOG_PATH"] = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")

from vori import tasks, workers                             # noqa: E402
from vori.config import CFG                                 # noqa: E402
from vori.state import runtime as _state_runtime            # noqa: E402

CFG.INCOGNITO = True
FIELDS = ("store", "store_source", "scope", "workdir_rel", "repo_identity",
          "repo_display", "reference_repo")
FAILED = 0


def check(name: str, ok: bool) -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}")
    if not ok:
        FAILED += 1


OLD = {"label": "old", "prompt": "p", "status": "finished", "pid": 0,
       "base_branch": "main", "base_commit": "abc", "repo": "/tmp/r",
       "spawned_at": 1.0, "updated_at": 2.0}

with tempfile.TemporaryDirectory() as td:
    store = tasks.TaskStore(root=td)
    with open(os.path.join(td, "old.json"), "w") as f:
        json.dump(OLD, f)
    rec = store.load("old")
    check("a pre-change record loads", rec is not None and rec.repo == "/tmp/r")
    check("every placement field defaults to ''",
          all(getattr(rec, f) == "" for f in FIELDS))
    store.save(rec)
    back = store.load("old")
    check("round-trips unchanged",
          back.repo == "/tmp/r" and all(getattr(back, f) == "" for f in FIELDS))

    rec.store, rec.store_source, rec.repo_display = "repo", "project", "vori"
    rec.repo_identity, rec.scope = "git@x:y/vori.git", "projects/wsb"
    store.save(rec)
    back = store.load("old")
    check("set values persist", (back.store, back.store_source, back.repo_display,
                                 back.repo_identity, back.scope)
          == ("repo", "project", "vori", "git@x:y/vori.git", "projects/wsb"))

    _state_runtime.reset()
    pool = workers.WorkerPool(on_event=lambda *a: None, store=store)
    q = pool.query("old", reconcile=False)
    check("query output contains store:", q is not None and "store" in q)
    check("query carries every placement field",
          q is not None and all(f in q for f in FIELDS))
    check("query reports the value", q is not None and q["store"] == "repo")

print("FAILED" if FAILED else "all ok")
sys.exit(1 if FAILED else 0)
