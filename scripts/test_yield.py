#!/usr/bin/env python3
"""A turn that ends to WAIT is not a turn that ends because it is DONE.

Lanes cut off mid-task used to be written down as FINISHED. Not a race, not
indiscipline — those
whose last words survive were explicitly parked, several of them saying the
word *committing* in the sentence the harness took as their handover. They had
ended their turn to wait for a background-task notification that cannot arrive
under this bridge, and `_judge_turn` could not tell "I am waiting" from "I am
finished" because it was only asking whether the worker had said *something*.

The discriminator was in `WORKER_PROMPT` the whole time: a handover closes
with a line beginning `NEWS: `. Against every lane examined it
separates the two groups with zero errors. This suite holds that line.
The twelve final sentences below are typical of both groups. No real
CLI, no audio, no models.

Run:  python scripts/test_yield.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import branches, tasklog, tasks, workers
from vori.config import CFG
from vori.screen import LineBuffer

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")
CFG.WORKER_WORKTREES = False
CFG.INCOGNITO = False
CFG.WORKER_MAX_YIELDS = 3


# -- fakes -------------------------------------------------------------------


class FakeProc:
    def __init__(self, pid=4242, code=None):
        self.pid = pid
        self._code = code

    def poll(self):
        return self._code


class FakeTurn:
    def __init__(self, text, is_error=False):
        self.full_text = text
        self.is_error = is_error
        self.was_interrupted = False
        self.superseded = False


class FakeBridge:
    """Enough of ClaudeBridge for the turn path, including the one behaviour
    the yield fix leans on: `send` returns the NEW turn, and `wait_for_turn`
    hands a named waiter its own turn back."""

    def __init__(self, turns=(), proc=None, raise_on_send=False):
        self.session_id = "fake-session"
        self.sent: list[str] = []
        self.proc = proc if proc is not None else FakeProc()
        self.stopped = False
        self.interrupts = 0
        self._replies = list(turns)
        self._raise = raise_on_send

    @property
    def alive(self):
        return not self.stopped and self.proc.poll() is None

    def start(self):
        pass

    def send(self, text):
        if self._raise:
            raise RuntimeError("claude process is not running")
        self.sent.append(text)
        return FakeTurn("")

    def wait_for_turn(self, timeout=0, turn=None):
        return self._replies.pop(0) if self._replies else None

    def stderr_tail(self, n=10):
        return ["Killed: 9"]

    def interrupt(self):
        self.interrupts += 1

    def stop(self):
        self.stopped = True


def _worker(label, bridge, store=None, events=None, **fields):
    """A Worker with its constructor bypassed, exactly as the sibling suites
    do it — the real one would build a bridge, a gate and a role table this
    has no use for."""
    w = workers.Worker.__new__(workers.Worker)
    w.rec = tasks.TaskRecord(label=label, spawned_at=time.time(),
                             status=tasks.RUNNING, **fields)
    w.store = store or tasks.TaskStore(root=tempfile.mkdtemp())
    w.bridge = bridge
    w.gate = None
    w._retired = False
    w._waiter = None
    w._turn = None
    w._watching = True
    w._turn_lock = threading.Lock()
    w._yielded = 0
    w._narr_buf = []
    w._tail_line = ""
    w.tail = LineBuffer()      # a delivered steering message echoes into it (panelsend)
    w.on_tail_line = None
    w.on_event = events if events is not None else (lambda k, r, d: None)
    w.store.save(w.rec)
    return w


def _git(*argv, cwd):
    r = subprocess.run(["git", "-C", cwd, *argv], capture_output=True, text=True)
    assert r.returncode == 0, f"git {argv} in {cwd} failed: {r.stderr}"
    return r.stdout


def _project():
    d = tempfile.mkdtemp()
    _git("init", "-q", "-b", "main", cwd=d)
    _git("config", "user.email", "test@example.com", cwd=d)
    _git("config", "user.name", "Test", cwd=d)
    with open(os.path.join(d, "README.md"), "w") as f:
        f.write("hello\n")
    _git("add", "README.md", cwd=d)
    _git("commit", "-q", "-m", "init", cwd=d)
    return d


def _worktree(project, name):
    path = os.path.join(tempfile.mkdtemp(), name)
    _git("worktree", "add", "-q", "--detach", path, cwd=project)
    return path


# -- the token itself --------------------------------------------------------

print("\n  the finish token: what counts and what does not\n")

check("a plain finish line counts",
      workers._has_finish_line("Did the thing.\n\nNEWS: the thing is done."),
      True)
check("...bolded, as a model that likes markdown writes it",
      workers._has_finish_line("**NEWS:** the thing is done."), True)
check("...indented a little", workers._has_finish_line("  NEWS: done."), True)
check("...with a FOLLOW-UP line after it",
      workers._has_finish_line("NEWS: done.\nFOLLOW-UP: merge it."), True)

check("no line at all does not count", workers._has_finish_line("All done."),
      False)
check("empty text does not count", workers._has_finish_line(""), False)
# The sentence at the heart of the bug: a lane TALKING about the line it
# intends to write later is a lane that has not written one.
check("a lane promising the line later does not count",
      workers._has_finish_line(
          "I'll close with a NEWS: line once the suite is green."), False)
check("...even mid-paragraph after a newline",
      workers._has_finish_line(
          "Running the suite.\nI will then write the NEWS: line."), False)
check("the bare token with nothing after it does not count",
      workers._has_finish_line("NEWS: "), False)

# One parser, not two: this is `summarize.news_line`, the same code that
# decides what gets SPOKEN. A token with two readers is a token that drifts,
# and the property worth having is that the harness finishes a task if and
# only if there is a line it can actually announce.
check("it is the summariser's own parser, so the two can never disagree",
      [workers._has_finish_line(t)
       for t in ("- news: it is done.",           # a list marker, lower case
                 "> NEWS: it is done.",           # quoted back
                 "NEWS: a first guess.\nNEWS: it is done.")],  # last wins
      [True, True, True])
check("...including its distrust of a rambling paragraph, which is a nudge "
      "rather than a finish nobody can announce",
      workers._has_finish_line("NEWS: " + "and then " * 60), False)


print("\n  twelve lanes that were still waiting\n")

# Every one of these was recorded FINISHED. Every one was mid-wait.
WAITING = [
    ("lane-a", "Holding here — the 8x solo stability run "
                       "is still in progress in the background."),
    ("lane-b", "I'm now waiting for the background offline-suite task "
                        "to finish; I'll get a notification."),
    ("lane-c", "Waiting for the background offline test run to finish; no "
                   "further action needed until it completes."),
    ("lane-d", "Implementation is done; I'm holding here until the "
                        "background test run finishes so I can confirm the "
                        "suite is green before committing."),
    ("lane-e", "Stopping here — I'll resume once the Monitor reports the "
                     "offline suite has finished."),
    ("lane-f", "Full offline suite is running on the final tree. I'll report "
                 "when it lands."),
    ("lane-g", "The full offline suite run is still in progress. I'll pause "
                   "here and resume automatically once it completes."),
    ("lane-h", "Test suite is running in the background; "
                    "I'll resume once it completes."),
    ("lane-i", "Waiting for the offline test suite to finish (monitored "
                     "in the background) before committing."),
    ("lane-j", "Standing by for the background suite run to finish."),
    ("lane-k", "Waiting for the background offline test suite to complete "
                  "before finishing up."),
    ("lane-l", "Stopping here for real — no more checks until the background "
                 "run notifies completion."),
]
check("all twelve read as yields, not finishes",
      [lane for lane, text in WAITING if workers._has_finish_line(text)], [])

# And the shape that worked, for contrast: announce AFTER the commit.
check("the shape that worked reads as a finish",
      workers._has_finish_line(
          "Clean tree, committed on `task/example`.\n\n"
          "NEWS: the settings page is open and tested."), True)


print("\n  a yield keeps the worker alive and sends it back to work\n")

proj = _project()
base = _git("rev-parse", "HEAD", cwd=proj).strip()
wt = _worktree(proj, "yielder")
with open(os.path.join(wt, "half.py"), "w") as f:
    f.write("half the work\n")     # loose on the tree, as all thirteen were

events: list[tuple[str, str]] = []
b = FakeBridge()
w = _worker("yielder", b, worktree_path=wt, base_commit=base,
            events=lambda k, r, d: events.append((k, d)))
w._judge_turn(FakeTurn(WAITING[8][1]))    # lane-i, verbatim

check("a lane waiting on a test run is NOT finished",
      w.store.load("yielder").status, tasks.RUNNING)
check("...nothing is announced to the session", events, [])
check("...its process is left alone", (b.stopped, b.interrupts), (False, 0))
check("...its work is NOT harvested out from under it",
      branches.dirt(wt), 1)
check("...and it is sent back with the fact it was missing",
      b.sent, [workers.RESUME_PROMPT])
check("...the resume prompt says no notification is coming",
      "nothing will\never wake you" in workers.RESUME_PROMPT, True)
check("...and the log row says yield, not finish",
      any("treated as a yield" in r["reason"]
          for r in tasklog.read("yielder")), True)
check("...counted, so the cap can bite", w._yielded, 1)


print("\n  ...and then finishes for real\n")

w._judge_turn(FakeTurn("Suite is green and committed.\n\n"
                       "NEWS: the night watcher is in and the suite is green."))
rec = w.store.load("yielder")
check("a finish line after a yield still finishes", rec.status, tasks.FINISHED)
check("...the process is stopped this time", b.stopped, True)
check("...and the loose file is on the branch, not on the floor",
      branches.dirt(wt), 0)
check("...announced once", [k for k, _ in events], ["finished"])
# §6.2: the reason used to read "its worktree is clean" — over a tree the
# harness had just cleaned, one line earlier, by committing it. Thirteen
# rescues were invisible in the task log because of that sentence.
check("the log row admits the harness did the committing",
      any("the harness committed 1 file" in r["reason"]
          for r in tasklog.read("yielder")), True)


print("\n  the cap: three nudges, then the lane's own words as the notice\n")
# Status follows what the task PRODUCED, not how it ended (`_finish_if_delivered`):
# a lane that hits the cap over a tree with work in it is FINISHED on that
# work; a lane that hits it over nothing is the FAILED one. Both are asserted.

proj2 = _project()
base2 = _git("rev-parse", "HEAD", cwd=proj2).strip()
wt2 = _worktree(proj2, "stubborn")
with open(os.path.join(wt2, "notes.md"), "w") as f:
    f.write("findings nobody would have seen\n")

events2: list[tuple[str, str]] = []
b2 = FakeBridge()
w2 = _worker("stubborn", b2, worktree_path=wt2, base_commit=base2,
             events=lambda k, r, d: events2.append((k, d)))
for _ in range(CFG.WORKER_MAX_YIELDS):
    w2._judge_turn(FakeTurn("Still waiting on the background run."))
check("three yields, three nudges, still alive",
      (w2.store.load("stubborn").status, len(b2.sent), b2.stopped),
      (tasks.RUNNING, 3, False))

w2._judge_turn(FakeTurn("Still waiting on the background run."))
rec2 = w2.store.load("stubborn")
check("the fourth is the end, not a fourth nudge — and over real work it is "
      "FINISHED on what it produced", rec2.status, tasks.FINISHED)
check("...and no fourth prompt was sent", len(b2.sent), 3)
check("...the death notice quotes the lane, which is better evidence "
      "than ours",
      "Still waiting on the background run." in rec2.result, True)
check("...and says what actually happened", "without a finish line" in
      rec2.result, True)
check("...the work is harvested rather than lost with the worktree",
      (branches.dirt(wt2), rec2.commits), (0, 1))
check("...reported once, as finished (it delivered)",
      [k for k, _ in events2], ["finished"])

proj2b = _project()
wt2b = _worktree(proj2b, "stubborn-empty")
events2b: list[tuple[str, str]] = []
b2b = FakeBridge()
w2b = _worker("stubborn-empty", b2b, worktree_path=wt2b,
              base_commit=_git("rev-parse", "HEAD", cwd=proj2b).strip(),
              events=lambda k, r, d: events2b.append((k, d)))
for _ in range(CFG.WORKER_MAX_YIELDS + 1):
    w2b._judge_turn(FakeTurn("Still waiting on the background run."))
check("the same cap over a branch nothing was put on is FAILED",
      w2b.store.load("stubborn-empty").status, tasks.FAILED)
check("...reported as failed, once", [k for k, _ in events2b], ["failed"])


print("\n  a send from outside is a new mandate, not more of the loop\n")

b3 = FakeBridge()
w3 = _worker("chatty", b3)
w3._judge_turn(FakeTurn("Two configs done so far."))
w3._judge_turn(FakeTurn("Three now."))
check("two follow-up answers, two yields", w3._yielded, 2)
ok, why = w3.send_message("ADDITION to your brief")
check("...a send lands", (ok, why), (True, "sent"))
check("...and the budget starts over, so a chatty task cannot be killed "
      "by its own conversation", w3._yielded, 0)


print("\n  what a yield is NOT\n")

# Non-empty text over a process that has already exited is not a yield:
# there is nothing left to read the prompt.
dead = FakeBridge(proc=FakeProc(code=137))
w4 = _worker("crashed", dead)
w4._judge_turn(FakeTurn("Kicked off the suite; I'll check back."))
rec4 = w4.store.load("crashed")
check("a dead process is a death, not a yield", rec4.status, tasks.FAILED)
check("...with the exit code as evidence",
      "exited with code 137" in rec4.result, True)

# A send that cannot go must not take the waiter thread down with it. This
# runs ON the waiter; an exception here leaves the record RUNNING with
# nobody watching — the same silence by another road.
broken = FakeBridge(raise_on_send=True)
w5 = _worker("unresumable", broken)
w5._judge_turn(FakeTurn("Waiting for the run."))
rec5 = w5.store.load("unresumable")
check("a resume that cannot be sent is written down, not swallowed",
      rec5.status, tasks.FAILED)
check("...saying so in words", "could not resume" in rec5.result, True)

# A question still parks safely and keeps its process — the yield check must
# sit behind `_is_question`, not in front of it.
b6 = FakeBridge()
w6 = _worker("asker", b6)
w6._judge_turn(FakeTurn("Which config is canonical?"))
check("a question still parks as BLOCKED, ahead of the yield check",
      w6.store.load("asker").status, tasks.BLOCKED)
check("...and is not sent a resume prompt", b6.sent, [])

# An error turn is still an error turn.
b7 = FakeBridge()
w7 = _worker("errored", b7)
w7._judge_turn(FakeTurn("the CLI blew up", is_error=True))
check("an error turn is still FAILED, not a yield",
      w7.store.load("errored").status, tasks.FAILED)

# And the guard that was written a day too early still does its narrower
# job: a lane that DECLARES itself done over a branch nothing was put on has
# finished nothing.
proj8 = _project()
base8 = _git("rev-parse", "HEAD", cwd=proj8).strip()
wt8 = _worktree(proj8, "empty-handed")
w8 = _worker("empty-handed", FakeBridge(), worktree_path=wt8, base_commit=base8)
w8._judge_turn(FakeTurn("All set.\n\nNEWS: it is all set."))
check("a declared finish over an untouched branch is still FAILED",
      w8.store.load("empty-handed").status, tasks.FAILED)


print("\n  the trigger is removed in the prompt, not only caught in code\n")

# §5.2: the fix above stops the false finish; it does not stop a lane from
# WANTING to yield. The paragraph is what removes the reason.
check("the worker prompt says the notification contract does not hold here",
      "does NOT hold here" in workers.WORKER_PROMPT, True)
check("...and says what to do instead, in the turn you are already in",
      "foreground" in workers.WORKER_PROMPT
      and "poll" in workers.WORKER_PROMPT, True)
check("...and warns that ending a turn to wait costs a nudge",
      "three of those" in workers.WORKER_PROMPT, True)
check("the resume prompt offers the safe way to stop, too — a question mark",
      "question mark" in workers.RESUME_PROMPT, True)


print("\n  the waiter stays on duty across a yield\n")

# The subtlety `_yield_turn` turns on: the resume must go through `_send`,
# which publishes the new turn under `_turn_lock`. Round the bridge directly
# and `_stand_down` would find `_turn` still pointing at the turn just
# judged, retire the only waiter, and leave the resumed worker with nobody
# watching it — a false finish's silent twin.
t_yield = FakeTurn("Waiting on the suite before I commit.")
t_done = FakeTurn("Committed.\n\nNEWS: the wiring is done.")


class ScriptedBridge(FakeBridge):
    """`send` publishes a turn the next `wait_for_turn` will hand back, so
    the real `_await_turn` loop can be driven end to end."""

    def __init__(self, first, then):
        super().__init__()
        self._first, self._then = first, then
        self._next = first

    def send(self, text):
        self.sent.append(text)
        turn = self._then if len(self.sent) > 1 else self._first
        self._next = turn
        return turn

    def wait_for_turn(self, timeout=0, turn=None):
        time.sleep(0.01)
        return self._next


proj9 = _project()
base9 = _git("rev-parse", "HEAD", cwd=proj9).strip()
wt9 = _worktree(proj9, "relay")
with open(os.path.join(wt9, "wiring.py"), "w") as f:
    f.write("the wiring\n")

events9: list[tuple[str, str]] = []
b9 = ScriptedBridge(t_yield, t_done)
w9 = _worker("relay", b9, worktree_path=wt9, base_commit=base9,
             events=lambda k, r, d: events9.append((k, d)))
w9._watching = False
w9.start("your brief")          # opens the first turn AND starts the waiter
# The finish is saved to the store BEFORE `on_event("finished")` fires and
# the waiter returns, so polling the stored status and asserting at once
# races those last two steps. Wait for the waiter thread itself: its exit
# is the signal that everything the worker does at the end has happened.
w9._waiter.join(timeout=20)

check("the worker that yielded is followed to its real finish",
      w9.store.load("relay").status, tasks.FINISHED)
check("...having been nudged exactly once",
      b9.sent[1:], [workers.RESUME_PROMPT])
check("...and announced once, at the end", [k for k, _ in events9], ["finished"])
check("...with no waiter left running",
      [t for t in threading.enumerate()
       if t.name == "worker-relay" and t.is_alive()], [])


print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
