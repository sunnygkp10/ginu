#!/usr/bin/env python3
"""The false finish: a mid-run `send` must never report a worker finished.

Diagnosed in the false-finish race and reproduced here against
the REAL `ClaudeBridge` — only the subprocess is faked, because the defect
lived in the bridge's own threading and a fake bridge would have tested our
fake instead.

About testing a race honestly. The interleaving that produced the six false
notifications (the sender winning `bridge._lock` against a waiter that had
just woken) cannot be forced from outside without hooks in the code under
test, so nothing here claims to reproduce that ordering on demand. What is
tested instead is the invariant that makes the ordering irrelevant:

  * a waiter is handed the turn it named, superseded ones flagged — checked
    directly, in the exact post-swap state the race produces;
  * a worker has ONE waiter, so there is no second thread to lose the race;
  * a send to a running worker leaves it RUNNING and emits no completion —
    run repeatedly, with the interrupt's `result` delivered from another
    thread, so real orderings get shaken rather than simulated;
  * an empty turn is never scored as a finish, whatever the race did.

Run:  python scripts/test_false_finish.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import summarize, tasklog, tasks, workers
from vori.cli_bridge import ClaudeBridge
from vori.config import CFG

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


# Nothing here touches the real registry or the real task log.
tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")
CFG.INCOGNITO = False
CFG.WORKER_WORKTREES = False
CFG.WORKER_TURN_TIMEOUT_S = 5        # the tests never mean to reach it


class FakeProc:
    """A `claude` process that is alive unless told otherwise, and that
    exits when asked — the teardown path is under test too."""

    def __init__(self, bridge_box, code=None, latency=0.02):
        self.pid = 4242
        self._code = code
        self.stdin = _Stdin(bridge_box, latency)
        self.stdout = self.stderr = None

    def poll(self):
        return self._code

    def wait(self, timeout=None):
        if self._code is None:
            self._code = 0          # closing stdin is the CLI's clean exit
        return self._code

    def terminate(self):
        self.wait()

    def kill(self):
        self.wait()


class _Stdin:
    """The CLI's end of the pipe. It answers an interrupt the way the real
    one does (verified in Phase 0): a `result` with subtype
    `error_during_execution`, delivered from ANOTHER thread a moment later —
    which is the wakeup that used to poison whoever was waiting."""

    closed = False

    def __init__(self, bridge_box, latency):
        self.lines: list[str] = []
        self._box = bridge_box
        self._latency = latency

    def write(self, line):
        self.lines.append(line)
        if "voice-interrupt" in line:
            threading.Timer(self._latency, self._interrupted).start()

    def _interrupted(self):
        bridge = self._box[0]
        bridge._handle({"type": "result", "subtype": "error_during_execution",
                        "is_error": True})

    def flush(self):
        pass

    def close(self):
        self.closed = True


def new_bridge(**kw):
    """A real bridge on a fake process — every line of ClaudeBridge under
    test except the two reader threads."""
    box: list = [None]
    bridge = ClaudeBridge(on_text=lambda t: None, **kw)
    bridge.proc = FakeProc(box)
    box[0] = bridge
    bridge.session_id = "fake-session"
    return bridge


def say(bridge, text):
    bridge._handle({"type": "assistant",
                    "message": {"content": [{"type": "text", "text": text}]}})


def ended(bridge, ok=True):
    bridge._handle({"type": "result",
                    "subtype": "success" if ok else "error",
                    "is_error": not ok})


print("\n  the bridge: a waiter gets the turn it named\n")

bridge = new_bridge()
t1 = bridge.send("your brief")
say(bridge, "working on it")
t2 = bridge.send("ADDITION to your brief")     # the mid-run send

check("the send opened a new turn", t2 is t1, False)
check("turns carry an identity", (t1.seq, t2.seq), (1, 2))
check("the replaced turn knows it was replaced", t1.superseded, True)
check("the new one does not", t2.superseded, False)

# The exact state the race leaves behind. Step 2 of what the old waiter did —
# "wake, then read whatever turn is current" — is the whole defect, so it is
# worth pinning down what that read used to return.
check("the unnamed read gets the SENDER's turn", bridge._current is t2, True)
check("...which is empty, and that is what got scored as a finish",
      (bridge._current.full_text, bridge._current.is_error,
       bridge._current.was_interrupted), ("", False, False))

got = bridge.wait_for_turn(timeout=0.1, turn=t1)
check("a named waiter gets ITS OWN turn back", got is t1, True)
check("...with the text it was actually waiting on", got.full_text,
      "working on it")
check("...flagged, so it knows to stand down", got.superseded, True)

# And the ordinary case still works: a turn that ends normally comes back.
t3 = new_bridge()
turn = t3.send("do the thing")
say(t3, "Done. NEWS: it is done.")
ended(t3)
check("a turn that really ended comes back to its waiter",
      t3.wait_for_turn(timeout=0.5, turn=turn) is turn, True)
check("a turn that never ends times out, and says so with None",
      new_bridge().wait_for_turn(timeout=0.05, turn=None), None)


print("\n  the worker: a send to a running worker is not a finish\n")


def worker(label, bridge, events, **fields):
    """A Worker with its constructor bypassed — the real one would build a
    bridge, a gate and a role table this suite has no use for. Every field
    the turn path touches is set here, including the single-waiter
    bookkeeping `_send` owns."""
    w = workers.Worker.__new__(workers.Worker)
    w.rec = tasks.TaskRecord(label=label, spawned_at=time.time(),
                             status=tasks.RUNNING, **fields)
    w.store = tasks.TaskStore(root=tempfile.mkdtemp())
    w.bridge = bridge
    w.gate = None
    w._retired = False
    w._waiter = None
    w._turn = None
    w._watching = False
    w._turn_lock = threading.Lock()
    w._yielded = 0
    w._narr_buf = []
    w._tail_line = ""
    w.on_tail_line = None
    w.on_event = lambda k, r, d: events.append((k, r.label, d))
    from vori.screen import LineBuffer
    w.tail = LineBuffer()
    w.store.save(w.rec)
    return w


def waiter_threads(label):
    return [t for t in threading.enumerate()
            if t.name == f"worker-{label}" and t.is_alive()]


class LosersLock:
    """A real lock that makes the WAITER lose, every time.

    The false finish needed one interleaving: the waiter wakes on the shared
    turn-done event, and the sender takes `bridge._lock` first, so the
    waiter's read happens after `_current` has been swapped. Left to chance
    that is ~5% of sends (measured on the pre-fix code over 200 rounds),
    which would make a ten-round test pass by luck a third of the time. So
    the ordering is forced instead: the waiter thread is held at the lock
    until the test opens the gate, which puts it in exactly the poisoned
    state the six real occurrences were in.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self.gate = threading.Event()

    def _wait_turn(self):
        if threading.current_thread().name.startswith("worker-"):
            self.gate.wait(timeout=2.0)

    def acquire(self, *a, **kw):
        self._wait_turn()
        return self._lock.acquire(*a, **kw)

    def release(self):
        return self._lock.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()


