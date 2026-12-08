"""The janitor: a housekeeping thread with no voice and one narrow attention
right — raising stranded unmerged work, once per goal, after 24 hours
(`raise_stranded_work`). Nothing else it
does reaches the user; it closes and archives.
A dedicated thread so bookkeeping never degrades the main thread's
conversation quality. It reads what workers
wrote, reconstructs from transcript tails when a worker died without
reporting, keeps the continuity note current and speakable, and clears
long-finished registry entries.
Idempotent — it usually finds nothing to do.

Runs once at startup (the important pass: it cleans up after last session's
crash), then on an in-process timer. NOT cron, deliberately: cron complicates
packaging and uninstall, and nothing is lost if cycles are missed —
transcripts are the durable truth, notes are a derived convenience.
Best-effort tidying over a durable log.

The interval is adaptive, same shape as the coupling probe: tight while
workers are active, backed off when the registry is quiet.

The janitor composes no greeting. The boot brief (session continuity §A.2,
step 10b) carries the work state into the model's first turn; the spoken
opener and the landing note are fact-free lines drawn from the pools in the
"greeting" section below.
"""

from __future__ import annotations

import datetime
import json
import os
import random
import string
import subprocess
import threading
import time
from dataclasses import fields
from typing import Callable, Iterable

from . import branches as _branches
from . import crash
from . import delivery
from . import oneshot
from . import review_queue
from . import session_time
from . import tasklog
from . import tasks
from . import threadguard
from . import winproc
from .config import CFG
from .storage import paths

# The speakable continuity note the janitor maintains. Derived from the mechanical skeleton vori appends in real time
# (~/.vori/state/runtime/session.md); this file is the "upgraded to something
# speakable" half of the split described in §10.
CONTINUITY = str(paths.state() / "runtime/continuity.md")


def migrate_runtime_files() -> None:
    """One-time boot move of the runtime files out of `notes/` (design §7.1).

    `notes/` is for deliverables; these are machine state. Each file
    moves only if its destination is absent (the old one is then left), and
    the stray `session.md.*.tmp` from interrupted atomic writes are deleted.
    Never raises: a failed move just leaves the old file where it was.
    """
    old = paths.home() / "notes"
    new = paths.state() / "runtime"
    try:
        os.makedirs(new, exist_ok=True)
    except OSError:
        return
    for name in ("continuity.md", "session.md"):
        src, dst = old / name, new / name
        try:
            if src.is_file() and not dst.exists():
                os.replace(src, dst)
        except OSError:
            pass
    try:
        for stray in old.glob("session.md.*.tmp"):
            try:
                os.remove(stray)
            except OSError:
                pass
    except OSError:
        pass


migrate_runtime_files()

_CONTINUITY_PROMPT = """\
Below is the running work log of a voice-assistant session, newest last,
plus any tasks still open. Write two or three short PLAIN SPOKEN sentences
capturing where things stand: what was being worked on, the headline
decisions, and what is unfinished. Written to be read aloud as a reminder —
no markdown, no lists, no file paths spelled out, under 60 words. If the
log shows nothing of substance, reply with exactly: NOTHING.

Open tasks: {open_tasks}

Log:
{log}\
"""


def _oneshot(prompt: str, timeout: float = 20.0) -> str | None:
    """One cheap model call, bare directory, no tools. None on any failure.

    A thin wrapper over `oneshot.run`, keeping the whitespace-flattening
    that call deliberately dropped: the janitor parses a single line off a
    ` ||| ` marker, so its own callers still need one flat line, not the
    line-break-preserving text a classifier's `merged_body` needs instead.
    """
    line = " ".join(oneshot.run(prompt, timeout=timeout).split())
    return line or None


# -- the jobs -----------------------------------------------------------------

def reconstruct_the_dead(store: tasks.TaskStore,
                         live: Iterable[str] = ()) -> int:
    """A worker that died without reporting still gets its story told.

    `crash.death_summary` owns the precedence — the record's own question,
    then its result, and only then the transcript tail (facts, not a model —
    decision 0015). This used to check neither of the first two: its guard
    was `rec.summary or not rec.transcript_path`, so a record that already
    explained itself in `result` ("You've hit your session limit") got a
    reconstruction written over the top of it saying it had died without a
    handover. `live` names the labels the current session is actually
    running, so a healthy worker is never written off mid-task.
    """
    live = set(live)
    fixed = 0
    for rec in store.all():
        if rec.label in live or rec.summary:
            continue
        if rec.status not in tasks.DEAD_STATES:
            # Only a record whose story is OVER gets one written. This used
            # to run over open records too, and a summary is sticky: `query`
            # prefers it to `result` forever after, so a line written onto a
            # still-blocked worker would outlive the answer and mask whatever
            # it eventually reported. An open record that is really dead
            # becomes ORPHANED in `WorkerPool.reconcile` first, and lands
            # here on the next cycle with a state that is actually true.
            continue
        summary = crash.death_summary(rec)
        if summary:
            rec.summary = summary
            store.save(rec)
            tasks.note(f"janitor: '{rec.label}' — {summary}")
            fixed += 1
    return fixed


# -- worktrees: taking the disk back, only when it is truly safe --------------
#
# Finished tasks nobody reclaims leave registered worktrees behind by the
# dozen, gigabytes in ~/.vori/worktrees, half of it
# per-worker virtualenvs that never needed to exist (see `workers._worker_env`
# for the other half of that fix). Nothing reclaimed them because nothing was
# allowed to: removing a worktree is the one janitor action that can destroy
# work, and it has destroyed work before — the "roles" task, reset mid-run,
# took unrelated uncommitted files with it and they were not recoverable.
#
# So the predicate below is built to REFUSE. Every check has to actively clear
# a worktree; anything unreadable holds it. An untracked file with nothing
# staged holds it exactly as hard as a modified tracked one. And the sweep is
# off by default (CFG.JANITOR_REAP_WORKTREES) — `taskctl worktrees` shows what
# it would take, and what it is holding and why, before anyone points it at a
# real disk.

def _git(args: list[str], cwd: str, timeout: float = 15.0) -> str | None:
    """One git command; its stdout on a clean exit, None on any failure —
    a missing repo, a timeout, a nonzero exit. Callers here always treat
    None as "not proven", never as "proven false": for the reap decision,
    an unreadable git command must hold a worktree, not clear it."""
    try:
        r = subprocess.run(["git", "-C", cwd, *args],
                           capture_output=True, text=True, timeout=timeout,
                           creationflags=winproc.creationflags())
        if r.returncode != 0:
            return None
        return r.stdout
    except Exception:
        return None


