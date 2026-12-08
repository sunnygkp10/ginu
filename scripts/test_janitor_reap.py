#!/usr/bin/env python3
"""The janitor's worktree reaper, against real git repos and worktrees.

No mocking git: the whole point of this predicate is "trust what git
actually reports", so the fixtures are real `git init`/`git worktree add`
trees on disk, in a tempdir, never the live ~/.vori/worktrees.

Run:  .venv/bin/python scripts/test_janitor_reap.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import janitor, review_queue, tasklog, tasks

# TaskStore.save() appends every status change to tasklog.PATH (default
# ~/.vori/task-log.jsonl) — route it to scratch so the fixture labels below
# (clean/dirty/orphan/...) don't land in the user's real log.
tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")
review_queue.PATH = os.path.join(tempfile.mkdtemp(), "review_pending.json")

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def _git(*argv: str, cwd: str) -> str:
    r = subprocess.run(["git", "-C", cwd, *argv], capture_output=True, text=True)
    assert r.returncode == 0, f"git {argv} in {cwd} failed: {r.stderr}"
    return r.stdout


def _make_project() -> str:
    d = tempfile.mkdtemp()
    _git("init", "-q", "-b", "main", cwd=d)
    _git("config", "user.email", "test@example.com", cwd=d)
    _git("config", "user.name", "Test", cwd=d)
    with open(os.path.join(d, "README.md"), "w") as f:
        f.write("hello\n")
    _git("add", "README.md", cwd=d)
    _git("commit", "-q", "-m", "init", cwd=d)
    _git("branch", "interface", cwd=d)   # a second integration branch, same tip
    return d


def _add_worktree(project: str, name: str) -> str:
    path = os.path.join(tempfile.mkdtemp(), name)
    _git("worktree", "add", "-q", "--detach", path, cwd=project)
    return path


def _rec(label: str, status: str, worktree: str) -> tasks.TaskRecord:
    return tasks.TaskRecord(label=label, status=status, worktree_path=worktree)


BRANCHES = ("main", "interface")

print("\n  the reap predicate, one fixture per case\n")

project = _make_project()

# -- clean + merged: nothing unique here, safe to let go -------------------
clean = _add_worktree(project, "clean")
rec = _rec("clean", tasks.FINISHED, clean)
check("clean worktree at the merged tip is safe to reap",
      janitor.worktree_reap_reason(rec, project, BRANCHES), None)

# -- dirty tracked file: a modified tracked file, never committed ----------
dirty = _add_worktree(project, "dirty")
with open(os.path.join(dirty, "README.md"), "a") as f:
    f.write("scribbled on\n")
rec = _rec("dirty", tasks.FINISHED, dirty)
check("a modified tracked file holds the worktree",
      janitor.worktree_reap_reason(rec, project, BRANCHES), "uncommitted changes")

# -- untracked-only: the exact failure that lost work before ---------------
untracked = _add_worktree(project, "untracked")
with open(os.path.join(untracked, "findings.md"), "w") as f:
    f.write("things I discovered but never got to commit\n")
rec = _rec("untracked", tasks.FAILED, untracked)
check("an untracked file ALONE still holds the worktree",
      janitor.worktree_reap_reason(rec, project, BRANCHES), "uncommitted changes")

# -- unmerged branch: committed, but not reachable from main or interface --
unmerged = _add_worktree(project, "unmerged")
_git("checkout", "-q", "-b", "feature/unmerged", cwd=unmerged)
with open(os.path.join(unmerged, "feature.py"), "w") as f:
    f.write("new = True\n")
_git("add", "feature.py", cwd=unmerged)
_git("commit", "-q", "-m", "feature work", cwd=unmerged)
rec = _rec("unmerged", tasks.FINISHED, unmerged)
check("a committed, unmerged branch holds the worktree",
      janitor.worktree_reap_reason(rec, project, BRANCHES),
      "unmerged into main or interface")

# -- unmerged, still detached: the same worry, no branch name to look at ---
detached_ahead = _add_worktree(project, "detached-ahead")
with open(os.path.join(detached_ahead, "scratch.py"), "w") as f:
    f.write("x = 1\n")
_git("add", "scratch.py", cwd=detached_ahead)
_git("-c", "user.email=t@e.com", "-c", "user.name=T", "commit", "-q",
     "-m", "detached work", cwd=detached_ahead)
rec = _rec("detached-ahead", tasks.CANCELLED, detached_ahead)
check("a detached HEAD with an unmerged commit also holds the worktree",
      janitor.worktree_reap_reason(rec, project, BRANCHES),
      "unmerged into main or interface")

# -- cancelled, no commits, no uncommitted changes: safe immediately -------
cancelled_clean = _add_worktree(project, "cancelled-clean")
rec = _rec("cancelled-clean", tasks.CANCELLED, cancelled_clean)
check("a cancelled task with no commits and nothing uncommitted is safe "
      "to reap right away",
      janitor.worktree_reap_reason(rec, project, BRANCHES), None)

# -- merged via a NAMED branch (not just the same tip) ----------------------
merged_branch = _add_worktree(project, "merged-branch")
_git("checkout", "-q", "-b", "feature/merged", cwd=merged_branch)
with open(os.path.join(merged_branch, "landed.py"), "w") as f:
    f.write("done = True\n")
_git("add", "landed.py", cwd=merged_branch)
_git("commit", "-q", "-m", "lands cleanly", cwd=merged_branch)
_git("merge", "-q", "feature/merged", cwd=project)   # now an ancestor of main
rec = _rec("merged-branch", tasks.FINISHED, merged_branch)
check("a branch actually merged into main is safe to reap",
      janitor.worktree_reap_reason(rec, project, BRANCHES), None)

# -- task still open: must never be reaped regardless of worktree state ----
running = _add_worktree(project, "running")
rec = _rec("running", tasks.RUNNING, running)
check("a running task's worktree is held even when clean",
      janitor.worktree_reap_reason(rec, project, BRANCHES), "task is still open")
rec = _rec("running-blocked", tasks.BLOCKED, running)
check("a blocked task's worktree is held too",
      janitor.worktree_reap_reason(rec, project, BRANCHES), "task is still open")

# -- orphaned: nobody watched it die, so nobody has read its work either ---
orphan = _add_worktree(project, "orphan")
rec = _rec("orphan", tasks.ORPHANED, orphan)
check("an orphaned task's worktree is held even when clean and merged",
      janitor.worktree_reap_reason(rec, project, BRANCHES),
      "orphaned — nobody watched it end, so nobody has read it")

# -- no worktree at all: absence is not evidence ----------------------------
# Both of these used to answer None — "safe to reap" — because the predicate
# short-circuited on a path it could not find, before any of its checks ran.
# That is the hole (scripts/test_janitor_reap_safety.py has the
# incident and the branch-level cases). A record with nothing left to ask
# now holds instead: neither of these names a repository either, so there is
# no history to establish the branch against.
_gone_reason = ("the repository this task ran in is not recorded, and no "
                "worktree is left to ask")
check("a record with no worktree path is HELD, not read as safe",
      janitor.worktree_reap_reason(_rec("bare", tasks.FINISHED, ""), project,
                                   BRANCHES),
      _gone_reason)
check("a worktree path that no longer exists on disk is held too",
      janitor.worktree_reap_reason(
          _rec("gone", tasks.FINISHED, "/no/such/path/anywhere"), project,
          BRANCHES),
      _gone_reason)

print("\n  reap_worktrees: the sweep actually removes only what's safe\n")

store = tasks.TaskStore(root=tempfile.mkdtemp())
for label, path, status in [
    ("clean", clean, tasks.FINISHED),
    ("dirty", dirty, tasks.FINISHED),
    ("untracked", untracked, tasks.FAILED),
    ("unmerged", unmerged, tasks.FINISHED),
    ("detached-ahead", detached_ahead, tasks.CANCELLED),
    ("merged-branch", merged_branch, tasks.FINISHED),
    ("running", running, tasks.RUNNING),
]:
    store.save(tasks.TaskRecord(label=label, status=status, worktree_path=path))

result = janitor.reap_worktrees(store, project=project, branches=BRANCHES)

check("only the genuinely safe worktrees were reaped",
      sorted(result["reaped"]), ["clean", "merged-branch"])
check("the dirty/untracked/unmerged ones are reported held, with reasons",
      sorted(label for label, _ in result["held"]),
      ["detached-ahead", "dirty", "unmerged", "untracked"])
check("a running task never shows up as held (it isn't stale, it's expected)",
      any(label == "running" for label, _ in result["held"]), False)

check("the reaped worktree directories are actually gone",
      os.path.isdir(clean) or os.path.isdir(merged_branch), False)
check("the held worktree directories are untouched",
      all(os.path.isdir(p) for p in
          (dirty, untracked, unmerged, detached_ahead)),
      True)
check("the untracked file itself survived — the exact thing that was lost "
      "before",
      os.path.exists(os.path.join(untracked, "findings.md")), True)

check("reaped records drop their worktree_path but keep everything else",
      store.load("clean").worktree_path, "")
check("held records keep their worktree_path exactly as it was",
      store.load("dirty").worktree_path, dirty)
check("running task's record is untouched",
      store.load("running").worktree_path, running)

print("\n  reap_worktrees holds a worktree a parked review still names\n")

# review-deferral-stuck.md §7A.1: a "not now" chip on Home names a task by
# label; if the janitor reaps that task's worktree, the chip is left
# promising a review of a tree that no longer exists.
parked = _add_worktree(project, "parked")
parked_store = tasks.TaskStore(root=tempfile.mkdtemp())
parked_store.save(tasks.TaskRecord(label="parked", status=tasks.FINISHED,
                                   worktree_path=parked))
review_queue.put("parked", label="parked", display="parked review",
                 target={"type": "task", "label": "parked"})
presult = janitor.reap_worktrees(parked_store, project=project,
                                 branches=BRANCHES)
check("the parked task's worktree is held, not reaped",
      presult["reaped"], [])
check("...with a reason naming the parked review",
      any(label == "parked" and "parked" in reason
          for label, reason in presult["held"]),
      True)
check("the worktree directory itself survives",
      os.path.isdir(parked), True)
review_queue.pop("parked")
presult2 = janitor.reap_worktrees(parked_store, project=project,
                                  branches=BRANCHES)
check("once the review is no longer parked, the same clean worktree reaps "
      "normally",
      presult2["reaped"], ["parked"])

print("\n  reap_worktrees also takes the branch, and only the branch, "
      "with it\n")

branch_store = tasks.TaskStore(root=tempfile.mkdtemp())

# a real named branch, actually merged — the branch ref should go too
bstore_merged = _add_worktree(project, "bstore-merged")
_git("checkout", "-q", "-b", "task/bstore-merged", cwd=bstore_merged)
with open(os.path.join(bstore_merged, "m.py"), "w") as f:
    f.write("m = True\n")
_git("add", "m.py", cwd=bstore_merged)
_git("commit", "-q", "-m", "merged work", cwd=bstore_merged)
_git("merge", "-q", "task/bstore-merged", cwd=project)
branch_store.save(tasks.TaskRecord(label="bstore-merged", status=tasks.FINISHED,
                                   worktree_path=bstore_merged,
                                   branch="task/bstore-merged"))

# a real named branch, NOT merged — must survive right alongside its worktree
bstore_unmerged = _add_worktree(project, "bstore-unmerged")
_git("checkout", "-q", "-b", "task/bstore-unmerged", cwd=bstore_unmerged)
with open(os.path.join(bstore_unmerged, "u.py"), "w") as f:
    f.write("u = True\n")
_git("add", "u.py", cwd=bstore_unmerged)
_git("commit", "-q", "-m", "still open work", cwd=bstore_unmerged)
branch_store.save(tasks.TaskRecord(label="bstore-unmerged", status=tasks.FINISHED,
                                   worktree_path=bstore_unmerged,
                                   branch="task/bstore-unmerged"))

bresult = janitor.reap_worktrees(branch_store, project=project, branches=BRANCHES)
check("the merged one was reaped", bresult["reaped"], ["bstore-merged"])

branches_now = _git("branch", "--list", "task/bstore-merged",
                    "task/bstore-unmerged", cwd=project)
check("the merged branch's ref is gone",
      "task/bstore-merged" in branches_now, False)
check("the unmerged branch's ref survives untouched",
      "task/bstore-unmerged" in branches_now, True)
check("the unmerged worktree directory survives untouched",
      os.path.isdir(bstore_unmerged), True)

print("\n  held_worktrees: the on-demand visibility surface\n")

held = janitor.held_worktrees(store, project=project, branches=BRANCHES)
check("held_worktrees names exactly the same stale set",
      sorted(h["label"] for h in held if not h["reapable"]),
      ["detached-ahead", "dirty", "unmerged", "untracked"])
check("every held entry carries a reason",
      all(h["reason"] for h in held if not h["reapable"]), True)
check("a running task never appears in held_worktrees",
      any(h["label"] == "running" for h in held), False)

# held_worktrees is a pure read regardless of CFG.JANITOR_REAP_WORKTREES —
# "what WOULD you take" has to be answerable without taking anything.
# Nothing above was reaped in this second store.
store2 = tasks.TaskStore(root=tempfile.mkdtemp())
fresh = _add_worktree(project, "fresh")
store2.save(tasks.TaskRecord(label="fresh", status=tasks.FINISHED,
                            worktree_path=fresh))
report = janitor.held_worktrees(store2, project=project, branches=BRANCHES)
check("a clean, merged worktree is listed as reapable rather than removed",
      [(h["label"], h["reapable"], h["reason"]) for h in report],
      [("fresh", True, "")])
check("...and listing it did not touch it", os.path.isdir(fresh), True)

print("\n  run_once wires the sweep in without raising\n")

quiet_store = tasks.TaskStore(root=tempfile.mkdtemp())
# run_once() also calls refresh_continuity(), which reads
# the real session notes and, if they look newer than the real
# continuity note, fires a genuine model call and overwrites that
# real file (vori/janitor.py). Point both at scratch paths — an empty
# _NOTE makes tasks.note_age() read as infinite, which is what actually
# short-circuits refresh_continuity() before any model call.
old_note, old_continuity = tasks._NOTE, janitor.CONTINUITY
tasks._NOTE = os.path.join(tempfile.mkdtemp(), "session.md")
janitor.CONTINUITY = os.path.join(tempfile.mkdtemp(), "continuity.md")
try:
    janitor.run_once(store=quiet_store, live=())
    ran_clean = True
except Exception as e:
    ran_clean = False
    print(f"        raised: {e!r}")
finally:
    tasks._NOTE, janitor.CONTINUITY = old_note, old_continuity
check("a quiet registry passes through run_once without error", ran_clean, True)

print("\n  WorkerPool.worktree_sweep: the on-demand `taskctl worktrees "
      "sweep` verb\n")

from vori import workers as _workers
from vori.config import CFG as _CFG

pool_store = tasks.TaskStore(root=tempfile.mkdtemp())
pool_clean = _add_worktree(project, "pool-clean")
pool_store.save(tasks.TaskRecord(label="pool-clean", status=tasks.FINISHED,
                                 worktree_path=pool_clean))
pool_unmerged = _add_worktree(project, "pool-unmerged")
_git("checkout", "-q", "-b", "task/pool-unmerged", cwd=pool_unmerged)
with open(os.path.join(pool_unmerged, "p.py"), "w") as f:
    f.write("p = True\n")
_git("add", "p.py", cwd=pool_unmerged)
_git("commit", "-q", "-m", "still going", cwd=pool_unmerged)
pool_store.save(tasks.TaskRecord(label="pool-unmerged", status=tasks.FINISHED,
                                 worktree_path=pool_unmerged,
                                 branch="task/pool-unmerged"))

old_workdir = _CFG.WORKDIR
_CFG.WORKDIR = project
try:
    pool = _workers.WorkerPool(on_event=lambda *a: None, store=pool_store)
    swept = pool.worktree_sweep()
finally:
    _CFG.WORKDIR = old_workdir
check("worktree_sweep reaps the safe one via the real WorkerPool wiring",
      swept["reaped"], ["pool-clean"])
check("...and leaves the unmerged one exactly alone",
      os.path.isdir(pool_unmerged), True)

print("\n  taskctl worktrees sweep: the client-side verb\n")

from vori import taskctl

_captured: list[dict] = []
taskctl.request = lambda payload, **kw: (_captured.append(payload)
                                         or {"ok": True})
taskctl.main(["worktrees"])
check("bare `worktrees` still just lists", _captured[-1], {"verb": "worktrees"})
taskctl.main(["worktrees", "sweep"])
check("`worktrees sweep` carries the sweep action", _captured[-1],
      {"verb": "worktrees", "action": "sweep"})
rc = taskctl.main(["worktrees", "nonsense"])
check("an unknown worktrees argument is rejected, not silently ignored",
      rc, 2)

print("\n  reap_worktrees with vanished worktrees: the race condition fix\n")

# When a worktree directory is deleted between the check and save (race),
# the janitor should re-check if the branch/commit is merged, not skip it.
#
# Both records below carry `repo`, as every record spawned since that field
# existed does. Without it — and with no worktree left to ask — the janitor
# has no history to judge the branch against and holds instead; that case is
# its own test in scripts/test_janitor_reap_safety.py.
gone_store = tasks.TaskStore(root=tempfile.mkdtemp())

# Case 1: worktree gone, but commit IS merged into main
gone_merged = _add_worktree(project, "gone-merged")
_git("checkout", "-q", "-b", "task/gone-merged", cwd=gone_merged)
with open(os.path.join(gone_merged, "gone.py"), "w") as f:
    f.write("gone = True\n")
_git("add", "gone.py", cwd=gone_merged)
_git("commit", "-q", "-m", "work to merge", cwd=gone_merged)
_git("merge", "-q", "task/gone-merged", cwd=project)  # merge it
head = _git("rev-parse", "HEAD", cwd=gone_merged).strip()

gone_store.save(tasks.TaskRecord(label="gone-merged", status=tasks.FINISHED,
                                 worktree_path=gone_merged,
                                 branch="task/gone-merged",
                                 head_commit=head, repo=project))
# Now delete the worktree directory to simulate the race
import shutil
shutil.rmtree(gone_merged)

gresult = janitor.reap_worktrees(gone_store, project=project, branches=BRANCHES)
check("when worktree is gone but commit IS merged, it still reaps",
      gresult["reaped"], ["gone-merged"])
check("...and the record's worktree_path is cleared",
      gone_store.load("gone-merged").worktree_path, "")

# Case 2: worktree gone, and commit is NOT merged
gone_unmerged = _add_worktree(project, "gone-unmerged")
_git("checkout", "-q", "-b", "task/gone-unmerged", cwd=gone_unmerged)
with open(os.path.join(gone_unmerged, "unmerged.py"), "w") as f:
    f.write("unmerged = True\n")
_git("add", "unmerged.py", cwd=gone_unmerged)
_git("commit", "-q", "-m", "unmerged work", cwd=gone_unmerged)
# Do NOT merge it
head = _git("rev-parse", "HEAD", cwd=gone_unmerged).strip()

gone_store.save(tasks.TaskRecord(label="gone-unmerged", status=tasks.FINISHED,
                                 worktree_path=gone_unmerged,
                                 branch="task/gone-unmerged",
                                 head_commit=head, repo=project))
# Delete this one too
shutil.rmtree(gone_unmerged)

gresult2 = janitor.reap_worktrees(gone_store, project=project, branches=BRANCHES)
check("when worktree is gone and commit is NOT merged, it is held",
      gresult2["reaped"], [])  # only gone-merged from before
check("...with a reason naming the branch that is actually at risk",
      any(label == "gone-unmerged"
          and reason == "task/gone-unmerged is unmerged into main or interface"
          for label, reason in gresult2["held"]),
      True)
check("...and the held record keeps its original worktree_path (not cleared)",
      bool(gone_store.load("gone-unmerged").worktree_path), True)

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
