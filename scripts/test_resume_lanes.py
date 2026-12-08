#!/usr/bin/env python3
"""T9 — lanes resume by
themselves at boot, and say why.

A fake pool: the real `WorkerPool`, `TaskStore` and `Worker`, with the CLI
bridge faked so nothing spawns. Each section names the mutation that turns it
red; they were run, not just written.

  1. shutdown stamp   — `stamp_interrupted` marks live lanes and only them;
                        `VoiceSession.shutdown` calls it BEFORE `stop_all`.
  2. cause            — stamped -> shutdown; else boot later than the last
                        write -> reboot; else crash.
  3. resume           — orphan with a session id relaunches on the SAME
                        session, told it was interrupted, harvest quoted,
                        stamp cleared.
  4. refusals         — CANCELLED stays stopped; no session id is named;
                        the cap holds; RESUME_INTERRUPTED_LANES off resumes
                        nothing; a lane orphaned by an EARLIER boot is not
                        retried.
  5. blocked on words — channel reopened, nothing sent.
  6. the screen       — one line per cause; the old "say resume and the label"
                        announcement is gone from `_start_workers`.

Run:  python scripts/test_resume_lanes.py
"""
from __future__ import annotations

import inspect
import os
import sys
import tempfile
import time
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import tasklog, tasks, workers
from vori.config import CFG
from vori.state import runtime as _state_runtime

tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")
CFG.WORKER_WORKTREES = False
CFG.WORKER_PERMISSIONS = False

_results: list[bool] = []