def task_repo(rec: tasks.TaskRecord) -> str:
    """The repository whose history this record must be judged against — or
    "" when nothing on the record can say, which means UNKNOWN, which holds.

    A live worktree first: it is the ground truth about which repo a task
    belongs to, and `delivery.repo_root_of` folds `<x>/.git` away to the
    checkout that owns it. Then the repository harvest recorded
    (`workers._note_repo`), which is the only thing left saying where a
    task's branch lives once its worktree is gone.
    Deliberately NO fallback to the session's own working directory. That
    fallback is what the failure ran on: every git command here
    used `cwd=project`, so a lane whose work lived in a second checkout was
    judged — and had a branch force-deleted — in a repository that knew
    nothing about it, against a same-named branch the spawn had left there.
    A record that predates the `repo` field (192 of the 255 live records on
    the day this was written) simply cannot answer the question, and the
    honest thing to do with an unanswerable question is not to act on it.
    """
    wt = (rec.worktree_path or "").strip()
    if wt and os.path.isdir(wt):
        root = delivery.repo_root_of(wt)
        if root and os.path.isdir(root):
            return root
    repo = (rec.repo or "").strip()
    if repo and os.path.isdir(repo):
        return repo
    return ""


# What `branch_disposition` can conclude. Three answers, not two: "not
# proven" and "proven not merged" both hold the record, but only one of them
# is a statement about the branch, and a reason a person reads has to say
# which it was.
PROVEN_MERGED = "merged"
PROVEN_UNMERGED = "unmerged"
UNPROVEN = "unproven"

# How the worktree's own HEAD is named in `branch_disposition`'s proof list.
# Empty on purpose: it is the only item the older code could report
# on, and its reason string is kept verbatim so the message a person has
# been reading for a month does not change meaning under them.
_HEAD_ITEM = ""


def _branch_tip(repo: str, branch: str) -> str | None:
    """Where `branch` points in `repo`; "" when the repo is readable and has
    no such branch; None when the repo could not be read at all.

    `rev-parse --verify --quiet` exits nonzero for BOTH "no such branch" and
    "that directory is not a repository", and those must not collapse: the
    first means there is no branch to lose, the second means we know nothing
    and must hold. So a failure is re-asked as `rev-parse --git-dir` before
    it is believed.
    """
    if not branch:
        return ""
    out = _git(["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"],
               cwd=repo)
    if out is not None:
        return out.strip()
    if _git(["rev-parse", "--git-dir"], cwd=repo) is None:
        return None
    return ""


def branch_disposition(rec: tasks.TaskRecord, repo: str,
                       branches: Iterable[str]) -> tuple[str, str]:
    """Has this record's work reached an integration branch? `(state, why)`.

    Asked of `repo` and of nothing else. In particular it is NOT asked of
    whether a worktree still exists on disk: a missing directory is not
    evidence about a branch, and reading it as evidence is precisely the bug
    this function was extracted to kill.

    Every commit the record can be tied to has to clear, not just one:

      * the live worktree's own HEAD, when there is a live worktree — a
        detached or re-pointed worktree can sit somewhere `rec.branch` does
        not describe;
      * the tip of `rec.branch` as `repo` has it right now, which is the ref
        a reap would delete and therefore the thing actually at risk. The
        commit recorded at harvest is a snapshot and can be stale — the
        branch may have moved since, and it is the branch that gets deleted;
      * the commit recorded at harvest, which catches a branch that has been
        reset backwards over work.

    An item that `repo` does not even know is UNPROVEN, never "not merged" —
    the same invariant `delivery.verdict` is built on. Point this at the
    wrong repository and it goes quiet; it does not start making claims.

    Stricter than `delivery.verdict` in one deliberate way: only ancestry
    counts, never `git cherry`'s patch-equivalence. Patch-equivalence is
    good enough to tell a person their work landed; it is not good enough to
    delete a ref on, and holding costs a stale branch name.
    """
    branches = list(branches)
    if not branches:
        return UNPROVEN, "no integration branch is configured to check against"
    joined = " or ".join(branches)
    if not repo:
        return UNPROVEN, ("the repository this task ran in is not recorded, "
                          "and no worktree is left to ask")

    to_prove: list[tuple[str, str]] = []
    wt = (rec.worktree_path or "").strip()
    if wt and os.path.isdir(wt):
        head = _git(["rev-parse", "HEAD"], cwd=wt)
        if not head or not head.strip():
            return UNPROVEN, "could not resolve HEAD"
        to_prove.append((_HEAD_ITEM, head.strip()))
    branch = (rec.branch or "").strip()
    if branch:
        tip = _branch_tip(repo, branch)
        if tip is None:
            return UNPROVEN, f"could not read the repository at {repo}"
        if tip:
            to_prove.append((branch, tip))
    recorded = (rec.head_commit or "").strip()
    if recorded:
        if _git(["cat-file", "-e", f"{recorded}^{{commit}}"], cwd=repo) is None:
            return UNPROVEN, (f"{repo} does not know commit {recorded[:12]} — "
                              f"not the repository this task ran in")
        to_prove.append(("the commit recorded at harvest", recorded))
    if not to_prove:
        return UNPROVEN, ("nothing on the record names a branch or a commit "
                          "to check")

    for what, commit in to_prove:
        for b in branches:
            # `--is-ancestor` reports true/false purely by exit code; `_git`
            # folds "false" and "the branch doesn't even exist" into the same
            # None, which is exactly right here — either way this integration
            # branch does not clear the commit, so the loop tries the next.
            if _git(["merge-base", "--is-ancestor", commit, b],
                    cwd=repo) is not None:
                break
        else:
            return PROVEN_UNMERGED, (f"unmerged into {joined}" if what == _HEAD_ITEM
                                     else f"{what} is unmerged into {joined}")
    return PROVEN_MERGED, (f"{branch or 'its HEAD'} is reachable from "
                           f"{joined} in {repo}")


def _reap_verdict(rec: tasks.TaskRecord, branches: Iterable[str],
                  ) -> tuple[str | None, str]:
    """`(reason to hold, the proof when there is none)` — the whole decision
    in one place, for a worktree that is present and for one that is gone
    alike. There used to be two of these, `worktree_reap_reason` and an
    inline twin inside `reap_worktrees` for the vanished case, and only one
    of them was ever hardened.
    """
    if rec.status == tasks.ORPHANED:
        return "orphaned — nobody watched it end, so nobody has read it", ""
    if rec.status not in {tasks.FINISHED, tasks.FAILED, tasks.CANCELLED}:
        return "task is still open", ""
    # Lane reuse: a follow-up inside the window resumes the lane in THIS
    # worktree on THIS branch, and the most likely moment for one is just
    # after a merge — exactly when this reaper would otherwise delete both.
    from . import lane_reuse
    until = lane_reuse.until(rec)
    if until > time.time():
        return (f"resumable until {lane_reuse.hhmm(until)} — a follow-up "
                f"may still reuse it"), ""
    path = (rec.worktree_path or "").strip()
    if path and os.path.isdir(path):
        # Only askable while the directory is there. When it is gone there is
        # no uncommitted work left to protect — but that says nothing about
        # the branch, which is checked below either way.
        status = _git(["status", "--porcelain"], cwd=path)
        if status is None:
            return "could not read git status", ""
        if status.strip():
            return "uncommitted changes", ""
    state, why = branch_disposition(rec, task_repo(rec), branches)
    return (None, why) if state == PROVEN_MERGED else (why, "")


