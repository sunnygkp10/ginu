#!/usr/bin/env python3
"""A worker whose turn dies on the engine's usage limit is paused, not failed;
the pool resumes it on reset; a non-limit error still fails.

No real CLI: the bridge is faked, as in test_worker_deaths.py.
Run: python scripts/test_limit_pause.py   (or pytest)
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from vori import limitwatch as lw, tasklog, tasks, workers   # noqa: E402
from vori.config import CFG                                  # noqa: E402

tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")
CFG.WORKER_WORKTREES = False
CFG.INCOGNITO = False

LIMIT = ("subtype=error_during_execution | result=\"You've hit your session "
         "limit · resets 4:15pm (America/Denver)\"")


class Bridge:
    platform = "claude"
    session_id = "sess-1"
    alive = True
    rate_limit_info = None

    def interrupt(self): pass

    def stop(self): self.alive = False


class Turn:
    def __init__(self, detail, is_error=True):
        self.full_text = ""
        self.is_error = is_error
        self.was_interrupted = False
        self.auth_failed = False
        self.error_detail = detail


def worker(label="auth"):
    w = workers.Worker.__new__(workers.Worker)
    w.rec = tasks.TaskRecord(label=label, spawned_at=time.time(), session_id="sess-1",
                             status=tasks.RUNNING, platform="claude")
    w.store = tasks.TaskStore(root=tempfile.mkdtemp())
    w.bridge = Bridge()
    w.gate = None
    w._retired = False
    w._turn = None
    w._watching = True
    w._turn_lock = threading.Lock()
    w.events = []
    w.on_event = lambda k, r, d: w.events.append((k, d))
    w.on_tail_line = None
    w.store.save(w.rec)
    return w


def install(path=None):
    watcher = lw.LimitWatcher(path or os.path.join(tempfile.mkdtemp(), "lw.json"),
                              probe=lambda p: lw.ProbeResult(None), log=lambda m: None)
    lw.install(watcher)
    return watcher


def test_limit_turn_parks_the_lane_and_schedules_a_wake():
    watcher = install()
    w = worker()
    w._judge_turn(Turn(LIMIT))
    rec = w.store.load("auth")
    assert rec.status == tasks.PARKED, rec.status
    assert rec.paused_reason == "usage limit" and rec.resume_at > time.time()
    assert rec.session_id == "sess-1"                       # the conversation is kept
    assert [k for k, _ in w.events] == ["paused"], w.events
    assert "resumes ~" in w.events[0][1]
    assert watcher.pauses["claude"].labels == ["auth"]
    lw.install(None)


def test_structured_event_time_wins_over_prose():
    watcher = install()
    w = worker()
    w.bridge.rate_limit_info = {"status": "rejected", "resetsAt": int(time.time()) + 5000}
    w._judge_turn(Turn("You've hit your session limit"))
    assert watcher.pauses["claude"].source == lw.STRUCTURED
    lw.install(None)


def test_other_errors_still_fail():
    install()
    w = worker()
    w._judge_turn(Turn("subtype=error | result='segfault'"))
    assert w.store.load("auth").status == tasks.FAILED
    assert [k for k, _ in w.events] == ["failed"]
    lw.install(None)


def test_no_watcher_means_failed_not_stranded():
    lw.install(None)
    w = worker()
    w._judge_turn(Turn(LIMIT))
    assert w.store.load("auth").status == tasks.FAILED


def test_pool_resumes_paused_lanes_only():
    install()
    w = worker("auth")
    w._judge_turn(Turn(LIMIT))
    store = w.store
    other = tasks.TaskRecord(label="other", status=tasks.PARKED, session_id="s2")
    store.save(other)
    calls = []
    fake = types.SimpleNamespace(
        store=store,
        resume=lambda label, note=None, reopen_only=False: (calls.append((label, note)) or (True, label)))
    resumed, failed = workers.WorkerPool.resume_after_limit(fake, "claude", ["auth", "other", "gone"])
    assert resumed == ["auth"] and failed == [], (resumed, failed)
    assert [c[0] for c in calls] == ["auth"] and "usage limit has reset" in calls[0][1]
    rec = store.load("auth")
    assert rec.paused_reason == "" and rec.resume_at == 0.0
    lw.install(None)


def test_failed_resume_is_reported_and_not_left_parked():
    install()
    w = worker("auth")
    w._judge_turn(Turn(LIMIT))
    fake = types.SimpleNamespace(store=w.store,
                                 resume=lambda *a, **k: (False, "the cap is 3"))
    resumed, failed = workers.WorkerPool.resume_after_limit(fake, "claude", ["auth"])
    assert resumed == [] and failed == [("auth", "the cap is 3")]
    assert w.store.load("auth").status == tasks.FAILED
    lw.install(None)


def test_card_follows_a_moved_wake():
    watcher = install()
    w = worker("auth")
    w._judge_turn(Turn(LIMIT))
    pause = watcher.pauses["claude"]
    pause.wake_at += 3600
    fake = types.SimpleNamespace(store=w.store)
    workers.WorkerPool.refresh_pause(fake, "claude", pause)
    assert w.store.load("auth").resume_at == pause.wake_at
    lw.install(None)


def test_boot_adopts_a_parked_lane_with_no_pending_wake():
    w = worker("auth")
    install()
    w._judge_turn(Turn(LIMIT))
    fresh = install()                                       # watcher file lost
    fake = types.SimpleNamespace(store=w.store)
    assert workers.WorkerPool.adopt_paused(fake, fresh) == 1
    assert fresh.pauses["claude"].labels == ["auth"]
    lw.install(None)


if __name__ == "__main__":
    bad = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn(); print("  ok  ", name)
            except Exception as e:
                bad += 1; print("  FAIL", name, repr(e))
    sys.exit(1 if bad else 0)
