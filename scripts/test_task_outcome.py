#!/usr/bin/env python3
"""A task's final status follows what it PRODUCED, not how its process exited.

The bug: tasks that delivered (commits, or a note) all
read `failed` — because the exit path (turn timeout, error turn, yield cap,
"nothing on its branch" for a planner that is forbidden the worktree) wrote
the verdict. Run:  python scripts/test_task_outcome.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading as _threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import roles, tasklog, tasks, workers
from vori.config import CFG

_results: list[bool] = []


def check(name, got, want):
    ok = got == want
    _results.append(ok)
    print(f"{'  ok' if ok else 'FAIL'}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")
CFG.WORKER_WORKTREES = False
CFG.INCOGNITO = False
CFG.WORKER_TURN_TIMEOUT_S = 1
NOTES = tempfile.mkdtemp()
workers._notes_dir = lambda: NOTES
workers._team_table = lambda: roles.default_vocabulary()


class Proc:
    def __init__(self, code=None):
        self.pid, self._c = 4242, code

    def poll(self):
        return self._c


class Bridge:
    def __init__(self, turns=(), proc=None):
        self.session_id, self.alive, self.proc = "s", True, proc
        self.sent, self._t = [], list(turns)

    def start(self): pass
    def send(self, t): self.sent.append(t)
    def stderr_tail(self, n=10): return ["Killed: 9"]
    def interrupt(self): pass
    def stop(self): self.alive = False

    def wait_for_turn(self, timeout=0, turn=None):
        time.sleep(0.01)
        return self._t.pop(0) if self._t else None


class Turn:
    def __init__(self, text="", is_error=False):
        self.full_text, self.is_error, self.was_interrupted = text, is_error, False


class Gate:
    def __init__(self, pending=None):
        self.pending = pending


def worker(label, bridge, gate=None, commits=0, **fields):
    w = workers.Worker.__new__(workers.Worker)
    w.rec = tasks.TaskRecord(label=label, spawned_at=time.time(), **fields)
    w.store = tasks.TaskStore(root=tempfile.mkdtemp())
    w.bridge, w.gate, w._retired, w._waiter = bridge, gate, False, None
    w._turn, w._watching, w._turn_lock = None, True, _threading.Lock()
    w._yielded, w._narr_buf, w._tail_line = 0, [], ""
    w.on_tail_line = None
    w.events = []
    w.on_event = lambda k, r, d: w.events.append(k)
    w._commits = commits
    w.store.save(w.rec)
    return w


def fake_harvest(rec, reason):
    rec.commits = getattr(fake_harvest, "commits", 0)
    rec.branch = "task/x" if rec.commits else ""
    return ""


workers._harvest = fake_harvest

# committed, then the turn clock expired on a live-but-silent process
fake_harvest.commits = 3
w = worker("committed-timeout", Bridge(turns=[None], proc=Proc()))
w.rec.status = tasks.RUNNING
w._await_turn()
r = w.store.load("committed-timeout")
check("committed-then-timeout => finished", r.status, tasks.FINISHED)
check("...exit info is kept in the result", "no reply in 1s" in r.result, True)
check("...reported as finished, not failed", w.events, ["finished"])

# committed, then the process was killed
w = worker("committed-killed", Bridge(turns=[None], proc=Proc(code=137)))
w.rec.status = tasks.RUNNING
w._await_turn()
check("committed-then-killed => finished",
      w.store.load("committed-killed").status, tasks.FINISHED)

# committed, then an error turn
w = worker("committed-error", Bridge(turns=[Turn("boom", is_error=True)], proc=Proc()))
w.rec.status = tasks.RUNNING
w._await_turn()
check("committed-then-error-turn => finished",
      w.store.load("committed-error").status, tasks.FINISHED)

# nothing produced
fake_harvest.commits = 0
for label, b in (("empty-timeout", Bridge(turns=[None], proc=Proc())),
                 ("empty-killed", Bridge(turns=[None], proc=Proc(code=1))),
                 ("empty-error", Bridge(turns=[Turn("x", True)], proc=Proc()))):
    w = worker(label, b)
    w.rec.status = tasks.RUNNING
    w._await_turn()
    check(f"nothing produced ({label}) => failed",
          w.store.load(label).status, tasks.FAILED)

# a read-only role that wrote a note, with an empty branch
with open(os.path.join(NOTES, "board-design.md"), "w") as f:
    f.write("design\n")
w = worker("planner-note", Bridge(turns=[Turn("Designed.\n\nNEWS: the doc is written.")],
                                  proc=Proc()),
           role="planner", worktree_path="/nonexistent")
w.rec.status = tasks.RUNNING
workers._harvest = lambda rec, reason: ""        # facts: zero commits, zero dirty
w._await_turn()
check("notes-written planner, empty branch => finished",
      w.store.load("planner-note").status, tasks.FINISHED)

# the same planner with no note written, and a code role with a note around
old = time.time() + 100
w = worker("planner-nothing", Bridge(turns=[Turn("Hm.\n\nNEWS: done.")], proc=Proc()),
           role="planner", worktree_path="/nonexistent")
w.rec.spawned_at = old                          # the note predates this task
w.rec.status = tasks.RUNNING
w._await_turn()
check("planner that wrote nothing new => failed",
      w.store.load("planner-nothing").status, tasks.FAILED)
w = worker("coder-nothing", Bridge(turns=[Turn("Hm.\n\nNEWS: done.")], proc=Proc()),
           role="assistant", worktree_path="/nonexistent")
w.rec.status = tasks.RUNNING
w._await_turn()
check("a note does not rescue a code role with an empty branch => failed",
      w.store.load("coder-nothing").status, tasks.FAILED)

# parked permission => blocked, never failed
w = worker("parked", Bridge(turns=[None, None, Turn("ok\n\nNEWS: done.")], proc=Proc()),
           gate=Gate(pending=object()), status=tasks.BLOCKED)
w.rec.blocked_since = time.time()
w.rec.question = "may I delete /tmp/x?"
w.store.save(w.rec)
w._await_turn()
check("parked permission is never failed by the clock",
      "failed" in w.events, False)
check("...the timeout was ignored while parked",
      len([x for x in tasklog.read("parked") if "ignored" in x["reason"]]), 2)

# waiting on a backgrounded command is not "no progress"
fake_harvest.commits = 2
w = worker("bg-wait", Bridge(proc=Proc()))
w.rec.status = tasks.RUNNING
for i in range(6):                  # six wait-turns, each with new tool calls
    w.rec.tool_uses += 3
    w._yield_turn("Waiting for the test run to finish.")
check("yields with fresh tool activity never hit the cap",
      w.rec.status, tasks.RUNNING)
check("...and the lane kept being nudged", len(w.bridge.sent), 6)
w = worker("stuck", Bridge(proc=Proc()))
w.rec.status = tasks.RUNNING
fake_harvest.commits = 0
for i in range(CFG.WORKER_MAX_YIELDS + 1):
    w._yield_turn("Still thinking.")
check("yields with no activity still hit the cap and fail",
      w.rec.status, tasks.FAILED)

print(f"\n  {sum(_results)}/{len(_results)} passed\n")
sys.exit(0 if all(_results) else 1)