def worktree_reap_reason(rec: tasks.TaskRecord, project: str,
                         branches: Iterable[str] = ("main", "interface"),
                         ) -> str | None:
    """Why `rec`'s worktree must be LEFT ALONE — None means it is safe to
    remove.

    Never remove a worktree carrying uncommitted work, tracked or untracked,
    and never let go of a record whose branch — or whose worktree's bare HEAD
    commit, or whose recorded head — has anything not reachable from at least
    one of `branches`.

    A missing or empty `worktree_path` is NOT an answer. It used to return
    None here ("no worktree left to hold onto"), which reads as SAFE TO REAP
    and short-circuited every check below it: the uncommitted-changes check,
    the HEAD resolution and the reachability loop all never ran. Absence of a
    directory is absence of evidence. The branch is now established from the
    repository itself (`branch_disposition`), whether or not any worktree is
    left, and an unanswerable question holds.

    `orphaned` is deliberately NOT reapable. A task nobody watched die is
    also a task nobody has read the work of, and it is still resumable; the
    disk it holds is cheaper than the judgement call.

    Branch and worktree are matched via the registry's own `rec.branch` /
    `rec.worktree_path` — the fields the spawn and harvest paths actually
    wrote — never by re-deriving either one from `git branch --merged` or
    `git worktree list --porcelain` output. That sidesteps two real parsing
    traps in those commands (a branch checked out in another worktree is
    prefixed `+ `, not `* `, in `--merged` output; a re-spawned label's path
    can disagree with its name, e.g. `foo-2`) by never needing to parse
    either format at all.

    `project` no longer decides anything. Which repository the git questions
    are asked in comes off the record (`task_repo`), so handing this the
    wrong one can no longer produce a wrong answer — it is kept in the
    signature because every caller and test passes it positionally, and
    because it still documents the session the sweep is running for.
    """
    del project                            # see the last paragraph above
    return _reap_verdict(rec, branches)[0]


def _integration_branches() -> list[str]:
    return [b.strip() for b in CFG.JANITOR_INTEGRATION_BRANCHES.split(",")
            if b.strip()]


def done_event(rec: tasks.TaskRecord, merged_note: str = "",
               repo: str = "") -> None:
    """Raise the done event: tick the task, log it, note it, close its
    attention record if it's clean, and record where its work ended up.

    Called from reap_worktrees after a worktree is successfully reaped,
    guarded on `rec.reaped_at` to run exactly once per finished task.

    `merged_note` is the proof the CALLER actually performed, in the words of
    the check that performed it — `branch_disposition`'s sentence, naming the
    branch, the integration branch and the repository. Empty means no proof
    was performed in this path, and then nothing here claims one.
    """
    from . import work as _work
    # The run-once guard is `reaped_at`, not `done_at` (unified-state §9.2).
    # They were one field holding two facts: "this function has run" and
    # "the reaper proved delivery and cleaned up". `delivery.verdict`
    # short-circuits on the second (`delivery.py:238`) while this line only
    # ever needed the first, so the day anything else has a reason to write
    # `done_at` the guard would move with it by accident. Two facts, two
    # fields; `done_at` is still written last, below, and still means proof.
    if rec.reaped_at != 0:
        return                          # this function has already run
    if rec.done_at != 0:
        # The pre-`reaped_at` guard, kept as a legacy arm rather than
        # dropped. Every record reaped before this field existed carries
        # `done_at` with `reaped_at == 0`, and §9.4 backfills nothing — so
        # removing this line un-guards all 70 of them. A second run is not
        # harmless: it rewrites `closed_at`/`closed_note` to "merged and
        # reaped", overwriting a note a person actually wrote. `reap_worktrees`
        # skips them anyway (`not rec.worktree_path`, :575), so this only
        # covers a direct call — which is exactly the case that has no other
        # guard. Delete it once no record has `done_at` without `reaped_at`.
        return

    now = time.time()
    rec.reaped_at = now
    summary = rec.harvest_note or "(no harvest note)"

    # Tick the task in the vault if possible. This renders the checkbox
    # line in the project's tasks.md, written by the janitor alone.
    #
    # Resolved by `task_line_id` alone, via `Work.project_of_line` — the
    # same rule `_board_status_for` uses. An id that resolves to no project
    # REFUSES rather than falling back to `stream`/`project` (decision
    # 0035): a wrong tick is worse than no tick. A record with no
    # `task_line_id` at all resolves to `""` and is simply not ticked.
    stream = rec.stream
    w = _work.current()
    if w and rec.title:
        slug = w.project_of_line(rec.task_line_id)
        if slug:
            try:
                w.tick_task(slug, rec.title, task_line_id=rec.task_line_id,
                            done=True)
            except Exception:
                pass                    # tick failures don't kill the event

    # Log the done event with full context for diagnosis.
    tasklog.write({
        "kind": "done",
        "label": rec.label,
        "stream": stream,
        "branch": rec.branch,
        "head_commit": rec.head_commit,
        "ts": round(now, 3),
    })

    # Note it in the session log.
    tasks.note(
        f"done: '{rec.label}' merged and cleaned up — {summary}")

    # Close the attention record if this is a clean finish: no follow-up,
    # no dirty files, and status is FINISHED.
    if (rec.status == tasks.FINISHED and
        not rec.follow_up and rec.dirty_files == 0):
        rec.closed_at = now
        rec.closed_note = "merged and reaped"

    # The delivery verdict, ASKED rather than asserted. This used to hardcode
    # MERGED with the note "the janitor reaped this after proving the branch
    # merged", on the reasoning that the proof was the caller's — and the
    # vanished-worktree path could reach it having proved nothing at all but
    # that a directory was absent.
    # A false MERGED is worse than an unknown one, because `delivery.verdict`
    # short-circuits on `done_at` and every later check inherits the claim.
    #
    # `delivery.stamp` answers from the repository and has four answers, not
    # one. EMPTY matters here: both incident records had base_commit ==
    # head_commit and no commits, which is "the branch never moved off its
    # base", and MERGED was written over the top of it. Run BEFORE `done_at`
    # is set, or the verdict would only read back this function's own
    # assumption.
    state = delivery.stamp(rec, repo)
    if merged_note and state in (delivery.MERGED, delivery.UNKNOWN):
        # The caller's own check is stricter (ancestry only) and more
        # specific (it names the branch and the repository it was proved in),
        # so it replaces a bare MERGED and stands in for an UNKNOWN that only
        # means git could not be reached from here. EMPTY and UNMERGED are
        # left exactly as git found them — neither is contradicted by a
        # reachability proof, and saying so was the whole point.
        rec.delivery = delivery.MERGED
        rec.delivery_note = merged_note[:400]
        rec.delivery_branch = (_integration_branches() or ["main"])[0]
        rec.delivery_at = now

    rec.done_at = now


