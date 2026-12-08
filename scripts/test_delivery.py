#!/usr/bin/env python3
"""vori/delivery.py: did a finished task's work reach the integration branch?

The failure this guards: tasks that were reviewed and merged, and a board that
still announced each one as never delivered. Merging IS delivery, and nothing
recorded it.

No mocking git. Every fixture here is a real repository in a tempdir, built
with the same commands a person would use, because the whole point of this
predicate is what git actually reports — and the four answers are only
worth anything if the awkward ones (a cherry-pick that landed, a deleted
branch that did not) come back right.

Run:  python scripts/test_delivery.py
"""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import tempfile
from dataclasses import asdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Every durable path resolves through VORI_HOME (vori/storage/paths.py) —
# scratch, so nothing here can read or write the real store.
os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-delivery-test-")

from vori import delivery  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.tasks import TaskRecord, TaskStore, _from_dict  # noqa: E402

# The machine's own config decides what counts as an integration branch;
# this test is about the four answers, not about the config, so it pins the
# one branch every fixture below merges into.
CFG.JANITOR_INTEGRATION_BRANCHES = "main"

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def check_true(name: str, cond) -> None:
    check(name, bool(cond), True)


def _git(cwd: str, *argv: str) -> str:
    r = subprocess.run(["git", "-C", cwd, *argv], capture_output=True, text=True)
    assert r.returncode == 0, f"git {argv} in {cwd} failed: {r.stderr}"
    return r.stdout.strip()


def repo() -> str:
    """A real repository with one commit on `main`."""
    root = tempfile.mkdtemp(prefix="vori-delivery-repo-")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "delivery-test@example.invalid")
    _git(root, "config", "user.name", "delivery test")
    pathlib.Path(root, "base.txt").write_text("base\n")
    _git(root, "add", "base.txt")
    _git(root, "commit", "-q", "-m", "base")
    return root


def work(root: str, name: str) -> str:
    """One commit on `task/<name>` cut from `main`, left checked out on
    that branch. Returns the commit's sha — the record's `head_commit`."""
    _git(root, "checkout", "-q", "-B", f"task/{name}", "main")
    pathlib.Path(root, f"{name}.txt").write_text(f"{name}\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", f"{name}: a change")
    return _git(root, "rev-parse", "HEAD")


def on_main(root: str) -> None:
    _git(root, "checkout", "-q", "main")


def is_ancestor(root: str, sha: str, ref: str) -> bool:
    """Whether git itself says `sha` is reachable from `ref` — the assertion
    that keeps the two patch-equivalence cases below honest, so neither can
    quietly degrade into re-testing ancestry."""
    r = subprocess.run(["git", "-C", root, "merge-base", "--is-ancestor", sha, ref],
                       capture_output=True, text=True)
    assert r.returncode in (0, 1), r.stderr
    return r.returncode == 0


def rec(**fields):
    """A record with attributes, the shape `tasks.TaskRecord` has. The dict
    path `nightwatch` uses is exercised in test_nightwatch_delivery.py."""
    class _Rec:
        pass

    r = _Rec()
    for name in ("delivery", "delivery_note", "repo", "worktree_path",
                 "branch", "head_commit", "base_commit", "label"):
        setattr(r, name, "")
    for name in ("delivery_at", "done_at", "updated_at"):
        setattr(r, name, 0.0)
    for k, v in fields.items():
        setattr(r, k, v)
    return r


print("\n  the ordinary case: the work landed\n")

landed = repo()
head = work(landed, "landed")
on_main(landed)
_git(landed, "merge", "-q", "--no-ff", "-m", "merge task/landed", "task/landed")
state, why = delivery.verdict(rec(repo=landed, branch="task/landed", head_commit=head))
check("a merged branch reads merged", state, delivery.MERGED)
check_true("...and the sentence names the integration branch", "main" in why)

picked = repo()
head = work(picked, "picked")
on_main(picked)
# main moves on FIRST: cherry-pick has fast-forwarded by default since git
# 2.45, and without this the fixture would be measuring ancestry again.
pathlib.Path(picked, "later.txt").write_text("later\n")
_git(picked, "add", "-A")
_git(picked, "commit", "-q", "-m", "main moves on")
_git(picked, "cherry-pick", head)
check_true("(the cherry-picked commit really is not an ancestor of main)",
          not is_ancestor(picked, head, "main"))
