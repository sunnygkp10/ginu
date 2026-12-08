#!/usr/bin/env python3
"""vori/nightwatch.py's fourth signal: a terminal task whose work is still
stranded on its branch.
Pinned at the behaviour boundary. The signal used to fire on any terminal
record nobody had
opened or closed — which meant tasks that had been reviewed and merged hours
earlier were each announced as "never
delivered". Merging IS delivery, so the nudge now asks git: it fires only
for a branch that genuinely still carries commits no integration branch
has, and it goes quiet — not loud — for every answer it cannot prove.

Nothing here reads `entry["reported"]["undelivered"]` or any other internal
flag directly; every assertion is on what `run_tick` actually reports. The
repositories are real ones in a tempdir: a fixture that cannot tell merged
from stranded would pass this file while failing the man on the board.

    python scripts/test_nightwatch_delivery.py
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

os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-nightwatch-delivery-test-")

from vori import nightwatch as nw  # noqa: E402
from vori.config import CFG  # noqa: E402

# The machine's own config decides what counts as an integration branch.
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


def stranded_repo(name: str) -> tuple[str, str]:
    """A repository with branch `task/<name>` one commit ahead of `main`
    and NOT merged — (repo path, the branch head commit)."""
    root = tempfile.mkdtemp(prefix="vori-nw-delivery-repo-")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "nightwatch-test@example.invalid")
    _git(root, "config", "user.name", "nightwatch test")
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


def scratch_dir() -> str:
    return tempfile.mkdtemp()


def write_record(directory: str, label: str, **fields) -> str:
    path = os.path.join(directory, f"{label}.json")
    rec = {"label": label, "status": "finished", "pid": 0, "spawned_at": 0.0,
          "updated_at": 0.0, "seen_at": 0.0, "closed_at": 0.0,
          "transcript_path": "", "worktree_path": "", **fields}
    with open(path, "w") as f:
        json.dump(rec, f)
    return path


class Reports:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def __call__(self, label: str, text: str) -> None:
        self.calls.append((label, text))

    def labels(self) -> list[str]:
        return [label for label, _ in self.calls]


now = 1_000_000.0
past_grace = now - nw.DEFAULT_UNDELIVERED_S - 10

print("\n  a terminal task whose branch never landed\n")

tasks_a = scratch_dir()
repo_a, head_a = stranded_repo("stranded")
write_record(tasks_a, "stranded", status="finished", updated_at=now - 100,
             repo=repo_a, branch="task/stranded", head_commit=head_a)

reports = Reports()
state = nw.run_tick(now, tasks_a, scratch_dir(), {}, {}, report_fn=reports)
check("still inside the grace window: no report yet", reports.calls, [])

reports2 = Reports()
state = nw.run_tick(now + nw.DEFAULT_UNDELIVERED_S + 10, tasks_a, scratch_dir(),
                    state, {}, report_fn=reports2)
check("past the grace window: exactly one line", len(reports2.calls), 1)
check("...and it's about the stranded task", reports2.labels(), ["stranded"])
check_true("the line names the label", "stranded" in reports2.calls[0][1])
check_true("...names the branch it is stuck on",
           "task/stranded" in reports2.calls[0][1])
check_true("...and names what it has not reached",
           "main" in reports2.calls[0][1])

reports3 = Reports()
state = nw.run_tick(now + nw.DEFAULT_UNDELIVERED_S + 40, tasks_a, scratch_dir(),
                    state, {}, report_fn=reports3)
check("same unresolved task next tick: not reported again", reports3.calls, [])

print("\n  the four false alarms: merged work says nothing\n")

tasks_merged = scratch_dir()
repo_m, head_m = stranded_repo("landed")
_git(repo_m, "merge", "-q", "--no-ff", "-m", "merge task/landed", "task/landed")
write_record(tasks_merged, "testscratch", status="finished", updated_at=past_grace,
             repo=repo_m, branch="task/landed", head_commit=head_m)
reports_merged = Reports()
nw.run_tick(now, tasks_merged, scratch_dir(), {}, {}, report_fn=reports_merged)
check("a merged branch is delivered: no report at all", reports_merged.calls, [])

tasks_j = scratch_dir()
write_record(tasks_j, "distverify8", status="finished",
             updated_at=past_grace, done_at=now - 5000.0,
             branch="task/distverify8", head_commit="c" * 40)
reports_j = Reports()
nw.run_tick(now, tasks_j, scratch_dir(), {}, {}, report_fn=reports_j)
check("the janitor's own reap (done_at) settles it with no git call",
      reports_j.calls, [])

print("\n  and neither does an answer that could not be told\n")

tasks_k = scratch_dir()
write_record(tasks_k, "nobranch", status="finished", updated_at=past_grace)
reports_k = Reports()
nw.run_tick(now, tasks_k, scratch_dir(), {}, {}, report_fn=reports_k)
check("a record with no branch and no commit is silent, not accused",
      reports_k.calls, [])

tasks_l = scratch_dir()
wrong_repo, _ = stranded_repo("other")
write_record(tasks_l, "onbverify56", status="finished", updated_at=past_grace,
             repo=wrong_repo, branch="task/onbverify56", head_commit="d" * 40)
reports_l = Reports()
nw.run_tick(now, tasks_l, scratch_dir(), {}, {}, report_fn=reports_l)
check("a repo that does not know the commit is silent — the wrong-repo case",
      reports_l.calls, [])

print("\n  a task someone actually opened or closed stays silent\n")

tasks_b = scratch_dir()
write_record(tasks_b, "splitfix", status="finished",
             updated_at=past_grace, seen_at=now - 5)
reports4 = Reports()
nw.run_tick(now, tasks_b, scratch_dir(), {}, {}, report_fn=reports4)
check("seen_at alone is enough evidence: no report", reports4.calls, [])

tasks_c = scratch_dir()
write_record(tasks_c, "splitfix2", status="finished",
             updated_at=past_grace, closed_at=now - 5)
reports5 = Reports()
nw.run_tick(now, tasks_c, scratch_dir(), {}, {}, report_fn=reports5)
check("closed_at alone is enough evidence: no report", reports5.calls, [])

print("\n  a merge the person does by hand silences it — the whole point\n")

tasks_m = scratch_dir()
repo_n, head_n = stranded_repo("mergedlater")
write_record(tasks_m, "mergedlater", status="finished", updated_at=past_grace,
             repo=repo_n, branch="task/mergedlater", head_commit=head_n)
reports_m1 = Reports()
nw.run_tick(now, tasks_m, scratch_dir(), {}, {}, report_fn=reports_m1)
check("before the merge: it is named", reports_m1.labels(), ["mergedlater"])

_git(repo_n, "merge", "-q", "--no-ff", "-m", "merge task/mergedlater", "task/mergedlater")
reports_m2 = Reports()
# A fresh state: the watcher remembers its last verdict for a few minutes,
# and a restarted watcher is exactly the case where this used to keep
# nagging about work that had already landed.
nw.run_tick(now + nw.DEFAULT_UNDELIVERED_S + 60, tasks_m, scratch_dir(), {},
            {}, report_fn=reports_m2)
check("after the merge, hand-made and hours late: silent", reports_m2.calls, [])

print("\n  failed and cancelled carry the same signal; a live task never does\n")

tasks_d = scratch_dir()
repo_d, head_d = stranded_repo("failedtask")
write_record(tasks_d, "failedtask", status="failed",
             updated_at=past_grace, repo=repo_d, branch="task/failedtask",
             head_commit=head_d)
reports6 = Reports()
nw.run_tick(now, tasks_d, scratch_dir(), {}, {}, report_fn=reports6)
check("an unacknowledged failure with work stranded is reported too",
      reports6.labels(), ["failedtask"])

tasks_e = scratch_dir()
repo_e, head_e = stranded_repo("cancelledtask")
write_record(tasks_e, "cancelledtask", status="cancelled",
             updated_at=past_grace, repo=repo_e, branch="task/cancelledtask",
             head_commit=head_e)
reports7 = Reports()
nw.run_tick(now, tasks_e, scratch_dir(), {}, {}, report_fn=reports7)
check("an unacknowledged cancellation with work stranded is reported too",
      reports7.labels(), ["cancelledtask"])

tasks_f = scratch_dir()
write_record(tasks_f, "stillgoing", status="running", pid=os.getpid(),
             spawned_at=past_grace)
reports8 = Reports()
nw.run_tick(now, tasks_f, scratch_dir(), {}, {}, report_fn=reports8)
check("a live task never trips the undelivered signal",
      any("delivered" in t for _, t in reports8.calls), False)

print("\n  a task already past grace when the watcher first sees it fires once\n")

tasks_g = scratch_dir()
repo_g, head_g = stranded_repo("restartedwatcher")
write_record(tasks_g, "restartedwatcher", status="finished",
             updated_at=past_grace, repo=repo_g, branch="task/restartedwatcher",
             head_commit=head_g)
reports9 = Reports()
nw.run_tick(now, tasks_g, scratch_dir(), {}, {}, report_fn=reports9)
check_true("reported on the very first tick, already past the window",
           reports9.calls)
check("exactly one line, not one per signal", len(reports9.calls), 1)

print("\n  a queue reminder cancelled before it ever ran has no news to deliver\n")

tasks_h = scratch_dir()
write_record(tasks_h, "queuereminder", status="cancelled",
             updated_at=past_grace, pid=0, spawned_at=0.0, worktree_path="",
             queued_at=now - 5000)
reports10 = Reports()
nw.run_tick(now, tasks_h, scratch_dir(), {}, {}, report_fn=reports10)
check("a was_never_born record never trips signal 4", reports10.calls, [])


# ---------------------------------------------------------------------------
# Part A: the pending readback (design A.3). The watcher has always parked a
# notice to `pending.md` when the socket was unreachable; until this, nothing
# ever read it back.
# ---------------------------------------------------------------------------

print("\n  take_pending: rename first, parse second, rotate to five\n")

_pend_dir = scratch_dir()
_pend = os.path.join(_pend_dir, "pending.md")

check("nothing parked reads back empty, with no consumed path",
      nw.take_pending(_pend), ([], ""))

nw._append_pending("orphan1", "the 'orphan1' task looks orphaned.", _pend)
nw._append_pending("stalled2", "no progress for 20m.", _pend)
nw._append_pending("chainx", "chain 'chainx' stalled.", _pend)
check("three parked lines are on disk", nw.pending_count(_pend), 3)

rows, consumed = nw.take_pending(_pend)
check("three rows parsed back", len(rows), 3)
check("labels survive the round trip", [r["label"] for r in rows],
      ["orphan1", "stalled2", "chainx"])
check("text survives without the bullet or the stamp", rows[1]["text"],
      "no progress for 20m.")
check_true("the stamp parses to a real epoch, local time",
           rows[0]["at"] and abs(rows[0]["at"] - time.time()) < 120)
check("pending.md is gone — consumed, not copied",
      os.path.exists(_pend), False)
check_true("...renamed to a .read spool", consumed.endswith(".read")
           and os.path.exists(consumed))
check("a second call finds nothing — nothing is ever consumed twice",
      nw.take_pending(_pend), ([], ""))

# A line that does not match the writer's shape is KEPT, undated and
# unlabelled — the file only exists because something already went wrong,
# so discarding what it holds is the one wrong answer.
with open(_pend, "w") as fh:
    fh.write("- 2026-09-20 03:14:15 — [good] a well-formed line\n")
    fh.write("something a hand-edit left behind\n")
rows, _ = nw.take_pending(_pend)
check("a malformed line is kept, not dropped", len(rows), 2)
check("...undated", rows[1]["at"], None)
check("...and unlabelled rather than mislabelled", rows[1]["label"], "")

# Rotation. Six stale spools plus the one this call makes would be seven.
for i in range(6):
    with open(os.path.join(_pend_dir, f"pending.md.2026091{i}T000000.read"), "w") as fh:
        fh.write("- 2026-09-1%d 00:00:00 — [old] stale\n" % i)
nw._append_pending("fresh", "one more", _pend)
nw.take_pending(_pend)
_spools = [n for n in os.listdir(_pend_dir)
           if n.startswith("pending.md.") and n.endswith(".read")]
check("consumed spools are rotated to five", len(_spools), nw.PENDING_KEEP_READ)
check_true("...keeping the newest", max(_spools) >= "pending.md.20260915T000000.read")

print("\n  status names the parked backlog\n")

_st_dir = scratch_dir()
os.environ["VORI_HOME"] = _st_dir
check("a clean directory says nothing about pending",
      "pending:" in nw.status_report({}, {}), False)
nw._append_pending("parked1", "one", None)
nw._append_pending("parked2", "two", None)
check("two parked notices are named in status",
      "pending: 2 parked notice(s)" in nw.status_report({}, {}), True)
check("...and beside a registered task too",
      "pending: 2 parked notice(s)" in nw.status_report(
          {"solo": {}}, {"solo": {}}), True)


# -- swapstall F5: the muted driving door must not hold work orders ---------
print("\nF5: owned-work lines reach the model through a self-mute")
from vori import outbound  # noqa: E402
from vori.session import VoiceSession  # noqa: E402

CFG.INCOGNITO = True
for _tag, _ref in (("nightwatch:owned:design-system", "owned_work"),
                   ("nightwatch:stream:design-system", "")):
    _sess = VoiceSession(no_ears=True)
    _sess._pacing._unanswered = 2        # muted, not paused
    _got: list = []
    _sess._deliver_outbound = lambda item, silent=False, _g=_got: _g.append(
        (item.tag, silent))
    _sess._outbound.push("you own design-system; nothing runs under it",
                         source=outbound.REPORT, via_model=True, ttl=0.0,
                         tag=_tag, ref=_ref)
    _taken = _sess._deliver_driving_item()
    check(f"{_tag} is delivered while muted", _taken, True)
    check(f"...silently, because it is for the model", _got, [(_tag, True)])
    check(f"...and costs no pacing", _sess._pacing._unanswered, 2)

_sess = VoiceSession(no_ears=True)
_sess._pacing._unanswered = 2
_sess._deliver_outbound = lambda item, silent=False: None
_sess._outbound.push("ds11 finished 10m ago and has not reached main",
                     source=outbound.REPORT, via_model=True, ttl=0.0,
                     tag="nightwatch:ds11")
check("control: an ordinary watcher line is still held while muted",
      _sess._deliver_driving_item(), False)


print("\n  swapstall F11: delivered means reaching the branch the lane was "
      "cut for\n")


def release_repo(name: str, *, merge_into_release: bool) -> tuple[str, str]:
    """`main`, a `task/release04` cut from it, and `task/<name>` cut from
    release04 — one commit ahead; optionally merged into release04 only."""
    root = tempfile.mkdtemp(prefix="vori-nw-release-repo-")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "nightwatch-test@example.invalid")
    _git(root, "config", "user.name", "nightwatch test")
    pathlib.Path(root, "base.txt").write_text("base\n")
    _git(root, "add", "base.txt")
    _git(root, "commit", "-q", "-m", "base")
    _git(root, "checkout", "-q", "-b", "task/release04", "main")
    _git(root, "checkout", "-q", "-b", f"task/{name}", "task/release04")
    pathlib.Path(root, f"{name}.txt").write_text(f"{name}\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", f"{name}: a change")
    head = _git(root, "rev-parse", "HEAD")
    _git(root, "checkout", "-q", "task/release04")
    if merge_into_release:
        _git(root, "merge", "-q", "--no-ff", "-m", f"merge {name}",
             f"task/{name}")
    _git(root, "checkout", "-q", "main")
    return root, head


tasks_r = scratch_dir()
repo_r, head_r = release_repo("ds11", merge_into_release=True)
write_record(tasks_r, "ds11", status="finished", updated_at=past_grace,
             repo=repo_r, branch="task/ds11", head_commit=head_r,
             base_branch="task/release04")
reports_r = Reports()
nw.run_tick(now, tasks_r, scratch_dir(), {}, {}, report_fn=reports_r)
check("merged into the release branch it was cut from: no 'not reached main'",
      reports_r.calls, [])

tasks_r2 = scratch_dir()
repo_r2, head_r2 = release_repo("ds12", merge_into_release=False)
write_record(tasks_r2, "ds12", status="finished", updated_at=past_grace,
             repo=repo_r2, branch="task/ds12", head_commit=head_r2,
             base_branch="task/release04")
reports_r2 = Reports()
nw.run_tick(now, tasks_r2, scratch_dir(), {}, {}, report_fn=reports_r2)
check("control: not merged into either branch is still reported",
      reports_r2.labels(), ["ds12"])
check_true("...and the line says what it has not reached",
           "task/release04" in reports_r2.calls[0][1])

tasks_r3 = scratch_dir()
repo_r3, head_r3 = release_repo("ds13", merge_into_release=True)
write_record(tasks_r3, "ds13", status="finished", updated_at=past_grace,
             repo=repo_r3, branch="task/ds13", head_commit=head_r3)
reports_r3 = Reports()
nw.run_tick(now, tasks_r3, scratch_dir(), {}, {}, report_fn=reports_r3)
check("control: a record that names no base branch is judged against main",
      reports_r3.labels(), ["ds13"])

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
