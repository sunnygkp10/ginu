#!/usr/bin/env python3
"""Lane reuse: `send` to a lane that
finished inside its resumable window relaunches the SAME engine session in the
SAME worktree on the SAME branch, with the message as the new turn.

Real `WorkerPool`, `TaskStore`, `Worker` and a real git repository with a real
worktree; only the CLI bridge is faked, so nothing spawns.

  1. the red case     — send to a finished lane resumes it (on the old code:
                        "no live worker by that label").
  2. refusals         — window expired; worktree reaped; branch gone; an
                        engine that cannot resume; cancelled; failed with
                        nothing committed.
  3. base sync        — merged meanwhile -> fast-forward; cherry-picked ->
                        rebase drops the picked commit; a conflict stops,
                        aborts the rebase and leaves the lane exactly as it was.
  4. surfaces         — `resumable_until` on the record view; the reaper holds
                        a worktree inside the window and lets it go after.

Run:  python scripts/test_lane_reuse.py
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from vori import tasklog, tasks, workers  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.state import runtime as _state_runtime  # noqa: E402

assert workers.__file__.startswith(ROOT), workers.__file__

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
        self.workdir = kw.get("workdir")
        self.sent: list[str] = []
        self.session_id = self.resume or "fresh"
        self.alive = True
        FakeBridge.made.append(self)

    def start(self):
        pass

    def send(self, text):
        self.sent.append(text)

    def wait_for_turn(self, timeout=0, turn=None):
        time.sleep(0.05)

    def interrupt(self):
        pass

    def stop(self, grace=5.0):
        self.alive = False

    def respond_permission(self, *a, **kw):
        pass


workers.bridge_for = lambda **kw: FakeBridge(**kw)

GIT = ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t",
       "-c", "commit.gpgsign=false", "-c", "init.defaultBranch=main"]


def git(cwd, *args) -> str:
    return subprocess.run(GIT + list(args), cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def write(path, text):
    with open(path, "w") as f:
        f.write(text)


def commit(cwd, name, text, msg):
    write(os.path.join(cwd, name), text)
    git(cwd, "add", name)
    git(cwd, "commit", "-qm", msg)
    return git(cwd, "rev-parse", "HEAD")


def lane(label="padglass", status=tasks.FINISHED, ago=60.0, platform="",
         session="sess-1", commits=1, two_commits=False):
    """A repo on main, a worktree on task/<label> with one commit, and a
    record saying the lane ended `ago` seconds back."""
    _state_runtime.reset()
    FakeBridge.made.clear()
    base = tempfile.mkdtemp()
    repo = os.path.join(base, "repo")
    os.makedirs(repo)
    git(repo, "init", "-q")
    base_commit = commit(repo, "a.txt", "one\n", "base")
    wt = os.path.join(base, "wt")
    branch = f"task/{label}"
    git(repo, "worktree", "add", "-q", "-b", branch, wt, "HEAD")
    commit(wt, "b.txt", "lane work\n", "lane work")
    if two_commits:
        commit(wt, "a.txt", "lane edit\n", "lane edits a")
    store = tasks.TaskStore(root=tempfile.mkdtemp())
    pool = workers.WorkerPool(on_event=lambda *a: None, store=store)
    rec = tasks.TaskRecord(
        label=label, prompt="do it", status=status, session_id=session,
        worktree_path=wt, branch=branch, base_branch="main",
        base_commit=base_commit, repo=repo, commits=commits,
        platform=platform, spawned_at=time.time() - 3600,
        terminal_at=time.time() - ago, closed_at=time.time() - 30,
        closed_note="looked at it", result="NEWS: done")
    store.save(rec, touch=False)
    return pool, store, repo, wt


def send(pool, label, text):
    return workers.VerbServer(pool)._dispatch(
        {"verb": "send", "label": label, "text": text})


def stop(pool):
    for w in list(pool.workers.values()):
        w.retire()


# 1 ------------------------------------------------------------------------
print("\n  the red case: send to a finished lane resumes it\n")
pool, store, repo, wt = lane()
r = send(pool, "padglass", "make the copy button smaller")
check("send is accepted", r.get("ok"), True)
b = FakeBridge.made[-1] if FakeBridge.made else None
check("...on the SAME engine session", b and b.resume, "sess-1")
check("...in the SAME worktree", b and b.workdir, wt)
truthy("...with the message as the new turn",
       b and "make the copy button smaller" in "".join(b.sent))
rec = store.load("padglass")
check("the record is running again", rec.status, tasks.RUNNING)
check("...marked resumed once", rec.resumed_count, 1)
truthy("...with a resume time", rec.resumed_at > time.time() - 10)
check("...its attention close is undone, so the next finish is news",
      (rec.closed_at, rec.closed_note), (0.0, ""))
check("...the old handover is cleared", rec.result, "")
check("...still on the same branch", git(wt, "rev-parse", "--abbrev-ref", "HEAD"),
      "task/padglass")
check("the board word is resumed", tasks.outcome(rec), "resumed")
r2 = send(pool, "padglass", "and the padding")
check("a second send reaches the now-live worker", r2.get("ok"), True)
stop(pool)

# FAILED after committing is a delivered lane too
pool, store, repo, wt = lane(status=tasks.FAILED, commits=2)
check("failed after committing resumes",
      send(pool, "padglass", "carry on").get("ok"), True)
stop(pool)

# Codex resumes its thread
pool, store, repo, wt = lane(platform="codex")
check("a codex lane resumes", send(pool, "padglass", "again").get("ok"), True)
stop(pool)

# 2 ------------------------------------------------------------------------
print("\n  refusals\n")
CFG.LANE_REUSE_WINDOW_S = 1800
pool, store, repo, wt = lane(ago=1801)
r = send(pool, "padglass", "too late")
check("window expired is refused", r.get("ok"), False)
truthy("...saying the window closed", "window closed" in r.get("error", ""))
check("...no bridge was made", FakeBridge.made, [])
check("...the record is untouched", store.load("padglass").status,
      tasks.FINISHED)

CFG.LANE_REUSE_WINDOW_S = 4000
check("the window is a config value",
      send(pool, "padglass", "now in time").get("ok"), True)
stop(pool)
CFG.LANE_REUSE_WINDOW_S = 1800

pool, store, repo, wt = lane()
git(repo, "worktree", "remove", "--force", wt)
r = send(pool, "padglass", "x")
check("a reaped worktree is refused", r.get("ok"), False)
truthy("...saying so", "reaped" in r.get("error", ""))

pool, store, repo, wt = lane()
git(wt, "checkout", "-q", "--detach")
git(repo, "branch", "-D", "task/padglass")
r = send(pool, "padglass", "x")
check("a deleted branch is refused", r.get("ok"), False)
truthy("...naming the branch", "task/padglass" in r.get("error", ""))

pool, store, repo, wt = lane(platform="gemini")
r = send(pool, "padglass", "x")
check("an engine that cannot resume is refused", r.get("ok"), False)
truthy("...pointing at a fresh spawn", "spawn" in r.get("error", ""))

pool, store, repo, wt = lane(status=tasks.CANCELLED)
check("a cancelled lane is refused",
      send(pool, "padglass", "x").get("ok"), False)

pool, store, repo, wt = lane(status=tasks.FAILED, commits=0)
check("a failure that committed nothing is refused",
      send(pool, "padglass", "x").get("ok"), False)

pool, store, repo, wt = lane(session="")
check("no session id is refused", send(pool, "padglass", "x").get("ok"), False)

r = send(pool, "nosuch", "x")
check("an unknown label keeps the old refusal", r.get("error"),
      "no live worker by that label")

# 3 ------------------------------------------------------------------------
print("\n  base sync\n")
pool, store, repo, wt = lane()
git(repo, "merge", "-q", "--ff-only", "task/padglass")
main_tip = commit(repo, "c.txt", "later on main\n", "later")
r = send(pool, "padglass", "follow-up")
check("merged meanwhile: resumes", r.get("ok"), True)
check("...fast-forwarded onto the current base",
      git(wt, "rev-parse", "HEAD"), main_tip)
check("...base_commit moves to the new base", store.load("padglass").base_commit,
      main_tip)
truthy("...and the lane is told", "fast-forwarded" in "".join(FakeBridge.made[-1].sent))


class FakeTurn:
    def __init__(self, text):
        self.full_text = text
        self.is_error = False
        self.was_interrupted = False


events: list[str] = []
w = pool.workers["padglass"]
w.on_event = lambda k, r, d: events.append(k)
CFG.WORKER_WORKTREES = True        # make the harvest measure the real branch
try:
    w._judge_turn(FakeTurn("It was the padding token.\n\nNEWS: answered."))
finally:
    CFG.WORKER_WORKTREES = False
rec = store.load("padglass")
check("the finish flow runs again: a follow-up answered without a new commit "
      "is FINISHED", rec.status, tasks.FINISHED)
check("...and raises the finished event", events.count("finished"), 1)
truthy("...with a fresh finish time, so the window restarts",
       rec.terminal_at > time.time() - 10)
stop(pool)

pool, store, repo, wt = lane()
lane_commit = git(wt, "rev-parse", "HEAD")
commit(repo, "c.txt", "other work\n", "other")
git(repo, "cherry-pick", lane_commit)
main_tip = git(repo, "rev-parse", "HEAD")
r = send(pool, "padglass", "follow-up")
check("cherry-picked meanwhile: resumes", r.get("ok"), True)
check("...rebased, the picked commit dropped", git(wt, "rev-parse", "HEAD"),
      main_tip)
check("...still on its branch", git(wt, "rev-parse", "--abbrev-ref", "HEAD"),
      "task/padglass")
stop(pool)

pool, store, repo, wt = lane(two_commits=True)
first = git(wt, "rev-parse", "HEAD~1")
before = git(wt, "rev-parse", "HEAD")
# a commit first, or a same-second pick onto the same parent is the SAME sha
commit(repo, "c.txt", "other work\n", "other")
git(repo, "cherry-pick", first)
commit(repo, "a.txt", "main edit\n", "main edits a")
r = send(pool, "padglass", "follow-up")
check("a rebase conflict is refused", r.get("ok"), False)
truthy("...naming the conflicting file", "a.txt" in r.get("error", ""))
check("...the lane is exactly where it was", git(wt, "rev-parse", "HEAD"), before)
check("...no rebase left in progress",
      os.path.exists(os.path.join(git(wt, "rev-parse", "--git-dir"),
                                  "rebase-merge")), False)
check("...the tree is clean", git(wt, "status", "--porcelain"), "")
check("...the record still says finished", store.load("padglass").status,
      tasks.FINISHED)
check("...no bridge was made", FakeBridge.made, [])

# 4 ------------------------------------------------------------------------
print("\n  surfaces\n")
from vori import janitor  # noqa: E402

pool, store, repo, wt = lane()
rec = store.load("padglass")
view = workers._record_view(rec, [])
truthy("the record view carries resumable_until",
       abs(view.get("resumable_until", 0) - (rec.terminal_at + 1800)) < 1)
git(repo, "merge", "-q", "--ff-only", "task/padglass")
reason, _ = janitor._reap_verdict(rec, ["main"])
truthy("the reaper holds a merged lane inside its window",
       reason and "resumable" in reason)
rec.terminal_at = time.time() - 1801
reason, _ = janitor._reap_verdict(rec, ["main"])
check("...and lets it go once the window closes", reason, None)
check("...when the view says it is no longer resumable",
      workers._record_view(rec, []).get("resumable_until"), 0)

pool, store, repo, wt = lane()
q = pool.query("padglass", reconcile=False) or {}
truthy("taskctl query shows resumable_until",
       q.get("resumable_until", 0) > time.time())

shutil.rmtree(os.path.dirname(repo), ignore_errors=True)
print(f"\n  {sum(_results)}/{len(_results)} passed\n")
sys.exit(0 if all(_results) else 1)