state, why = delivery.verdict(rec(repo=picked, branch="task/picked", head_commit=head))
check("a cherry-pick that landed reads merged", state, delivery.MERGED)
check_true("...and says it landed by patch", "patch" in why)

squashed = repo()
head = work(squashed, "squashed")
on_main(squashed)
_git(squashed, "merge", "-q", "--squash", "task/squashed")
_git(squashed, "commit", "-q", "-m", "squash-merge task/squashed")
check_true("(nor is the squash-merged commit an ancestor of main)",
          not is_ancestor(squashed, head, "main"))
state, why = delivery.verdict(rec(repo=squashed, branch="task/squashed", head_commit=head))
check("a patch-identical squash reads merged", state, delivery.MERGED)

print("\n  the one answer that means something is owed\n")

stranded = repo()
head = work(stranded, "stranded")
on_main(stranded)
state, why = delivery.verdict(rec(repo=stranded, branch="task/stranded", head_commit=head))
check("a branch carrying unlanded commits reads unmerged", state, delivery.UNMERGED)
check_true("...and the sentence names the branch", "task/stranded" in why)
check_true("...and the branch it is missing from", "main" in why)

lost = repo()
head = work(lost, "lost")
on_main(lost)
_git(lost, "branch", "-q", "-D", "task/lost")
state, why = delivery.verdict(rec(repo=lost, branch="task/lost", head_commit=head))
check("a deleted branch nothing proves landed is UNKNOWN, never unmerged",
      state, delivery.UNKNOWN)

nothing = repo()
base = _git(nothing, "rev-parse", "HEAD")
_git(nothing, "checkout", "-q", "-b", "task/nothing", "main")
state, why = delivery.verdict(rec(repo=nothing, branch="task/nothing",
                                 head_commit=base, base_commit=base))
check("a branch that never moved produced nothing to deliver", state, delivery.EMPTY)

print("\n  the guard: UNMERGED only ever comes from the task's own repo\n")

elsewhere = repo()
state, why = delivery.verdict(rec(repo=elsewhere, branch="task/otherrepo",
                                 head_commit="f" * 40))
check("a repo that does not know the commit is UNKNOWN — the vori-server case",
      state, delivery.UNKNOWN)
check_true("...and says so rather than blaming the branch",
          "does not know commit" in why)

state, why = delivery.verdict(rec(repo="", branch="task/nowhere", head_commit="a" * 40),
                             fallback_project="/nonexistent/vori-project")
check("no reachable repository at all is UNKNOWN",
      state, delivery.UNKNOWN)
check_true("...and the sentence says it could not be checked",
          "no repository" in why)

state, why = delivery.verdict(rec(repo=elsewhere))
check("a record naming neither branch nor commit is UNKNOWN",
      state, delivery.UNKNOWN)

print("\n  which directory the check runs in\n")

live = repo()
head = work(live, "live")
on_main(live)
other = repo()
state, why = delivery.verdict(rec(worktree_path=live, repo=other,
                                  branch="task/live", head_commit=head))
check("a live worktree wins over the recorded repo", state, delivery.UNMERGED)

state, why = delivery.verdict(rec(worktree_path="/nonexistent/reaped-worktree",
                                  repo=live, branch="task/live", head_commit=head))
check("a reaped worktree falls back to the recorded repo", state, delivery.UNMERGED)

wt_parent = tempfile.mkdtemp(prefix="vori-delivery-wt-")
wt = os.path.join(wt_parent, "checkout")
_git(live, "worktree", "add", "-q", "-b", "task/inworktree", wt)
check("repo_root_of folds a worktree's .git back to the repository",
      os.path.realpath(delivery.repo_root_of(wt)), os.path.realpath(live))
check("repo_root_of on a directory that is not a checkout is empty",
      delivery.repo_root_of(tempfile.mkdtemp()), "")

print("\n  done_at is proof, and only with something behind it\n")

proof = repo()
state, why = delivery.verdict(rec(repo=proof, done_at=1_700_000_000.0,
                                  branch="task/x", head_commit="b" * 40))
check("done_at alone settles it — no git call, even for an unknown commit",
      state, delivery.MERGED)
