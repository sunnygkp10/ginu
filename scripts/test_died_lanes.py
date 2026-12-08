#!/usr/bin/env python3
"""A lane recorded as running whose process is gone is marked died.

vori segfaulted with two lanes running; the board kept showing them running
and `taskctl cancel` refused ("running, not queued"). Guarded:
  * a dead pid is detected on listing and on boot reconcile, marked orphaned
    with a plain reason, its branch and worktree path untouched;
  * cancel then succeeds, archived, branch untouched;
  * a live process is left alone: still running, cancel refuses, never killed;
  * resume_from_branch respawns the same brief with a resuming note.

Run:  python scripts/test_died_lanes.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import tasklog, tasks, workers  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.state import runtime  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def _dead_pid() -> int:
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


def main() -> int:
    tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")
    CFG.STATE_STORE = False
    runtime.reset()
    tasks._record_saved.clear()
    live = subprocess.Popen(["sleep", "60"])
    workers.CFG.CLAUDE_BIN = "sleep"
    try:
        with tempfile.TemporaryDirectory() as td:
            store = tasks.TaskStore(root=td)
            pool = workers.WorkerPool(on_event=lambda *a: None, store=store)

            def put(label, pid):
                store.save(tasks.TaskRecord(
                    label=label, title=label, prompt="the brief",
                    status=tasks.RUNNING, executor="specialist", pid=pid,
                    branch=f"task/{label}", worktree_path=f"/tmp/wt/{label}",
                    spawned_at=1.0))

            put("dead1", _dead_pid())
            put("dead2", _dead_pid())
            put("alive", live.pid)

            print("\nlisting the board")
            rows = {r["label"]: r for r in pool.listing()}
            check("a dead pid is marked died (orphaned) on listing",
                  rows["dead1"]["status"] == tasks.ORPHANED,
                  str(rows["dead1"]["status"]))
            rec = store.load("dead1")
            check("…with a plain reason", "stopped" in rec.summary, rec.summary)
            check("…and its branch is left untouched",
                  rec.branch == "task/dead1"
                  and rec.worktree_path == "/tmp/wt/dead1")
            check("a live pid is left alone",
                  rows["alive"]["status"] == tasks.RUNNING
                  and store.load("alive").status == tasks.RUNNING)

            print("\ncancel")
            ok, why = pool.cancel_queued("dead1")
            check("cancel now succeeds on the died lane", ok, why)
            arch = {r.label: r for r in store.archived()}
            check("…archived as cancelled, branch intact",
                  "dead1" in arch and arch["dead1"].status == tasks.CANCELLED
                  and arch["dead1"].branch == "task/dead1")
            ok, why = pool.cancel_queued("alive")
            check("cancel refuses a live process and never kills it",
                  not ok and live.poll() is None
                  and store.load("alive").status == tasks.RUNNING, why)

            print("\nboot reconcile")
            put("dead3", _dead_pid())
            pool2 = workers.WorkerPool(on_event=lambda *a: None, store=store)
            pool2.reconcile()
            r3 = store.load("dead3")
            check("boot marks it died with the crash reason",
                  r3.status == tasks.ORPHANED
                  and "crashed" in r3.summary + r3.interrupted_by, r3.summary)
            check("boot leaves the live one running",
                  store.load("alive").status == tasks.RUNNING
                  and live.poll() is None)

            print("\nresume from branch")
            spawned = []
            pool2.spawn = lambda label, prompt, **kw: (
                spawned.append((label, prompt)) or (True, label))
            ok, new = pool2.resume_from_branch("dead2")
            check("one step respawns the same brief",
                  ok and spawned and spawned[0][1].endswith("the brief"),
                  str(spawned))
            check("…with a note that it resumes from its branch",
                  "RESUMING" in spawned[0][1] and "task/dead2" in spawned[0][1])
            ok, why = pool2.resume_from_branch("alive")
            check("a live lane is refused", not ok and len(spawned) == 1, why)
    finally:
        live.kill()
        live.wait()
    n_fail = _results.count(False)
    print(f"\n{len(_results) - n_fail}/{len(_results)} passed")
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