def _delete_branch(repo: str, branch: str) -> bool:
    """Delete a task branch that has ALREADY been proven merged. True if the
    ref is gone.

    `-d` first, and only then `-D`. This used to reach straight for `-D`, on
    the reasoning that `-d`'s own merge check runs against whatever `repo`
    currently has checked out — which may not be the integration branch the
    work actually landed in (checked out on `main` when a task merged into
    `interface`) — and so can refuse a delete that is genuinely safe. That
    reasoning is still true, and it is still why the force is here at all.
    What was wrong was reaching for it first: `-d` is a free second opinion
    from a checker that is not ours, and a bug in our proof should not be the
    only thing standing between a branch and `-D`. So the force is now the
    fallback for the case that argument describes, not the first move.

    Never called without a proof. The one caller runs it after
    `_reap_verdict` has returned None, which only happens on PROVEN_MERGED.
    """
    if _branch_tip(repo, branch) == "":
        return True                        # nothing there to delete
    if _git(["branch", "-d", branch], cwd=repo) is not None:
        return True
    return _git(["branch", "-D", branch], cwd=repo) is not None


def reap_worktrees(store: tasks.TaskStore, project: str | None = None,
                   live: Iterable[str] = (),
                   branches: Iterable[str] | None = None) -> dict:
    """Remove the worktree — never the record, that's `clear_finished`'s job
    — for every task that is safe to let go, and the branch that went with
    it. Returns `{"reaped": [label, ...], "held": [(label, reason), ...]}`;
    `held` only ever names tasks whose story is already OVER but whose
    worktree could not be cleared, since a still-open task holding its own
    worktree is not stale, it's expected.

    A worktree removal and a branch deletion are two separate git
    operations; skipping the second leaves a `task/*` ref behind forever,
    which is half the mess this exists to clear. The delete goes through
    `_delete_branch`, and only ever for a branch this pass has just PROVEN
    merged — see there for why `-d` is tried before `-D` now rather than
    reaching straight for the force.

    A failed branch delete does NOT hold the worktree back — the worktree is
    already gone by the time it's attempted, and a leftover branch ref is
    clutter, not lost work.

    One path, not two. There used to be a separate inline branch here for a
    worktree that had already vanished off disk, and it was the weak one: it
    could reach the reap with `reason = None` on a record carrying no head
    commit at all, force-delete the branch, and stamp the record MERGED.
    Present and absent worktrees now get the identical decision from
    `_reap_verdict`; the only thing absence changes is that there is no
    directory to remove and no uncommitted work left to protect.
    """
    project = project or CFG.WORKDIR or os.getcwd()
    branches = list(branches) if branches is not None else _integration_branches()
    live = set(live)
    reaped: list[str] = []
    held: list[tuple[str, str]] = []
    branch_delete_failed: list[str] = []
    pruned: set[str] = set()
    for rec in store.all():
        if rec.label in live or not rec.worktree_path:
            continue
        # OPEN_STATES, not LIVE_STATES: this asks "is the story over?", and a
        # queued task's story has not started, let alone ended. (It cannot
        # reach here anyway — no worktree_path — but the meaning is the one
        # that would still be right if it could.)
        terminal = rec.status not in tasks.OPEN_STATES
        reason, proof = _reap_verdict(rec, branches)
        if reason is not None:
            if terminal:
                held.append((rec.label, reason))
            continue
        if rec.label in review_queue.pending_task_labels():
            # A chip on Home still names this record — reaping the
            # worktree would leave it dangling (review-deferral-stuck.md
            # §7A.1): `vori/review.py`'s "this task has no worktree to
            # review" answer is exactly the dead end that bug produced.
            held.append((rec.label, "a review of this task is parked, "
                                     "waiting to be reopened"))
            continue
        # The record's own repository, never the session's — the same one
        # `_reap_verdict` just proved the branch merged in. Running the
        # destructive half somewhere else is how a same-named branch in the
        # wrong checkout gets deleted.
        repo = task_repo(rec)
        if not repo:
            held.append((rec.label, "the repository this task ran in is not "
                                     "recorded"))
            continue
        if os.path.isdir(rec.worktree_path):
            if _git(["worktree", "remove", rec.worktree_path],
                    cwd=repo) is None:
                # git itself refused — locked, or its own stricter judgement
                # of dirty. Leave it exactly alone; do not fall back to rm -rf.
                held.append((rec.label, "git worktree remove refused"))
                continue
        rec.worktree_path = ""
        branch = rec.branch
        if branch and branch.startswith(_branches.BRANCH_PREFIX):
            if not _delete_branch(repo, branch):
                branch_delete_failed.append(rec.label)
        # Same ending either way, so the same event: a vanished worktree whose
        # work did land is as finished as one we removed ourselves, and must
        # tick its checkbox and close its attention exactly the same way.
        done_event(rec, merged_note=proof, repo=repo)
        store.save(rec)
        reaped.append(rec.label)
        pruned.add(repo)
    for repo in pruned:
        # Administrative cleanup for anything `worktree remove` itself
        # didn't fully clear — cheap, and only worth doing in a repository
        # something actually changed in this pass.
        _git(["worktree", "prune"], cwd=repo)
    for label in reaped:
        tasks.note(f"janitor: reaped the worktree for '{label}' — finished, "
                   f"clean, and merged")
    for label in branch_delete_failed:
        tasks.note(f"janitor: reaped '{label}''s worktree but could not "
                   f"delete its branch — left in place, harmless clutter")
    return {"reaped": reaped, "held": held}


