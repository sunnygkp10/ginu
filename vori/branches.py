"""Branches: a task's work lands on a named branch, committed, always.

The failure this exists to stop: a task ran to
completion, reported "finished" with a tidy summary, and left its files
uncommitted in a worktree sitting on a DETACHED HEAD.
There was no branch to merge and nothing but somebody's curiosity recovered
it. Several other records in the registry had died the same way.

Two halves, and they are deliberately independent:
- **At spawn**, the worktree is cut with `-b task/<label>` off the
  integration branch instead of `--detach`, so from the first second there is
  somewhere for the work to land and a name that says where it came from.
- **At every terminal transition** — finished, failed, cancelled, and
  orphaned — the harness looks at the tree and commits whatever it finds.
  `orphaned` is the one that matters most and the one added last (the
  lifecycle state landed alongside this module): every other
  ending has a session standing over it that will at least be told where the
  work went, and an orphan has nobody. Its session is gone, its record was
  the only trace, and its worktree is exactly the one nobody would ever open
  again. That is the shape precisely, so
  `WorkerPool._reconcile` harvests on the way past.

The worker is *also* told to commit itself (`workers.WORKER_PROMPT`), because
a commit message written by whoever did the work is worth more than one
written by a for-loop. That instruction is the good path; this module is the
floor under it. Today is what an instruction with no floor looks like.

NOTHING HERE IS DESTRUCTIVE. No reset, no clean, no checkout that discards,
no branch deletion, and deliberately no `git stash` — the stash stack is
shared across every worktree on the machine and other sessions pop it
concurrently. The one checkout used is `checkout -b` on a detached HEAD,
which carries the working tree across untouched. The worst outcome any path
in this file can produce is an extra commit nobody asked for. That is the
trade, and it is the right way round.
"""

from __future__ import annotations

import os
import subprocess

from . import tasks
from .storage import git as storage_git
from . import winproc

# `task/` rather than a bare slug: a task branch is visibly a task branch in
# `git branch`, and it cannot collide with a hand-cut branch of the same name.
BRANCH_PREFIX = "task/"

# How many `-2`, `-3` suffixes to try before giving up on a name. A label is
# already unique in the registry; this only bites when an OLD task's branch
# survived its record.
_NAME_TRIES = 20


def _git(root: str, *args: str, timeout: float = 30.0) -> tuple[int, str]:
    """One git call. Never raises — a missing binary, a timeout and a real
    git error all come back as (nonzero, why), because every caller here has
    the same answer to all three: record it and carry on."""
    try:
        r = subprocess.run(["git", "-C", root, *args],
                           capture_output=True, text=True, timeout=timeout,
                           creationflags=winproc.creationflags())
    except Exception as e:
        return -1, str(e)
    if r.returncode == 0:
        return 0, r.stdout.strip()
    return r.returncode, (r.stderr.strip() or r.stdout.strip())


def branch_for(label: str) -> str:
    """The branch a label gets. The same slug the record file uses, so the
    branch name and the registry entry can never drift apart."""
    return BRANCH_PREFIX + tasks._slug(label)


def _name_clash(err: str) -> bool:
    # "a branch named 'task/x' already exists" / "'task/x' is already checked
    # out at ...". Anything else means retrying names is pointless.
    return "already" in err


# -- reading -----------------------------------------------------------------


def branch_of(root: str) -> str:
    """The branch a worktree is on, or "" if it is detached (or not a repo)."""
    code, out = _git(root, "symbolic-ref", "--short", "HEAD", timeout=10)
    return out if code == 0 else ""


def head(root: str) -> str:
    code, out = _git(root, "rev-parse", "--short", "HEAD", timeout=10)
    return out if code == 0 else ""


def dirt(root: str) -> int:
    """How many paths are uncommitted. 0 when unknowable — which is also the
    honest answer for "not a git repo at all"."""
    if not root or not os.path.isdir(root):
        return 0
    code, out = _git(root, "status", "--porcelain", timeout=30)
    if code != 0:
        return 0
    return len([ln for ln in out.splitlines() if ln.strip()])


def status_lines(root: str, limit: int = 40) -> list[str]:
    """What is loose, by name, as `git status --porcelain` lines. [] when
    unknowable. Trimmed, because this goes in a commit message a person is
    meant to read at a glance — a hundred-line body is a diff by another
    name, and the diff is right there anyway."""
    if not root or not os.path.isdir(root):
        return []
    code, out = _git(root, "status", "--porcelain", timeout=30)
    if code != 0:
        return []
    lines = [ln.rstrip() for ln in out.splitlines() if ln.strip()]
    if len(lines) > limit:
        lines = lines[:limit] + [f"... and {len(lines) - limit} more"]
    return lines


def commits_since(root: str, base: str) -> int:
    """Commits this worktree has that its base didn't. 0 when unknowable."""
    if not base:
        return 0
    code, out = _git(root, "rev-list", "--count", f"{base}..HEAD", timeout=30)
    try:
        return int(out) if code == 0 else 0
    except ValueError:
        return 0


# -- writing (additive only) --------------------------------------------------


def add_worktree(project: str, path: str, label: str) -> tuple[str, str]:
    """Cut a worktree ON ITS OWN BRANCH off the project's current HEAD.

    Returns (worktree_path, branch); either may be "". A branch that cannot
    be created falls back to the old `--detach` behaviour rather than
    refusing to spawn — a task on a detached HEAD is the bug this file
    exists for, but a task that never starts is worse, and `harvest` gives
    the detached case a branch later anyway.
    """
    path, branch, _why = cut_worktree(project, path, label)
    return path, branch