print("  the losing interleave, forced\n")

events = []
b = new_bridge()
b._lock = LosersLock()
w = worker("forced", b, events)
w._send("your brief")
say(b, "Started. Two configs so far.")
time.sleep(0.05)
# The mid-run send: interrupt, wait for its result, swap in a fresh turn.
# The waiter is woken by that result and then held at the lock, so the swap
# is complete before it reads — the exact order that produced the six.
w.send_message("ADDITION to your brief")
time.sleep(0.05)
check("the waiter is parked on the swapped bridge, mid-race",
      len(waiter_threads("forced")), 1)
b._lock.gate.set()
time.sleep(0.15)
check("the loser of the race writes NO verdict",
      w.store.load("forced").status, tasks.RUNNING)
check("...and announces nothing", events, [])
check("...and no second waiter was ever started",
      len(waiter_threads("forced")), 1)
say(b, "Done both.\n\nNEWS: both configs are merged.")
ended(b)
time.sleep(0.15)
check("...and the real finish still lands afterwards",
      w.store.load("forced").status, tasks.FINISHED)
check("...on the worker's own words",
      "both configs are merged" in w.store.load("forced").result, True)

print()


# And the same thing with the ordering left free: the interrupt's result
# lands from a timer thread while the sender is mid-send, so which of them
# touches the bridge first varies run to run. Every ordering must hold, which
# is what the forced round above cannot show on its own.
rounds_ok = {"terminal": 0, "events": 0, "one waiter": 0}
for i in range(10):
    events: list[tuple[str, str, str]] = []
    b = new_bridge()
    w = worker(f"verify{i}", b, events)
    w._send("your brief")
    say(b, "I have started, and here is a thought about it.")
    time.sleep(0.02)

    ok, why = w.send_message("ADDITION to your brief — also do the other bit")
    time.sleep(0.15)        # long enough for a false finish to land

    if w.store.load(w.rec.label).status == tasks.RUNNING:
        rounds_ok["terminal"] += 1
    if not [e for e in events if e[0] in ("finished", "failed", "blocked")]:
        rounds_ok["events"] += 1
    if len(waiter_threads(w.rec.label)) == 1:
        rounds_ok["one waiter"] += 1

    # ...and the worker still finishes normally afterwards, which is the
    # other half: the fix must not cost a real completion.
    say(b, "Did the thing.\n\nNEWS: the thing is done.")
    ended(b)
    time.sleep(0.15)
    if i == 0:
        check("the worker's own text is what it finishes on",
              w.store.load(w.rec.label).status, tasks.FINISHED)
        check("...with its handover on the record",
              "NEWS: the thing is done." in w.store.load(w.rec.label).result,
              True)
        check("...announced exactly once, at the end and not before",
              [e[0] for e in events], ["finished"])
        check("send to a running worker is still accepted", (ok, why),
              (True, "sent"))
        check("...and the waiter stood down after the verdict",
              waiter_threads(w.rec.label), [])

