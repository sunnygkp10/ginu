#!/usr/bin/env python3
"""`edit` and `delete`: the board's two missing verbs.

Forty queued tasks accumulate on the board with no way to fix a wrong
brief short of cancel-and-refile, and nothing at all could be removed —
not even a long-dead queued record. `edit_queued` amends a QUEUED
record's title/prompt/role/priority/project in place; `delete_task`
removes a record from the board outright.

What is guarded, because it matters more than the feature:
  * both verbs REFUSE LOUDLY on a task they cannot touch, never a
    silent ok — the exact shape `send`'s finished-task bug was;
  * `edit` refuses a RUNNING task (cancel it first) and a FINISHED one
    (it's history, not a draft) with the reason named in the error;
  * `delete` refuses a RUNNING task and tells the caller to cancel it
    first;
  * `delete` never touches a branch or a worktree — it only removes the
    on-disk JSON record, even for a task that ran and committed;
  * the VerbServer's `edit`/`delete` (taskctl's door) answer the same
    way a socket client would see it.

Run:  python scripts/test_edit_delete.py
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
    tasks._record_saved.clear()
    tasks.on_record_removed = None
    with tempfile.TemporaryDirectory() as td:
        store = tasks.TaskStore(root=td)
        pool = workers.WorkerPool(on_event=lambda *a: None, store=store)
        srv = workers.VerbServer(pool)

        print("\nediting a queued brief")
        ok, label = pool.queue_task("orbit", "do the thing", title="Orbit cards",
                                    executor="specialist", priority="normal")
        check("a specialist task queues", ok and label == "orbit", label)
        # project= is exercised separately, against a real Work handle and
        # the bind_task_line validator — test_task_queue.py's rebind block.
        # Here there is no Work handle at all, so editing in a project is a
        # no-op rather than a blind field write (the old `rec.project =
        # project` write this fixture relied on is gone, unified-state row
        # 2 — a project can no longer be stamped on a record without going
        # through the id-binding door).
        ok2, detail = pool.edit_queued(
            "orbit", title="Orbit cards v2", prompt="do the other thing",
            role="analyst", priority="high")
        check("edit answers ok", ok2, detail)
        rec = store.load("orbit")
        check("…title changed", rec.title == "Orbit cards v2", rec.title)
        check("…prompt changed", rec.prompt == "do the other thing", rec.prompt)
        check("…role/executor changed together",
              rec.executor == "analyst" and rec.role == "analyst",
              f"executor={rec.executor} role={rec.role}")
        check("…priority changed", rec.priority == "high", rec.priority)
        check("…still queued (edit does not spawn)", rec.status == tasks.QUEUED, rec.status)

        print("\nediting only what's given")
        ok3, _ = pool.edit_queued("orbit", title="Orbit cards v3")
        rec = store.load("orbit")
        check("a partial edit changes only that field",
              rec.title == "Orbit cards v3" and rec.prompt == "do the other thing"
              and rec.priority == "high",
              f"title={rec.title} prompt={rec.prompt} priority={rec.priority}")

        print("\nediting the due date")
        # the board's date input sends `due` on every save; before this it
        # was accepted by the form and silently dropped by the door, so the
        # date a person typed vanished on reopen.
        ok_d, detail = pool.edit_queued("orbit", due="2026-10-01")
        rec = store.load("orbit")
        check("a due date set on a queued task sticks",
              ok_d and rec.due == "2026-10-01", f"{detail} due={rec.due!r}")
        view = workers._record_view(rec, [])
        check("…and the board's record carries it",
              view.get("due") == "2026-10-01", json.dumps(view.get("due")))
        pool.edit_queued("orbit", title="Orbit cards v4")
        rec = store.load("orbit")
        check("…an edit that omits due leaves the date alone",
              rec.due == "2026-10-01", rec.due)
        pool.edit_queued("orbit", due="")
        rec = store.load("orbit")
        check("…and an empty due clears it", rec.due == "", repr(rec.due))
        res = srv._dispatch({"verb": "edit", "label": "orbit", "due": "2026-12-25"})
        check("the verb door forwards due too",
              res.get("ok") is True and store.load("orbit").due == "2026-12-25",
              json.dumps(res))

        print("\nedit validates what it's given")
        ok4, why = pool.edit_queued("orbit", role="not-a-real-role")
        check("an unknown role is refused", not ok4 and "unknown role" in why, why)
        ok5, why = pool.edit_queued("orbit", priority="urgent")
        check("a bad priority is refused", not ok5 and "priority" in why, why)
        rec = store.load("orbit")
        check("…neither refusal touched the record",
              rec.role == "analyst" and rec.priority == "high",
              f"role={rec.role} priority={rec.priority}")

        print("\nwhat edit refuses, loudly, and why")
        res = srv._dispatch({"verb": "edit", "label": "ghost", "title": "x"})
        check("an unknown label is 'no task', not ok",
              res.get("ok") is False and "no task" in res.get("error", ""), json.dumps(res))

        live = tasks.TaskRecord(label="live", title="running one", prompt="x",
                                status=tasks.RUNNING, executor="specialist", pid=99999)
        store.save(live)
        ok6, why = pool.edit_queued("live", title="sneaky")
        check("a RUNNING task refuses edit and names why",
              not ok6 and "running" in why and "cancel" in why, why)
        check("…and is untouched", store.load("live").title == "running one")

        done = tasks.TaskRecord(label="done-one", title="finished one", prompt="x",
                                status=tasks.FINISHED, executor="specialist")
        store.save(done)
        ok7, why = pool.edit_queued("done-one", title="rewrite history")
        check("a FINISHED task refuses edit and names why",
              not ok7 and "finished" in why, why)
        check("…and is untouched", store.load("done-one").title == "finished one")

        res = srv._dispatch({"verb": "edit", "label": "done-one", "title": "x"})
        check("VerbServer.edit on a finished task answers error, not ok",
              res.get("ok") is False and "error" in res, json.dumps(res))

        print("\ndeleting a task")
        ok8, label2 = pool.queue_task("stale", "dead brief", title="Stale one",
                                      executor="specialist")
        check("a second task queues", ok8, label2)
        ok9, detail2 = pool.delete_task("stale")
        check("delete answers ok", ok9, detail2)
        check("…the record is gone from the board", store.load("stale") is None)
        check("…and NOT archived either — a true delete, not a soft one",
              "stale" not in {r.label for r in store.archived()})

        print("\ndelete on a finished task (board-only — no branch/worktree touch)")
        harvested = tasks.TaskRecord(
            label="harvested", title="already merged", prompt="x",
            status=tasks.FINISHED, executor="specialist",
            branch="task/harvested", worktree_path="/tmp/does-not-exist-harvested",
            commits=3)
        store.save(harvested)
        ok10, detail3 = pool.delete_task("harvested")
        check("a finished, already-committed task can still be deleted",
              ok10, detail3)
        check("…gone from the board", store.load("harvested") is None)

        print("\nwhat delete refuses, loudly, and why")
        res = srv._dispatch({"verb": "delete", "label": "ghost"})
        check("an unknown label is 'no task', not ok",
              res.get("ok") is False and "no task" in res.get("error", ""), json.dumps(res))

        res = srv._dispatch({"verb": "delete", "label": "live"})
        check("VerbServer.delete on a RUNNING task answers error naming cancel",
              res.get("ok") is False and "cancel" in res.get("error", ""), json.dumps(res))
        check("…and the record is still there", store.load("live") is not None)

        ok11, why = pool.delete_task("live")
        check("delete_task itself refuses a RUNNING record",
              not ok11 and "running" in why and "cancel" in why, why)

        blocked = tasks.TaskRecord(label="stuck", title="asked a question", prompt="x",
                                   status=tasks.BLOCKED, executor="specialist", pid=99998)
        store.save(blocked)
        ok12, why = pool.delete_task("stuck")
        check("delete also refuses a BLOCKED task (still has a process)",
              not ok12 and "cancel" in why, why)

    print("\nthe taskctl CLI parses both verbs (real main(), socket stubbed)")
    from vori import taskctl

    captured: list[dict] = []
    real_request = taskctl.request
    taskctl.request = lambda payload, **kw: (captured.append(payload)
                                             or {"ok": True, "status": "stub"})
    try:
        taskctl.main(["edit", "orbit", "--title", "New title", "--priority", "low",
                      "the new prompt", "words"])
        check("edit's flag grammar mirrors queue's (flags then trailing prompt)",
              captured and captured[-1] == {
                  "verb": "edit", "title": "New title", "priority": "low",
                  "label": "orbit", "prompt": "the new prompt words"},
              json.dumps(captured[-1] if captured else None))

        captured.clear()
        taskctl.main(["edit", "solo", "--role", "analyst"])
        check("edit with only a flag sends no unrelated fields",
              captured[-1] == {"verb": "edit", "role": "analyst", "label": "solo"},
              json.dumps(captured[-1]))

        captured.clear()
        taskctl.main(["edit", "solo", "--due", "2026-10-01"])
        check("edit --due reaches the request as a field",
              captured[-1] == {"verb": "edit", "due": "2026-10-01", "label": "solo"},
              json.dumps(captured[-1]))

        captured.clear()
        rc = taskctl.main(["edit"])
        check("edit with no label is a usage error, not a request",
              rc == 2 and not captured, f"rc={rc} captured={captured}")

        captured.clear()
        rc = taskctl.main(["delete", "stale-one"])
        check("delete sends just the label",
              rc == 0 and captured[-1] == {"verb": "delete", "label": "stale-one"},
              json.dumps(captured))

        captured.clear()
        rc = taskctl.main(["delete"])
        check("delete with no label is a usage error, not a request",
              rc == 2 and not captured, f"rc={rc} captured={captured}")
    finally:
        taskctl.request = real_request

    n_fail = _results.count(False)
    print(f"\n  {'all passed' if not n_fail else f'{n_fail} failed'}\n")
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
