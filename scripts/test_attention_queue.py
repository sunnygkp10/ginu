#!/usr/bin/env python3
"""The attention queue: a durable record of
finished work nobody has closed out yet.

Section 6 (whether every terminal task enters) is resolved as a THIRD
option, not the spec's A or B: every terminal task enters — RANK, do not
FILTER. Two verification tasks that correctly changed nothing revealed real
stale board entries the night this was decided, and a filter keyed on the
worker's own words would have hidden exactly that. The worker's optional
FOLLOW-UP: line (§6's Option B, built anyway) decides ORDER, not admission —
together with a dead status or an uncommitted worktree, it sorts an item to
the top; a clean finish with nothing flagged sinks to the bottom, where
clearing it is a one-word close.

Run:  python scripts/test_attention_queue.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from dataclasses import asdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lane_repo  # noqa: E402

from vori import janitor, policy, tasklog, tasks, workers          # noqa: E402
from vori.config import CFG                                        # noqa: E402
from vori.state import runtime as _state_runtime                   # noqa: E402

# The refusal/close paths below write a `tasklog` row and (on close) touch
# `tasks.note()` machinery — keep both out of the real files.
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


def fresh_pool() -> workers.WorkerPool:
    _state_runtime.reset()
    pool = workers.WorkerPool(on_event=lambda *a: None,
                              store=tasks.TaskStore(root=tempfile.mkdtemp()))
    lane_repo.bind(pool)
    return pool


def save_aged(store: tasks.TaskStore, rec: tasks.TaskRecord,
             updated_at: float) -> None:
    """`TaskStore.save` always re-stamps `updated_at` via `touch()` — the
    same reason `test_purge_manifest.py` writes the aged record straight to
    disk rather than through `save()`."""
    store.save(rec)
    rec.updated_at = updated_at
    with open(os.path.join(store.root, f"{rec.label}.json"), "w") as f:
        json.dump(asdict(rec), f)


# -- entry: every terminal state, and only terminal states -------------------

print("\n  entry — rank, don't filter (§6)\n")

for status in (tasks.FINISHED, tasks.FAILED, tasks.ORPHANED):
    store = tasks.TaskStore(root=tempfile.mkdtemp())
    store.save(tasks.TaskRecord(label="t", status=status, pid=1,
                                spawned_at=1.0))
    rec = store.load("t")
    check(f"{status} with closed_at=0 is in the attention queue",
          tasks.in_attention_queue(rec), True)
    check(f"needs_attention sees the {status} record",
          [r.label for r in tasks.needs_attention(store)], ["t"])

# CANCELLED mid-work (a real process existed) enters; CANCELLED never-born
# (queue_task's own shape, no pid/worktree/spawned_at) does not.
store = tasks.TaskStore(root=tempfile.mkdtemp())
store.save(tasks.TaskRecord(label="midwork", status=tasks.CANCELLED,
                            pid=1, spawned_at=1.0, worktree_path="/tmp/x"))
store.save(tasks.TaskRecord(label="neverborn", status=tasks.CANCELLED,
                            queued_at=1.0))
check("a task cancelled mid-work enters the queue",
      tasks.in_attention_queue(store.load("midwork")), True)
check("a task cancelled before it ever ran does not (was_never_born)",
      tasks.in_attention_queue(store.load("neverborn")), False)

# DONE closes itself (mark_done); QUEUED hasn't finished. Neither enters.
store = tasks.TaskStore(root=tempfile.mkdtemp())
store.save(tasks.TaskRecord(label="reminder", status=tasks.DONE,
                            queued_at=1.0))
store.save(tasks.TaskRecord(label="pending", status=tasks.QUEUED,
                            queued_at=1.0))
check("DONE never enters — it closes itself",
      tasks.in_attention_queue(store.load("reminder")), False)
check("QUEUED never enters — it hasn't finished",
      tasks.in_attention_queue(store.load("pending")), False)

# The motivating case: a verification task that correctly changed nothing —
# commits=0, dirty_files=0, no FOLLOW-UP — must still enter. Option B's
# filter (never shipped) would have hidden exactly this.
store = tasks.TaskStore(root=tempfile.mkdtemp())
store.save(tasks.TaskRecord(label="wtdecide", status=tasks.FINISHED, pid=1,
                            spawned_at=1.0, commits=0, dirty_files=0,
                            follow_up=""))
check("a clean no-op finish STILL enters — the motivating case",
      tasks.in_attention_queue(store.load("wtdecide")), True)


# -- ordering: a real signal first, a clean finish last ----------------------

print("\n  ordering (§6) — rank, never admission\n")

check("policy.attention_rank: a clean finish sinks to the bottom",
      policy.attention_rank(status=tasks.FINISHED, updated_at=5.0)[0], 1)
check("...a dead state sorts to the top",
      policy.attention_rank(status=tasks.FAILED, updated_at=5.0)[0], 0)
check("...cancelled sorts to the top",
      policy.attention_rank(status=tasks.CANCELLED, updated_at=5.0)[0], 0)
check("...dirty_files sorts to the top even on a plain finish",
      policy.attention_rank(status=tasks.FINISHED, dirty_files=2,
                            updated_at=5.0)[0], 0)
check("...a FOLLOW-UP marker sorts to the top even on a plain finish",
      policy.attention_rank(status=tasks.FINISHED, follow_up="merge it",
                            updated_at=5.0)[0], 0)

store = tasks.TaskStore(root=tempfile.mkdtemp())
now = time.time()
save_aged(store, tasks.TaskRecord(label="clean-old", status=tasks.FINISHED,
                                  pid=1, spawned_at=1.0), now - 3000)
save_aged(store, tasks.TaskRecord(label="clean-new", status=tasks.FINISHED,
                                  pid=1, spawned_at=1.0), now - 100)
save_aged(store, tasks.TaskRecord(label="flagged-new", status=tasks.FINISHED,
                                  pid=1, spawned_at=1.0,
                                  follow_up="drop task/handoff"), now - 50)
save_aged(store, tasks.TaskRecord(label="dead-old", status=tasks.FAILED,
                                  pid=1, spawned_at=1.0), now - 9000)
ranked = [r.label for r in tasks.attention_ranked(store)]
check("a dead state and a FOLLOW-UP lead (oldest of the two first), "
      "clean finishes trail (oldest first)",
      ranked, ["dead-old", "flagged-new", "clean-old", "clean-new"])


# -- close: the one door out --------------------------------------------------

print("\n  attention close — the one door out\n")

pool = fresh_pool()
pool.store.save(tasks.TaskRecord(label="wtdecide", status=tasks.FINISHED,
                                 pid=1, spawned_at=1.0,
                                 summary="found nothing to change"))
ok, why = pool.attention_close("wtdecide", "")
check("an empty note is refused", ok, False)
check("...and says why", "note" in why, True)
check("...and does not close it", pool.store.load("wtdecide").closed_at, 0.0)

ok, why = pool.attention_close("no-such-label", "dealt with it")
check("closing a label that doesn't exist is refused", ok, False)

ok, why = pool.attention_close("wtdecide", "confirmed — nothing needed changing")
check("a real note closes it", ok, True)
rec = pool.store.load("wtdecide")
check("closed_at is stamped", rec.closed_at > 0, True)
check("closed_note is stored verbatim",
      rec.closed_note, "confirmed — nothing needed changing")
check("it drops out of the queue", tasks.in_attention_queue(rec), False)
check("needs_attention no longer sees it",
      [r.label for r in tasks.needs_attention(pool.store)], [])

first_closed_at = rec.closed_at
ok, why = pool.attention_close("wtdecide", "again")
check("closing an already-closed item is refused", ok, False)
check("...and it stays closed, unchanged",
      pool.store.load("wtdecide").closed_at, first_closed_at)

rows = tasklog.read("wtdecide")
check("the closure is logged", any(r.get("to") == "attention_closed"
                                   for r in rows), True)


# -- reset on re-run -----------------------------------------------------------

print("\n  a re-spawn under the same label clears a prior closure\n")


class _FakeTurn:
    def __init__(self, text: str) -> None:
        self.full_text = text
        self.is_error = False
        self.was_interrupted = False


class _FakeBridge:
    """Same surface as ClaudeBridge, no process (mirrors test_workers.py)."""

    _turn = _FakeTurn("still going")

    def __init__(self, **kw) -> None:
        self.session_id = "fake-attn"
        self.alive = True

    def start(self) -> None:
        pass

    def send(self, text: str):
        return None

    def wait_for_turn(self, timeout=0, turn=None):
        time.sleep(0.05)
        return self._turn

    def interrupt(self) -> None:
        pass

    def stop(self) -> None:
        self.alive = False


CFG.WORKER_WORKTREES = False
real_bridge = workers.bridge_for
workers.bridge_for = lambda **kw: _FakeBridge(**kw)
try:
    pool2 = fresh_pool()
    rec = tasks.TaskRecord(label="rerun", status=tasks.FINISHED, pid=1,
                           spawned_at=1.0, closed_at=123.0,
                           closed_note="closed last time",
                           follow_up="an old marker")
    pool2.store.save(rec)
    loaded = pool2.store.load("rerun")
    ok, label = pool2.spawn("rerun", "do it again", existing=loaded)
    check("respawn under the same label succeeds", ok, True)
    check("closed_at is cleared", loaded.closed_at, 0.0)
    check("closed_note is cleared", loaded.closed_note, "")
    check("follow_up is cleared", loaded.follow_up, "")
finally:
    workers.bridge_for = real_bridge


# -- janitor: unclosed survives the prune, closed does not -------------------

print("\n  janitor.clear_finished respects an open attention item\n")

jstore = tasks.TaskStore(root=tempfile.mkdtemp())
old = time.time() - (CFG.JANITOR_PRUNE_H + 1) * 3600
save_aged(jstore, tasks.TaskRecord(label="stale-unclosed",
                                   status=tasks.FINISHED, pid=1,
                                   spawned_at=1.0), old)
closed_rec = tasks.TaskRecord(label="stale-closed", status=tasks.FINISHED,
                              pid=1, spawned_at=1.0,
                              closed_at=time.time(), closed_note="done")
save_aged(jstore, closed_rec, old)
removed = janitor.clear_finished(jstore)
check("only the closed record is archived", removed, 1)
check("...the unclosed one is skipped and still on the live board",
      jstore.load("stale-unclosed") is not None, True)
check("...the closed one is gone from the live board",
      jstore.load("stale-closed") is None, True)
check("...archived, not deleted (R2)",
      any(r.label == "stale-closed" for r in jstore.archived()), True)

# once closed, the ordinary age rule applies again on the very next pass
save_aged(jstore, tasks.TaskRecord(label="stale-unclosed-2",
                                   status=tasks.FINISHED, pid=1,
                                   spawned_at=1.0, closed_at=time.time(),
                                   closed_note="dealt with"), old)
removed2 = janitor.clear_finished(jstore)
check("a record closed AND old archives on the next pass",
      jstore.load("stale-unclosed-2") is None, True)


# -- janitor: a parked review is the same kind of open loop -------------------
#
# review-deferral-stuck.md §7A: a parked review is deliberately NOT an
# attention item (review_queue.py's own docstring), so the guard above does
# not see it — and until now nothing else did either, so the janitor
# archived the record a "not now" pointed at and reaped its worktree,
# leaving the chip on Home dangling forever.

print("\n  janitor.clear_finished also respects a parked review\n")

from vori import review_queue                                      # noqa: E402
review_queue.PATH = os.path.join(tempfile.mkdtemp(), "review_pending.json")

review_queue.put("parked-task", label="parked-task", display="parked task",
                 target={"type": "task", "label": "parked-task"})

rstore = tasks.TaskStore(root=tempfile.mkdtemp())
save_aged(rstore, tasks.TaskRecord(label="parked-task", status=tasks.FINISHED,
                                   worktree_path="/tmp/does-not-matter",
                                   closed_at=time.time(),
                                   closed_note="done"), old)
save_aged(rstore, tasks.TaskRecord(label="unparked-task", status=tasks.FINISHED,
                                   worktree_path="/tmp/does-not-matter",
                                   closed_at=time.time(),
                                   closed_note="done"), old)
removed3 = janitor.clear_finished(rstore)
check("only the record with no parked review is archived", removed3, 1)
check("the parked one is skipped and still on the live board",
      rstore.load("parked-task") is not None, True)
check("the unparked one is gone from the live board",
      rstore.load("unparked-task") is None, True)

# reopening (or the reconciliation in review.py) clears the park; the
# ordinary age rule applies again on the very next pass
review_queue.pop("parked-task")
removed4 = janitor.clear_finished(rstore)
check("once the review is no longer parked, the record archives normally",
      rstore.load("parked-task") is None, True)


# -- 5.3: the model is told "loose ends", not "attention" ---------------------

print("\n  the disk queue is called loose ends in what the model reads\n")

from vori import loose_ends, taskctl                                   # noqa: E402

_texts = [loose_ends.poke_line(3, "recwire", "2h", "did the thing"),
          loose_ends.briefing_pointer(),
          loose_ends.closed_notice("recwire", "merged"),
          loose_ends.not_a_loose_end("recwire")]
check("no model-facing line about the disk queue says 'attention'",
      [t for t in _texts if "attention" in t.lower()], [])
check("the poke points at the new verb",
      "taskctl loose-ends list" in _texts[0], True)
check("the poke says these are the conversation's, not the user's",
      "not for the user" in _texts[0], True)

_sent: list[dict] = []
_real_request = taskctl.request
taskctl.request = lambda payload, *a, **kw: (_sent.append(payload)
                                             or {"ok": True})
try:
    for argv in (["loose-ends", "list"], ["loose-ends", "count"],
                 ["loose-ends", "close", "recwire", "merged", "already"],
                 ["attention", "list"], ["attention", "close", "x", "note"]):
        _sent.clear()
        rc = taskctl.main(argv)
        check(f"{' '.join(argv)} reaches the disk-queue handler",
              (rc, [(p.get("verb"), p.get("action")) for p in _sent]),
              (0, [("attention", argv[1])]))
    _sent.clear()
    check("loose-ends close carries the label and the whole note",
          (taskctl.main(["loose-ends", "close", "a", "two", "words"]),
           _sent[0].get("label"), _sent[0].get("note")),
          (0, "a", "two words"))
    _sent.clear()
    check("loose-ends refuses an action it does not own (raise is attention's)",
          (taskctl.main(["loose-ends", "raise", "--action", "Review x"]), _sent),
          (2, []))
    check("loose-ends with no action is refused",
          (taskctl.main(["loose-ends"]), _sent), (2, []))
finally:
    taskctl.request = _real_request

_usage = (taskctl.__doc__ or "")
check("the usage names loose-ends list/close/count",
      all(f"taskctl loose-ends {a}" in _usage for a in ("list", "close", "count")),
      True)

print(f"\n  {sum(_results)}/{len(_results)} checks passed\n")
sys.exit(0 if all(_results) else 1)
