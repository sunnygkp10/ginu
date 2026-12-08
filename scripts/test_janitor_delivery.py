#!/usr/bin/env python3
"""The janitor's delivery sweep, and the proof the reap writes.

`refresh_delivery` exists because the answer genuinely moves: a branch can
be merged by hand an hour after the task ended, and nothing inside vori
gets an event for that. So the question is re-asked on a bounded clock —
stalest first, no more than a handful per pass, and never for a record
whose verdict is already settled (work that has landed cannot un-land).
The other half is `done_event`, which records where a reaped task's work
ended up. It takes the proof the reaper actually performed and writes THAT;
with no proof offered it asks git and writes whatever git says, including
"still unmerged". It used to assert MERGED unconditionally, on the reasoning
that the caller must have proved it — and one caller, the vanished-worktree
path, had proved nothing but that a directory was absent.

Run:  python scripts/test_janitor_delivery.py
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-janitor-delivery-test-")

from vori import delivery, janitor, review_queue, tasklog, tasks  # noqa: E402
from vori.config import CFG  # noqa: E402

# The sweep's writes go through TaskStore.save, which appends every status
# change to tasklog.PATH (default ~/.vori/task-log.jsonl) — scratch, so the
# fixture labels below never land in the real log.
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


def check_true(name: str, cond) -> None:
    check(name, bool(cond), True)


def _git(cwd: str, *argv: str) -> str:
    r = subprocess.run(["git", "-C", cwd, *argv], capture_output=True, text=True)
    assert r.returncode == 0, f"git {argv} in {cwd} failed: {r.stderr}"
    return r.stdout.strip()


def project_with(name: str) -> tuple[str, str]:
    """A real repository whose branch `task/<name>` carries one unmerged
    commit — (repo path, branch head)."""
    root = tempfile.mkdtemp(prefix="vori-janitor-delivery-repo-")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "janitor-test@example.invalid")
    _git(root, "config", "user.name", "janitor test")
    pathlib.Path(root, "base.txt").write_text("base\n")
    _git(root, "add", "base.txt")
    _git(root, "commit", "-q", "-m", "base")
    _git(root, "checkout", "-q", "-b", f"task/{name}", "main")
    pathlib.Path(root, f"{name}.txt").write_text(f"{name}\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", f"{name}: a change")
    head = _git(root, "rev-parse", "HEAD")
    _git(root, "checkout", "-q", "main")
    return root, head


def new_store() -> tasks.TaskStore:
    return tasks.TaskStore(root=tempfile.mkdtemp(prefix="vori-janitor-store-"))


def saved(store: tasks.TaskStore, **fields) -> tasks.TaskRecord:
    fields.setdefault("status", tasks.FINISHED)
    rec = tasks.TaskRecord(**fields)
    store.save(rec, touch=False)
    return rec


def delivery_rows() -> list[dict]:
    if not os.path.exists(tasklog.PATH):
        return []
    with open(tasklog.PATH) as f:
        return [json.loads(ln) for ln in f
                if ln.strip() and '"delivery"' in ln]


print("\n  only the records whose answer could have moved\n")

repo, head = project_with("stranded")
store = new_store()
saved(store, label="stranded", branch="task/stranded", head_commit=head)
saved(store, label="settled", delivery=delivery.MERGED, delivery_at=1.0)
saved(store, label="still-running", status=tasks.RUNNING, branch="task/stranded",
      head_commit=head)
saved(store, label="live-one", branch="task/stranded", head_commit=head)

result = janitor.refresh_delivery(store, project=repo, live={"live-one"})
by_label = {r.label: r for r in store.all()}
check("one record was due", result["checked"], 1)
check("the terminal record with an unlanded branch is the one checked",
      by_label["stranded"].delivery, delivery.UNMERGED)
check_true("...and its sentence names the branch",
           "task/stranded" in by_label["stranded"].delivery_note)
check("a settled verdict is never re-asked",
      by_label["settled"].delivery_at, 1.0)
check("an open task is not asked at all", by_label["still-running"].delivery, "")
check("a live label is skipped even though it is terminal",
      by_label["live-one"].delivery, "")

print("\n  a verdict is not a state change\n")

store2 = new_store()
saved(store2, label="untouched", branch="task/stranded", head_commit=head,
            updated_at=111.0)
before_updated = store2.load("untouched").updated_at
janitor.refresh_delivery(store2, project=repo)
after = store2.load("untouched")
check("the verdict reached disk", after.delivery, delivery.UNMERGED)
check("...and updated_at did not move", (before_updated, after.updated_at),
      (111.0, 111.0))

print("\n  the clock: unmerged sooner, everything else later\n")

now = time.time()
store3 = new_store()
saved(store3, label="just-asked", branch="task/stranded", head_commit=head,
      delivery=delivery.UNMERGED, delivery_at=now - 30)
saved(store3, label="asked-a-while-ago", branch="task/stranded", head_commit=head,
      delivery=delivery.UNMERGED, delivery_at=now - 200)
saved(store3, label="unknown-and-fresh", branch="task/stranded", head_commit=head,
      delivery=delivery.UNKNOWN, delivery_at=now - 200)
saved(store3, label="unknown-and-stale", branch="task/stranded", head_commit=head,
      delivery=delivery.UNKNOWN, delivery_at=now - 3000)
result3 = janitor.refresh_delivery(store3, project=repo)
by3 = {r.label: r for r in store3.all()}
check("an unmerged verdict inside its interval waits", by3["just-asked"].delivery_at,
      now - 30)
check_true("...and past it is asked again",
           by3["asked-a-while-ago"].delivery_at > now)
check("an unproven answer is not re-asked on the unmerged clock",
      by3["unknown-and-fresh"].delivery_at, now - 200)
check_true("...but does get asked once it is stale",
           by3["unknown-and-stale"].delivery_at > now)
check("two of the four were due", result3["checked"], 2)

print("\n  bounded, and stalest first\n")

store4 = new_store()
for i in range(4):
    # No repo, no branch: the verdict is UNKNOWN every time, so the thing
    # this measures is which records the pass spends its budget on.
    saved(store4, label=f"q{i}", delivery_at=float(i + 1))
janitor.refresh_delivery(store4, project=repo, limit=2)
by4 = {r.label: r for r in store4.all()}
check("the two stalest were asked, the two freshest left alone",
      [by4["q0"].delivery_at > 1.0, by4["q1"].delivery_at > 1.0,
       by4["q2"].delivery_at, by4["q3"].delivery_at],
      [True, True, 3.0, 4.0])

print("\n  the log gets a row only when the answer changed\n")

already = len(delivery_rows())
store5 = new_store()
saved(store5, label="logged-once", branch="task/stranded", head_commit=head)
janitor.refresh_delivery(store5, project=repo)
first = delivery_rows()[already:]
check("a first verdict is logged", [r["label"] for r in first], ["logged-once"])
check("...with both ends of the change",
      (first[0]["from"], first[0]["to"]), ("", delivery.UNMERGED))

# Make it due again by hand rather than by waiting: the point of the second
# pass is to be genuinely re-asked and still have nothing new to say.
aged = store5.load("logged-once")
aged.delivery_at = 0.0
store5.save(aged, touch=False)
janitor.refresh_delivery(store5, project=repo)
check_true("...and the second pass really did re-ask it",
           store5.load("logged-once").delivery_at > 0)
check("a re-ask that learned nothing new is not logged again",
      len(delivery_rows()), already + 1)

print("\n  the reap's own proof is written before done_at\n")

# The proof the reaper performed, in the words of the check that performed
# it (`janitor.branch_disposition`). done_event used to hardcode MERGED and
# the sentence "the janitor reaped this after proving the branch merged"
# whatever the caller had actually done — and the vanished-worktree path
# could reach it having proved nothing. Now the caller hands
# over its own sentence, and a caller with no proof gets no claim.
repo_d, head_d = project_with("reaped")
_git(repo_d, "merge", "-q", "task/reaped")       # it really did land
rec = tasks.TaskRecord(label="reaped", status=tasks.FINISHED,
                       branch="task/reaped", head_commit=head_d,
                       repo=repo_d, harvest_note="did the thing")
proof = f"task/reaped is reachable from main in {repo_d}"
janitor.done_event(rec, merged_note=proof, repo=repo_d)
check("done_event records MERGED when the caller proved it", rec.delivery,
      delivery.MERGED)
check("...in the caller's own words, naming the branch and the repository",
      rec.delivery_note, proof)
check_true("...on the same clock as done_at",
           rec.delivery_at > 0 and rec.done_at > 0)
check("...and a second call changes nothing",
      (janitor.done_event(rec), rec.delivery), (None, delivery.MERGED))

print("\n  the run-once guard is reaped_at, not done_at\n")

# Two facts that used to share one field: "this function has run"
# (`reaped_at`) and "the reaper proved delivery and cleaned up" (`done_at`,
# which `delivery.verdict` short-circuits on). Split in unified-state §9.2.
check_true("reaped_at is set by the reap",
           rec.reaped_at > 0)
check_true("...at the TOP of the body, before done_at at the bottom",
           rec.reaped_at <= rec.done_at)

# The guard is the NEW field, on its own. Old guard: done_at. A record with
# reaped_at and no done_at would have sailed straight through it.
half = tasks.TaskRecord(label="halfreaped", status=tasks.FINISHED,
                        harvest_note="did the thing",
                        reaped_at=time.time() - 60, done_at=0.0)
janitor.done_event(half)
check("REFUSES on reaped_at alone, with done_at still 0", half.done_at, 0.0)
check_true("...and writes no delivery verdict on the way past",
           half.delivery == "")

# ...and the legacy arm. Every record reaped before `reaped_at` existed
# carries done_at with reaped_at == 0, and §9.4 backfills nothing. If the
# guard were reaped_at ALONE, all of them would re-run — and a second run
# is not harmless: it rewrites closed_at/closed_note to "merged and
# reaped", destroying a note a person actually wrote.
legacy = tasks.TaskRecord(label="prer9", status=tasks.FINISHED,
                          harvest_note="did the thing",
                          done_at=time.time() - 3600, reaped_at=0.0,
                          closed_at=time.time() - 1800,
                          closed_note="checked it by hand, needs a follow-up")
was_done_at, was_note = legacy.done_at, legacy.closed_note
janitor.done_event(legacy)
check("REFUSES on a pre-reaped_at record (done_at, no reaped_at)",
      legacy.done_at, was_done_at)
check("...so a person's own close note is not overwritten",
      legacy.closed_note, was_note)
check("...and reaped_at is NOT invented for it either", legacy.reaped_at, 0.0)

# No proof offered, and the branch genuinely has not landed: the record must
# say what git says, not what the reap would like to be true.
repo_u, head_u = project_with("unproved")
unproved = tasks.TaskRecord(label="unproved", status=tasks.FINISHED,
                            branch="task/unproved", head_commit=head_u,
                            repo=repo_u, harvest_note="did the thing")
janitor.done_event(unproved)
check("done_event with no proof claims no merge", unproved.delivery,
      delivery.UNMERGED)
check_true("...and says which branch is still carrying the work",
           "task/unproved" in unproved.delivery_note)

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
