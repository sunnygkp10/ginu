"""Lane reuse: a follow-up to a finished lane resumes it instead of spawning.
Design:. No process idles
between turns. When `send` names a lane that ended inside its resumable window
(`CFG.LANE_REUSE_WINDOW_S`, counted from `terminal_at`), the pool relaunches the
SAME engine session in the SAME worktree on the SAME branch with the message as
the new turn (`WorkerPool.reopen`). This module holds the two decisions that
needs and nothing else:

- `refusal(rec)` — may this record be reopened right now, and if not, why not,
  in words a person reads. `until(rec)` is the cheap half (no git), shared by
  the reaper and the board.
- `sync_with_base(rec)` — if the lane's work reached the base meanwhile, move
  the branch onto the current base first: fast-forward when the branch is an
  ancestor of it, rebase when some of its commits were cherry-picked. A
  conflict aborts the rebase and refuses. Nothing here ever forces, resets,
  stashes or deletes.
"""
from __future__ import annotations

import os
import time

from . import branches, tasks
from .config import CFG

#: Engines whose bridge can return to a stored conversation. Claude CLI
#: (`--resume <id>`) and DeepSeek, which IS the Claude CLI on another
#: endpoint; Codex (`thread/resume`, lane threads are not ephemeral). Gemini's
#: `--conversation` flag exists but the bridge has never been probed live
#: holding a conversation, and a
#: silently blank conversation working in a finished worktree is worse than a
#: fresh spawn — so it is left out until that probe is done.
RESUMABLE_ENGINES = {"claude", "deepseek", "codex"}

#: Statuses a follow-up may reopen. FAILED only with commits (`_eligible`).
#: CANCELLED is a person's stop; ORPHANED has its own `resume` verb.
_REOPENABLE = {tasks.FINISHED, tasks.FAILED}


def _engine(rec: tasks.TaskRecord) -> str:
    # empty only on records from before per-task engines: those ran on Claude
    return rec.platform or "claude"


def _eligible(rec: tasks.TaskRecord) -> str:
    """Why the RECORD rules reuse out, ignoring the clock and the disk; ""
    when it does not."""
    if rec.kind:                       # a VS Code tab has its own resume path
        return f"{rec.label} is a {rec.kind} tab, not a lane"
    if rec.status not in _REOPENABLE:
        return f"{rec.label} is {rec.status}"
    if rec.status == tasks.FAILED and rec.commits <= 0:
        return f"{rec.label} failed without committing anything"
    if not rec.session_id:
        return f"{rec.label} never recorded an engine session to return to"
    if _engine(rec) not in RESUMABLE_ENGINES:
        return (f"{rec.label} ran on {_engine(rec)}, which Ginu cannot resume "
                f"yet — spawn a fresh task instead")
    if not rec.worktree_path:
        return f"{rec.label}'s worktree was reaped — spawn a fresh task"
    return ""


def window_s() -> float:
    return max(0.0, float(CFG.LANE_REUSE_WINDOW_S or 0))


def until(rec: tasks.TaskRecord) -> float:
    """Epoch the resumable window closes, or 0 when the record could never be
    reopened (wrong status, no session, an engine that cannot resume, no
    finish time). Says nothing about the clock having passed it."""
    if not window_s() or not rec.terminal_at or _eligible(rec):
        return 0.0
    return rec.terminal_at + window_s()


def open_until(rec: tasks.TaskRecord, now: float | None = None) -> float:
    """`until`, but 0 once it has passed or the worktree is gone from disk —
    what the board shows as "resumable until HH:MM"."""
    now = time.time() if now is None else now
    t = until(rec)
    if t <= now or not os.path.isdir(rec.worktree_path):
        return 0.0
    return t


def hhmm(ts: float) -> str:
    return time.strftime("%H:%M", time.localtime(ts))


def _git(cwd: str, *args: str, timeout: float = 60.0) -> tuple[int, str]:
    # One git runner for worktree work: `branches._git` already owns the
    # never-raises contract and the Windows console-window flags.
    return branches._git(cwd, *args, timeout=timeout)


