#!/usr/bin/env python3
"""The permission card on the conversation screen: closing it, clearing it,
and never letting it outlive the task that asked.

A card is an entry in the `permissions` slice, not a task record. Closing the
record (`taskctl attention close`) never touched it, and nothing removed the
entry when a worker ended with an ask parked — so a finished task's card sat
there with live buttons wired to nothing.

Run:  python scripts/test_attention_cards.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lane_repo  # noqa: E402

from vori import permissions, tasklog, tasks, workers          # noqa: E402
from vori.config import CFG                                    # noqa: E402
from vori.state import runtime as _state_runtime               # noqa: E402

CFG.INCOGNITO = True
CFG.STATE_STORE = True
CFG.WORKER_PERMISSIONS = True
CFG.WORKER_WORKTREES = False
_tmp = tempfile.mkdtemp()
CFG.PERMISSIONS_GRANTS_PATH = os.path.join(_tmp, "grants.toml")
CFG.PERMISSIONS_LOG_PATH = os.path.join(_tmp, "log.jsonl")
tasklog.PATH = os.path.join(_tmp, "task-log.jsonl")

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


class HoldingBridge:
    """No process; a turn that never ends, so the worker stays parked."""

    def __init__(self, **kw):
        self.kw = kw
        self.session_id = "fake-session"
        self.alive = True
        self.responses: list[tuple] = []
        self._never = threading.Event()

    def start(self): pass
    def send(self, text): pass
    def interrupt(self): pass

    def stop(self):
        self.alive = False
        self._never.set()

    def wait_for_turn(self, timeout=0, turn=None):
        self._never.wait(30)
        return None

    def respond_permission(self, rid, allow, msg, inp):
        self.responses.append((rid, allow))


workers.bridge_for = lambda **kw: HoldingBridge(**kw)
workers.SOCKET_PATH = os.path.join(_tmp, "test.sock")


def cards() -> list[dict]:
    data, _ = _state_runtime.get().snapshot("permissions")
    return list(data["pending"])


def fresh():
    _state_runtime.reset()
    pool = workers.WorkerPool(on_event=lambda *a: None,
                              store=tasks.TaskStore(root=tempfile.mkdtemp()))
    lane_repo.bind(pool)
    return pool


def parked_worker(pool, label):
    ok, why = pool.spawn(label, "do the thing")
    assert ok, why
    w = pool.get(label)
    w.gate.handle(f"req-{label}", "Bash", {"command": "git push origin main"})
    return w


print("\n  (a) closing a card dismisses it without deciding\n")

pool = fresh()
w = parked_worker(pool, "linuxvm")
check("the ask is on screen", [c["agent"] for c in cards()], ["linuxvm"])
n = permissions.dismiss_cards(request_id="req-linuxvm")
check("dismiss touched one card", n, 1)
check("the card is kept, marked dismissed (reversible, in the record)",
      [c.get("dismissed") for c in cards()], [True])
check("it did NOT approve or deny: the CLI heard nothing",
      w.bridge.responses, [])
check("the ask is still parked on the gate", w.gate.pending is not None, True)
check("dismissing twice changes nothing",
      permissions.dismiss_cards(request_id="req-linuxvm"), 0)
n = permissions.dismiss_cards(request_id="req-linuxvm", dismissed=False)
check("it comes back on request", (n, cards()[0].get("dismissed")), (1, None))
permissions.dismiss_cards(request_id="req-linuxvm")
w.resolve_permission(True)
check("answering a dismissed ask removes it for good", cards(), [])
check("and that answer is the one that went to the CLI",
      w.bridge.responses, [("req-linuxvm", True)])


print("\n  (b) the verb clears an orphan whose task has finished\n")

pool = fresh()
w = parked_worker(pool, "orphan")
# The orphan: the ask is gone from the gate (the CLI withdrew it, the process
# died) but its card is still in the slice, and the task has since finished.
w.gate._pending.clear()
w.rec.status = tasks.FINISHED
w.rec.summary = "ssh done"
pool.store.save(w.rec)
check("setup: a card with nothing behind it", [c["agent"] for c in cards()],
      ["orphan"])
ok, why = pool.attention_close("orphan", "approved earlier, task finished")
check("the verb succeeds", ok, True)
check("...and says it removed the card", "orphaned permission card" in why, True)
check("the card is gone from the screen", cards(), [])
check("the task record is closed out too",
      pool.store.load("orphan").closed_at > 0, True)

# Already closed and gone from the queue: the verb must still clear a card.
pool = fresh()
w = parked_worker(pool, "orphan2")
w.gate._pending.clear()
w.rec.status = tasks.FINISHED
w.rec.closed_at = time.time()
pool.store.save(w.rec)
ok, why = pool.attention_close("orphan2", "clear it")
check("an already-closed task's card can still be cleared", (ok, cards()),
      (True, []))
ok, why = pool.attention_close("orphan2", "again")
check("with no card and no queue entry it still refuses", ok, False)

# A card whose ask is genuinely still parked is hidden, never stranded.
pool = fresh()
w = parked_worker(pool, "live")
ok, why = pool.attention_close("live", "not now")
check("a live ask is dismissed, not purged",
      (ok, [c.get("dismissed") for c in cards()], w.gate.pending is not None),
      (True, [True], True))


print("\n  (c) resolution and task end clear the card\n")

pool = fresh()
w = parked_worker(pool, "resolved")
w.resolve_permission(False)
check("deny clears the card", cards(), [])

for status in (tasks.FINISHED, tasks.FAILED, tasks.CANCELLED):
    pool = fresh()
    w = parked_worker(pool, f"end-{status}")
    check(f"setup ({status}): card up", len(cards()), 1)
    w._close(status)
    check(f"a task that ends {status} takes its card with it", cards(), [])
    check(f"...and its gate holds nothing ({status})", w.gate.pending, None)

pool = fresh()
a = parked_worker(pool, "keep")
b = parked_worker(pool, "go")
b._close(tasks.FINISHED)
check("only the ended task's card goes",
      [c["agent"] for c in cards()], ["keep"])
a.retire()
check("retiring a worker (sleep-resume, teardown) clears its card too",
      cards(), [])

pool = fresh()
w = parked_worker(pool, "stale")
w.gate._pending.clear()
check("sweep removes a card no live gate is holding",
      (permissions.sweep_orphans(), cards()), (1, []))
w = parked_worker(pool, "fresh")
check("...and leaves a card that is live",
      (permissions.sweep_orphans(), len(cards())), (0, 1))

# The Approve/Deny buttons on an orphan: nothing live can take the answer, so
# the press itself takes the dead card down instead of doing nothing.
from vori.session import VoiceSession  # noqa: E402


class _Ui:
    def event(self, *a, **k): pass


class _Stub:
    _pending_consent = None
    _main_gate = None
    _pool = None
    ui = _Ui()


pool = fresh()
w = parked_worker(pool, "dead-button")
w.gate._pending.clear()
VoiceSession._resolve_permission_command(_Stub(), True)
check("pressing Approve on an orphaned card clears it", cards(), [])

print(f"\n  {sum(_results)}/{len(_results)} passed\n")
sys.exit(0 if all(_results) else 1)
