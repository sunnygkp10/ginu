"""Delivery: did a finished task's work actually reach the integration branch?
WHY THIS EXISTS. Nothing used to record that a finished task's branch
arrived in `main`. `taskctl` knew the branch name (`task/<label>`) and knew
the task finished; it never asked whether that branch was an ancestor of
the integration branch. So "delivered" was tracked only by a person opening
the task detail — `seen_at`, or the attention queue's `closed_at` — and
that is the wrong signal, because MERGING IS DELIVERY. Judged that way, tasks
that were reviewed, merged and reaped hours before are still reported to the
user, each "was never
delivered — no one has opened or closed it". Every one of those was already
settled by `done_at` alone.

A board that cries wolf about undelivered work is a board you stop reading,
and the one time something really is stranded on a branch you skim past it.
That asymmetry is what this module is shaped around: it is READ-ONLY, it
never guesses, and every answer it cannot prove comes back `UNKNOWN` rather
than as a claim that work went missing.

FOUR ANSWERS, not two. The brief for this work named the reason: an
ancestor check alone says "no" for a rebase or a cherry-pick that genuinely
did land, and a branch that has been deleted after a squash merge looks
exactly like one that was deleted to hide the evidence.

    MERGED    the work IS in an integration branch, proven one of four ways:
              the janitor reaped it (`done_at` — see below), the recorded
              head commit is an ancestor, or every commit on the branch is
              patch-equivalent to one that landed (`git cherry`, which is
              what catches a rebase, a cherry-pick, and a patch-identical
              squash).
    UNMERGED  the branch still exists and carries commits that are in no
              integration branch. This is the ONLY state that means
              something is genuinely owed.
    EMPTY     the branch never moved off its base commit, so there was
              nothing to deliver. Not a failure — a queue reminder, a task
              that decided to change nothing.
    UNKNOWN   cannot be told: no branch and no commit on the record, the
              repository does not know the recorded commit (a worktree made
              by hand in a second repo whose path has since been reaped), or
              the branch is gone and nothing proves the patch landed.

`done_at` IS PROOF — but only because the reaper was made to earn it.
`janitor.done_event` is called only after `janitor._reap_verdict` has shown
the branch reachable from an integration branch, in the repository the
record itself names, so a record the janitor has closed out needs no git
call at all. That is the whole answer for the ordinary case, and it is why
the four false alarms above cannot recur.
That claim was false for a year. The reaper had two paths, and the one for a
worktree already deleted off disk reached `done_event` on the strength of an
absent directory — no commit checked, no branch checked, in a repository
that was only ever the session's own working directory. It force-deleted the
branch and wrote MERGED. The paths are now one, and `done_event`
writes the sentence the check that ran actually produced; a caller with no
proof gets `stamp`'s honest answer instead, which may well be UNMERGED.

THE ONE INVARIANT that makes a wrong answer structurally impossible:
`UNMERGED` is only ever returned by a repository that has been shown to
contain the task's own recorded commit (`git cat-file -e <head>`). So a
record whose worktree was made by hand in `vori-server` can never be
reported as stranded because the check ran in `ginu` and did not find
it — that comes back `UNKNOWN`. Point the check at the wrong repo and it
goes quiet; it does not start lying.

WHAT IT MUST NEVER DO. Nothing here touches a repository: no branch, no
worktree, no commit. Every git call is read-only — `merge-base`,
`cherry`, `cat-file -e`, `rev-parse` — and every one that fails, for any
reason (missing binary, timeout, nonzero exit), folds into "not proven",
never "proven false". The only thing this module writes is the verdict
itself, onto the task record, through `stamp` — so the two callers that
need a record to carry one (`workers._harvest` at a terminal transition,
`janitor` on its sweep) cannot drift into two different ideas of what the
verdict means.

    from . import delivery
    state, why = delivery.verdict(rec, project=CFG.WORKDIR or os.getcwd())
"""

from __future__ import annotations

import os
import subprocess

from . import winproc

# The four answers. Compared by callers — never by string literal, so a
# typo is an ImportError instead of a silent false alarm.
MERGED = "merged"
UNMERGED = "unmerged"
EMPTY = "empty"
UNKNOWN = "unknown"

# Which answers mean "nothing is owed": no branch work to land, and so no
# reason for `nightwatch` signal 4 to say a word. UNMERGED is deliberately
# absent — it is the one state that means something really is stranded.
SETTLED = (MERGED, EMPTY)

# What a repository is checked against when the config cannot be read. The
# same default `CFG.JANITOR_INTEGRATION_BRANCHES` ships with.
DEFAULT_BRANCH = "main"

_GIT_TIMEOUT = 10.0


def _f(rec, name: str, default=""):
    """One field off a record that may be a `tasks.TaskRecord` OR the raw
    JSON dict `nightwatch` reads directly (it never loads through
    TaskStore). Same field access either way, so both callers can share the
    one implementation of the rule."""
    if isinstance(rec, dict):
        return rec.get(name, default)
    return getattr(rec, name, default)


