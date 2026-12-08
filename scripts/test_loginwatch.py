#!/usr/bin/env python3
"""loginwatch: an expired engine login is classified, held, said once, retried.

Both sides of the classifier (auth strings in, ordinary failures out), the
one-announcement hold, the pool queueing a spawn instead of starting it, and
the retry path with a probe that is logged-out / logged-in / can't-tell.

Run: python scripts/test_loginwatch.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["VORI_TASK_LOG_PATH"] = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lane_repo                                    # noqa: E402
from vori import loginwatch as lw, tasks, workers   # noqa: E402
from vori.state import runtime as _state_runtime    # noqa: E402
from vori.config import CFG                         # noqa: E402

CFG.INCOGNITO = True

CLOUDFLARE = "Failed to authenticate. API Error: 403 Attention Required! | Cloudflare"


# -- classifier -------------------------------------------------------------------

def test_real_auth_strings_are_login_failures():
    for text in (
        CLOUDFLARE,
        "Failed to authenticate: OAuth session expired and could not be refreshed",
        "Not logged in · Please run /login",
        "OAuth token has expired. Please run /login",
        'API Error: 401 {"type":"error","error":{"type":"authentication_error"}}',
        "API Error: 403 Attention Required! | Cloudflare",   # status + challenge page
        "Invalid authentication credentials",
    ):
        assert lw.is_login_failure("claude", text), text


def test_structured_flag_alone_is_enough():
    assert lw.is_login_failure("claude", "", auth_flag=True)


def test_ordinary_failures_are_not():
    for text in (
        "",
        "the claude process exited with code 1 — stderr: ENOENT",
        "You've hit your session limit · resets 4:15pm (America/Denver)",
        "API Error: 529 Overloaded. This is a server-side issue",
        "There's an issue with the selected model (claude-x). API Error: 404",
        # a 403 about plan/model access is NOT fixed by logging in
        "API Error: 403 permission_error: your plan does not have access to this model",
        "tests failed: 3 assertions, see auth_test.py line 403",
        "no reply in 600s — the process was still alive",
    ):
        assert not lw.is_login_failure("claude", text), text


def test_unknown_engine_is_never_a_login_failure():
    assert not lw.is_login_failure("codex", CLOUDFLARE, auth_flag=True)
    assert not lw.is_login_failure("", CLOUDFLARE)


def test_message_is_plain_and_voice_safe():
    m = lw.message("claude")
    assert m == "Claude is logged out — run claude and log in, then say retry."
    assert "403" not in m and "Cloudflare" not in m


# -- probe ------------------------------------------------------------------------

def _runner(stdout="", stderr="", code=0, raises=None):
    def run(argv, **kw):
        if raises:
            raise raises
        return subprocess.CompletedProcess(argv, code, stdout, stderr)
    return run


def test_probe_three_answers():
    assert lw.probe("claude", run=_runner(stdout="ok")) is True
    assert lw.probe("claude", run=_runner(stdout=CLOUDFLARE, code=1)) is False
    assert lw.probe("claude", run=_runner(raises=subprocess.TimeoutExpired("claude", 1))) is None
    assert lw.probe("claude", run=_runner(stderr="boom", code=2)) is None
    assert lw.probe("nosuch") is None


# -- hold -------------------------------------------------------------------------

def test_first_failure_announces_once_and_holds():
    w = lw.LoginWatch()
    assert not w.held("claude")
    assert w.note_failure("claude", "a") is True
    assert w.note_failure("claude", "b") is False
    assert w.held("claude") and not w.held("codex")
    w.hold_spawn("claude", "c")
    held, failed = w.release("claude")
    assert held == ["c"] and failed == ["a", "b"]
    assert not w.held("claude")
    assert w.note_failure("claude", "d") is True      # a new loss announces again


def test_hold_survives_a_restart():
    path = os.path.join(tempfile.mkdtemp(), "loginwatch.json")
    w = lw.LoginWatch(path)
    w.note_failure("claude", "a")
    w.hold_spawn("claude", "q")
    again = lw.LoginWatch(path)
    assert again.held("claude")
    assert again.release("claude") == (["q"], ["a"])


def test_tick_probes_rate_limited_and_calls_back_only_when_logged_in():
    t = [1000.0]
    answers = [None, False, True]
    back = []
    w = lw.LoginWatch(clock=lambda: t[0], probe=lambda p: answers.pop(0),
                      on_back=back.append)
    w.note_failure("claude", "a")
    assert w.tick() == [] and back == []           # None: can't tell, no restart
    assert w.tick() == []                           # too soon: no second probe
    assert len(answers) == 2
    t[0] += lw.AUTO_PROBE_EVERY_S
    assert w.tick() == [] and back == []           # False: still out
    t[0] += lw.AUTO_PROBE_EVERY_S
    assert w.tick() == ["claude"] and back == ["claude"]


def test_probe_that_raises_does_not_crash_tick():
    def boom(p):
        raise RuntimeError("x")
    w = lw.LoginWatch(probe=boom)
    w.note_failure("claude", "a")
    assert w.tick() == []


# -- the pool ---------------------------------------------------------------------

def _pool():
    _state_runtime.reset()
    pool = workers.WorkerPool(on_event=lambda *a: None,
                              store=tasks.TaskStore(root=tempfile.mkdtemp()))
    lane_repo.bind(pool)
    return pool


def test_spawn_while_held_is_queued_not_started():
    pool = _pool()
    w = lw.LoginWatch()
    lw.install(w)
    try:
        w.note_failure("claude", "dead")
        ok, why = pool.spawn("fresh", "do the thing", title="Fresh", platform="claude")
        assert ok is False
        assert "logged out" in why and "retry" in why and "Cloudflare" not in why
        rec = pool.store.load("fresh")
        assert rec is not None and rec.status == tasks.QUEUED
        assert rec.login_hold == "claude"
        assert not pool.workers                    # nothing started
        assert w.status()["claude"]["held"] == ["fresh"]
        # an already-queued record is held the same way
        pool.queue_task("old", "brief", title="Old", platform="claude")
        ok, why = pool.run_queued("old")
        assert ok is False and pool.store.load("old").status == tasks.QUEUED
        assert pool.store.load("old").login_hold == "claude"
    finally:
        lw.install(None)


def test_retry_starts_held_and_restarts_login_failed(monkeypatch=None):
    pool = _pool()
    w = lw.LoginWatch(probe=lambda p: True)
    lw.install(w)
    ran, respawned = [], []
    pool.run_queued = lambda label, model="": (ran.append(label) or (True, label))
    pool.spawn = lambda label, prompt, **kw: (respawned.append(label) or (True, label))
    try:
        pool.queue_task("waiting", "brief", title="W", platform="claude")
        q = pool.store.load("waiting")
        q.login_hold = "claude"
        pool.store.save(q)
        pool.store.save(tasks.TaskRecord(
            label="died", prompt="redo me", status=tasks.FAILED, login_hold="claude",
            result=lw.message("claude")))
        w.note_failure("claude", "died")
        w.hold_spawn("claude", "waiting")

        res = pool.retry_login("claude")
        assert res["ok"] and sorted(res["started"]) == ["died-retry", "waiting"], res
        assert ran == ["waiting"] and respawned == ["died-retry"]
        assert not w.held("claude")
        assert pool.store.load("waiting").login_hold == ""
        # the dead record is archived, not left on the board as a failure
        assert pool.store.load("died") is None
    finally:
        lw.install(None)


def test_retry_refuses_while_probe_says_still_logged_out():
    pool = _pool()
    w = lw.LoginWatch(probe=lambda p: False)
    lw.install(w)
    try:
        w.note_failure("claude", "died")
        res = pool.retry_login("claude")
        assert res["ok"] is False and "still logged out" in res["error"]
        assert w.held("claude")                     # hold stays
    finally:
        lw.install(None)


def test_retry_goes_ahead_when_probe_cannot_tell():
    pool = _pool()
    w = lw.LoginWatch(probe=lambda p: None)
    lw.install(w)
    try:
        w.note_failure("claude", "gone")
        res = pool.retry_login("claude")
        assert res["ok"] is True and not w.held("claude")
    finally:
        lw.install(None)


def test_retry_with_nothing_held_is_a_quiet_no_op():
    pool = _pool()
    lw.install(lw.LoginWatch())
    try:
        res = pool.retry_login("claude")
        assert res["ok"] and res["started"] == []
    finally:
        lw.install(None)


# -- the worker -------------------------------------------------------------------

def test_worker_death_on_login_is_filed_as_login_failure_and_announced_once():
    events = []
    store = tasks.TaskStore(root=tempfile.mkdtemp())
    w = lw.LoginWatch()
    lw.install(w)
    try:
        def make(label):
            rec = tasks.TaskRecord(label=label, status=tasks.RUNNING, platform="claude")
            worker = workers.Worker.__new__(workers.Worker)
            worker.rec, worker.store = rec, store
            worker.on_event = lambda kind, r, d: events.append((kind, r.label, d))
            worker.bridge = type("B", (), {"platform": "claude", "auth_detail": ""})()
            worker._close = lambda status: setattr(rec, "status", status)
            return worker
        workers._harvest, saved = (lambda rec, why: ""), workers._harvest
        try:
            a, b = make("a"), make("b")
            assert a._fail_for_login(CLOUDFLARE) is True
            assert b._fail_for_login(CLOUDFLARE) is True
        finally:
            workers._harvest = saved
        assert [e[0] for e in events] == ["login"]          # once, not twice
        assert events[0][2] == lw.message("claude")
        rec = store.load("a")
        assert rec.status == tasks.FAILED and rec.login_hold == "claude"
        assert "Cloudflare" not in rec.result and "403" not in rec.result
    finally:
        lw.install(None)


def test_worker_ordinary_failure_is_left_to_the_normal_path():
    store = tasks.TaskStore(root=tempfile.mkdtemp())
    w = lw.LoginWatch()
    lw.install(w)
    try:
        worker = workers.Worker.__new__(workers.Worker)
        worker.rec = tasks.TaskRecord(label="x", status=tasks.RUNNING, platform="claude")
        worker.store = store
        worker.on_event = lambda *a: None
        worker.bridge = type("B", (), {"platform": "claude", "auth_detail": ""})()
        assert worker._fail_for_login("pytest: 2 failed") is False
        assert not w.held("claude")
    finally:
        lw.install(None)


if __name__ == "__main__":
    bad = 0
    for name, fn in sorted((n, f) for n, f in globals().items()
                           if n.startswith("test_") and callable(f)):
        try:
            fn()
            print(f"  ok    {name}")
        except Exception as e:      # noqa: BLE001
            bad += 1
            import traceback
            traceback.print_exc()
            print(f"  FAIL  {name}: {e!r}")
    raise SystemExit(1 if bad else 0)
