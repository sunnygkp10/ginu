#!/usr/bin/env python3
"""The sweep is wired to the record-saved hook and the janitor pass
(task 3.2).

Run:  python scripts/test_attention_sweep_wiring.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import attention, janitor, tasklog, tasks, workers  # noqa: E402
from vori.config import CFG                                    # noqa: E402
from vori.state import runtime as _state_runtime               # noqa: E402

CFG.INCOGNITO = True
tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


_state_runtime.reset()
tstore = tasks.TaskStore(root=tempfile.mkdtemp())
pool = workers.WorkerPool(on_event=lambda *a: None, store=tstore)
astore = attention.AttentionStore(root=os.path.join(tempfile.mkdtemp(), "attention"))
pool._attention_store = astore


def item(label):
    it = attention.new_item(action=f"Review and merge {label}", kind="review",
                            done_when=f"merged:{label}")
    astore.save(it)
    return it


# a record that finishes unmerged does not close the item
rec = tasks.TaskRecord(label="wiring", run_id="wiring@1", status=tasks.FINISHED,
                       delivery="unmerged")
tstore.save(rec, reason="test")
it = item("wiring")
tstore.save(rec, reason="still unmerged")
check("saving an unmerged record leaves the item open",
      astore.load(it.id).state, "open")

# the delivery verdict turns merged: the very save closes it
rec.delivery = "merged"
tstore.save(rec, reason="delivery verdict")
back = astore.load(it.id)
check("saving a record with delivery merged closes its item",
      (back.state, back.closed_by), ("done", "auto"))
check("the close note names the observation", "wiring" in back.closed_note, True)

# a running record's progress save does not run the sweep at all
it2 = item("busy")
calls = []
orig = attention.sweep
attention.sweep = lambda *a, **k: calls.append(1) or orig(*a, **k)
try:
    run = tasks.TaskRecord(label="busy", run_id="busy@1", status=tasks.RUNNING)
    tstore.save(run, reason="spawn")
    calls.clear()
    tstore.save(run, reason="progress")
    check("a running record's progress save skips the sweep", calls, [])
finally:
    attention.sweep = orig

# the janitor pass closes what no save caught
late = tasks.TaskRecord(label="late", run_id="late@1", status=tasks.FINISHED,
                        delivery="merged")
tstore.save(late, reason="seed")
# the item is raised AFTER the save, so no hook saw the merge
fresh = attention.new_item(action="Review and merge late", kind="review",
                           done_when="merged:late")
astore.save(fresh)
real = attention.AttentionStore
attention.AttentionStore = lambda *a, **k: astore
try:
    janitor.sweep_attention(tstore)
finally:
    attention.AttentionStore = real
check("the janitor's sweep closes an item whose lane is already merged",
      (astore.load(fresh.id).state, astore.load(fresh.id).closed_by),
      ("done", "auto"))

print(f"\n{sum(_results)}/{len(_results)} passed")
sys.exit(0 if all(_results) else 1)