def _git(root: str, *args: str, timeout: float = _GIT_TIMEOUT) -> str | None:
    """One read-only git command; its stdout on a clean exit, None on any
    failure — missing binary, timeout, nonzero exit. Callers always treat
    None as "not proven", never as "proven false". The same discipline
    `janitor._git` follows, and for the same reason."""
    try:
        r = subprocess.run(["git", "-C", root, *args],
                           capture_output=True, text=True, timeout=timeout,
                           creationflags=winproc.creationflags())
    except Exception:
        return None
    if r.returncode != 0:
        return None
    return r.stdout


def integration_branches() -> tuple[str, ...]:
    """The branches work is delivered into. Read lazily, never cached at
    import — a test that points `VORI_HOME` (or the env) somewhere else must
    be in effect by the time this is asked, the same rule
    `nightwatch._home` follows."""
    try:
        from .config import CFG

        raw = CFG.JANITOR_INTEGRATION_BRANCHES or ""
    except Exception:
        raw = ""
    got = tuple(b.strip() for b in raw.split(",") if b.strip())
    # An empty configuration would make every task read UNMERGED and put the
    # false alarm back, so an empty answer falls back to the shipped default
    # rather than to "nothing is ever delivered".
    return got or (DEFAULT_BRANCH,)


def targets_for(rec) -> tuple[str, ...]:
    """Where THIS task's work is meant to land: the configured integration
    branches, plus the branch it was cut from when that is a different one.

    A lane spawned off `task/release04` is delivered when it reaches
    `task/release04`; judged against `main` alone it read as stranded for
    days (swapstall F11), and the false alarm landed in exactly the queue
    that was being held. The record's own `base_branch` is the evidence. It
    only WIDENS the check — a merge into `main` still counts — and it is
    for callers that report; the janitor's reap keeps its own, stricter rule.
    """
    order = integration_branches()
    base = (_f(rec, "base_branch", "") or "").strip()
    own = (_f(rec, "branch", "") or "").strip()
    if base and base != own and base not in order:
        order = order + (base,)
    # Release branches named in config: for lanes cut from `main` that are
    # merged into a release branch. Only ever WIDENS, like `base_branch`.
    for extra in release_branches():
        if extra != own and extra not in order:
            order = order + (extra,)
    return order


def release_branches() -> tuple[str, ...]:
    """`DELIVERY_RELEASE_BRANCHES` (comma list, default empty): branches that
    count as a landing place besides the integration branches. Read lazily,
    like `integration_branches`."""
    try:
        from .config import CFG

        raw = CFG.DELIVERY_RELEASE_BRANCHES or ""
    except Exception:
        raw = ""
    return tuple(b.strip() for b in raw.split(",") if b.strip())


def default_project() -> str:
    """Where to look for a record that carries no repository of its own.

    The same value a spawn cuts a worktree from (`workers._repo_base`,
    `workers._make_worktree`), and reachable from `nightwatch` too: that
    process is started with `cwd=_PROJECT_ROOT` (`nightwatch.ensure_running`),
    so `os.getcwd()` is the repository there and not whatever shell launched
    it."""
    try:
        from .config import CFG

        configured = CFG.WORKDIR or ""
    except Exception:
        configured = ""
    return configured or os.getcwd()


def project_root(rec, fallback: str = "") -> str:
    """The directory to run git in. A live worktree first — it is the ground
    truth about which repo this task belongs to — then the repository the
    record itself carries, then the caller's fallback. Empty when none of
    them exist, which the verdict reports as UNKNOWN rather than as an
    unmerged branch."""
    worktree = (_f(rec, "worktree_path", "") or "").strip()
    if worktree and os.path.isdir(worktree):
        return worktree
    repo = (_f(rec, "repo", "") or "").strip()
    if repo and os.path.isdir(repo):
        return repo
    fallback = (fallback or "").strip()
    if fallback and os.path.isdir(fallback):
        return fallback
    return ""


def repo_root_of(path: str) -> str:
    """The main repository a checkout belongs to — `<x>/.git` folded away —
    so a task's repo can be recorded once, at harvest time, while its
    worktree still exists, and still be findable after the janitor reaps
    that worktree. Empty when `path` is not a git checkout."""
    out = _git(path, "rev-parse", "--git-common-dir")
    if not out or not out.strip():
        return ""
    common = out.strip()
    if not os.path.isabs(common):
        common = os.path.join(path, common)
    common = os.path.normpath(common)
    if os.path.basename(common) == ".git":
        return os.path.dirname(common)
    # A bare repo, or a submodule's own git dir — either way it is already
    # something `git -C` can be pointed at.
    return common


def _branch_exists(root: str, branch: str) -> bool:
    if not branch:
        return False
    return _git(root, "rev-parse", "--verify", "--quiet",
                f"refs/heads/{branch}") is not None


def verdict(rec, fallback_project: str = "",
            branches: tuple[str, ...] | None = None) -> tuple[str, str]:
    """(state, why) for one task record. See `verdict_branch`, which also
    says which branch proved a MERGED answer."""
    state, why, _ = verdict_branch(rec, fallback_project, branches)
    return state, why


