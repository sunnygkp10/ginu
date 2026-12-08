#!/usr/bin/env python3
"""cancel removes a QUEUED task.

Before this, a queued task could be filed but never taken back: `cancel`
only knew the pool's live workers ("no such task" for a record that was
right there on disk) and `done` refused anything but a `me` reminder.
`cancel` now has a second half for records with no process: mark
cancelled, archive — never delete — so a slip is recoverable.

What is guarded:
  * a queued agent task and a queued `me` reminder both cancel;
  * the record lands in archive/ with status cancelled, not on the floor;
  * a record that is not queued (running on disk, or finished) is refused
    and left exactly where it was — the running half of cancel is the
    worker's, and the two must never be confused;
  * the registry's removed hook fires, so the live slice drops the card;
  * the VerbServer's `cancel` (taskctl's door) answers a clear JSON result
    both ways.

Run:  python scripts/test_cancel_queued.py
"""
from __future__ import annotations

import json
import os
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


def main() -> int:
    tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")
    CFG.STATE_STORE = False
    runtime.reset()
    removed: list[str] = []
    tasks._record_saved.clear()
    tasks.on_record_removed = removed.append
    with tempfile.TemporaryDirectory() as td:
        store = tasks.TaskStore(root=td)
        pool = workers.WorkerPool(on_event=lambda *a: None, store=store)
        srv = workers.VerbServer(pool)

        print("\nthe queued half of cancel")
        ok, label = pool.queue_task("orbit", "do the thing", title="Orbit cards",
                                    executor="specialist")
        check("a specialist task queues", ok and label == "orbit", label)
        res = srv._dispatch({"verb": "cancel", "label": "orbit"})
        check("cancel answers ok with a clear result",
              res.get("ok") is True and res.get("status") == "cancelled"
              and res.get("archived") is True and res.get("label") == "orbit",
              json.dumps(res))
        check("…the record left the live registry", store.load("orbit") is None)
        arch = {r.label: r for r in store.archived()}
        check("…and sits in archive/ as cancelled, not deleted",
              "orbit" in arch and arch["orbit"].status == tasks.CANCELLED,
              str({k: v.status for k, v in arch.items()}))
        check("…with a summary that says what happened",
              "removed from the queue" in arch["orbit"].summary, arch["orbit"].summary)
        check("the removed hook fired, so the slice drops the card", removed == ["orbit"], str(removed))

        print("\nyour own reminder")
        ok, label = pool.queue_task("milk", "", title="buy milk", executor="me")
        ok2, detail = pool.cancel_queued("milk")
        check("a `me` reminder cancels too (done is not the only way out)",
              ok2 and store.load("milk") is None, detail)

        print("\nwhat cancel refuses")
        res = srv._dispatch({"verb": "cancel", "label": "ghost"})
        check("an unknown label is still 'no task'",
              res.get("ok") is False and "no task" in res.get("error", ""), json.dumps(res))
        # a genuinely live process wearing the claude name (a dead pid would
        # now be marked died and cancellable — scripts/test_died_lanes.py)
        import subprocess
        proc = subprocess.Popen(["sleep", "60"])
        workers.CFG.CLAUDE_BIN = "sleep"
        rec = tasks.TaskRecord(label="live", title="running one", prompt="x",
                               status=tasks.RUNNING, executor="specialist", pid=proc.pid)
        store.save(rec)
        ok3, why = pool.cancel_queued("live")
        check("a record that is RUNNING on disk is refused by the queued half",
              not ok3 and "running" in why, why)
        check("…and left exactly where it was",
              store.load("live") is not None and store.load("live").status == tasks.RUNNING)
        rec = tasks.TaskRecord(label="gone", title="finished one", prompt="x",
                               status=tasks.FINISHED, executor="specialist")
        store.save(rec)
        ok4, why = pool.cancel_queued("gone")
        check("a finished record is refused (it is already history)",
              not ok4 and "finished" in why, why)
        check("nothing else was archived along the way",
              sorted(r.label for r in store.archived()) == ["milk", "orbit"],
              str([r.label for r in store.archived()]))

        print("\nthe running half is untouched")
        res = srv._dispatch({"verb": "cancel", "label": "live"})
        check("cancel on a running record with no worker still says so, no archive",
              res.get("ok") is False and store.load("live") is not None, json.dumps(res))
        proc.kill()
        proc.wait()

    tasks.on_record_removed = None
    n_fail = _results.count(False)
    print(f"\n  {'all passed' if not n_fail else f'{n_fail} failed'}\n")
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
