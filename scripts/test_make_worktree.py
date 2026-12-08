#!/usr/bin/env python3
"""workspace-boundaries T6 — `_make_worktree(label, placement)` and `_workspace`.

Guards:
  - a desk lane is cut from the desk at `<VORI_HOME>/worktrees/<label>` on
    its own branch, with its scope folder made, and that scope folder is
    both the permission workspace and the CLI's cwd
  - a desk lane gets a worktree even with WORKER_WORKTREES off; the
    kill-switch only applies to an explicitly named repo
  - a git failure comes back as a reason, never as ("", "") that would run
    the lane somewhere else
  - `_make_worktree(` has exactly one caller (B8: no door cuts its own)

Run:  python scripts/test_make_worktree.py
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile

os.environ["VORI_HOME"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import delivery, placement, tasklog, tasks, workers  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.storage import paths  # noqa: E402

tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")
FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def lane_dirs(rec: tasks.TaskRecord) -> tuple[str, str | None]:
    w = workers.Worker.__new__(workers.Worker)
    w.rec = rec
    return w._workspace(), w._bridge_workdir()


def user_repo() -> str:
    root = tempfile.mkdtemp()
    for args in (("init", "-q", "-b", "main"), ("config", "user.email", "t@t"),
                 ("config", "user.name", "t"),
                 ("commit", "-q", "--allow-empty", "-m", "seed")):
        subprocess.run(["git", "-C", root, *args], check=True)
    return os.path.realpath(root)


def main() -> int:
    pool = workers.WorkerPool(on_event=lambda *a: None,
                              store=tasks.TaskStore(root=tempfile.mkdtemp()))
    root = str(paths.home() / "worktrees")
    check("worktrees live under the vori home", workers.WORKTREE_ROOT == root,
          workers.WORKTREE_ROOT)
    desk = str(paths.desk())

    print("desk lane")
    where = placement.Placement(store="desk", repo=desk, scope="projects/book",
                                source="role")
    wt, branch, why = pool._make_worktree("plan-book", where)
    check("no refusal", why == "", why)
    check("worktree at <home>/worktrees/<label>", wt == os.path.join(root, "plan-book"), wt)
    check("on its own branch", branch == "task/plan-book", branch)
    check("cut from the desk", os.path.realpath(delivery.repo_root_of(wt))
          == os.path.realpath(desk))
    check("scope folder exists", os.path.isdir(os.path.join(wt, "projects", "book")))
    rec = tasks.TaskRecord(label="plan-book", worktree_path=wt, branch=branch,
                           repo=desk, store="desk", scope="projects/book",
                           workdir_rel=where.workdir_rel)
    ws, cwd = lane_dirs(rec)
    check("workspace is the scope folder", ws == os.path.join(wt, "projects", "book"), ws)
    check("the CLI cwd is the same folder", cwd == ws, str(cwd))

    saved = CFG.WORKER_WORKTREES
    CFG.WORKER_WORKTREES = False
    try:
        print("kill-switch")
        wt2, _b, why = pool._make_worktree("plan-two", where)
        check("a desk lane still gets a worktree", bool(wt2) and not why, why)
        repo = user_repo()
        explicit = placement.Placement(store="repo", repo=repo, source="explicit")
        got = pool._make_worktree("dbg", explicit)
        check("explicit repo honours the kill-switch", got == ("", "", ""), str(got))
        rec = tasks.TaskRecord(label="dbg", repo=repo, store="repo")
        ws, cwd = lane_dirs(rec)
        check("...and runs in that repo, not the launch folder",
              ws == repo and cwd == repo, f"{ws} {cwd}")
        linked = placement.Placement(store="repo", repo=repo, source="project")
        wt3, b3, why = pool._make_worktree("built", linked)
        check("a linked repo still gets a worktree", bool(wt3) and b3 == "task/built", why)
        ws, _ = lane_dirs(tasks.TaskRecord(label="built", worktree_path=wt3, repo=repo))
        check("a repo lane's workspace is the worktree root", ws == wt3, ws)
    finally:
        CFG.WORKER_WORKTREES = saved

    print("git failure refuses")
    plain = tempfile.mkdtemp()
    bad = placement.Placement(store="repo", repo=plain, source="project")
    got = pool._make_worktree("nope", bad)
    check("not a repo → a reason, no worktree",
          got[0] == "" and got[1] == "" and "could not cut a worktree" in got[2], str(got))
    check("nothing was created", not os.path.exists(os.path.join(root, "nope")))
    check("the plain folder gained no .git", not os.path.exists(os.path.join(plain, ".git")))
    taken = pool._make_worktree("plan-book", where)
    check("a taken path → a reason", taken[0] == "" and taken[2] != "", str(taken))
    got = pool._make_worktree("empty", placement.Placement(store="repo", source="project"))
    check("no repo at all → a reason", got[0] == "" and got[2] != "", str(got))

    print("one caller")
    src_root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "vori")
    calls = []
    for dirpath, _dirs, files in os.walk(src_root):
        for f in files:
            if f.endswith(".py"):
                p = os.path.join(dirpath, f)
                for n, line in enumerate(open(p, encoding="utf-8"), 1):
                    if re.search(r"_make_worktree\(", line) and "def _make_worktree" not in line:
                        calls.append(f"{os.path.relpath(p, src_root)}:{n}")
    check("_make_worktree( has exactly one caller", len(calls) == 1, str(calls))

    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