check_true("...and the sentence names the janitor as the source",
          "janitor" in why)

state, why = delivery.verdict(rec(repo=proof, done_at=1_700_000_000.0))
check("done_at with neither branch nor commit proves nothing",
      state, delivery.UNKNOWN)

print("\n  the integration-branch list can never be empty\n")

saved = CFG.JANITOR_INTEGRATION_BRANCHES
CFG.JANITOR_INTEGRATION_BRANCHES = ""
check("an empty config falls back to main, never to 'nothing is delivered'",
      delivery.integration_branches(), ("main",))
CFG.JANITOR_INTEGRATION_BRANCHES = " trunk , release "
check("a configured list is split and trimmed",
      delivery.integration_branches(), ("trunk", "release"))
CFG.JANITOR_INTEGRATION_BRANCHES = saved

print("\n  stamp: the one write, and what it must not disturb\n")

stamped = repo()
head = work(stamped, "stamped")
on_main(stamped)
r = rec(repo=stamped, branch="task/stamped", head_commit=head, updated_at=111.0)
check("stamp returns the verdict", delivery.stamp(r), delivery.UNMERGED)
check("...and writes it onto the record", r.delivery, delivery.UNMERGED)
check_true("...with the sentence that produced it", "task/stamped" in r.delivery_note)
check_true("...and its own clock", r.delivery_at > 0)
check("...without touching updated_at: a re-check is not a state change",
      r.updated_at, 111.0)

real_git = delivery._git
delivery._git = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("git exploded"))
try:
    r = rec(repo=stamped, branch="task/stamped", head_commit=head, delivery="merged")
    check("a git failure leaves the previous verdict standing",
          (delivery.stamp(r), r.delivery), ("merged", "merged"))
finally:
    delivery._git = real_git

print("\n  the fields have to survive the disk, not just the object\n")

store = TaskStore(tempfile.mkdtemp(prefix="vori-delivery-store-"))
saved_rec = TaskRecord(label="roundtrip", delivery="unmerged",
                       delivery_note="still on its branch", delivery_at=5.0,
                       repo="/tmp/somewhere")
store.save(saved_rec, touch=False)
back = {r.label: r for r in store.all()}["roundtrip"]
check("delivery round-trips through the store",
      (back.delivery, back.delivery_note, back.delivery_at, back.repo),
      ("unmerged", "still on its branch", 5.0, "/tmp/somewhere"))
check("...and asdict carries them, which is how they reach the browser",
      {k: asdict(back)[k] for k in ("delivery", "delivery_note", "repo")},
      {"delivery": "unmerged", "delivery_note": "still on its branch",
       "repo": "/tmp/somewhere"})
check("...and a record written before this field existed still loads",
      _from_dict({"label": "legacy", "status": "finished"}).delivery, "")

print("\n  the door a person actually uses: taskctl delivery [<label>]\n")

from vori import taskctl  # noqa: E402
from vori import workers  # noqa: E402

captured: list[dict] = []
taskctl.request = lambda payload, **kw: (captured.append(payload) or {"ok": True})
taskctl.main(["delivery"])
check("bare `delivery` asks for the whole list", captured[-1], {"verb": "delivery"})
taskctl.main(["delivery", "stranded"])
check("`delivery <label>` names one task", captured[-1],
      {"verb": "delivery", "label": "stranded"})

pool_repo = repo()
pool_head = work(pool_repo, "pooljob")
on_main(pool_repo)
pool_store = TaskStore(tempfile.mkdtemp(prefix="vori-delivery-pool-"))
pool_store.save(TaskRecord(label="pooljob", status="finished", repo=pool_repo,
                           branch="task/pooljob", head_commit=pool_head),
                touch=False)
pool = workers.WorkerPool(on_event=lambda *a: None, store=pool_store)

one = pool.delivery_report("pooljob")
check("one label is checked live, not read off the record",
      (one["ok"], one["delivery"]), (True, delivery.UNMERGED))
check("...and the answer is persisted for the board and the watcher",
      pool_store.load("pooljob").delivery, delivery.UNMERGED)
check("...naming the branch that is owed", one["branch"], "task/pooljob")

summary = pool.delivery_report()
check("the whole-registry path lists the stranded one",
      [r["label"] for r in summary["rows"]], ["pooljob"])
