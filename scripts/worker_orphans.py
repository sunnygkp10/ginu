#!/usr/bin/env python3
"""Does the task board match the machine? Report only — this kills nothing.

Compares every live worker process against the registry, both directions:

    untracked  a `claude -p` worker alive with no open record naming its pid
    missing    an open record whose process is gone (reconcile calls these
               ORPHANED next time a session boots)
Why it only reports: some untracked workers are doing real work. Eleven workers
were running that nothing was tracking and two of them were mid-task with
uncommitted files — an automatic sweep would have destroyed both. Killing one
is a deliberate act by a person, with the pid in front of them:

    kill <pid>              # after looking at what is in its worktree

    python scripts/worker_orphans.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import tasks, workers


def main() -> int:
    store = tasks.TaskStore()
    pool = workers.WorkerPool.__new__(workers.WorkerPool)   # no state claim
    pool.store = store
    report = pool.process_report()

    print(f"\n  {report['live']} worker process"
          f"{'' if report['live'] == 1 else 'es'} alive\n")

    for proc in report["tracked"]:
        print(f"  tracked    pid {proc['pid']:<7} up {proc['etime']:>9}  "
              f"{proc['label']}")
    for proc in report["untracked"]:
        print(f"  UNTRACKED  pid {proc['pid']:<7} up {proc['etime']:>9}  "
              f"{proc['worktree'] or '(unknown directory)'}")
    for rec in report["missing"]:
        print(f"  MISSING    pid {rec['pid']:<7} {' ':>12}  {rec['label']} "
              f"is recorded as {rec['status']} but its process is gone")

    n = len(report["untracked"])
    print(f"\n  {n} untracked worker{'' if n == 1 else 's'}"
          + (" — look at each worktree before killing anything; some are "
             "still working" if n else ""))
    print(f"  {len(report['missing'])} open record"
          f"{'' if len(report['missing']) == 1 else 's'} with no process\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
