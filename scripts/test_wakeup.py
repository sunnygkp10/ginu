#!/usr/bin/env python3
"""Surviving the machine going to sleep — driven on a fake clock, no lid.

Five things have to be true and none of them can be checked by hand:

  1. the detector notices a sleep, whichever clock the platform suspends,
     and does NOT notice a garbage-collection pause
  2. the bridge comes back on the SAME conversation, not a new one
  3. workers resume automatically — nobody is asked anything
  4. a resumed worker is TOLD it was interrupted and made to verify its
     worktree before it continues; a silent resume is the dangerous one
  5. a worker that could not be resumed is named in the report, not
     quietly dropped

Nothing here opens audio. A live voice session owns the device.

Run:  .venv/bin/python scripts/test_wakeup.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import clock, tasklog, tasks, wakeup, workers
from vori.cli_bridge import ClaudeBridge
from vori.config import CFG
from vori.state import runtime as _state_runtime
from vori.watchdog import AudioWatchdog, OK, STALLED, GAVE_UP

# TaskStore.save() appends to tasklog.PATH (default ~/.vori/task-log.jsonl)
# on every status change — route it to scratch so this doesn't leave fake
# rows in the user's real log.
tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def truthy(name: str, got) -> None:
    check(name, bool(got), True)


# ---------------------------------------------------------------------------
print("\n  the two clocks\n")

check("now() is the monotonic one", clock.now() > 0, True)
check("wall() is the epoch one", clock.wall() > 1_700_000_000, True)
a, b = clock.now(), clock.now()
check("now() never goes backwards", b >= a, True)


# ---------------------------------------------------------------------------
print("\n  the sleep detector\n")

# The whole point of taking two clocks is that only ONE of them is guaranteed
# to show the gap, and which one is a platform detail. Both shapes, same
# verdict.
POLL = 5.0

d = wakeup.SleepDetector(interval=POLL, threshold=60.0)
d.prime(1000.0, 5000.0)
check("a normal tick is not a sleep", d.tick(1005.0, 5005.0), 0.0)
check("jitter is not a sleep", d.tick(1010.4, 5010.4), 0.0)

# macOS / Linux shape: monotonic is suspended with the machine, so the
# sampling thread believes it waited its usual 5s and only the wall clock
# knows three hours went by.


def settle(d, mono, wall, n=4):
    """n normal ticks after a wake; returns (last mono, last wall, reports)."""
    out = []
    for _ in range(n):
        mono, wall = mono + POLL, wall + POLL
        out.append(d.tick(mono, wall))
    return mono, wall, out


d = wakeup.SleepDetector(interval=POLL, threshold=60.0)
d.prime(1000.0, 5000.0)
check("the wake itself is held, not reported",
      d.tick(1005.0, 5000.0 + 5.0 + 3600.0), 0.0)
_, _, out = settle(d, 1005.0, 5005.0 + 3600.0)
check("a sleep the wall clock alone saw is caught after 4 normal ticks",
      [round(x) for x in out], [0, 0, 0, 3600])

# Windows shape: monotonic keeps counting through standby, so the thread's
# own wait overran by the whole sleep and both clocks agree.
d = wakeup.SleepDetector(interval=POLL, threshold=60.0)
d.prime(1000.0, 5000.0)
d.tick(1005.0 + 3600.0, 5005.0 + 3600.0)
_, _, out = settle(d, 1005.0 + 3600.0, 5005.0 + 3600.0)
check("a sleep both clocks saw is caught", round(out[-1]), 3600)

# Reported once. A detector that re-reports the same gap on the next tick
# would restart the bridge every five seconds for the rest of the session.
d = wakeup.SleepDetector(interval=POLL, threshold=60.0)
d.prime(1000.0, 5000.0)
d.tick(1005.0, 5000.0 + 5.0 + 3600.0)
m, w_, out = settle(d, 1005.0, 5005.0 + 3600.0)
check("the gap is reported once", round(out[-1]), 3600)
check("the same gap is not reported twice",
      settle(d, m, w_, 10)[2], [0.0] * 10)

# DarkWake storm: the machine wakes for a few seconds, sleeps again, over and
# over. Each wake shows a gap; none stays awake for 4 ticks. One report, at
# the end, carrying the summed gap.
d = wakeup.SleepDetector(interval=POLL, threshold=60.0)
d.prime(1000.0, 5000.0)
m, w_ = 1000.0, 5000.0
reports = []
for gap in (300.0, 600.0, 900.0, 120.0):
    w_ += POLL + gap                      # slept: only the wall clock moves
    m += POLL
    reports.append(d.tick(m, w_))
    for _ in range(3):                    # short wake: 3 normal ticks only
        m, w_ = m + POLL, w_ + POLL
        reports.append(d.tick(m, w_))
check("a DarkWake storm reports nothing while it lasts",
      reports, [0.0] * len(reports))
_, _, out = settle(d, m, w_)
# the last short wake already had 3 normal ticks; the 4th confirms it
check("...then ONE wake carrying the summed gap",
      [round(x) for x in out], [1920, 0, 0, 0])

# Awake time counts too: 4 ticks of a fast sampler is not 20 seconds.
d = wakeup.SleepDetector(interval=1.0, threshold=60.0)
d.prime(1000.0, 5000.0)
d.tick(1001.0, 5001.0 + 600.0)
fast = [d.tick(1001.0 + i, 5001.0 + 600.0 + i) for i in range(1, 20)]
check("4 ticks but under 20s awake is not yet a real wake",
      fast, [0.0] * 19)
check("...the 20th second confirms it",
      round(d.tick(1021.0, 5021.0 + 600.0)), 600)

# A sub-threshold blip while nothing is pending never starts a report.
d = wakeup.SleepDetector(interval=POLL, threshold=60.0)
d.prime(1000.0, 5000.0)
check("no gap, no report, however many ticks",
      settle(d, 1000.0, 5000.0, 12)[2], [0.0] * 12)

# A clock that jumps BACKWARDS is never a sleep — that is a correction, and
# treating it as a wake would restart everything for nothing.
d = wakeup.SleepDetector(interval=POLL, threshold=60.0)
d.prime(1000.0, 5000.0)
check("a backwards clock step is not a sleep",
      d.tick(1005.0, 5005.0 - 900.0), 0.0)

# Under the threshold: a laptop that dozed for twenty seconds does not need
# its bridge rebuilt.
d = wakeup.SleepDetector(interval=POLL, threshold=60.0)
d.prime(1000.0, 5000.0)
check("a short doze is below the bar", d.tick(1005.0, 5025.0), 0.0)

# Never primed: the very first reading cannot be a gap.
d = wakeup.SleepDetector(interval=POLL, threshold=60.0)
check("the first tick primes rather than fires", d.tick(9e9, 9e9), 0.0)

check("a duration is said, not printed", wakeup.describe(7200), "2 hours")
check("...minutes below the hour", wakeup.describe(600), "10 minutes")
check("...and seconds below that", wakeup.describe(30), "30 seconds")


# ---------------------------------------------------------------------------
print("\n  the watcher fires the handler\n")

fired: list[float] = []
w = wakeup.DivergenceWatcher(fired.append, interval=0.05, threshold=0.2,
                             confirm_ticks=2, min_awake_s=0)
w.start()
# Forge a sleep by winding the watcher's own anchors back — the detector
# cannot tell that from the machine having been away, which is the point.
w.detector._last_mono -= 30.0
w.detector._last_wall -= 30.0
for _ in range(40):
    if fired:
        break
    time.sleep(0.05)
w.stop()
truthy("a forged gap reaches the handler", fired)
check("...with roughly the right duration", 25 < (fired[0] if fired else 0) < 35,
      True)

# A handler that blows up must not take the watcher down with it, or the
# NEXT sleep goes unnoticed too.
boom: list[int] = []


def explode(_slept):
    boom.append(1)
    raise RuntimeError("recovery failed")


w = wakeup.DivergenceWatcher(explode, interval=0.05, threshold=0.2,
                             confirm_ticks=2, min_awake_s=0)
w.start()
for _ in range(2):
    w.detector._last_mono -= 30.0
    w.detector._last_wall -= 30.0
    time.sleep(0.3)
w.stop()
check("a handler that raises does not kill the watcher", len(boom) >= 2, True)

# Recovery is slow and happens ON this thread, so the time it takes is time
# the watcher did not spend sampling. Unless the anchors are reset afterwards
# a long recovery detects its own wake, forever.
again: list[float] = []


def slow(_slept):
    again.append(_slept)
    time.sleep(0.6)             # far longer than the 0.2s threshold


w = wakeup.DivergenceWatcher(slow, interval=0.05, threshold=0.2,
                             confirm_ticks=2, min_awake_s=0)
w.start()
w.detector._last_mono -= 30.0
w.detector._last_wall -= 30.0
time.sleep(1.5)
w.stop()
check("a slow recovery does not detect its own wake", len(again), 1)


# ---------------------------------------------------------------------------
print("\n  the bridge comes back on the same conversation\n")

spawned: list[list[str]] = []
b = ClaudeBridge(on_text=lambda t: None)
b.session_id = "sess-abc123"
b.proc = None
b.start = lambda: spawned.append(b._argv())          # no real process
b.stop = lambda grace=5.0: None
b.restart(resume=True)

truthy("the restart respawned", spawned)
argv = spawned[-1]
check("--resume is on the command line", "--resume" in argv, True)
check("...carrying the session we were already in",
      argv[argv.index("--resume") + 1], "sess-abc123")
check("the bridge still believes it is that session",
      b.session_id, "sess-abc123")

# The opposite, so the flag above is actually testing something.
spawned.clear()
b2 = ClaudeBridge(on_text=lambda t: None)
b2.session_id = "sess-abc123"
b2.proc = None
b2.start = lambda: spawned.append(b2._argv())
b2.stop = lambda grace=5.0: None
b2.restart(resume=False)
check("a deliberate fresh start carries no --resume",
      "--resume" in spawned[-1], False)


# ---------------------------------------------------------------------------
print("\n  the note a resumed worker is given\n")

note = wakeup.sleep_resume_note(3600 * 2)
truthy("it says the machine slept", "sleep" in note.lower())
truthy("...and for how long", "2 hours" in note)
truthy("it demands the worktree be checked", "git status" in note)
truthy("...and the diff read", "git diff" in note)
truthy("it forbids a blind re-apply",
       "without reading the file first" in note)
truthy("it does not ask whether to continue",
       "do not ask me whether to continue" in note.lower())
truthy("it does not tell the worker to start over",
       "do not restart the task" in note.lower())

parked = wakeup.sleep_resume_note(3600, permission="delete the build dir")
truthy("a lost permission ask is named",
       "delete the build dir" in parked)
truthy("...and said to be neither granted nor denied",
       "never granted and never denied" in parked)
check("a worker with nothing parked is not told about permissions",
      "granted" in note, False)


# ---------------------------------------------------------------------------
print("\n  workers resume without anyone being asked\n")


class FakeBridge:
    """Stands in for ClaudeBridge: same surface, no process. Records the
    `resume=` it was built with, which is the fact under test."""

    made: list["FakeBridge"] = []

    def __init__(self, **kw):
        self.kw = kw
        self.resume = kw.get("resume")
        self.sent: list[str] = []
        self.session_id = kw.get("resume") or "fake-session-1"
        self.alive = True
        self.started = False
        self.stopped = False
        FakeBridge.made.append(self)

    def start(self):
        self.started = True

    def send(self, text):
        self.sent.append(text)

    def wait_for_turn(self, timeout=0, turn=None):
        time.sleep(0.02)
        return None            # nothing completes during these tests

    def interrupt(self):
        pass

    def stop(self, grace=5.0):
        self.stopped = True
        self.alive = False

    def respond_permission(self, *a, **kw):
        pass


events: list[tuple[str, str]] = []
CFG.WORKER_WORKTREES = False
CFG.WORKER_PERMISSIONS = False
_real_bridge = workers.bridge_for
workers.bridge_for = lambda **kw: FakeBridge(**kw)

try:
    store = tasks.TaskStore(root=tempfile.mkdtemp())
    pool = workers.WorkerPool(
        on_event=lambda kind, rec, detail: events.append((kind, rec.label)),
        store=store)

    def seed(label, status, session_id="sess-" + "x", question=""):
        rec = tasks.TaskRecord(label=label, prompt="do the thing",
                               status=status, session_id=session_id,
                               question=question, spawned_at=clock.wall())
        store.save(rec)
        w = workers.Worker(rec, store, pool.on_event)
        w.bridge.start()
        pool.workers[label] = w
        return rec, w

    running, running_w = seed("router", tasks.RUNNING, "sess-router")
    asked, asked_w = seed("tests", tasks.BLOCKED, "sess-tests",
                          question="should I bump the timeout?")
    orphan, orphan_w = seed("docs", tasks.SPAWNED, "")     # never got an id

    FakeBridge.made.clear()
    state = pool.resume_after_sleep(7200.0)

    check("the running worker came back",
          state["resumed"], ["router"])
    check("nobody was asked anything first",
          [k for k, _ in events if k in {"blocked", "permission_ask"}], [])
    check("its stale process was killed, not kept",
          running_w.bridge.stopped, True)

    fresh = [b for b in FakeBridge.made if b.resume == "sess-router"]
    check("the replacement resumed the SAME worker session", len(fresh), 1)
    truthy("...and was told it had been interrupted",
           fresh and "went to sleep" in "".join(fresh[0].sent))
    truthy("...and made to verify its worktree first",
           fresh and "git status" in "".join(fresh[0].sent))
    truthy("...naming how long it was out",
           fresh and "2 hours" in "".join(fresh[0].sent))

    check("a worker blocked on a question is not pushed past it",
          state["waiting"], ["tests"])
    revived = [b for b in FakeBridge.made if b.resume == "sess-tests"]
    check("...but its channel is live again so an answer can reach it",
          [b.started for b in revived], [True])
    check("...and nothing was sent down it",
          [b.sent for b in revived], [[]])
    check("...and it is still blocked",
          store.load("tests").status, tasks.BLOCKED)

    check("a worker with no session id is named, not dropped",
          [l for l, _ in state["failed"]], ["docs"])
    truthy("...with the reason attached",
           "no session id" in dict(state["failed"])["docs"])
    check("...and its record says so", store.load("docs").status, tasks.FAILED)

    # A resume that throws on the way up is a failure to report, not an
    # exception that takes the whole wake handler with it.
    _state_runtime.reset()
    store2 = tasks.TaskStore(root=tempfile.mkdtemp())
    pool2 = workers.WorkerPool(on_event=lambda *a: None, store=store2)
    rec = tasks.TaskRecord(label="wedged", status=tasks.RUNNING,
                           session_id="sess-wedged", spawned_at=clock.wall())
    store2.save(rec)
    bad = workers.Worker(rec, store2, pool2.on_event)
    bad.bridge.start()
    pool2.workers["wedged"] = bad

    def refuse(**kw):
        raise RuntimeError("the CLI would not start")

    workers.bridge_for = lambda **kw: FakeBridge(**kw)
    _real_start = workers.Worker.start
    workers.Worker.start = lambda self, msg: refuse()
    try:
        state2 = pool2.resume_after_sleep(60.0)
    finally:
        workers.Worker.start = _real_start
    check("a worker that will not restart is reported",
          [l for l, _ in state2["failed"]], ["wedged"])
    check("...and not counted as resumed", state2["resumed"], [])
    check("...and its record is honest", store2.load("wedged").status,
          tasks.FAILED)

    # The switch exists, and off means off — but the task is still named,
    # because its process did not survive the sleep either and pretending it
    # was "left alone" would be the comfortable lie.
    from vori import session as _s

    _state_runtime.reset()
    store3 = tasks.TaskStore(root=tempfile.mkdtemp())
    pool3 = workers.WorkerPool(on_event=lambda *a: None, store=store3)
    store3.save(tasks.TaskRecord(label="quiet", status=tasks.RUNNING,
                                 session_id="sess-quiet"))

    class Stub:
        _pool = pool3
        ui = None

    was, CFG.WAKE_RESUME_WORKERS = CFG.WAKE_RESUME_WORKERS, False
    try:
        skipped = _s.VoiceSession._resume_workers_after_sleep(Stub(), 60.0)
    finally:
        CFG.WAKE_RESUME_WORKERS = was
    check("with auto-resume off nothing is resumed", skipped["resumed"], [])
    check("...but the task is still named",
          [l for l, _ in skipped["failed"]], ["quiet"])
    truthy("...with the way back attached",
           "say resume and the label" in dict(skipped["failed"])["quiet"])

    # And a pool that throws is a report, not a crashed wake handler.
    class Boom:
        ui = None

        class _pool:
            @staticmethod
            def resume_after_sleep(_s):
                raise RuntimeError("nope")
        _pool = _pool()

        def __init__(self):
            self.said = []
            self.ui = type("U", (), {
                "event": lambda _s2, *a, **k: self.said.append(a)})()

    boom_stub = Boom()
    out = _s.VoiceSession._resume_workers_after_sleep(boom_stub, 60.0)
    check("a pool that throws does not take the wake down",
          out, {"resumed": [], "waiting": [], "failed": []})
    truthy("...and says so", boom_stub.said)
finally:
    workers.bridge_for = _real_bridge


# ---------------------------------------------------------------------------
print("\n  the report\n")

from vori import session as sessionmod       # noqa: E402  (heavy import)


class Recorder:
    """Just enough session to call `_report_wake` against."""

    def __init__(self):
        self.lines: list[str] = []
        self.logged: list[str] = []
        self.pushed: list[dict] = []
        self.ui = self
        self._outbound = self

    def event(self, kind, text, level=None):
        self.lines.append(text)

    def _log(self, line):
        self.logged.append(line)

    def push(self, text, **kw):
        self.pushed.append({"text": text, **kw})


r = Recorder()
sessionmod.VoiceSession._report_wake(
    r, "2 hours", True,
    {"resumed": ["router", "tests"], "waiting": ["docs"],
     "failed": [("build", "no session id was recorded")]})

screen = "\n".join(r.lines)
truthy("the screen says how long we were out", "2 hours" in screen)
truthy("...that the conversation came back", "conversation resumed" in screen)
truthy("...which workers came back", "router, tests" in screen)
truthy("...who is still waiting", "docs" in screen)
truthy("...and names what could not be recovered", "build" in screen)
truthy("...with the reason", "no session id" in screen)

spoken = r.pushed[0]["text"] if r.pushed else ""
truthy("the spoken half is one line", "\n" not in spoken)
truthy("...and reads as speech, not a status page",
       "router and tests are running again" in spoken)
truthy("...naming the failure out loud", "build" in spoken)
check("it is a report, not a question", "?" in spoken, False)
check("...delivered as news through the queue",
      r.pushed[0].get("source"), "report")

r2 = Recorder()
sessionmod.VoiceSession._report_wake(
    r2, "40 minutes", False, {"resumed": [], "waiting": [], "failed": []})
truthy("a dead bridge is said plainly",
       "did NOT come back" in "\n".join(r2.lines))
truthy("...out loud too",
       "could not get our conversation back" in (
           r2.pushed[0]["text"] if r2.pushed else ""))


# ---------------------------------------------------------------------------
print("\n  the audio watchdog is held off while the room is rebuilt\n")

reports: list[tuple[str, str]] = []
dog = AudioWatchdog(frames_at=lambda: 0.0, signal_at=lambda: 0.0,
                    restart=lambda: False, report=lambda k, t:
                    reports.append((k, t)))
check("a dead stream stalls as usual", dog.tick(100.0), STALLED)
check("...and again once the cooldown is over", dog.tick(111.0), STALLED)
check("...then gives up rather than loop out loud", dog.tick(122.0), GAVE_UP)
check("a watchdog that gave up stays quiet", dog.tick(200.0), OK)
dog.pause(300.0, 20.0)
check("a wake holds off judging while the room is rebuilt",
      dog.tick(305.0), OK)
# The real assertion: STALLED rather than OK here means `_dead` was cleared,
# so a give-up from before the lid closed is not held against the new stream.
check("...and afterwards it has its attempts back", dog.tick(330.0), STALLED)


print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