def held_worktrees(store: tasks.TaskStore, project: str | None = None,
                   branches: Iterable[str] | None = None) -> list[dict]:
    """Every task whose worktree still exists, with what the reaper thinks of
    it — the answer to "what is eating disk right now, and why won't the
    janitor take it back", on demand rather than only ever as a line in the
    session log.

    Includes the ones it WOULD take (`reason: ""`, `reapable: True`), because
    the sweep is off by default and "show me what you would do" has to be
    answerable before anyone turns it on.
    """
    project = project or CFG.WORKDIR or os.getcwd()
    branches = list(branches) if branches is not None else _integration_branches()
    out = []
    for rec in store.all():
        # OPEN_STATES: an unfinished task's worktree is expected, not stale —
        # the same "is the story over?" question as `reap_worktrees`.
        if rec.status in tasks.OPEN_STATES or not rec.worktree_path:
            continue
        if not os.path.isdir(rec.worktree_path):
            continue
        reason = worktree_reap_reason(rec, project, branches)
        out.append({"label": rec.label, "path": rec.worktree_path,
                    "status": rec.status, "reason": reason or "",
                    "reapable": reason is None})
    return out


# -- delivery, re-asked on a clock ------------------------------------------
# `delivery.verdict` answers a question whose answer MOVES: a finished task's
# branch is normally still unmerged the moment it finishes, and the thing that
# settles it is a merge a person does later, by hand. So the verdict written
# at the terminal transition (`workers._stamp_delivery`) goes stale on a
# schedule nobody controls, and something has to re-ask — the board reads the
# persisted field, so a verdict nobody refreshes is a board that keeps showing
# "unmerged" for work that landed hours ago. That is the false
# alarm wearing a new hat, and it is the failure this sweep exists to stop.
#
# Bounded twice, because the janitor ticks every few minutes forever and a
# record set that only ever grows is how a housekeeping thread becomes a
# cost: `DELIVERY_SWEEP_MAX` records per pass, stalest first, and no record
# re-asked inside its own interval. A settled verdict — MERGED or EMPTY — is
# never re-asked at all: work that has landed cannot un-land, and a task that
# produced nothing cannot produce something after the fact.

DELIVERY_SWEEP_MAX = 12

# UNMERGED is the state that moves on someone else's schedule, and the one
# worth being current about; UNKNOWN is usually structural (no branch on the
# record, a squash merge with the branch deleted) and re-asking it often
# would spend git calls to hear the same answer.
DELIVERY_RECHECK_UNMERGED_S = 120.0
DELIVERY_RECHECK_OTHER_S = 1800.0


def _merged_to_release(rec) -> bool:
    """A MERGED verdict proved against a branch that is not an integration
    branch (the lane's base, e.g. a release branch). The one settled verdict
    that still moves: it becomes "merged to main" when the release lands, so
    it is re-asked at the slow interval. A MERGED with no recorded branch
    (written before the field existed) is left alone."""
    via = (getattr(rec, "delivery_branch", "") or "").strip()
    return (rec.delivery == delivery.MERGED and bool(via)
            and via not in delivery.integration_branches())


def refresh_delivery(store: tasks.TaskStore, project: str | None = None,
                     live: Iterable[str] = (),
                     limit: int = DELIVERY_SWEEP_MAX) -> dict:
    """Re-ask the delivery question for the terminal records whose answer
    could have moved, oldest verdict first. Returns counts, never a story.

    `store.save(rec, touch=False)` throughout: a verdict is not a state
    change, and `updated_at` is load-bearing three other ways — the board's
    "updated" column, `clear_finished`'s age rule, and nightwatch's grace
    window. Bumping it here would reset all three, which is why `save` has
    a `touch` parameter at all.
    """
    project = project or CFG.WORKDIR or os.getcwd()
    live = set(live)
    now = time.time()
    due: list = []
    for rec in store.all():
        if rec.label in live or rec.status not in tasks.ATTENTION_STATES:
            continue
        if rec.delivery in delivery.SETTLED and not _merged_to_release(rec):
            continue
        interval = (DELIVERY_RECHECK_UNMERGED_S
                    if rec.delivery == delivery.UNMERGED
                    else DELIVERY_RECHECK_OTHER_S)
        if rec.delivery_at and (now - rec.delivery_at) < interval:
            continue
        due.append(rec)
    due.sort(key=lambda r: r.delivery_at or 0.0)
    checked = 0
    for rec in due[:max(0, limit)]:
        before = (rec.delivery, rec.delivery_note)
        delivery.stamp(rec, project)
        # Always saved, even when the answer did not change: the point of
        # this pass is the clock as much as the verdict, and a record whose
        # `delivery_at` never reaches disk is re-checked on every single tick.
        store.save(rec, touch=False)
        checked += 1
        if (rec.delivery, rec.delivery_note) != before:
            tasklog.write({"kind": "delivery", "label": rec.label,
                           "from": before[0], "to": rec.delivery,
                           "why": rec.delivery_note, "ts": round(now, 3)})
    return {"checked": checked, "due": len(due)}


CLASSIFY_PER_PASS = 5
CLASSIFY_MIN_CONFIDENCE = 0.6

_CLASSIFY_PROMPT = """\
Choose the one category that best fits this task. Categories: {cats}.
Reply with only JSON: {{"category": "<one of the categories>", \
"confidence": <0 to 1>}}. If none clearly fits, give a low confidence.

Title: {title}
Brief: {brief}\
"""