def refusal(rec: tasks.TaskRecord | None, now: float | None = None) -> str:
    """Why `rec` cannot be reopened now; "" when it can. Every refusal names
    its reason, because "no live worker" is what this exists to replace."""
    if rec is None:
        return "no live worker by that label"
    why = _eligible(rec)
    if why:
        return why
    if not window_s():
        return "lane reuse is off (LANE_REUSE_WINDOW_S is 0)"
    if not rec.terminal_at:
        return f"{rec.label} has no recorded finish time to count a window from"
    now = time.time() if now is None else now
    closes = rec.terminal_at + window_s()
    if now > closes:
        return (f"{rec.label}'s resumable window closed at {hhmm(closes)} — "
                f"spawn a fresh task")
    wt = rec.worktree_path
    if not os.path.isdir(wt):
        return f"{rec.label}'s worktree was reaped ({wt}) — spawn a fresh task"
    if not rec.branch:
        return f"{rec.label} has no branch recorded to work on"
    code, _ = _git(wt, "rev-parse", "--verify", "--quiet",
                   f"refs/heads/{rec.branch}")
    if code != 0:
        return f"{rec.label}'s branch {rec.branch} is gone — spawn a fresh task"
    code, on = _git(wt, "symbolic-ref", "--quiet", "--short", "HEAD")
    if code != 0 or on != rec.branch:
        return (f"{rec.label}'s worktree is not on {rec.branch} "
                f"(it is on {on or 'a detached HEAD'}) — left alone")
    return ""


def sync_with_base(rec: tasks.TaskRecord) -> tuple[bool, str]:
    """Bring the branch up to the current base IF its work reached it.

    Returns (ok, note). `note` is a sentence for the lane's new turn ("" when
    nothing moved); on `ok=False` it is the refusal. Moves `rec.base_commit`
    to the base tip after a sync, so `commits` counts only the new work.
    The caller saves the record.
    """
    wt, base = rec.worktree_path, rec.base_branch
    if not base:
        return True, ""
    code, tip = _git(wt, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}")
    if code != 0:
        return True, ""                # no base to compare with: work as is
    code, head = _git(wt, "rev-parse", "HEAD")
    if code != 0:
        return False, f"could not read {rec.branch}'s head: {head}"
    if head == tip or _git(wt, "merge-base", "--is-ancestor", tip, head)[0] == 0:
        return True, ""                # base has nothing the branch lacks
    dirty = _git(wt, "status", "--porcelain")
    if dirty[0] != 0 or dirty[1]:
        return False, (f"{rec.branch}'s work reached {base}, but the worktree "
                       f"has uncommitted changes, so it was not moved onto "
                       f"{base} — commit or clear them first")
    if _git(wt, "merge-base", "--is-ancestor", head, tip)[0] == 0:
        code, out = _git(wt, "merge", "--ff-only", "--quiet", tip)
        if code != 0:
            return False, f"could not fast-forward {rec.branch} to {base}: {out}"
        rec.base_commit = tip
        return True, (f"Your branch was merged into {base} meanwhile; it has been "
                      f"fast-forwarded to {base}'s tip ({tip[:9]}).")
    code, cherry = _git(wt, "cherry", tip, head)
    if code != 0 or not any(l.startswith("-") for l in cherry.splitlines()):
        # the base moved on without this branch's work: not ours to rebase
        return True, ""
    code, out = _git(wt, "rebase", "--quiet", tip, timeout=120)
    if code != 0:
        _, conflicted = _git(wt, "diff", "--name-only", "--diff-filter=U")
        _git(wt, "rebase", "--abort")
        files = ", ".join(conflicted.split()) or "files git did not name"
        return False, (f"{rec.branch}'s work was cherry-picked into {base}, and "
                       f"rebasing onto {base} conflicts in {files} — the rebase "
                       f"was aborted and the lane left exactly as it was; "
                       f"resolve by hand or spawn a fresh task")
    rec.base_commit = tip
    return True, (f"Some of your commits were cherry-picked into {base} "
                  f"meanwhile; your branch has been rebased onto {base}'s tip "
                  f"({tip[:9]}) and the picked commits dropped.")


def first_turn(text: str, note: str) -> str:
    """The new turn the lane receives: the message, said to be a follow-up."""
    head = ("Follow-up on the task you finished — same worktree, same branch. "
            "Do what this asks, commit, and end with the handover and NEWS: "
            "line as before.")
    if note:
        head += " " + note
    return f"{head}\n\n{text}"