def verdict_branch(rec, fallback_project: str = "",
                   branches: tuple[str, ...] | None = None
                   ) -> tuple[str, str, str]:
    """(state, why, branch) for one task record. `branch` is the target that
    proved a MERGED answer, "" for every other state. `why` is one sentence fit to show a
    person — `taskctl delivery` prints it, and the tests assert on it, so
    neither has to guess what a state meant. Read-only: no git command run
    here changes anything."""
    order = tuple(branches) if branches else integration_branches()
    if not order:
        return UNKNOWN, "no integration branch is configured to check against", ""

    root = project_root(rec, fallback_project or default_project())
    if not root:
        return UNKNOWN, "no repository is reachable to check", ""

    head = (_f(rec, "head_commit", "") or "").strip()
    base = (_f(rec, "base_commit", "") or "").strip()
    branch = (_f(rec, "branch", "") or "").strip()

    # The janitor closes a task out only after proving its branch reachable
    # from an integration branch (`janitor.done_event`) — a recorded proof,
    # and the cheapest possible one, needing no git call at all. Guarded on
    # the record carrying something that COULD have been proven: the reap
    # used to have a second path, for a worktree already deleted on disk,
    # that could reach the same ending with no commit and no branch to check,
    # and seven records in the registry are in exactly that state. `done_at`
    # with nothing behind it proves nothing, so it falls through to the git
    # checks rather than claiming a merge. That path no longer exists — a
    # record with neither a branch nor a commit is now held, never reaped —
    # so this guard is only load-bearing for records written before the fix.
    if _f(rec, "done_at", 0.0) and (head or branch):
        # Proved against an integration branch (`janitor.done_event`).
        return MERGED, (f"the janitor closed this out after proving the "
                        f"branch reachable from {' or '.join(order)}"
                        ), integration_branches()[0]

    if not head and not branch:
        return UNKNOWN, ("the record names neither a branch nor a commit to "
                         "check"), ""

    # THE GUARD: before any of the answers below can say "not merged", show
    # that this repository is this task's repository. `cat-file` failing
    # means the commit is unknown here — the wrong repo, or a worktree made
    # by hand somewhere this check cannot see — and the honest answer to
    # that is UNKNOWN, never UNMERGED.
    if head and _git(root, "cat-file", "-e", f"{head}^{{commit}}") is None:
        return UNKNOWN, (f"{root} does not know commit {head} — not the "
                         f"repository this task ran in"), ""

    if head and base and head == base:
        return EMPTY, (f"the branch never moved off {base} — this task "
                       f"produced no commits to deliver"), ""

    if head:
        for b in order:
            if _git(root, "merge-base", "--is-ancestor", head, b) is not None:
                return MERGED, f"{head} is reachable from {b}", b

    if _branch_exists(root, branch):
        for b in order:
            cherry = _git(root, "cherry", b, branch)
            if cherry is None:
                continue
            # `git cherry` marks a commit `+` when the equivalent patch is
            # NOT in `b`, and `-` when it is — which is how a rebase, a
            # cherry-pick and a patch-identical squash all read as landed
            # even though the recorded head commit is no longer an ancestor.
            if not [ln for ln in cherry.splitlines() if ln.startswith("+")]:
                return MERGED, (f"every commit on {branch} is already in {b} "
                                f"by patch — it landed as a rebase, "
                                f"cherry-pick or squash"), b
        return UNMERGED, (f"{branch} still carries commits that are not in "
                          f"{' or '.join(order)}"), ""

    if head:
        return UNKNOWN, (f"{head} is in {' or '.join(order)} by no route and "
                         f"{branch or 'its branch'} no longer exists — a "
                         f"squash merge looks the same as a lost branch here"), ""
    return UNKNOWN, "nothing on the record is left to check", ""


def stamp(rec, fallback_project: str = "") -> str:
    """Compute the verdict and write it onto the record. Returns the state.

    The ONLY write in this module, and deliberately the only way a caller
    is meant to persist one: the two callers that need it — `workers` at a
    terminal transition, `janitor` on its sweep — then cannot drift into
    two different ideas of what the field means.

    Never raises, and on failure leaves the previous verdict standing: this
    runs inside the terminal transition of a task whose real news is its
    handover, and a git problem there must not become that task's story.

    `delivery_at` is its own clock rather than a `touch()`. A re-check is
    not a state change — bumping `updated_at` for one would push the board's
    "updated" column, and nightwatch's own grace window, forward every time
    this ran."""
    import time

    try:
        state, why, via = verdict_branch(rec, fallback_project,
                                         targets_for(rec))
    except Exception:
        return _f(rec, "delivery", "") or ""
    rec.delivery = state
    rec.delivery_note = why[:400]
    # The target that proved a MERGED answer; "" for every other state, so a
    # re-check that no longer proves it clears a stale value.
    rec.delivery_branch = via if state == MERGED else ""
    rec.delivery_at = time.time()
    return state