def _parse_category(reply: str, cats: list[str]) -> tuple[str, float] | None:
    """(category, confidence) from a model reply, None if it is not usable."""
    import json
    import re
    m = re.search(r"\{.*\}", reply or "", re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
        cat = str(d.get("category", "")).strip()
        conf = float(d.get("confidence", 0))
    except (ValueError, TypeError, AttributeError):
        return None
    by_lower = {c.lower(): c for c in cats}
    cat = by_lower.get(cat.lower(), "")
    return (cat, conf) if cat else ("", conf)


def classify_tasks(store: tasks.TaskStore, limit: int = CLASSIFY_PER_PASS,
                   ask: Callable[[str], str | None] | None = None) -> dict:
    """Tag tasks with a category — a tag, never a move. Each record is asked
    about once (`category_checked_at`), a person's tag is never touched, and a
    reply below the confidence bar leaves the record untagged. The first
    failed model call ends the pass; that record is retried next time.
    Also the one-time sweep: existing records simply have no checked stamp."""
    cats = tasks.categories()
    out = {"tagged": 0, "left": 0, "failed": 0}
    if not cats or limit <= 0:
        return out
    ask = ask or _oneshot
    todo = [r for r in store.all()
            if not r.category_checked_at and r.category_by != "user"
            and r.kind != "ide" and (r.title or r.prompt)]
    todo.sort(key=lambda r: -(r.updated_at or r.queued_at or 0))
    for rec in todo[:limit]:
        reply = ask(_CLASSIFY_PROMPT.format(
            cats=", ".join(cats), title=rec.title or rec.label,
            brief=(rec.prompt or "")[:600]))
        got = _parse_category(reply or "", cats) if reply else None
        if got is None:
            out["failed"] += 1
            break
        fresh = store.load(rec.label)
        if fresh is None or fresh.category_by == "user":
            continue
        cat, conf = got
        fresh.category_checked_at = time.time()
        if cat and conf >= CLASSIFY_MIN_CONFIDENCE:
            fresh.category, fresh.category_by = cat, "auto"
            out["tagged"] += 1
        else:
            out["left"] += 1
        store.save(fresh, touch=False)
    return out


def clear_finished(store: tasks.TaskStore) -> int:
    """Registry entries whose story is over and old enough to stop telling.

    Archived, not deleted (ruling R2): the browser's Archived tab promises
    history, and a 72-hour prune that deletes would quietly break the
    promise. The archive is capped; the LIVE listing stays lean either way.

    Considers every `ATTENTION_STATES` member — FINISHED, FAILED, CANCELLED,
    ORPHANED — not just the FINISHED/CANCELLED pair this used to check.
    FAILED and ORPHANED records used to sit on the board forever regardless
    of age; there is nothing special about them that should exempt them
    from the same sweep.

    A record still sitting in the attention queue (docs/attention-queue-
    spec.md §4) gets a longer ceiling, `JANITOR_ATTENTION_PRUNE_H`, instead
    of no ceiling at all: archiving it out from under an unclosed loop on
    the ordinary 72-hour clock is the exact silent-loss failure that queue
    exists to close, so a recently-finished, still-open item stays exempt
    from the ordinary sweep — but an attention item nobody has touched in a
    week is not an open loop any more, it's debris, and archives like
    everything else. Once closed (`closed_at` set via `attention_close`),
    a record falls back under the ordinary 72h rule immediately, same as
    before.

    Same reasoning extends to a parked review (`review_queue.
    pending_task_labels()`): it is deliberately not an attention item
    (`review_queue.py`'s docstring, `state/schema.py`'s), but archiving its
    target is just as much a silent-loss failure — the chip on Home would
    outlive the record it names (review-deferral-stuck.md §7A.1).
    """
    cutoff = time.time() - CFG.JANITOR_PRUNE_H * 3600
    attention_cutoff = time.time() - CFG.JANITOR_ATTENTION_PRUNE_H * 3600
    removed = 0
    for rec in store.all():
        if rec.status not in tasks.ATTENTION_STATES or not rec.updated_at:
            continue
        if rec.label in review_queue.pending_task_labels():
            continue
        stale_after = attention_cutoff if tasks.in_attention_queue(rec) else cutoff
        if rec.updated_at < stale_after:
            store.archive(rec.label)
            removed += 1
    return removed


def archive_project_tasks(store: tasks.TaskStore, project: str) -> int:
    """A project closing takes its finished board debris with it.
    Called once, at the moment Work puts a project on the archive shelf.
    Complete/cancel preserve board records; only shelving performs this
    existing cleanup. Not polled from
    `clear_finished` on every janitor tick, so this
    never has to re-read vault frontmatter for every project on every pass
    just to notice one changed.

    Archives regardless of age: the project ending IS the closure signal,
    standing in for the per-task one `attention_close` would otherwise
    require. Restricted to `CLOSED_STATES` — a queued or live (spawned/
    running/blocked) record for that project is left alone, because an
    active worker doesn't stop just because the project note it's filed
    under got a frontmatter flip, and archiving its record out from under a
    live process would only orphan it, not close it.

    A record matches this project iff its `task_line_id` resolves, through
    `Work.project_of_line`, to this project's slug — the same shared,
    cached index every other reader uses, not a fresh read of this
    project's `tasks.md` per call. Being an id, this is exactly as sound as
    every other resolution here (decision 0035: a miss refuses rather than
    defaulting wider) — there is no `stream`/`project` fallback any more. A
    record with no `task_line_id` at all is not this project's debris,
    full stop. When no `Work` handle is available, `project_of_line` can't
    be asked at all, so nothing is archived this call — fail closed, not
    the old guess.
    """
    from . import work as _work
    w = _work.current()

    removed = 0
    for rec in store.all():
        matched = (w is not None and bool(rec.task_line_id)
                   and w.project_of_line(rec.task_line_id) == project)
        if matched and rec.status in tasks.CLOSED_STATES:
            store.archive(rec.label)
            removed += 1
    return removed


# `updated_at` differs between a live twin and its archived original BY
# CONSTRUCTION — every save of the live copy refreshes it, the archived
# copy's is frozen at the moment it was archived. Comparing it would flag
# every twin as a conflict, which is exactly backwards.
_TWIN_IGNORE_FIELDS = {"label", "updated_at"}


def _json_names(directory: str) -> set[str]:
    """Filenames only, no parsing — the cheap half of a twin check."""
    try:
        return {n for n in os.listdir(directory) if n.endswith(".json")}
    except OSError:
        return set()


def reconcile_twins(store: tasks.TaskStore) -> dict:
    """Removes a live record that is really just an already-archived one
    still sitting on the board.

    `TaskStore.save`'s archive guard (`tasks.py:269-274`) only stops a NEW
    live/archive twin from being created — when the live file is already
    there, the guard's own condition is false, so every ordinary save keeps
    writing it and `touch()` keeps refreshing `updated_at`. A twin's clock
    therefore never goes stale, and `clear_finished`'s cutoff — even with
    the wider ceiling above — never fires on it. These twins predate that
    guard; many live records can be exact duplicates (bar `updated_at`) of an
    already-archived label.

    Only removes the live copy when both agree on `status` and that status
    is terminal (`CLOSED_STATES`) — any disagreement means one copy saw
    something the other didn't, and that is a human call, not this sweep's;
    both are left in place and it logs a conflict instead of guessing.
    Before removing, any field the live copy carries that the archived one
    still holds at its default (most commonly `closed_at`/`closed_note` set
    after the archive write) is copied onto the archived record via
    `save_archived`, so a closing action taken on the live twin is never
    lost with it.

    Every action lands in task-log.jsonl — nothing here is silent. Safe to
    run twice: once a label's live copy is gone, `store.all()` no longer
    offers it up to match against.
    """
    # Cheap gate before the expensive read. `store.archived()` parses every
    # file in the archive (up to `tasks._GLOBAL_CAP` of them) and the
    # janitor runs every JANITOR_ACTIVE_S — but twins are a one-time
    # historical mess, so after the first successful pass there is nothing
    # here to do, forever.
    # Two directory listings answer "is there any overlap at all" without
    # opening a single file; only a real overlap pays for the parse.
    live_names = {n for n in _json_names(store.root)}
    archive_names = {n for n in _json_names(os.path.join(store.root, "archive"))}
    if not (live_names & archive_names):
        return {"removed": 0, "conflicts": 0, "carried_fields": 0}
    archived_by_label = {r.label: r for r in store.archived()}
    removed = conflicts = carried = 0
    for rec in store.all():
        arc = archived_by_label.get(rec.label)
        if arc is None:
            continue
        if rec.status != arc.status or rec.status not in tasks.CLOSED_STATES:
            tasklog.write({"kind": "twin-reconcile", "label": rec.label,
                           "outcome": "kept-conflict",
                           "live_status": rec.status,
                           "archived_status": arc.status})
            conflicts += 1
            continue
        moved = []
        for f in fields(tasks.TaskRecord):
            if f.name in _TWIN_IGNORE_FIELDS:
                continue
            live_val = getattr(rec, f.name)
            arc_val = getattr(arc, f.name)
            if live_val != arc_val and live_val and not arc_val:
                setattr(arc, f.name, live_val)
                moved.append(f.name)
        if moved:
            store.save_archived(arc)
            tasklog.write({"kind": "twin-reconcile", "label": rec.label,
                           "outcome": "carried-fields", "fields": moved})
            carried += 1
        store.remove(rec.label)
        tasklog.write({"kind": "twin-reconcile", "label": rec.label,
                       "outcome": "removed"})
        removed += 1
    return {"removed": removed, "conflicts": conflicts, "carried_fields": carried}


def _is_nothing(line: str) -> bool:
    """True only when the WHOLE reply is the no-content sentinel.

    The prompt asks for the bare word NOTHING, but a model answering
    one-word prompts habitually closes it like a sentence — "NOTHING." —
    and the original `line.strip().upper() == "NOTHING"` compared against
    that literally, so it never matched. The mismatch was silent: the
    check just fell through to "real content" and wrote the literal string
    `NOTHING.` into continuity.md as if it were the reminder (confirmed —
    that file's entire contents were exactly that string).

    Stripping trailing punctuation before comparing fixes the common case.
    Comparing the ENTIRE line rather than checking whether it merely
    *contains* "nothing" is what keeps this from misfiring on a real,
    substantive reply that happens to use the word — "nothing changed on
    the auth refactor since last time, still blocked on the API key" is
    content, not the sentinel, and must survive this check.
    """
    core = line.strip().rstrip(string.punctuation + " \t").strip()
    return core.upper() == "NOTHING"


def refresh_continuity(store: tasks.TaskStore) -> bool:
    """Upgrade the mechanical note to something speakable, when it moved.

    Skipped when the continuity file is already newer than the session log —
    that is the idempotence: a quiet session costs no model call at all.
    """
    log_age = tasks.note_age()
    if log_age == float("inf"):
        return False                       # no log, nothing to say
    try:
        cont_age = time.time() - os.path.getmtime(CONTINUITY)
    except Exception:
        cont_age = float("inf")
    if cont_age <= log_age:
        return False                       # already current
    open_labels = ", ".join(r.label for r in store.open_tasks()) or "none"
    log = "\n".join(tasks.note_tail(30))
    line = _oneshot(_CONTINUITY_PROMPT.format(open_tasks=open_labels, log=log))
    if not line or _is_nothing(line):
        return False
    try:
        os.makedirs(os.path.dirname(CONTINUITY), exist_ok=True)
        with open(f"{CONTINUITY}.tmp", "w", encoding="utf-8") as f:
            f.write(line + "\n")
        os.replace(f"{CONTINUITY}.tmp", CONTINUITY)
        return True
    except Exception:
        return False


def continuity() -> str:
    """The speakable note, or the raw tail as the honest fallback."""
    try:
        with open(CONTINUITY, encoding="utf-8") as f:
            text = f.read().strip()
        if text:
            return text
    except Exception:
        pass
    return " ".join(tasks.note_tail(5))


def sweep_attention(store: tasks.TaskStore) -> None:
    """Close open attention items whose condition is now evidently met and
    expire old acknowledgements. The janitor only closes here; it raises nothing new."""
    from . import attention
    attention.sweep(attention.AttentionStore(),
                    attention.evidence_for(store))


def raise_stranded_work(store: tasks.TaskStore) -> None:
    """The safety net: the one thing
    the janitor may put in front of the user. Everything else it does closes or
    archives. See `attention.raise_stranded` for the rule."""
    from . import attention, work as work_mod

    w = work_mod.current()
    attention.raise_stranded(
        attention.AttentionStore(), store.all(),
        goal_of=lambda r: attention.goal_for(r, w),
        live_states=tasks.LIVE_STATES,
        resolver=attention.default_resolver(store))


def run_once(store: tasks.TaskStore | None = None,
             live: Iterable[str] = (),
             reconcile_pending: Callable[[], None] | None = None) -> None:
    """One full pass. Never raises — bookkeeping must not cost a session.

    `reconcile_pending`, when given, is `ReviewManager.reconcile_pending` —
    the same dead-entry prune `_publish` runs on every review event, called
    here too so a stale chip clears itself even in a long session where
    nothing else touches the review slice (review-deferral-stuck.md
    §7A.2). Not available at the startup pass (the review layer boots
    later than the janitor's first run), so it's optional.
    """
    try:
        store = store or tasks.TaskStore()
        reconstruct_the_dead(store, live=live)
        if CFG.JANITOR_REAP_WORKTREES:
            reap_worktrees(store, live=live)
        # AFTER the reap, never before: a record the reaper just took is
        # settled by `done_event` and drops straight out of this sweep's due
        # list, where running it first would have spent git calls re-asking a
        # question the reap was about to answer for free.
        refresh_delivery(store, live=live)
        try:
            raise_stranded_work(store)
        except Exception:
            pass    # a net that fails must not cost the rest of the pass
        try:
            sweep_attention(store)
        except Exception:
            pass
        reconcile_twins(store)
        classify_tasks(store)
        clear_finished(store)
        refresh_continuity(store)
        if reconcile_pending is not None:
            reconcile_pending()
    except Exception:
        pass


# -- the greeting (§9) --------------------------------------------------------
#
# Nothing here composes anything. The spoken opener and the landing page's
# heading and note are fact-free lines drawn from the hand-written pools
# below. The work state reaches the model through the boot brief (session
# continuity §A.2, step 10b), in its first turn — not through a composed
# greeting. (docs/decisions/0019 describes the composed greeting this
# replaced; it is superseded.)
#
# The one fact the landing note may not get wrong is "nothing is running":
# `pick_greeting_written` takes the live worker count and, when any are
# running, draws from a pool that makes no claim about idleness.

# The four situations a landing heading can be written for. The code decides
# which one you are actually in, because only the code has the evidence (the
# clock, and the gap since the last turn in ~/.vori/turn-log.jsonl) — and the
# one failure that would really grate is being welcomed back when you never
# left.
_LANDING_BUCKETS = ("still", "today", "away", "night")

# What counts as the middle of the night, local time. Deliberately narrow and
# deliberately an override: at 2am "still at it" is both truer and funnier
# than anything the gap alone would have picked.
_NIGHT_FROM_HOUR = 23
_NIGHT_TO_HOUR = 5

GREETING_POOL = [
    # Spoken aloud by Kokoro at session start (see `pick_greeting`). Warm,
    # not gushing, no exclamation marks, no markdown, deliberately
    # name-free and fact-free: the boot brief carries the work state, so
    # the opener never has to. Chosen at random so it varies session to
    # session.
    "Good to have you back. Tell me what's on your mind, and we'll pick "
    "it up from there.",
    "Here again. Whatever you want to work on, old thread or new, I'm "
    "ready.",
    "Good to hear your voice. Say where you'd like to start and we'll "
    "get moving.",
    "Welcome back. Point me at something old or something new — either "
    "way, I'm listening.",
    "Good to be talking again. Tell me what we're doing today.",
    "Hey. Ready whenever you are — pick up where we left off, or start "
    "something new.",
    "Good to see you again. Whatever's next, I'm here for it.",
    "Good to have you here. Whatever you want to pick up or start, "
    "I'm ready.",
]

GREETING_WRITTEN_POOL = [
    # Shown on the landing page when nothing is running (see
    # `pick_greeting_written`; these all say or imply idleness, so they
    # are never used while workers are live). Statements, never questions:
    # that page is painted while the microphone is still off, so an opener
    # that asks something is addressing a room that cannot answer it. Also
    # deliberately name-free and unhurried, matching the spoken pool's
    # register so the two states read as one product.
    "Nothing in progress. Start whenever you're ready.",
    "No threads open — whatever you want to pick up, this is the place.",
    "Quiet here. Nothing running, nothing waiting on you.",
    "All clear. No work in flight.",
    "Ready when you are. Nothing left hanging from last time.",
]

GREETING_WRITTEN_BUSY_POOL = [
    # The landing note while workers are running. Makes no claim that
    # anything is idle, finished or "all clear" — only that work continues.
    "Work is still running in the background. Start whenever you're ready.",
    "Your workers are still going. Pick up whenever you like.",
    "Something is still running behind the scenes. Ask me where it stands.",
]


def pick_greeting_written(running: int = 0) -> str:
    """The line the landing page shows. Instant — a random pick, never a call.

    `running` is the live worker count. The idle pool says things like "no
    work in flight", which is false while workers run, so any running worker
    switches to a pool that claims nothing of the kind. The landing page is
    painted before anything else happens, so this must stay this cheap.
    """
    if running > 0:
        return random.choice(GREETING_WRITTEN_BUSY_POOL)
    return random.choice(GREETING_WRITTEN_POOL)


LANDING_HEADING_POOL = {
    # The landing heading, per situation. Short, never a question, and
    # never the same sentiment four times: the point of having four is that
    # arriving at 2am should not read like arriving after a week away.
    "still": ["Still here.", "Right where you left it.", "Barely gone."],
    "today": ["Round two.", "Back again.", "Where we left off."],
    "away": ["Welcome back.", "Good to see you.", "Picking it up again."],
    "night": ["Still at it.", "Late one.", "Small hours."],
}


def _last_activity() -> float | None:
    """When vori last did anything, from the tail of the turn log.

    The turn log already timestamps every turn-taking decision all session
    long (see session_time.py), so this needs no new bookkeeping — but it can
    grow large, and the landing page is painted before anything else happens.
    So it reads the last chunk of the file rather than parsing the whole
    thing: this must never become slower than a file read.
    """
    path = str(paths.home() / "turn-log.jsonl")
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            f.seek(max(0, size - 65536))
            tail = f.read().decode("utf-8", "replace").splitlines()
    except Exception:
        return None
    for raw in reversed(tail):
        try:
            ts = json.loads(raw).get("ts")
        except Exception:
            continue
        if isinstance(ts, (int, float)):
            return float(ts)
    return None


def landing_bucket(now: float, last_activity: float | None) -> str:
    """Which of `_LANDING_BUCKETS` the user is arriving in. Pure, so testable.

    Night is checked first and overrides everything on purpose: at 2am the
    fact worth naming is the hour, not the gap. Below that it is the gap
    alone — under one clustering window (session_time.SESSION_GAP_S, the same
    definition the history report uses, so "a session" means one thing in
    this codebase) you never really left; otherwise same calendar day or not.
    No last activity at all — a fresh install, or a wiped log — reads as
    `away`, which is the one that says nothing presumptuous.
    """
    hour = datetime.datetime.fromtimestamp(now).hour
    if hour >= _NIGHT_FROM_HOUR or hour < _NIGHT_TO_HOUR:
        return "night"
    if last_activity is None:
        return "away"
    if now - last_activity < session_time.SESSION_GAP_S:
        return "still"
    if (datetime.date.fromtimestamp(now)
            == datetime.date.fromtimestamp(last_activity)):
        return "today"
    return "away"


def pick_landing(now: float | None = None,
                 running: int = 0) -> tuple[str, str]:
    """The heading and the small line the landing page shows.

    Instant — a file read and a clock look, never a model call, because this
    runs while the page is painting. Returns (heading, note), both always
    non-empty. `running` is the live worker count, so the note never says
    nothing is in flight while workers are running.
    """
    now = time.time() if now is None else now
    bucket = landing_bucket(now, _last_activity())
    heading = random.choice(LANDING_HEADING_POOL[bucket])
    return heading, pick_greeting_written(running)


def pick_greeting() -> str:
    """The line startup actually speaks: a random pick from GREETING_POOL.

    Warm and fact-free; the boot brief tells the model the work state.
    """
    return random.choice(GREETING_POOL)


# -- the thread ---------------------------------------------------------------

class Janitor:
    """Periodic, cheap, silent. Start after the startup pass has run."""

    def __init__(self, live_labels: Callable[[], Iterable[str]] = tuple,
                 reconcile_pending: Callable[[], None] | None = None):
        self._live = live_labels
        self._reconcile_pending = reconcile_pending
        self._stop = threading.Event()

    def start(self) -> None:
        # Guarded (graceful-failure audit G7): `run_once` already swallows
        # its own exceptions, but a raise from `self._stop.wait(...)` or
        # anything that slips past that would otherwise end this loop with
        # nothing on record.
        threading.Thread(
            target=lambda: threadguard.guarded(self._loop, label="the janitor loop"),
            daemon=True, name="janitor").start()

    def stop(self) -> None:
        self._stop.set()

    def _interval(self) -> float:
        try:
            active = bool(list(self._live()))
        except Exception:
            active = False
        return CFG.JANITOR_ACTIVE_S if active else CFG.JANITOR_IDLE_S

    def _loop(self) -> None:
        while not self._stop.wait(self._interval()):
            run_once(live=self._live(),
                     reconcile_pending=self._reconcile_pending)