def cut_worktree(project: str, path: str, label: str) -> tuple[str, str, str]:
    """`add_worktree`, keeping git's own reason when nothing could be cut:
    (worktree_path, branch, why) — `why` is "" exactly when a worktree
    exists."""
    wanted = branch_for(label)
    err = ""
    for n in range(1, _NAME_TRIES + 1):
        branch = wanted if n == 1 else f"{wanted}-{n}"
        code, err = _git(project, "worktree", "add", "-b", branch, path, "HEAD")
        if code == 0:
            return path, branch, ""
        if not _name_clash(err):
            break       # the path is taken, or this isn't a repo: names won't help
    code, detach_err = _git(project, "worktree", "add", "--detach", path)
    if code == 0:
        return path, "", ""
    return "", "", (err or detach_err or "git worktree add failed")


def ensure_branch(root: str, label: str) -> str:
    """Give a detached worktree a branch without touching the working tree.

    `checkout -b` is the one checkout that never discards: index and working
    tree are carried onto the new branch exactly as they are. Returns the
    branch it is on afterwards, or "" if none could be made.
    """
    current = branch_of(root)
    if current:
        return current
    wanted = branch_for(label)
    for n in range(1, _NAME_TRIES + 1):
        branch = wanted if n == 1 else f"{wanted}-{n}"
        code, err = _git(root, "checkout", "-b", branch)
        if code == 0:
            return branch
        if not _name_clash(err):
            return ""
    return ""


def commit_all(root: str, message: str) -> tuple[bool, str]:
    """Everything in the tree, on one commit. Returns (ok, sha-or-why).

    Two attempts, because a pre-commit hook that rejects is worse than a
    slightly rude commit. Attempt two skips hooks. There is no attempt
    three: if git will not take the content, the caller says so out loud and
    the files stay where they are.

    The author is whoever git resolves for this repo (repo config, then
    global). The vori identity is supplied, per command and never written to
    config, only when git has none at all — see `storage.git.identity_args`.

    No `Co-Authored-By` trailer and no generated-with line, ever: the repo
    convention, and the message is composed by the caller in full.
    """
    _git(root, "add", "-A", timeout=120)
    ident = storage_git.identity_args(root)
    code, out = _git(root, *ident, "commit", "-m", message, timeout=120)
    if code != 0:
        code, out = _git(root, *ident, "commit", "--no-verify", "-m", message,
                         timeout=120)
    if code != 0:
        return False, " ".join(out.split())[:200]
    return True, head(root)


RESCUE_TRAILER = "harness-rescue"


def rescue_message(label: str, reason: str, files: list[str]) -> str:
    """What the harness's own commit says about itself.

    The subject keeps the caller's vocabulary — "uncommitted work at finish"
    against "work in flight when the task died / errored / stopped answering
    / was cancelled" — because those already tell the endings apart. The finish
    one is TRUE: nothing reaches
    the finish path any more without the worker's own `NEWS:` line, so "at
    finish" now means the task declared itself done and left files loose,
    rather than "the harness cut it off mid-sentence".

    The body is what was missing. A rescue used to
    have to be opened and diffed to find out what was in it and
    whether anyone had stood behind it, because a bare subject line says
    neither. So: who wrote it, what that does and does not mean, what is in
    it by name, and a `harness-rescue:` line that makes the whole set
    greppable — `git log --grep=harness-rescue` across every task branch.
    """
    body = [f"{label}: {reason}", "",
            "The harness wrote this commit, not the task. These files were "
            "loose in the",
            "worktree when the task ended and would have gone with it. "
            "Nobody reviewed",
            "them, nothing verified them, and the task never described them."]
    if files:
        body += [""] + [f"  {ln}" for ln in files]
    body += ["", f"{RESCUE_TRAILER}: {label}"]
    return "\n".join(body)


def harvest(root: str, label: str, reason: str,
            base_commit: str = "") -> dict:
    """Leave a task's worktree with nothing loose in it, and say what happened.

    Called at every terminal transition. Returns facts, never prose the
    session has to parse:

        {"branch": str, "dirty": int, "commit": str, "commits": int,
         "note": str}

    `dirty` is what could NOT be committed — normally 0, and a number there
    is the one case a human has to go and look. `note` is empty when there
    was nothing to do, which is the case worth keeping quiet.
    """
    facts = {"branch": "", "dirty": 0, "commit": "", "commits": 0, "note": ""}
    if not root or not os.path.isdir(root):
        return facts
    code, _ = _git(root, "rev-parse", "--is-inside-work-tree", timeout=10)
    if code != 0:
        return facts        # not a repo — a worker running in a plain dir

    n = dirt(root)
    # A branch first, unconditionally, even for a tree with nothing in it: a
    # task is never allowed to sit on a detached HEAD, because "there is
    # nothing to protect yet" is a statement about this instant and a commit
    # made a second later is reachable by hash alone. An empty branch at the
    # base commit is the cheapest thing in git.
    facts["branch"] = ensure_branch(root, label)

    if n:
        # The file list is read BEFORE the commit, for the obvious reason.
        ok, out = commit_all(root, rescue_message(label, reason,
                                                  status_lines(root)))
        where = facts["branch"] or "a detached HEAD"
        if ok:
            facts["commit"] = out
            facts["note"] = (f"the harness committed {_files(n)} the task left "
                             f"uncommitted, on {where} ({out})")
        else:
            facts["dirty"] = n
            facts["note"] = (f"{_files(n)} could NOT be committed and are "
                             f"still only in {root} — {out}")

    facts["commit"] = facts["commit"] or head(root)
    facts["commits"] = commits_since(root, base_commit)
    return facts


def _files(n: int) -> str:
    return f"{n} file" + ("" if n == 1 else "s")