check("a mid-run send never writes a terminal state", rounds_ok["terminal"], 10)
check("...and never emits a completion", rounds_ok["events"], 10)
check("...and never leaves a second waiter behind",
      rounds_ok["one waiter"], 10)


print("\n  an empty turn is never a finish\n")

events = []
b = new_bridge()
w = worker("silent", b, events)
w._send("your brief")
ended(b)                     # a turn that ended having said nothing at all
time.sleep(0.15)
check("a live worker that said nothing stays RUNNING",
      w.store.load("silent").status, tasks.RUNNING)
check("...and nothing is announced", events, [])
check("...and it is still an OPEN state, so recovery can still reach it",
      w.store.load("silent").status in tasks.OPEN_STATES, True)

rows = ([json.loads(l) for l in open(tasklog.PATH)]
        if os.path.exists(tasklog.PATH) else [])
silent_rows = [r for r in rows if r.get("label") == "silent"]
check("...but the silence is on the record, in words",
      any("no handover" in (r.get("reason") or "") for r in silent_rows), True)

events = []
b = new_bridge()
w = worker("crashed", b, events)
w._send("your brief")
# The process dies mid-turn: stdout closes, which is exactly what
# `_read_stdout` turns into a `_turn_done` with nothing on the turn.
b.proc._code = 9
b._turn_done.set()
time.sleep(0.15)
check("an empty turn from a DEAD process is a failure, not a finish",
      w.store.load("crashed").status, tasks.FAILED)
check("...with the exit code as the evidence",
      "exited with code 9" in w.store.load("crashed").result, True)
check("...and the session hears 'failed'", [e[0] for e in events], ["failed"])


print("\n  a terminal state means the process is GONE\n")

# The expensive half: a record used to go terminal and leave its `claude -p`
# running until the session ended — thirteen at once, none of
# them on the board.
closed_workers = []

events = []
b = new_bridge()
w = worker("reaped", b, events, pid=4242)
closed_workers.append(w)
w._send("your brief")
say(b, "All done.\n\nNEWS: it is done.")
ended(b)
time.sleep(0.15)
check("a finished task's process is stopped", b.alive, False)
check("...and the record is finished", w.store.load("reaped").status,
      tasks.FINISHED)
check("...and keeps no pid the OS can hand to someone else",
      w.store.load("reaped").pid, 0)
check("...and a send to it is refused in words, not swallowed",
      w.send_message("one more thing")[0], False)

events = []
b = new_bridge()
w = worker("errored", b, events)
closed_workers.append(w)
w._send("your brief")
say(b, "the CLI blew up")
ended(b, ok=False)
time.sleep(0.15)
check("a failed task's process is stopped too", b.alive, False)
check("...and the record is failed", w.store.load("errored").status,
      tasks.FAILED)

