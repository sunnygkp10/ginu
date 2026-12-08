#!/usr/bin/env python3
"""Absence is not evidence: the reaper's safety layer, against real repos.
The failure this guards: lanes spawned from one repo that did their real work
in hand-made worktrees under
~/.vori/server-worktrees, in the vori-server repo. Their voice worktrees
were gone by the time the janitor looked. It read that absence as proof,
force-deleted the voice branch with `git branch -D`, and wrote
`delivery = MERGED` with the note "the janitor reaped this after proving the
branch merged". Nothing had been proved. The real commits survived only
because the deleted branches happened to be empty.

The rule these tests pin down: a missing worktree says NOTHING about a
branch. Reachability is established from the repository itself — the
repository the record says it ran in — or it is not established at all, and
then the record is HELD. A worktree held forever costs disk; a branch
deleted wrongly costs work.

Sister file to test_janitor_reap.py, which covers the ordinary predicate.
This one covers only the cases where the worktree is absent, the repository
is in doubt, or the proof does not exist.

Run:  python scripts/test_janitor_reap_safety.py
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-reap-safety-test-")

from vori import delivery, janitor, review_queue, tasklog, tasks  # noqa: E402
from vori.config import CFG  # noqa: E402

tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")
review_queue.PATH = os.path.join(tempfile.mkdtemp(), "review_pending.json")
CFG.JANITOR_INTEGRATION_BRANCHES = "main"

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def check_true(name: str, got) -> None:
    check(name, bool(got), True)


def _git(*argv: str, cwd: str) -> str:
    r = subprocess.run(["git", "-C", cwd, *argv], capture_output=True, text=True)
    assert r.returncode == 0, f"git {argv} in {cwd} failed: {r.stderr}"
    return r.stdout


def _make_project() -> str:
    d = tempfile.mkdtemp(prefix="repo-")
    _git("init", "-q", "-b", "main", cwd=d)
    _git("config", "user.email", "test@example.com", cwd=d)
    _git("config", "user.name", "Test", cwd=d)
    with open(os.path.join(d, "README.md"), "w") as f:
        f.write("hello\n")
    _git("add", "README.md", cwd=d)
    _git("commit", "-q", "-m", "init", cwd=d)
    return d


def _branch_with_work(project: str, branch: str, filename: str) -> tuple[str, str]:
    """A real task branch carrying one real commit, built in a worktree that
    is then deleted — exactly the shape the incident left behind. Returns
    (base_commit, branch_tip)."""
    base = _git("rev-parse", "HEAD", cwd=project).strip()
    wt = os.path.join(tempfile.mkdtemp(), branch.replace("/", "-"))
    _git("worktree", "add", "-q", "-b", branch, wt, "main", cwd=project)
    with open(os.path.join(wt, filename), "w") as f:
        f.write("work nobody has read yet\n")
    _git("add", filename, cwd=wt)
    _git("commit", "-q", "-m", f"{branch}: real work", cwd=wt)
    tip = _git("rev-parse", "HEAD", cwd=wt).strip()
    shutil.rmtree(wt)
    _git("worktree", "prune", cwd=project)
    return base, tip


def _branches_in(project: str) -> list[str]:
    out = _git("branch", "--format=%(refname:short)", cwd=project)
    return sorted(ln.strip() for ln in out.splitlines() if ln.strip())


def _tip_of(project: str, branch: str) -> str:
    """Where a branch points, or "" if it is gone. Deliberately tolerant:
    against the unfixed code these refs have already been force-deleted, and
    a hard failure here would stop the run before the rest of the cases got
    to report."""
    r = subprocess.run(["git", "-C", project, "rev-parse", "--verify",
                        "--quiet", f"refs/heads/{branch}"],
                       capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


def _store() -> tasks.TaskStore:
    return tasks.TaskStore(root=tempfile.mkdtemp())


BRANCHES = ("main",)
GONE = "/no/such/worktree/anywhere"


# ── 1. the incident itself ──────────────────────────────────────────────────
#
# avatarsrv's record, faithfully: terminal, worktree_path pointing at a
# directory that no longer exists, base_commit == head_commit (the harvest
# saw nothing, because it was reading the wrong checkout), and a branch that
# really does carry unmerged work.

print("\n  the incident: a vanished worktree is not a proof\n")

proj = _make_project()
base, tip = _branch_with_work(proj, "task/vanished", "real.py")
store = _store()
store.save(tasks.TaskRecord(
    label="vanished", status=tasks.FAILED, worktree_path=GONE,
    branch="task/vanished", base_commit=base, head_commit=base,
    commits=0, dirty_files=0, repo=proj))

result = janitor.reap_worktrees(store, project=proj, branches=BRANCHES)
rec = store.load("vanished")

check("a vanished worktree whose branch is unmerged is NOT reaped",
      result["reaped"], [])
check("...it is held, with a reason",
      [label for label, _ in result["held"]], ["vanished"])
check("...the unmerged branch ref survives — this is the work itself",
      "task/vanished" in _branches_in(proj), True)
check("...the branch still points at the commit it did before",
      _tip_of(proj, "task/vanished"), tip)
check("...the record is NOT marked merged", rec.delivery == delivery.MERGED,
      False)
check("...and it is not marked done either", rec.done_at, 0.0)

# ── 2. the same hole, reached with no recorded commit at all ────────────────
#
# When harvest never resolved a head commit, the old code fell into a bare
# `else: reason = None` — no commit to check, therefore nothing to check,
# therefore safe. That is the same fallacy with the evidence removed.

print("\n  a record with no recorded commit proves nothing either\n")

proj2 = _make_project()
_base2, tip2 = _branch_with_work(proj2, "task/nohead", "alsoreal.py")
store2 = _store()
store2.save(tasks.TaskRecord(
    label="nohead", status=tasks.FINISHED, worktree_path=GONE,
    branch="task/nohead", head_commit="", repo=proj2))

result2 = janitor.reap_worktrees(store2, project=proj2, branches=BRANCHES)
check("no head commit on the record means held, not reaped",
      result2["reaped"], [])
check("...the branch survives", "task/nohead" in _branches_in(proj2), True)
check("...pointing where it did", _tip_of(proj2, "task/nohead"), tip2)
check("...and nothing claims a merge",
      store2.load("nohead").delivery == delivery.MERGED, False)

# ── 3. an empty worktree_path is absence too ────────────────────────────────
#
# `worktree_reap_reason` short-circuited on `not path or not isdir(path)`
# with None — "safe to reap" — before any of the checks under it ran. The
# predicate is read directly here, because that return value is what every
# caller of it acts on.

print("\n  worktree_reap_reason: absence short-circuits nothing\n")

proj3 = _make_project()
_base3, _tip3 = _branch_with_work(proj3, "task/nopath", "third.py")
norec = tasks.TaskRecord(label="nopath", status=tasks.FINISHED,
                         worktree_path="", branch="task/nopath", repo=proj3)
reason3 = janitor.worktree_reap_reason(norec, proj3, BRANCHES)
check_true("an empty worktree_path with an unmerged branch gives a REASON, "
           "not None", reason3)

gonerec = tasks.TaskRecord(label="gonepath", status=tasks.FINISHED,
                           worktree_path=GONE, branch="task/nopath",
                           repo=proj3)
check_true("...and so does a path that no longer exists on disk",
           janitor.worktree_reap_reason(gonerec, proj3, BRANCHES))

# ── 4. the repository the record actually ran in ────────────────────────────
#
# The janitor ran every git command with `cwd=project` — the session's own
# working directory — regardless of which repo the record belonged to. A lane
# whose work lives in a second checkout is then judged against a history that
# knows nothing about it, and the branch `-D` lands in the WRONG repository,
# where a same-named branch from the spawn is sitting.

print("\n  a record is judged in its own repository, not the session's\n")

session_repo = _make_project()      # the janitor's `project`
work_repo = _make_project()         # where the record says it really ran
_sb, session_tip = _branch_with_work(session_repo, "task/crossrepo", "spawn.py")
_wb, work_tip = _branch_with_work(work_repo, "task/crossrepo", "thework.py")

store4 = _store()
store4.save(tasks.TaskRecord(
    label="crossrepo", status=tasks.FINISHED, worktree_path=GONE,
    branch="task/crossrepo", head_commit="", repo=work_repo))

result4 = janitor.reap_worktrees(store4, project=session_repo,
                                 branches=BRANCHES)
check("a cross-repo record is held, not reaped", result4["reaped"], [])
check("...the session repo's same-named branch is NOT deleted",
      "task/crossrepo" in _branches_in(session_repo), True)
check("...still at its own tip",
      _tip_of(session_repo, "task/crossrepo"), session_tip)
check("...and the work repo's branch is untouched",
      _tip_of(work_repo, "task/crossrepo"), work_tip)

# ── 5. a record that predates the `repo` field ──────────────────────────────
#
# 192 of the 255 live records carry no `repo` at all. With no worktree left
# to ask, nothing on such a record says which history to judge it against, so
# the answer is UNKNOWN and the record holds. It costs a leftover ref.

print("\n  no repository on the record, and no worktree left to ask\n")

proj5 = _make_project()
_base5, tip5 = _branch_with_work(proj5, "task/norepo", "fifth.py")
store5 = _store()
store5.save(tasks.TaskRecord(
    label="norepo", status=tasks.FINISHED, worktree_path=GONE,
    branch="task/norepo", head_commit=tip5, repo=""))

result5 = janitor.reap_worktrees(store5, project=proj5, branches=BRANCHES)
check("a record with no repo is held rather than judged against a guess",
      result5["reaped"], [])
check("...the branch survives", "task/norepo" in _branches_in(proj5), True)
check_true("...and the reason says the repository is the thing in doubt",
           any("repos" in reason or "repo" in reason
               for _, reason in result5["held"]))

# ── 6. the worktree is present and the branch is unmerged ───────────────────
#
# The ordinary case, kept here as a regression guard: the fix must not make
# the present-worktree path any weaker than it already was.

print("\n  a worktree that IS there, on an unmerged branch, still holds\n")

proj6 = _make_project()
wt6 = os.path.join(tempfile.mkdtemp(), "present")
_git("worktree", "add", "-q", "-b", "task/present", wt6, "main", cwd=proj6)
with open(os.path.join(wt6, "present.py"), "w") as f:
    f.write("committed but not merged\n")
_git("add", "present.py", cwd=wt6)
_git("commit", "-q", "-m", "present work", cwd=wt6)
store6 = _store()
store6.save(tasks.TaskRecord(
    label="present", status=tasks.FINISHED, worktree_path=wt6,
    branch="task/present", head_commit=_git("rev-parse", "HEAD",
                                            cwd=wt6).strip(), repo=proj6))
result6 = janitor.reap_worktrees(store6, project=proj6, branches=BRANCHES)
check("an unmerged branch holds its worktree", result6["reaped"], [])
check("...the worktree directory is untouched", os.path.isdir(wt6), True)
check("...and the branch survives", "task/present" in _branches_in(proj6),
      True)

# ── 7. the legitimate reap must still happen ────────────────────────────────
#
# Erring towards holding is not the same as never letting go. A worktree that
# is gone AND a branch that genuinely landed is still cleanup, and breaking
# that would just trade one failure for another.

print("\n  the legitimate case still reaps: gone, and genuinely merged\n")

proj7 = _make_project()
base7, tip7 = _branch_with_work(proj7, "task/landed", "landed.py")
_git("merge", "-q", "task/landed", cwd=proj7)
store7 = _store()
store7.save(tasks.TaskRecord(
    label="landed", status=tasks.FINISHED, worktree_path=GONE,
    branch="task/landed", base_commit=base7, head_commit=tip7,
    harvest_note="landed the thing", repo=proj7))

result7 = janitor.reap_worktrees(store7, project=proj7, branches=BRANCHES)
rec7 = store7.load("landed")
check("a gone worktree whose branch really merged is reaped",
      result7["reaped"], ["landed"])
check("...its branch ref is taken too",
      "task/landed" in _branches_in(proj7), False)
check("...the record's worktree_path is cleared", rec7.worktree_path, "")
check("...and it is marked merged", rec7.delivery, delivery.MERGED)
check_true("...with a note naming the branch it proved",
           "task/landed" in rec7.delivery_note)
check_true("...and the repository it proved it in",
           proj7 in rec7.delivery_note)
check_true("...and done_at is set", rec7.done_at > 0)

# ── 8. an empty branch is EMPTY, not MERGED ─────────────────────────────────
#
# Both incident records had base_commit == head_commit and commits == 0 —
# `delivery.EMPTY`, "the branch never moved off its base". The janitor wrote
# MERGED over the top of that, which is a claim about work that was never
# done. Nothing is lost by reaping it, but the record must say what is true.

print("\n  a branch that never moved reads EMPTY, not MERGED\n")

proj8 = _make_project()
base8 = _git("rev-parse", "HEAD", cwd=proj8).strip()
_git("branch", "task/empty", "main", cwd=proj8)
store8 = _store()
store8.save(tasks.TaskRecord(
    label="empty", status=tasks.FINISHED, worktree_path=GONE,
    branch="task/empty", base_commit=base8, head_commit=base8,
    commits=0, repo=proj8))

result8 = janitor.reap_worktrees(store8, project=proj8, branches=BRANCHES)
rec8 = store8.load("empty")
check("a branch still sitting on its base is reaped", result8["reaped"],
      ["empty"])
check("...and recorded as EMPTY, not as a merge that never happened",
      rec8.delivery, delivery.EMPTY)

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
