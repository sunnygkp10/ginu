#!/usr/bin/env python3
"""Every task on its own branch, and nothing left uncommitted — against a
REAL git repo, because the whole bug was in what git actually did.
The failure being guarded: a task ran to completion, reported
"finished", and left 13 files uncommitted in a worktree on a detached HEAD.
So the checks here are deliberately end-to-end — a temp repo, real worktrees,
real commits — with only the CLI faked.

Run:  .venv/bin/python scripts/test_branching.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lane_repo  # noqa: E402
from vori import branches, tasklog, tasks, workers
from vori.config import CFG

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


def git(root, *args):
    return subprocess.run(["git", "-C", root, *args],
                          capture_output=True, text=True)


def new_repo() -> str:
    root = tempfile.mkdtemp()
    git(root, "init", "-b", "state")
    git(root, "config", "user.email", "t@t")
    git(root, "config", "user.name", "t")
    open(os.path.join(root, "seed.txt"), "w").write("seed\n")
    git(root, "add", "-A")
    git(root, "commit", "-m", "seed")
    return root


def write(root, name, text="x\n"):
    with open(os.path.join(root, name), "w") as f:
        f.write(text)


print("\n  branch names\n")

check("a label becomes a task branch", branches.branch_for("auth"), "task/auth")
check("spoken labels are slugged, same as the record file",
      branches.branch_for("The Auth One!"), "task/the-auth-one")

print("\n  cutting a worktree onto its own branch\n")

project = new_repo()
wt = os.path.join(tempfile.mkdtemp(), "auth")
path, branch = branches.add_worktree(project, wt, "auth")
check("the worktree exists", os.path.isdir(path), True)
check("...on a branch, not a detached HEAD", branch, "task/auth")
check("...and git agrees", branches.branch_of(path), "task/auth")
check("...cut from the integration branch",
      git(path, "rev-parse", "HEAD").stdout.strip(),
      git(project, "rev-parse", "state").stdout.strip())

# A branch left over from a task whose record is long gone must not stop a
# new one from spawning.
wt2 = os.path.join(tempfile.mkdtemp(), "auth")
_, branch2 = branches.add_worktree(project, wt2, "auth")
check("a name already taken falls to the next one", branch2, "task/auth-2")

print("\n  harvest: nothing is left loose\n")

base = git(project, "rev-parse", "--short", "HEAD").stdout.strip()
write(path, "one.py")
write(path, "two.py")
check("dirt is counted", branches.dirt(path), 2)
facts = branches.harvest(path, "auth", "uncommitted work at finish", base)
check("the tree is clean afterwards", branches.dirt(path), 0)
check("nothing was left uncommitted", facts["dirty"], 0)
check("a commit exists to point at", bool(facts["commit"]), True)
check("...on the task's own branch", facts["branch"], "task/auth")
check("...ahead of the base", facts["commits"], 1)
check("the note says what happened, in words",
      "the harness committed 2 files" in facts["note"], True)
msg = git(path, "log", "-1", "--format=%B").stdout.strip()
check("the subject names the task and why the harness stepped in",
      msg.splitlines()[0], "auth: uncommitted work at finish")
check("...with no attribution trailer of any kind",
      any(w in msg for w in ("Co-Authored-By", "Generated with", "Claude")),
      False)
# What made the harness's rescues unreadable: the subject
# alone said neither what was in the commit nor that a person had not stood
# behind it. Both now live in the body, so `git log -1` answers it.
check("...the body says the harness wrote it, not the task",
      "The harness wrote this commit, not the task." in msg, True)
check("...and lists what was harvested, by name",
      ("one.py" in msg and "two.py" in msg), True)
check("...and carries the greppable marker every rescue shares",
      f"{branches.RESCUE_TRAILER}: auth" in msg, True)

check("a clean tree harvests silently", branches.harvest(path, "auth", "x", base)["note"], "")

print("\n  harvest rescues a detached HEAD without touching the work\n")

det = os.path.join(tempfile.mkdtemp(), "old")
git(project, "worktree", "add", "--detach", det)
check("...it really is detached", branches.branch_of(det), "")
write(det, "rescued.py", "the 1330 insertions\n")
facts = branches.harvest(det, "old", "uncommitted work found after a restart",
                         base)
check("a branch was made for it", facts["branch"], "task/old")
check("the work survived the checkout -b",
      open(os.path.join(det, "rescued.py")).read(), "the 1330 insertions\n")
check("...and is committed", branches.dirt(det), 0)
check("...reachable by name, not just by hash",
      git(project, "rev-parse", "task/old").returncode, 0)

# The clean detached case: a branch, but no gratuitous commit.
det2 = os.path.join(tempfile.mkdtemp(), "idle")
git(project, "worktree", "add", "--detach", det2)
facts = branches.harvest(det2, "idle", "nothing doing", base)
check("a clean detached worktree still gets a name", facts["branch"],
      "task/idle")
check("...but no commit is invented", facts["commits"], 0)

print("\n  harvest never destroys, and never uses the shared stash\n")

# Every git argument in the module is a string literal, so looking for the
# QUOTED forms finds real calls and never the prose warning against them.
_src = open(os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "vori", "branches.py")).read()
check("no destructive git verb is ever passed",
      [v for v in ('"reset"', '"clean"', '"stash"', '"rm"', '"--hard"',
                   '"-D"', '"-f"', '"--force"', '"restore"')
       if v in _src],
      [])

# A hostile repo state must degrade, never raise and never lose the files.
plain = tempfile.mkdtemp()
write(plain, "loose.py")
facts = branches.harvest(plain, "nowhere", "x")
check("a non-repo worktree is a quiet no-op", facts["note"], "")
check("...and its files are still there", os.path.exists(
    os.path.join(plain, "loose.py")), True)
check("a missing worktree is a quiet no-op",
      branches.harvest("/nope/not/here", "gone", "x")["note"], "")

# No identity, and a pre-commit hook that always rejects: the two ways a
# rescue commit fails for reasons that have nothing to do with the work.
hostile = new_repo()
git(hostile, "config", "--unset", "user.email")
git(hostile, "config", "--unset", "user.name")
hook = os.path.join(hostile, ".git", "hooks", "pre-commit")
with open(hook, "w") as f:
    f.write("#!/bin/sh\nexit 1\n")
os.chmod(hook, 0o755)
write(hostile, "precious.py", "do not lose me\n")
facts = branches.harvest(hostile, "hostile", "rescue")
check("no identity and a rejecting hook still commits the work",
      branches.dirt(hostile), 0)
check("...and says nothing was left behind", facts["dirty"], 0)
check("...with the content intact",
      open(os.path.join(hostile, "precious.py")).read(), "do not lose me\n")

print("\n  the lifecycle: spawn, finish, cancel, die\n")


class FakeBridge:
    """Same surface as ClaudeBridge, no process. `_turn` is set per test, and
    `_writes` are files the 'worker' scribbles into its worktree."""

    _turn = None
    _writes: list[str] = []
    _delay = 0.05           # raise it to keep a worker "busy" long enough to cancel

    def __init__(self, **kw):
        self.kw = kw
        self.session_id = "fake-1"
        self.alive = True
        self.proc = None

    def start(self):
        pass

    def send(self, text):
        for name in FakeBridge._writes:
            write(self.kw["workdir"], name)

    def wait_for_turn(self, timeout=0, turn=None):
        time.sleep(FakeBridge._delay)
        return FakeBridge._turn

    def interrupt(self):
        pass

    def stop(self):
        self.alive = False


class FakeTurn:
    def __init__(self, text, is_error=False):
        self.full_text = text
        self.is_error = is_error
        self.was_interrupted = False


events: list[tuple[str, str, str]] = []
real_bridge = workers.bridge_for
workers.bridge_for = lambda **kw: FakeBridge(**kw)
workers.SOCKET_PATH = os.path.join(tempfile.mkdtemp(), "t.sock")
CFG.WORKER_WORKTREES = True
CFG.WORKER_PERMISSIONS = False
CFG.WORKDIR = new_repo()
workers.WORKTREE_ROOT = os.path.join(tempfile.mkdtemp(), "worktrees")

try:
    pool = workers.WorkerPool(on_event=lambda k, r, d: events.append(
        (k, r.label, d)), store=tasks.TaskStore(root=tempfile.mkdtemp()))
    lane_repo.bind(pool, CFG.WORKDIR)

    FakeBridge._turn = FakeTurn("Did it.\nNEWS: the thing is done")
    FakeBridge._writes = ["a.py", "b.py"]
    ok, label = pool.spawn("auth", "fix the router")
    check("spawn works", ok, True)
    rec = pool.store.load("auth")
    check("the branch is on the record at spawn", rec.branch, "task/auth")
    time.sleep(0.4)

    rec = pool.store.load("auth")
    check("it finished", rec.status, tasks.FINISHED)
    check("...with a clean tree", branches.dirt(rec.worktree_path), 0)
    check("...its work committed on its own branch",
          branches.branch_of(rec.worktree_path), "task/auth")
    check("...one commit ahead of the integration branch", rec.commits, 1)
    check("...and the summary says the harness had to do it",
          "the harness committed 2 files" in rec.result, True)
    check("the NEWS line still parses past the harness note",
          __import__("vori.summarize", fromlist=["x"]).news_line(rec.result),
          "the thing is done")

    q = pool.query("auth")
    check("query names the branch", q["branch"], "task/auth")
    check("...and flags nothing uncommitted", "uncommitted" in q, False)
    check("...and carries the note", "the harness committed" in q["commit_note"],
          True)
    check("list carries it too",
          next(t for t in pool.listing() if t["label"] == "auth")["branch"],
          "task/auth")

    # A live task with a dirty tree must SAY so — that is the visibility half.
    FakeBridge._turn = FakeTurn("Which config is canonical?")
    FakeBridge._writes = ["wip.py"]
    pool.spawn("configs", "audit them")
    time.sleep(0.4)
    q = pool.query("configs")
    check("a blocked task with loose work is flagged", q.get("uncommitted"), 1)
    check("...and named", q["branch"], "task/configs")

    # Cancellation: the honest partial state has to be recoverable.
    FakeBridge._turn = FakeTurn("running forever")
    FakeBridge._writes = ["half.py", "done.py", "notes.md"]
    FakeBridge._delay = 5.0         # still mid-turn when the axe falls
    pool.spawn("doomed", "run forever")
    time.sleep(0.2)
    state = pool.get("doomed").cancel()
    FakeBridge._delay = 0.05
    rec = pool.store.load("doomed")
    check("a cancelled task is cancelled", rec.status, tasks.CANCELLED)
    check("...its work is committed, not left on the floor",
          branches.dirt(rec.worktree_path), 0)
    check("...on a branch anyone can find", rec.branch, "task/doomed")
    check("...and the partial state says where it went",
          "the harness committed 3 files" in state, True)
    check("...still leading with the tool count", state.startswith("0 tool"),
          True)

    # A worker that dies without a word: the permgrant case exactly.
    events.clear()
    FakeBridge._turn = None
    FakeBridge._writes = ["thirteen.py"]
    pool.spawn("ghost", "vanish")
    time.sleep(0.4)
    rec = pool.store.load("ghost")
    # Status follows what the task PRODUCED (`_finish_if_delivered`): the
    # harness committed this ghost's file, so it is FINISHED on that work,
    # not failed. The FAILED side — it produced nothing — is pinned below.
    check("a dead worker that left work is finished on what it produced",
          rec.status, tasks.FINISHED)
    check("...but its work is NOT lost",
          branches.dirt(rec.worktree_path), 0)
    check("...it is on a branch", rec.branch, "task/ghost")
    check("...and the session was told",
          "the harness committed 1 file" in events[-1][2], True)

    events.clear()
    FakeBridge._turn = None
    FakeBridge._writes = []
    pool.spawn("ghost-empty", "vanish")
    time.sleep(0.4)
    check("a dead worker that produced nothing is failed",
          pool.store.load("ghost-empty").status, tasks.FAILED)

    # ORPHANED: a record from a session that is gone. This is the shape exactly
    # — nobody watched it end, so nobody has read its worktree — and it is the
    # one terminal transition with no session standing over it, so the harvest
    # matters here more than anywhere else.
    CFG.CLAUDE_BIN = sys.executable     # so a live pid reads as OUR process
    orphan_wt = os.path.join(tempfile.mkdtemp(), "orphan")
    branches.add_worktree(CFG.WORKDIR, orphan_wt, "orphan")
    write(orphan_wt, "left-behind.py", "1330 insertions\n")
    pool.store.save(tasks.TaskRecord(
        label="orphan", status=tasks.RUNNING, pid=0,
        worktree_path=orphan_wt, branch="task/orphan"))
    check("a dead session's record is found dead",
          pool._reconcile(pool.store.load("orphan")), True)
    check("...and downgraded to orphaned, not failed",
          pool.store.load("orphan").status, tasks.ORPHANED)
    check("...its work is harvested on the way, not stranded",
          branches.dirt(orphan_wt), 0)
    check("...and the record says so",
          "the harness committed 1 file" in pool.store.load("orphan").harvest_note,
          True)

    # ...but a LIVE task is never touched under it: committing under a worker
    # that is still writing could catch a file half-made, and skipping is the
    # safe way to be wrong.
    live_wt = os.path.join(tempfile.mkdtemp(), "live")
    branches.add_worktree(CFG.WORKDIR, live_wt, "live")
    write(live_wt, "mid-write.py")
    pool.store.save(tasks.TaskRecord(
        label="live", status=tasks.RUNNING, pid=os.getpid(),
        worktree_path=live_wt, branch="task/live"))
    check("a task whose process is alive is not judged dead",
          pool._reconcile(pool.store.load("live")), False)
    check("...and its work is left exactly where it is",
          branches.dirt(live_wt), 1)

    # The startup pass writes the verdicts inline and harvests on a thread,
    # so a boot with forty stale records is not forty git calls long. Late,
    # never dropped.
    boot_wt = os.path.join(tempfile.mkdtemp(), "boot")
    branches.add_worktree(CFG.WORKDIR, boot_wt, "boot")
    write(boot_wt, "from-the-last-session.py")
    pool.store.save(tasks.TaskRecord(
        label="boot", status=tasks.RUNNING, pid=0,
        worktree_path=boot_wt, branch="task/boot"))
    pool.reconcile()
    check("the startup pass names it orphaned straight away",
          pool.store.load("boot").status, tasks.ORPHANED)
    for _ in range(100):                # the harvest is on its own thread
        rec = pool.store.load("boot")
        if not branches.dirt(boot_wt) and "the harness committed 1 file" in (rec.harvest_note or ""):
            break
        time.sleep(0.05)
    check("...and the deferred harvest still lands",
          branches.dirt(boot_wt), 0)
    check("...with the note on the record",
          "the harness committed 1 file" in pool.store.load("boot").harvest_note,
          True)
finally:
    workers.bridge_for = real_bridge

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
