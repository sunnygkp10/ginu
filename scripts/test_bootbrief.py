#!/usr/bin/env python3
"""The boot brief (session-continuity design.md §A.2): a pure composition of
three bands — wants-the user, running, landed — over fixture records and fixture
streams. No vault, no disk: `compose_boot_brief` takes everything it needs
as arguments, so these fixtures ARE the four readers it would otherwise be
handed at boot.

Run:  python scripts/test_bootbrief.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import bootbrief, tasks                                  # noqa: E402
from vori.streams import Stream                                    # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def rec(label, **kw) -> tasks.TaskRecord:
    return tasks.TaskRecord(label=label, **kw)


def stream(slug, name="", kind="loose", project="", state="owned",
          owned_at=0.0) -> Stream:
    return Stream(name=name or slug, slug=slug, kind=kind, project=project,
                 state=state, owned_at=owned_at, parked_at=0.0, body="")


VIEW_EMPTY = {"products": [], "projects": [], "active": "", "streams": []}
BOUNDARY_EMPTY: dict = {}


print("\n  the empty case (Verify 3): byte-for-byte fallback\n")

brief = bootbrief.compose_boot_brief(
    streams=[], view=VIEW_EMPTY, tasks=[], boundary=BOUNDARY_EMPTY)
check("nothing anywhere → the exact fallback sentence, nothing appended",
      brief, "Nothing is running and nothing is waiting on you.")

print("\n  a band-1 item leads, even with two of three bands non-empty (Verify 1)\n")

nightwatch = stream("nightwatch", name="Nightwatch", kind="loose",
                    state="owned", owned_at=100.0)
view = {**VIEW_EMPTY, "streams": [
    {"slug": "nightwatch", "name": "Nightwatch", "kind": "loose",
     "project": "", "state": "owned", "done": None, "remaining": None,
     "unresolved": False},
]}
records = [
    # band 1: blocked, question non-empty
    rec("echo-gate", title="echo-gate lane", status=tasks.BLOCKED,
        question="which timbre threshold?", blocked_since=10.0),
    # band 2: a lane running inside the owned stream
    rec("nw-1", status=tasks.RUNNING, stream="nightwatch"),
    # band 3 deliberately absent — this is the "two of three" case
]
brief = bootbrief.compose_boot_brief(
    streams=[nightwatch], view=view, tasks=records, boundary=BOUNDARY_EMPTY)
check("band 1 opens the brief", brief.startswith("One thing wants you:"), True)
check("the blocked task's question is named in band 1",
      "which timbre threshold?" in brief.split(".")[0], True)
# Band 2 is gone (owned-work register Q4). The register is
# silent context in the per-turn marker; a brief that opens by reciting
# every owned stream is the failure mode this feature must avoid — a recital of
# the backlog — delivered on the first breath of every session.
check("an owned stream is NOT named in the brief",
      "Nightwatch" in brief, False)
check("...and nothing says Running:", "Running:" in brief, False)
check("...while band 1, the things that actually want the user, is untouched",
      brief.startswith("One thing wants you:"), True)

print("\n  an owned stream with a lane running is still not recited\n")

loose = stream("nightwatch", name="Nightwatch", kind="loose", state="owned",
               owned_at=5.0)
view_loose = {**VIEW_EMPTY, "streams": [
    {"slug": "nightwatch", "name": "Nightwatch", "kind": "loose",
     "project": "", "state": "owned", "done": None, "remaining": None,
     "unresolved": False},
]}
records_loose = [rec("nw-1", status=tasks.RUNNING, stream="nightwatch")]
brief = bootbrief.compose_boot_brief(
    streams=[loose], view=view_loose, tasks=records_loose,
    boundary=BOUNDARY_EMPTY)
check("an owned stream with a live lane and nothing wanting the user leaves the "
      "brief at the fallback — the register is carried, not spoken",
      brief, bootbrief.FALLBACK)

print("\n  band 1 naming budget: at most three names, the count stays complete\n")

many_blocked = [
    rec(f"b{i}", title=f"lane {i}", status=tasks.BLOCKED, question=f"q{i}?",
       blocked_since=float(i))
    for i in range(5)
]
brief = bootbrief.compose_boot_brief(
    streams=[], view=VIEW_EMPTY, tasks=many_blocked, boundary=BOUNDARY_EMPTY)
check("five band-1 items: the count says five", brief.startswith("Five things want you:"), True)
check("only the three most recently touched are named",
      "lane 4" in brief and "lane 3" in brief and "lane 2" in brief
      and "lane 1" not in brief and "lane 0" not in brief, True)
check("the truncated tail says how many more, not silently dropped",
      "and two more" in brief, True)

print("\n  band 3 naming budget: at most two names, the count stays complete\n")

many_landed = [
    rec(f"d{i}", title=f"done {i}", status=tasks.FINISHED, done_at=100.0 + i,
       reported_at=0.0)
    for i in range(4)
]
brief = bootbrief.compose_boot_brief(
    streams=[], view=VIEW_EMPTY, tasks=many_landed,
    boundary={"previous": {"started_at": 0.0}})
check("four landed: the count says four", brief.startswith("Four things have landed:"), True)
check("only the two most recently done are named",
      "done 3" in brief and "done 2" in brief and "done 1" not in brief
      and "done 0" not in brief, True)
check("and two more, named as a count", "and two more" in brief, True)

print("\n  band 3 respects the session boundary — only since `previous.started_at`\n")

boundary = {"previous": {"started_at": 500.0}}
old_and_new = [
    rec("before", title="before the boundary", status=tasks.FINISHED,
       done_at=100.0, reported_at=0.0),
    rec("after", title="after the boundary", status=tasks.FINISHED,
       done_at=600.0, reported_at=0.0),
]
brief = bootbrief.compose_boot_brief(
    streams=[], view=VIEW_EMPTY, tasks=old_and_new, boundary=boundary)
check("only the task that finished after the boundary is reported",
      "after the boundary" in brief and "before the boundary" not in brief, True)

print("\n  band 3 never re-reports what's already been heard\n")

already_reported = [rec("r1", title="already told", status=tasks.FINISHED,
                        done_at=100.0, reported_at=200.0)]
brief = bootbrief.compose_boot_brief(
    streams=[], view=VIEW_EMPTY, tasks=already_reported,
    boundary={"previous": {"started_at": 0.0}})
check("reported_at != 0 drops it from band 3", brief, bootbrief.FALLBACK)

print("\n  band 1 item 3: finished-and-unmerged shows regardless of stream\n")

unmerged = [rec("u1", title="browser-audio step two", status=tasks.FINISHED,
                done_at=0.0, worktree_path="/tmp/worktrees/u1", stream="")]
brief = bootbrief.compose_boot_brief(
    streams=[], view=VIEW_EMPTY, tasks=unmerged, boundary=BOUNDARY_EMPTY)
check("a finished-but-unmerged task is band 1, unconditionally",
      "browser-audio step two is finished and unmerged" in brief, True)

print("\n  band 1 item 4: a queued reminder only counts when its stream is owned\n")

owned_stream = stream("browseraudio", name="Browser audio", state="owned",
                      owned_at=1.0)
parked_stream = stream("nwdeliver", name="Nightwatch deliver", state="parked",
                       owned_at=1.0)
reminders = [
    rec("r-owned", title="check the fallback path", executor="me",
       status=tasks.QUEUED, stream="browseraudio", queued_at=10.0),
    rec("r-parked", title="revisit later", executor="me",
       status=tasks.QUEUED, stream="nwdeliver", queued_at=10.0),
    rec("r-unfiled", title="no home yet", executor="me",
       status=tasks.QUEUED, stream="", queued_at=10.0),
]
brief = bootbrief.compose_boot_brief(
    streams=[owned_stream, parked_stream],
    view={**VIEW_EMPTY, "streams": [
        {"slug": "browseraudio", "name": "Browser audio", "kind": "loose",
         "project": "", "state": "owned", "done": None, "remaining": None,
         "unresolved": False},
    ]},
    tasks=reminders, boundary=BOUNDARY_EMPTY)
check("a reminder in an owned stream is named in band 1",
      "check the fallback path" in brief, True)
check("a reminder in a parked stream is not",
      "revisit later" not in brief, True)
check("an unfiled reminder (no stream) is not",
      "no home yet" not in brief, True)

print("\n  a project-backed stream with boxes is not recited either\n")

proj_stream = stream("sc", name="Session continuity", kind="project",
                     project="sc", state="owned", owned_at=1.0)
view_proj = {**VIEW_EMPTY, "streams": [
    {"slug": "sc", "name": "Session continuity", "kind": "project",
     "project": "sc", "state": "owned", "done": 3, "remaining": 1,
     "unresolved": False},
]}
brief = bootbrief.compose_boot_brief(
    streams=[proj_stream], view=view_proj, tasks=[], boundary=BOUNDARY_EMPTY)
check("three of four boxes ticked is not something the brief announces",
      brief, bootbrief.FALLBACK)

print("\n  sixteen owned streams produce a brief of exactly zero clauses\n")

many = [stream(f"s{i}", name=f"Stream {i}", state="owned", owned_at=float(i))
        for i in range(16)]
view_many = {**VIEW_EMPTY, "streams": [
    {"slug": f"s{i}", "name": f"Stream {i}", "kind": "loose", "project": "",
     "state": "owned", "done": None, "remaining": None, "unresolved": False}
    for i in range(16)]}
brief = bootbrief.compose_boot_brief(
    streams=many, view=view_many, tasks=[], boundary=BOUNDARY_EMPTY)
check("the sixteen-task recital the user named as the failure mode cannot happen",
      brief, bootbrief.FALLBACK)

print("\n  compose_boot_brief makes no outbound call and touches no disk (purity)\n")

import inspect                                                     # noqa: E402
src = inspect.getsource(bootbrief)
check("no filesystem or network primitive appears in the module source",
      not any(tok in src for tok in ("open(", "requests.", "socket.",
                                     "os.path.exists", "write_json")),
      True)


print(f"\n  {sum(_results)}/{len(_results)} checks passed\n")
sys.exit(0 if all(_results) else 1)
