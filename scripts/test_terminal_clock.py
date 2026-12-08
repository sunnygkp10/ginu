"""unified-state R9 — the terminal clock: `terminal_at`, and what it refuses.

    python scripts/test_terminal_clock.py

`terminal_at` answers ONE question — *when did this record's story end* — and
the whole value of it is the answers it declines to give. Three fields sound
alike and mean different things (`tasks.py`, the block above `terminal_at`):

    terminal_at   when the status became terminal, any terminal
    done_at       the reaper proved it and cleaned up
    reaped_at     `done_event` has run

So most of what is checked here is refusal, not the happy path: a 0 that stays
0 because there is no honest time to put in it, a stamp that does not move
when something unrelated saves the record, a `done_at` that stays untouched.
A test that only proved "a finished record gets a timestamp" would pass just
as happily against `rec.terminal_at = time.time()` written unconditionally,
which is the bug.
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori import tasklog, tasks  # noqa: E402

# save() appends a row on every status change; keep it out of the real log.
tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def _rec(label: str, status: str = tasks.QUEUED) -> tasks.TaskRecord:
    return tasks.TaskRecord(label=label, status=status)


def main() -> int:
    print("\n\033[1mR9 — the terminal clock\033[0m\n")

    # --- the field exists, and starts unset --------------------------------
    fresh = _rec("fresh")
    check(fresh.terminal_at == 0.0, "terminal_at defaults to 0")
    check(fresh.reaped_at == 0.0, "reaped_at defaults to 0")

    # --- set once, on the transition ---------------------------------------
    with tempfile.TemporaryDirectory() as td:
        store = tasks.TaskStore(root=td)

        r = _rec("setonce")
        store.save(r)
        check(store.load("setonce").terminal_at == 0.0,
              "an OPEN record is not stamped")

        before = time.time()
        r.status = tasks.FINISHED
        store.save(r)
        first = store.load("setonce").terminal_at
        check(before <= first <= time.time(),
              "the terminal transition stamps terminal_at with now")

        # The set-once property, against the saves that really happen to a
        # finished record: a harvest note, an attention close, a delivery
        # re-check that explicitly does not touch the clock.
        r.harvest_note = "committed 3 files"
        store.save(r)
        check(store.load("setonce").terminal_at == first,
              "a later save of a still-terminal record does not bump it")
        r.closed_at = time.time()
        r.closed_note = "read it"
        store.save(r)
        check(store.load("setonce").terminal_at == first,
              "...nor does attention close")
        r.delivery = "merged"
        store.save(r, touch=False)
        check(store.load("setonce").terminal_at == first,
              "...nor does a save(touch=False) delivery re-check")

        # It is not done_at wearing a different name.
        check(store.load("setonce").done_at == 0.0,
              "REFUSES to imply the reaper: done_at is still 0")
        check(store.load("setonce").reaped_at == 0.0,
              "REFUSES to imply the reaper: reaped_at is still 0")

    # --- every terminal status, not just the happy one ---------------------
    # The point of the field is that it is status-BLIND. A cancel and a
    # failure both end a story; `status` is what says which.
    with tempfile.TemporaryDirectory() as td:
        store = tasks.TaskStore(root=td)
        for status in (tasks.FINISHED, tasks.FAILED, tasks.CANCELLED,
                       tasks.ORPHANED, tasks.DONE):
            r = _rec(f"end-{status}")
            store.save(r)
            r.status = status
            store.save(r)
            check(store.load(f"end-{status}").terminal_at > 0,
                  f"{status} is an ending and is stamped")

        # ...and a move BETWEEN endings is not a second ending.
        r = _rec("relabel")
        store.save(r)
        r.status = tasks.FAILED
        store.save(r)
        stamped = store.load("relabel").terminal_at
        time.sleep(0.01)
        r.status = tasks.CANCELLED
        store.save(r, reason="relabelled: the clock should not have run")
        check(store.load("relabel").terminal_at == stamped,
              "failed → cancelled keeps the FIRST ending's time")

    # --- the refusal that matters most: no accidental backfill -------------
    # 41 live and 292 archived records were already terminal when this
    # landed. §9.4 settled that they carry 0 forever — there is no honest
    # source for their real end time. The trap is that the very next save of
    # one of them would otherwise stamp `now`, which is not a missing answer
    # but a WRONG one, and indistinguishable from a real one afterwards.
    with tempfile.TemporaryDirectory() as td:
        store = tasks.TaskStore(root=td)
        legacy = {"label": "legacy", "status": "finished",
                  "result": "…", "updated_at": 1787118866.5,
                  "spawned_at": 1787117599.8}
        with open(os.path.join(td, "legacy.json"), "w") as f:
            json.dump(legacy, f)
        r = store.load("legacy")
        check(r is not None and r.terminal_at == 0.0,
              "a pre-R9 terminal record loads with terminal_at 0")
        r.delivery = "merged"
        r.delivery_note = "read off origin/main"
        store.save(r, touch=False)
        check(store.load("legacy").terminal_at == 0.0,
              "REFUSES to backfill: saving it again leaves 0, not now()")
        r.closed_at = time.time()
        r.closed_note = "dealt with"
        store.save(r)
        check(store.load("legacy").terminal_at == 0.0,
              "...still 0 after a close; no save invents a time")
        with open(os.path.join(td, "legacy.json")) as f:
            check(json.load(f)["terminal_at"] == 0,
                  "...and 0 is what reaches the JSON, not a missing key")

    # --- a record that comes BACK from terminal ----------------------------
    # `repair_queue_orphans` really does this (ORPHANED → QUEUED), and so
    # does an unarchive-and-retry. The stale stamp would make the record's
    # NEXT ending report its PREVIOUS one.
    with tempfile.TemporaryDirectory() as td:
        store = tasks.TaskStore(root=td)
        r = _rec("reopened", status=tasks.SPAWNED)
        store.save(r)
        r.status = tasks.ORPHANED
        store.save(r)
        orphaned_at = store.load("reopened").terminal_at
        check(orphaned_at > 0, "the bogus orphaning is stamped")

        r.status = tasks.QUEUED
        store.save(r, reason="repair: never had a process to lose")
        check(store.load("reopened").terminal_at == 0.0,
              "REFUSES a stale ending: leaving terminal clears terminal_at")

        time.sleep(0.01)
        r.status = tasks.FINISHED
        store.save(r)
        second = store.load("reopened").terminal_at
        check(second > orphaned_at,
              "the real ending stamps its own time, not the repaired one's")

    # --- the archive is history and keeps its clock stopped ----------------
    with tempfile.TemporaryDirectory() as td:
        store = tasks.TaskStore(root=td)
        arch_dir = os.path.join(td, "archive")
        os.makedirs(arch_dir, exist_ok=True)
        rec = tasks.TaskRecord(label="oldrun", status=tasks.FINISHED,
                               run_id="oldrun@1")
        with open(os.path.join(arch_dir, "oldrun.json"), "w") as f:
            json.dump({"label": "oldrun", "status": "finished",
                       "run_id": "oldrun@1"}, f)
        store.save_archived(rec)
        with open(os.path.join(arch_dir, "oldrun.json")) as f:
            check(json.load(f).get("terminal_at") == 0,
                  "save_archived REFUSES to stamp: history's clock is stopped")

        # ...and the live-save guard still refuses to resurrect it, which is
        # the path that would otherwise stamp an archived record.
        store.save(rec)
        check(not os.path.exists(os.path.join(td, "oldrun.json")),
              "an archived record is not resurrected (nor stamped) by save")

    n = 24
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
