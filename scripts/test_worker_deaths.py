#!/usr/bin/env python3
"""The nine ways a worker died in one week, and the code that stops each.

Every case here is taken from a real record in docs/task-deaths-analysis.md,
not invented: a healthy worker relabelled `failed` at 3600.1s while parked on
a permission nobody had answered; a record claiming `running` 4.7 days after
its process died; `rm -f /tmp/out_$$.txt` treated as deleting outside the
workspace; and eight consecutive death summaries reading "died without a
handover" over records that each already said why they stopped.

No real CLI, no audio, no models — the bridge is faked and every path is
driven directly.

Run:  .venv/bin/python scripts/test_worker_deaths.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading as _threading
import time
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import branches, crash, janitor, permissions, tasklog, tasks, workers
from vori.config import CFG

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


# Everything writes into a tempdir; nothing here touches the real registry
# or the real ~/.vori/task-log.jsonl.
tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")
CFG.WORKER_WORKTREES = False
CFG.INCOGNITO = False


class FakeProc:
    def __init__(self, pid=4242, code=None):
        self.pid = pid
        self._code = code

    def poll(self):
        return self._code


class FakeBridge:
    """Same surface as ClaudeBridge, no process. `turns` is the script of
    what each successive wait_for_turn returns; None means "timed out"."""

    def __init__(self, turns=(), proc=None, **kw):
        self.kw = kw
        self.session_id = "fake-session"
        self.alive = True
        self.sent: list[str] = []
        self.proc = proc
        self.waits = 0
        self._turns = list(turns)

    def start(self):
        pass

    def send(self, text):
        self.sent.append(text)

    def wait_for_turn(self, timeout=0, turn=None):
        self.waits += 1
        time.sleep(0.02)
        return self._turns.pop(0) if self._turns else None

    def stderr_tail(self, n=10):
        return ["Killed: 9"]

    def interrupt(self):
        pass

    def stop(self):
        self.alive = False


class FakeTurn:
    def __init__(self, text, is_error=False):
        self.full_text = text
        self.is_error = is_error
        self.was_interrupted = False


class FakeGate:
    def __init__(self, pending=None):
        self.pending = pending


def _worker(label, bridge, gate=None, store=None, events=None, **fields):
    """A Worker with its constructor bypassed — this suite drives
    `_await_turn` and friends directly, and building the real thing would
    pull in a bridge, a gate and a role table it has no use for."""
    w = workers.Worker.__new__(workers.Worker)
    w.rec = tasks.TaskRecord(label=label, spawned_at=time.time(), **fields)
    w.store = store or tasks.TaskStore(root=tempfile.mkdtemp())
    w.bridge = bridge
    w.gate = gate
    w._retired = False
    w._waiter = None
    # The single-waiter bookkeeping `_send` would normally set up: this suite
    # calls `_await_turn` directly, so it stands in as the one waiter.
    w._turn = None
    w._watching = True
    w._turn_lock = _threading.Lock()
    w._yielded = 0
    w._narr_buf = []
    w._tail_line = ""
    w.on_tail_line = None
    w.on_event = events if events is not None else (lambda k, r, d: None)
    w.store.save(w.rec)
    return w


print("\n  fix 1: the turn timeout does not run over a parked worker\n")

# The r9 case exactly: an ask-tier tool call parks, nobody answers, and the
# turn clock expires over the top of it. Four records died this way.
CFG.WORKER_TURN_TIMEOUT_S = 1
seen: list[tuple[str, str]] = []
gate = FakeGate(pending=object())
bridge = FakeBridge(turns=[None, None, FakeTurn("Done, finally.\n\nNEWS: r9 is done.")],
                    proc=FakeProc(code=None))
w = _worker("r9", bridge, gate=gate,
            events=lambda k, r, d: seen.append((k, d)))
w.rec.status = tasks.BLOCKED
w.rec.blocked_since = time.time()
w.rec.question = "permission to delete outside the workspace: /tmp/out.txt"
w.store.save(w.rec)

w._await_turn()

check("a parked worker is never given a terminal state by the clock",
      w.store.load("r9").status, tasks.FINISHED)
check("...and no 'failed' was ever reported",
      [k for k, _ in seen if k == "failed"], [])
check("...because the wait was re-armed instead of written off",
      bridge.waits, 3)
check("...and the record kept its question the whole time it waited",
      "permission to delete" in
      [r["reason"] for r in tasklog.read("r9")
       if "turn timeout" in r["reason"]][0], True)
check("the ignored timeout is still visible in the log, not silent",
      len([r for r in tasklog.read("r9") if "ignored" in r["reason"]]), 2)

# The same, from the other direction: the record says BLOCKED but the gate
# object is gone (a rebuilt worker, a restored session). Still no clock.
bridge2 = FakeBridge(turns=[None, FakeTurn("Back.\n\nNEWS: it came back.")], proc=FakeProc())
w2 = _worker("blocked-no-gate", bridge2, gate=None, status=tasks.BLOCKED)
w2.rec.blocked_since = time.time()
w2.rec.question = "which config is canonical?"
w2.store.save(w2.rec)
w2._await_turn()
check("a BLOCKED record with no gate object is still not on a clock",
      w2.store.load("blocked-no-gate").status, tasks.FINISHED)

print("\n  ...but a worker that is genuinely gone is still failed, loudly\n")

deaths: list[tuple[str, str]] = []
dead = FakeBridge(turns=[None], proc=FakeProc(code=137))
w3 = _worker("crashed", dead, events=lambda k, r, d: deaths.append((k, d)))
w3.rec.status = tasks.RUNNING
w3._await_turn()
rec3 = w3.store.load("crashed")
check("a dead process is a failure", rec3.status, tasks.FAILED)
check("...with the exit code kept, not a bare label",
      "exited with code 137" in rec3.result, True)
check("...and the stderr tail with it", "Killed: 9" in rec3.result, True)
check("...reported to the session once", [k for k, _ in deaths], ["failed"])

silent = FakeBridge(turns=[None], proc=FakeProc(code=None))
w4 = _worker("wedged", silent)
w4.rec.status = tasks.RUNNING
w4._await_turn()
rec4 = w4.store.load("wedged")
check("a live but silent process fails too — the backstop still works",
      rec4.status, tasks.FAILED)
check("...and says so in words, in seconds",
      "no reply in 1s" in rec4.result and "still alive" in rec4.result, True)

# A parked worker whose process died is holding an ask nobody can ever
# answer. Waiting forever on a dead conversation is not patience.
dead_parked = FakeBridge(turns=[None], proc=FakeProc(code=1))
w4b = _worker("parked-and-dead", dead_parked, gate=FakeGate(pending=object()),
              status=tasks.BLOCKED)
w4b.rec.question = "permission to push"
w4b.store.save(w4b.rec)
w4b._await_turn()
check("a parked worker whose process died does not wait forever",
      w4b.store.load("parked-and-dead").status, tasks.FAILED)
check("...and the exit code is the reason, not the parked question",
      "exited with code 1" in w4b.store.load("parked-and-dead").result, True)

print("\n  a retired worker's ghost never writes over the live record\n")

ghost = FakeBridge(turns=[None], proc=FakeProc(code=0))
w5 = _worker("rebuilt", ghost)
w5.rec.status = tasks.RUNNING
w5.store.save(w5.rec)
w5.retire()
w5._await_turn()
check("a deliberately stopped worker is left exactly as it was",
      w5.store.load("rebuilt").status, tasks.RUNNING)

print("\n  fix: /tmp is throwaway, so the test idiom stops parking\n")


def tier(cmd, workspace="/work/ws"):
    return permissions.classify("Bash", {"command": cmd}, workspace).tier


check("rm -f /tmp/out_$$.txt does not park — the exact command 3 workers died on",
      tier("rm -f /tmp/out_1234.txt") == permissions.ASK, False)
check("writing to a temp file does not park either",
      tier("echo hi > /tmp/out_1234.txt") == permissions.ASK, False)
check("TMPDIR is throwaway too",
      permissions._throwaway(
          os.path.join(os.environ.get("TMPDIR", "/tmp"), "x.txt")), True)
check("/private/var/folders (the macOS real path) is throwaway",
      permissions._throwaway("/private/var/folders/ab/cd/T/x.txt"), True)
check("rm -rf /tmp itself is NOT throwaway — the root is not the contents",
      tier("rm -rf /tmp") == permissions.ASK, True)
check("deleting somewhere real still asks",
      tier("rm -rf /Users/alex/code/ginu") == permissions.ASK, True)
check("...and so does deleting outside the workspace generally",
      tier("rm -f /etc/hosts") == permissions.ASK, True)
check("inside the workspace is still just a notify",
      tier("rm -f /work/ws/build.log") == permissions.NOTIFY, True)

print("\n  the gate says so when it cannot announce a parked ask\n")

logged: list[dict] = []
log_path = os.path.join(tempfile.mkdtemp(), "permission-log.jsonl")
CFG.PERMISSIONS_LOG_PATH = log_path


def _boom(decision):
    raise RuntimeError("the session went away")


responses: list[tuple] = []
g = permissions.PermissionGate(
    respond=lambda *a: responses.append(a),
    workspace="/work/ws", on_ask=_boom, label="silent")
g.handle("req-1", "Bash", {"command": "rm -rf /etc/hosts"})
check("the ask still parks despite the raise", g.pending is not None, True)
rows = [r for r in open(log_path).read().splitlines() if "ask_notify_failed" in r]
check("...and the failure to announce it is on the record, not swallowed",
      len(rows), 1)

print("\n  orphans: a record cannot outlive its process by 4.7 days\n")

store = tasks.TaskStore(root=tempfile.mkdtemp())
pool = workers.WorkerPool.__new__(workers.WorkerPool)
pool.store = store
pool.workers = {}
pool._state = None
import threading
pool._lock = threading.Lock()

# A pid that is definitely gone: spawn something trivial and reap it.
gone = subprocess.Popen([sys.executable, "-c", "pass"])
gone.wait()
store.save(tasks.TaskRecord(label="split", status=tasks.RUNNING,
                            pid=gone.pid, session_id="s1"))
# A record from before pid was recorded at all — 79 of 96 looked like this.
store.save(tasks.TaskRecord(label="ancient", status=tasks.RUNNING, pid=0))
# And one whose process really is alive: this interpreter, with CLAUDE_BIN
# pointed at it so the stranger-check recognises it as ours. The path comes
# from ps, because that is what the check reads and it is not always
# sys.executable: a macOS framework build started as `python3` (which is how
# `uv run` starts it) shows up as `.../Python.app/Contents/MacOS/Python`.
# Windows has no ps, and there the check has nothing to read either.
SELF_EXE = sys.executable if os.name == "nt" else subprocess.run(
    ["ps", "-o", "comm=", "-p", str(os.getpid())],
    capture_output=True, text=True).stdout.strip()
check("ps can name this interpreter", bool(SELF_EXE), True)
CFG.CLAUDE_BIN = SELF_EXE
store.save(tasks.TaskRecord(label="alive", status=tasks.RUNNING,
                            pid=os.getpid()))

reconciled = pool.reconcile()
check("a record whose process is gone becomes orphaned, not failed",
      store.load("split").status, tasks.ORPHANED)
check("...and orphaned is not failed — nobody watched it die",
      store.load("split").status == tasks.FAILED, False)
check("a record with no pid at all is orphaned too (it cannot be proven live)",
      store.load("ancient").status, tasks.ORPHANED)
check("a genuinely live process is left alone",
      store.load("alive").status, tasks.RUNNING)
check("the pass reports every record that was open, corrected",
      sorted(r.label for r in reconciled), ["alive", "ancient", "split"])
check("the downgrade explains itself in the task log",
      any("is gone" in r["reason"] for r in tasklog.read("split")), True)
check("orphaning keeps the partial state — the only trace of the work",
      store.load("split").session_id, "s1")

check("reconcile is idempotent — a second pass changes nothing",
      [r.label for r in pool.reconcile()], ["alive"])

# A pid the OS has since handed to something else must not read as alive.
store.save(tasks.TaskRecord(label="recycled", status=tasks.RUNNING,
                            pid=os.getpid()))
CFG.CLAUDE_BIN = "claude"           # this interpreter is not a claude process
pool.reconcile()
check("a recycled pid belonging to a stranger is orphaned, not trusted",
      store.load("recycled").status, tasks.ORPHANED)
CFG.CLAUDE_BIN = SELF_EXE

print("\n  reporting: the record already knew why it stopped\n")

parked = tasks.TaskRecord(
    label="r4", status=tasks.FAILED,
    question="permission to send data over the network",
    blocked_since=time.time() - 3600)
check("a parked record reports the ask, not a death",
      crash.death_summary(parked).startswith("is still waiting on you"), True)
check("...and how long it has been waiting",
      "(60 min so far)" in crash.death_summary(parked), True)

limited = tasks.TaskRecord(
    label="coldstart", status=tasks.FAILED,
    result="You've hit your session limit · resets 4:15pm (America/Denver)")
check("a provider error reports itself, verbatim",
      crash.death_summary(limited),
      "failed: You've hit your session limit · resets 4:15pm (America/Denver)")
check("...even when a transcript reconstruction is available",
      crash.death_summary(limited, "some detail").startswith("failed: You've"),
      True)

bare = tasks.TaskRecord(label="x", status=tasks.FAILED)
check("with nothing on the record, the detail argument is used",
      crash.death_summary(bare, "the claude process exited with code 137"),
      "failed: the claude process exited with code 137")
check("and only with all three empty is there nothing to say",
      crash.death_summary(bare, ""), "")

transcript = os.path.join(tempfile.mkdtemp(), "t.jsonl")
with open(transcript, "w") as f:
    f.write('{"type":"assistant","message":{"content":[{"type":"text",'
            '"text":"halfway through the migration"}]}}\n')
recon = tasks.TaskRecord(label="registry", status=tasks.FAILED,
                         transcript_path=transcript)
check("the transcript is the LAST resort, and it is still there",
      crash.NO_HANDOVER in crash.death_summary(recon), True)
check("the honest use survives: one record in nine, not nine in nine",
      "halfway through the migration" in crash.death_summary(recon), True)

print("\n  the janitor stops writing over records that explain themselves\n")

jstore = tasks.TaskStore(root=tempfile.mkdtemp())
jstore.save(tasks.TaskRecord(label="coldstart", status=tasks.FAILED,
                             transcript_path=transcript,
                             result="You've hit your session limit"))
jstore.save(tasks.TaskRecord(label="r9", status=tasks.FAILED,
                             transcript_path=transcript,
                             question="permission to delete /tmp/out.txt"))
jstore.save(tasks.TaskRecord(label="mystery", status=tasks.ORPHANED,
                             transcript_path=transcript))
jstore.save(tasks.TaskRecord(label="working", status=tasks.BLOCKED,
                             transcript_path=transcript,
                             question="which config?"))
janitor.reconstruct_the_dead(jstore)
check("a session limit is reported as a session limit",
      jstore.load("coldstart").summary,
      "failed: You've hit your session limit")
check("an unanswered ask is reported as an unanswered ask",
      jstore.load("r9").summary.startswith("is still waiting on you"), True)
check("a genuinely silent death still gets its transcript reconstruction",
      crash.NO_HANDOVER in jstore.load("mystery").summary, True)
check("a still-blocked worker gets no sticky summary written over its future",
      jstore.load("working").summary, "")

print("\n  the session's failed handler uses the same precedence\n")


class FakeOutbound:
    def __init__(self):
        self.pushed: list[str] = []

    def push(self, line, **kw):
        self.pushed.append(line)

    def drop_ref(self, *a, **kw):
        pass

    def drop_tag(self, *a, **kw):
        pass


from vori.session import VoiceSession

sstore = tasks.TaskStore(root=tempfile.mkdtemp())
ob = FakeOutbound()
fake_self = types.SimpleNamespace(
    _pool=types.SimpleNamespace(store=sstore), _outbound=ob)

rec = tasks.TaskRecord(label="micswap", status=tasks.FAILED,
                       transcript_path=transcript,
                       result="You've hit your session limit · resets 4:15pm")
sstore.save(rec)
VoiceSession._on_worker_event(fake_self, "failed", rec,
                              "the claude process exited with code 1")
check("the spoken line carries the real cause, not the reconstruction",
      "session limit" in ob.pushed[-1], True)
check("...and 'died without a handover' is nowhere near it",
      crash.NO_HANDOVER in ob.pushed[-1], False)
check("...and it is stored on the record for query to read back",
      "session limit" in sstore.load("micswap").summary, True)

ob.pushed.clear()
rec2 = tasks.TaskRecord(label="droplog", status=tasks.FAILED,
                        transcript_path=transcript,
                        question="permission to delete outside the workspace")
sstore.save(rec2)
VoiceSession._on_worker_event(fake_self, "failed", rec2, "")
check("a parked worker is narrated as waiting, not as dead",
      "waiting on you" in ob.pushed[-1], True)

ob.pushed.clear()
rec3 = tasks.TaskRecord(label="quiet", status=tasks.FAILED,
                        transcript_path=transcript)
sstore.save(rec3)
VoiceSession._on_worker_event(fake_self, "failed", rec3, "")
check("the reconstruction still speaks when nothing else can",
      crash.NO_HANDOVER in ob.pushed[-1], True)

print("\n  the task log: one row per transition, forever\n")

lstore = tasks.TaskStore(root=tempfile.mkdtemp())
r = tasks.TaskRecord(label="story", status=tasks.SPAWNED)
lstore.save(r, reason="spawned")
r.status = tasks.RUNNING
lstore.save(r, reason="started")
r.tool_uses = 12
lstore.save(r)                       # not a transition — no row
r.status = tasks.BLOCKED
lstore.save(r, reason="parked on a permission: delete /tmp/x")
r.status = tasks.RUNNING
lstore.save(r, reason="permission allowed")
r.status = tasks.FINISHED
lstore.save(r, reason="the worker wrote a handover")

rows = tasklog.read("story")
check("every transition is a row, and only transitions",
      [(x["from"], x["to"]) for x in rows],
      [("", "spawned"), ("spawned", "running"), ("running", "blocked"),
       ("blocked", "running"), ("running", "finished")])
check("the whole history survives, not just the last state",
      len(rows) > 1, True)
check("each row says why", all(x["reason"] for x in rows), True)
check("...and carries the facts a diagnosis needs",
      sorted(rows[-1]), ["from", "label", "pid", "reason", "to", "tool_uses",
                         "ts"])
check("a blocked-then-failed task is distinguishable from one that only failed",
      [x["to"] for x in rows].count("blocked"), 1)

check("incognito leaves no trace, same rule as the note", (
    lambda: (setattr(CFG, "INCOGNITO", True),
             lstore.save(tasks.TaskRecord(label="secret",
                                          status=tasks.RUNNING)),
             setattr(CFG, "INCOGNITO", False),
             tasklog.read("secret"))[-1])(), [])

print("\n  a turn ending is not a finish: commits/dirty_files decide it\n")

# A lane can end a
# turn mid-wait on a backgrounded command, write a plausible-sounding
# handover, and be recorded FINISHED over an empty branch — the janitor
# then reaped both. Real git fixtures throughout, in the spirit of
# test_janitor_reap.py: the whole point of this predicate is "trust what git
# actually reports".


def _fixture_git(*argv: str, cwd: str) -> str:
    r = subprocess.run(["git", "-C", cwd, *argv], capture_output=True, text=True)
    assert r.returncode == 0, f"git {argv} in {cwd} failed: {r.stderr}"
    return r.stdout


def _fixture_project() -> str:
    d = tempfile.mkdtemp()
    _fixture_git("init", "-q", "-b", "main", cwd=d)
    _fixture_git("config", "user.email", "test@example.com", cwd=d)
    _fixture_git("config", "user.name", "Test", cwd=d)
    with open(os.path.join(d, "README.md"), "w") as f:
        f.write("hello\n")
    _fixture_git("add", "README.md", cwd=d)
    _fixture_git("commit", "-q", "-m", "init", cwd=d)
    return d


def _fixture_worktree(project: str, name: str) -> str:
    path = os.path.join(tempfile.mkdtemp(), name)
    _fixture_git("worktree", "add", "-q", "--detach", path, cwd=project)
    return path


# -- ended its turn, changed nothing: FAILED, not FINISHED -----------------

proj_a = _fixture_project()
base_a = _fixture_git("rev-parse", "HEAD", cwd=proj_a).strip()
wt_a = _fixture_worktree(proj_a, "nothing-happened")

judged: list[tuple[str, str]] = []
bridge_a = FakeBridge(proc=FakeProc())
w_a = _worker("nothing-happened", bridge_a, worktree_path=wt_a, base_commit=base_a,
             events=lambda k, r, d: judged.append((k, d)))
w_a.rec.status = tasks.RUNNING
# The finish line is what gets a turn as far as this guard at all: without
# it the turn is a yield and the worker is sent back to work
# (scripts/test_yield.py). A lane that signs off mid-wait
# no longer reaches here. What does reach here is
# a lane that DECLARED itself done over a branch nothing was ever put on.
w_a._judge_turn(FakeTurn(
    "Baseline concurrent run is set up and the analysis is written up.\n\n"
    "NEWS: the baseline run is set up and analysed."))
rec_a = w_a.store.load("nothing-happened")
check("a turn that ends over an untouched worktree is FAILED, not FINISHED",
      rec_a.status, tasks.FAILED)
check("...with commits and dirty_files both proven zero, not assumed",
      (rec_a.commits, rec_a.dirty_files), (0, 0))
check("...and the reason says plainly nothing was produced",
      any("nothing on its branch" in row["reason"]
          for row in tasklog.read("nothing-happened")), True)
check("...reported as a failure, not a finish", [k for k, _ in judged], ["failed"])

# -- a workflow step that makes no commits but ends with its JSON line ------
# design-build's branch-only / fast-forward steps: done, output given, branch
# untouched. FINISHED. Without the JSON line it is still the same failure.

for _name, _text, _want in (
    ("wf-step-json", 'Created ds-build.\n\nNEWS: ds-build is created.\n\n'
     '{"ok": "yes", "sha": "abc"}', tasks.FINISHED),
    ("wf-step-nojson", "Created ds-build.\n\nNEWS: ds-build is created.",
     tasks.FAILED),
):
    _p = _fixture_project()
    _b = _fixture_git("rev-parse", "HEAD", cwd=_p).strip()
    _wt = _fixture_worktree(_p, _name)
    _w = _worker(_name, FakeBridge(proc=FakeProc()), worktree_path=_wt,
                 base_commit=_b, source="workflow:design-build")
    _w.rec.status = tasks.RUNNING
    _w._judge_turn(FakeTurn(_text))
    check(f"workflow step {_name}: no commits, status {_want}",
          _w.store.load(_name).status, _want)

# -- one commit landed: still FINISHED --------------------------------------

proj_b = _fixture_project()
base_b = _fixture_git("rev-parse", "HEAD", cwd=proj_b).strip()
wt_b = _fixture_worktree(proj_b, "one-commit")
with open(os.path.join(wt_b, "findings.md"), "w") as f:
    f.write("the fix and why\n")           # left uncommitted; harvest lands it

bridge_b = FakeBridge(proc=FakeProc())
w_b = _worker("one-commit", bridge_b, worktree_path=wt_b, base_commit=base_b)
w_b.rec.status = tasks.RUNNING
w_b._judge_turn(FakeTurn("Landed the fix.\n\nNEWS: the fix is in."))
rec_b = w_b.store.load("one-commit")
check("a worker with one commit on its branch is still FINISHED",
      rec_b.status, tasks.FINISHED)
check("...(the harness committed the file the worker left loose)",
      (rec_b.commits, rec_b.dirty_files), (1, 0))

# -- zero commits but dirty files (the analysis-note case): still FINISHED --
# `branches.harvest` always TRIES to commit anything loose first, so
# `dirty_files > 0` only survives when that commit attempt itself failed —
# real work sitting in the tree, not nothing. Faked at the `branches.harvest`
# seam (not by sabotaging a real `git commit`) to hit that path
# deterministically; the decision under test is workers.py's, not git's.

_orig_harvest = branches.harvest
try:
    branches.harvest = lambda root, label, reason, base_commit="": {
        "branch": f"task/{label}", "dirty": 1, "commit": "", "commits": 0,
        "note": "1 file could NOT be committed and is still only in "
                f"{root} — simulated failure",
    }
    bridge_c = FakeBridge(proc=FakeProc())
    w_c = _worker("analysis-note", bridge_c, worktree_path="/fake/analysis-note")
    w_c.rec.status = tasks.RUNNING
    w_c._judge_turn(FakeTurn("Wrote up what I found; could not commit it."
                          "\n\nNEWS: the findings are written up."))
finally:
    branches.harvest = _orig_harvest
rec_c = w_c.store.load("analysis-note")
check("zero commits but dirty files (analysis-only) is still FINISHED",
      rec_c.status, tasks.FINISHED)
check("...with the uncommitted count on the record, not silently dropped",
      rec_c.dirty_files, 1)

# ...and the janitor's own live check — independent of the field above —
# holds a FINISHED-but-dirty worktree exactly as it holds `packformat` today.
proj_c = _fixture_project()
wt_c = _fixture_worktree(proj_c, "analysis-note-live")
with open(os.path.join(wt_c, "notes.md"), "w") as f:
    f.write("things I discovered but never got to commit\n")
live_rec = tasks.TaskRecord(label="analysis-note-live", status=tasks.FINISHED,
                            worktree_path=wt_c)
check("...and the reap predicate refuses to remove it",
      janitor.worktree_reap_reason(live_rec, proj_c, ("main",)),
      "uncommitted changes")

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