def check(name, got, want):
    ok = got == want
    _results.append(ok)
    print(f"{'  ok' if ok else 'FAIL'}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def truthy(name, got):
    check(name, bool(got), True)


class FakeBridge:
    made: list["FakeBridge"] = []

    def __init__(self, **kw):
        self.resume = kw.get("resume")
        self.sent: list[str] = []
        self.session_id = self.resume or "fake"
        self.alive = True
        self.started = False
        FakeBridge.made.append(self)

    def start(self):
        self.started = True

    def send(self, text):
        self.sent.append(text)

    def wait_for_turn(self, timeout=0, turn=None):
        time.sleep(0.02)

    def interrupt(self):
        pass

    def stop(self, grace=5.0):
        self.alive = False

    def respond_permission(self, *a, **kw):
        pass


workers.bridge_for = lambda **kw: FakeBridge(**kw)
def _slow_harvest(rec, reason):
    time.sleep(0.3)            # a git commit: the resume must wait for it
    rec.harvest_note = "wip: half a fix"
    return rec.harvest_note


workers._harvest = _slow_harvest

NOW = time.time()
DEAD_PID = 2_999_999


def fresh_pool():
    _state_runtime.reset()
    FakeBridge.made.clear()
    store = tasks.TaskStore(root=tempfile.mkdtemp())
    return workers.WorkerPool(on_event=lambda *a: None, store=store), store


def seed(store, label, status=tasks.RUNNING, session="sess", age=600,
         by="", **kw):
    rec = tasks.TaskRecord(label=label, prompt="do it", status=status,
                           session_id=session, pid=DEAD_PID,
                           spawned_at=NOW - 9999, updated_at=NOW - age,
                           interrupted_by=by, **kw)
    store.save(rec, touch=False)
    return rec


def sent_to(session):
    return "".join("".join(b.sent) for b in FakeBridge.made
                   if b.resume == session)


# 1 ------------------------------------------------------------------------
print("\n  the shutdown stamp\n")
pool, store = fresh_pool()
seed(store, "live")
seed(store, "done", status=tasks.FINISHED)
seed(store, "asked", status=tasks.BLOCKED)
stamped = pool.stamp_interrupted("shutdown")
check("live and blocked lanes are stamped, a finished one is not",
      sorted(stamped), ["asked", "live"])
check("...the stamp is the cause", store.load("live").interrupted_by, "shutdown")
truthy("...and carries a time", store.load("live").interrupted_at >= NOW)
check("...the status stays open (no verdict at teardown)",
      store.load("live").status, tasks.RUNNING)
check("a finished lane carries no stamp", store.load("done").interrupted_by, "")

from vori.session import VoiceSession  # noqa: E402

# The teardown body lives in `_shutdown_teardown`; `shutdown` only sets the
# flag and delegates, so the ordering is a property of the former.
src = inspect.getsource(VoiceSession._shutdown_teardown)
truthy("shutdown stamps before it stops the pool",
       0 <= src.find("stamp_interrupted") < src.find("_pool.stop_all()"))

# 2 ------------------------------------------------------------------------
print("\n  the cause\n")
_real_boot = workers._kernel_boot_time
pool, store = fresh_pool()
seed(store, "quit-lane", by="shutdown", session="s-quit")
seed(store, "old-lane", age=7200, session="s-old")         # heard 2h ago
seed(store, "new-lane", age=60, session="s-new")           # heard 1m ago
workers._kernel_boot_time = lambda: NOW - 3600             # booted 1h ago
try:
    stale = pool.reconcile()
finally:
    workers._kernel_boot_time = _real_boot
causes = {r.label: r.interrupted_by for r in stale}
check("a stamped lane keeps the cause it was given", causes["quit-lane"], "shutdown")
check("boot later than the last write reads as a reboot", causes["old-lane"], "reboot")
check("boot earlier than the last write reads as a crash", causes["new-lane"], "crash")
truthy("...and the last-heard time survives the reconcile's own save",
       abs(store.load("old-lane").interrupted_at - (NOW - 7200)) < 1)

# 3 ------------------------------------------------------------------------
print("\n  resume\n")
CFG.WORKER_CAP = 4
res = pool.resume_interrupted(stale)
check("all three came back",
      sorted(l for l, _ in res["resumed"]), ["new-lane", "old-lane", "quit-lane"])
check("...each on its own session id",
      sorted(b.resume for b in FakeBridge.made), ["s-new", "s-old", "s-quit"])
note = sent_to("s-quit")
truthy("the quit lane is told Ginu quit", "Ginu was quit" in note)
truthy("...that it was mid-task and must reconcile first",
       "mid-task" in note and "git status" in note)
truthy("...and what the harvest committed for it", '"wip: half a fix"' in note)
truthy("the reboot lane is told it was rebooted", "Ginu was rebooted" in sent_to("s-old"))
truthy("the crash lane is told it was killed", "Ginu was killed" in sent_to("s-new"))
check("the stamp is cleared on resume, so it cannot explain a later death",
      store.load("quit-lane").interrupted_by, "")
check("...and the record is running again", store.load("quit-lane").status,
      tasks.RUNNING)

# 4 ------------------------------------------------------------------------
print("\n  refusals\n")
pool, store = fresh_pool()
seed(store, "stopped-by-the user", status=tasks.CANCELLED, session="s-x")
seed(store, "no-session", session="", by="shutdown")
seed(store, "ok", by="shutdown", session="s-ok")
stale = pool.reconcile()
res = pool.resume_interrupted(stale)
check("a lane the user cancelled is never touched", store.load("stopped-by-the user").status,
      tasks.CANCELLED)
check("...nor started", [b.resume for b in FakeBridge.made if b.resume == "s-x"], [])
check("a lane with no session id is named, not dropped",
      [(l, w) for l, w, _ in res["failed"] if l == "no-session"][0][0], "no-session")
check("...and the good one still resumed", [l for l, _ in res["resumed"]], ["ok"])

# `reconcile` only hands over live records, so the filter is a second line of
# defence — feed it directly, as a future caller might.
pool, store = fresh_pool()
cancelled = seed(store, "cancelled-stamped", status=tasks.CANCELLED,
                 session="s-c", by="shutdown")
unstamped = seed(store, "orphan-unstamped", status=tasks.ORPHANED, session="s-u")
res = pool.resume_interrupted([cancelled, unstamped])
check("a CANCELLED lane handed in directly is still refused",
      [b.resume for b in FakeBridge.made if b.resume == "s-c"], [])
check("...and so is an orphan with no recorded cause",
      [b.resume for b in FakeBridge.made if b.resume == "s-u"], [])

pool, store = fresh_pool()
seed(store, "older", age=900, by="shutdown", session="s-older")
seed(store, "newer", age=30, by="shutdown", session="s-newer")
seed(store, "middle", age=300, by="shutdown", session="s-mid")
CFG.WORKER_CAP = 2
try:
    stale = pool.reconcile()
    res = pool.resume_interrupted(stale)
finally:
    CFG.WORKER_CAP = 4
check("the cap holds, most recently updated first",
      sorted(l for l, _ in res["resumed"]), ["middle", "newer"])
check("...and the lane over the cap is named with the reason",
      [(l, "cap" in w) for l, w, _ in res["failed"]], [("older", True)])

pool, store = fresh_pool()
seed(store, "off", by="shutdown", session="s-off")
CFG.RESUME_INTERRUPTED_LANES = False
try:
    stale = pool.reconcile()
    res = pool.resume_interrupted(stale)
finally:
    CFG.RESUME_INTERRUPTED_LANES = True
check("RESUME_INTERRUPTED_LANES off: nothing is started", FakeBridge.made, [])
check("...but the lane is named", [l for l, _, _ in res["failed"]], ["off"])

pool, store = fresh_pool()
seed(store, "earlier-boot", status=tasks.ORPHANED, by="crash", session="s-e")
res = pool.resume_interrupted(pool.reconcile())
check("a lane orphaned by an EARLIER boot is not retried",
      (FakeBridge.made, res["resumed"]), ([], []))

# 5 ------------------------------------------------------------------------
print("\n  blocked on a question\n")
pool, store = fresh_pool()
seed(store, "asked", status=tasks.BLOCKED, by="shutdown", session="s-ask",
     question="which timeout?", blocked_since=NOW - 100)
res = pool.resume_interrupted(pool.reconcile())
check("it is reopened, not resumed", (res["waiting"], res["resumed"]),
      ([("asked", "shutdown")], []))
check("...the channel is live", [b.started for b in FakeBridge.made], [True])
check("...and nothing was sent down it", [b.sent for b in FakeBridge.made], [[]])
check("...and it is still blocked", store.load("asked").status, tasks.BLOCKED)

# 6 ------------------------------------------------------------------------
print("\n  the screen\n")
lines: list[str] = []
stub = types.SimpleNamespace(
    ui=types.SimpleNamespace(event=lambda kind, text, level=None: lines.append(text)),
    _pool=types.SimpleNamespace(resume_interrupted=lambda recs: {
        "resumed": [("alpha", "reboot"), ("beta", "reboot"), ("delta", "shutdown")],
        "waiting": [], "failed": [("gamma", "the cap is 4", "reboot")]}))
VoiceSession._resume_interrupted_lanes(stub, [])
check("one line per cause, naming the lanes",
      "   ⟲ resumed 2 lanes interrupted by the reboot: alpha, beta" in lines, True)
truthy("...and one for the quit", any("1 lane interrupted by the quit: delta" in l
                                      for l in lines))
truthy("a lane that could not come back is named with the verb offered",
       any(l.startswith("   ✗ gamma could not be resumed — the cap is 4")
           and "say resume and the label" in l for l in lines))
boot_src = inspect.getsource(VoiceSession._start_workers)
check("the old 'did not finish — say resume' announcement is gone",
      "did not finish" in boot_src, False)
truthy("...replaced by the resume", "_resume_interrupted_lanes" in boot_src)

# 7 ------------------------------------------------------------------------
print("\n  a refused resume puts the stamp back\n")
pool, store = fresh_pool()
seed(store, "refused", by="reboot", session="s-refused", age=600)
was_cap = CFG.WORKER_CAP
CFG.WORKER_CAP = 0                      # resume() refuses: "the cap is 0"
try:
    res = pool.resume_interrupted(pool.reconcile())
finally:
    CFG.WORKER_CAP = was_cap
check("the refusal is reported with its cause",
      [(l, c) for l, _w, c in res["failed"]], [("refused", "reboot")])
back = store.load("refused")
check("...the record still carries its cause", back.interrupted_by, "reboot")
truthy("...and the time it was interrupted", back.interrupted_at > 0)
check("...and is still ORPHANED", back.status, tasks.ORPHANED)
check("...and nothing was launched", FakeBridge.made, [])

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