events = []
b = new_bridge()
w = worker("stopped", b, events)
closed_workers.append(w)
w._send("your brief")
say(b, "half way")
w.cancel()
check("a cancelled task's process is stopped", b.alive, False)
check("...and the record is cancelled", w.store.load("stopped").status,
      tasks.CANCELLED)

# The invariant itself, over every way a task can close.
check("no closed record anywhere owns a live process",
      [w.rec.label for w in closed_workers
       if w.rec.status in tasks.CLOSED_STATES and w.alive], [])
check("...and every one of them did close",
      sorted(w.rec.status for w in closed_workers),
      sorted([tasks.FINISHED, tasks.FAILED, tasks.CANCELLED]))


print("\n  the reconciler reports drift, and never reaps\n")

pool = workers.WorkerPool.__new__(workers.WorkerPool)
pool.store = tasks.TaskStore(root=tempfile.mkdtemp())
pool.store.save(tasks.TaskRecord(label="tracked", status=tasks.RUNNING,
                                 pid=1001))
pool.store.save(tasks.TaskRecord(label="vanished", status=tasks.RUNNING,
                                 pid=1002))
pool.store.save(tasks.TaskRecord(label="done", status=tasks.FINISHED,
                                 pid=1003))
_real_ps = workers.live_worker_processes
workers.live_worker_processes = lambda: [
    {"pid": 1001, "etime": "10:00", "worktree": "/w/tracked"},
    # still running under a record that was closed — the false-finish orphan
    {"pid": 1003, "etime": "01:36:00", "worktree": "/w/done"},
    {"pid": 1004, "etime": "20:00", "worktree": "/w/nobody"},
]
try:
    report = pool.process_report()
finally:
    workers.live_worker_processes = _real_ps

check("a live process under an open record is tracked",
      [p["label"] for p in report["tracked"]], ["tracked"])
check("a worker still running under a CLOSED record is untracked",
      sorted(p["pid"] for p in report["untracked"]), [1003, 1004])
check("an open record whose process is gone is reported too",
      [r["label"] for r in report["missing"]], ["vanished"])
check("the report counts what the machine has", report["live"], 3)
check("the marker is the worker prompt's own first line",
      workers._WORKER_MARKER, workers.WORKER_PROMPT.split("\n", 1)[0])

# Read-only is a promise this suite keeps checking: not one call on the
# reporting path may reach for a signal. Read off the parse tree rather than
# the text, because the comments on that path talk ABOUT killing at length —
# they are the reason it doesn't.
import ast
import inspect
import textwrap

kills = []
for fn in (workers.WorkerPool.process_report,
           workers.WorkerPool.report_process_drift,
           workers.live_worker_processes, workers._cwd_of):
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = (getattr(node.func, "attr", None)
                or getattr(node.func, "id", None) or "")
        if name in ("kill", "killpg", "terminate", "stop", "retire", "_close"):
            kills.append(f"{fn.__name__}: {name}")
check("nothing on the reporting path can kill", kills, [])


print("\n  the fallback says why there is no handover\n")

running = tasks.TaskRecord(label="verify", status=tasks.RUNNING)
line = summarize.summarize("verify", "", rec=running)
check("a running record is never described as finished",
      "finished" in line, False)
check("...it is described as what it is", "running" in line, True)

dead = tasks.TaskRecord(label="r9", status=tasks.FAILED,
                        result="You've hit your session limit")
check("a dead record keeps its own cause",
      "session limit" in summarize.summarize("r9", "", rec=dead), True)

parked = tasks.TaskRecord(label="mute", status=tasks.BLOCKED,
                          question="delete /tmp/out.txt?")
check("a parked one is reported as waiting on the user",
      "waiting on you" in summarize.summarize("mute", "", rec=parked), True)

check("with no record at all it still does not invent an ending",
      "finished" in summarize.summarize("ghost", ""), False)
check("first_sentence claims nothing about finishing",
      summarize.first_sentence(""), "it left no summary")


bad = _results.count(False)
print(f"\n  {_results.count(True)}/{len(_results)} passed\n")
sys.exit(1 if bad else 0)