check("...and counts it", summary["counts"].get(delivery.UNMERGED), 1)

missing = pool.delivery_report("nosuchtask")
check("an unknown label refuses in words, it does not invent one",
      (missing["ok"], missing["error"]), (False, "no task 'nosuchtask'"))

print("\n  B1: merged into the lane's base branch, and which branch proved it\n")

rel = repo()
_git(rel, "checkout", "-q", "-b", "task/release04", "main")
head_r = work(rel, "relwork")
_git(rel, "checkout", "-q", "task/release04")
_git(rel, "merge", "-q", "--no-ff", "-m", "merge relwork", "task/relwork")
r1 = rec(repo=rel, branch="task/relwork", head_commit=head_r,
         base_branch="task/release04")
check("stamp checks the lane's base branch: merged into release reads merged",
      delivery.stamp(r1), delivery.MERGED)
check("...and records the branch that proved it", r1.delivery_branch,
      "task/release04")
check("without a base branch the same record is unmerged (bare verdict)",
      delivery.verdict(rec(repo=rel, branch="task/relwork",
                           head_commit=head_r))[0], delivery.UNMERGED)

_git(rel, "checkout", "-q", "main")
_git(rel, "merge", "-q", "--no-ff", "-m", "merge relwork to main",
     "task/relwork")
r2 = rec(repo=rel, branch="task/relwork", head_commit=head_r,
         base_branch="task/release04")
delivery.stamp(r2)
check("merged into main as well: main is the branch named",
      r2.delivery_branch, "main")

unm = repo()
_git(unm, "branch", "task/release04", "main")
head_u = work(unm, "stranded")
r3 = rec(repo=unm, branch="task/stranded", head_commit=head_u,
         base_branch="task/release04")
check("unmerged stays unmerged with a base branch",
      delivery.stamp(r3), delivery.UNMERGED)
check("...with no delivery_branch", r3.delivery_branch, "")

r4 = rec(repo=rel, branch="task/relwork", head_commit="0" * 40,
         base_branch="task/release04")
check("wrong repo is still unknown, never unmerged",
      delivery.stamp(r4), delivery.UNKNOWN)

# DELIVERY_RELEASE_BRANCHES: a lane cut from main, landed in a release branch
rb = repo()
head_b = work(rb, "fromrel")
_git(rb, "checkout", "-q", "-b", "release-x", "main")
_git(rb, "merge", "-q", "--no-ff", "-m", "m", "task/fromrel")
r5 = rec(repo=rb, branch="task/fromrel", head_commit=head_b)
check("a release branch not in the config does not prove it",
      delivery.stamp(r5), delivery.UNMERGED)
CFG.DELIVERY_RELEASE_BRANCHES = "release-x"
check("DELIVERY_RELEASE_BRANCHES widens the targets",
      delivery.stamp(r5), delivery.MERGED)
check("...naming it", r5.delivery_branch, "release-x")
CFG.DELIVERY_RELEASE_BRANCHES = ""

# janitor re-ask: release-merged verdicts are not settled
from vori import janitor  # noqa: E402
check("merged to release is re-askable",
      janitor._merged_to_release(rec(delivery="merged",
                                     delivery_branch="task/release04")), True)
check("merged to main is settled",
      janitor._merged_to_release(rec(delivery="merged",
                                     delivery_branch="main")), False)
check("merged with no recorded branch is settled",
      janitor._merged_to_release(rec(delivery="merged")), False)

rs_store = TaskStore(tempfile.mkdtemp(prefix="vori-delivery-reask-"))
rs_store.save(TaskRecord(label="reask", status="finished", repo=rel,
                         branch="task/relwork", head_commit=head_r,
                         base_branch="task/release04", delivery="merged",
                         delivery_branch="task/release04",
                         delivery_at=1.0), touch=False)
rs_store.save(TaskRecord(label="settled", status="finished", repo=rel,
                         branch="task/relwork", head_commit=head_r,
                         delivery="merged", delivery_branch="main",
                         delivery_at=1.0), touch=False)
got = janitor.refresh_delivery(rs_store, rel)
check("refresh re-asks only the release-merged record", got["checked"], 1)
check("...and it moved to main once the release landed",
      rs_store.load("reask").delivery_branch, "main")

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
