#!/usr/bin/env python3
"""The board stops being a graveyard.

Three pieces, all inside `janitor.clear_finished` plus two new janitor
helpers wired from a single site each:

  (a) FAILED/ORPHANED join FINISHED/CANCELLED in the statuses the sweep
      considers — they used to live forever regardless of age.
  (b) The attention-queue exemption gets a ceiling (`JANITOR_ATTENTION_
      PRUNE_H`, a week) instead of none — an unclosed record stays out of
      the ordinary 72h sweep, but not forever.
  (c) `janitor.archive_project_tasks`, called from `Work.archive()` when a
      project's frontmatter flips to `archived`, takes that project's
      terminal board records with it regardless of age.
  (d) `janitor.reconcile_twins` removes a live record that duplicates an
      already-archived one — the twins predate `TaskStore.save`'s archive
      guard and their `updated_at` never stops refreshing, so `clear_
      finished`'s cutoff never reaches them no matter how the ceiling
      above is tuned.

Run:  python scripts/test_janitor_prune.py
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import time
from dataclasses import asdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import janitor, tasklog, tasks                          # noqa: E402
from vori.config import CFG                                       # noqa: E402

tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def save_aged(store: tasks.TaskStore, rec: tasks.TaskRecord,
             updated_at: float) -> None:
    """`TaskStore.save` always re-stamps `updated_at` via `touch()` —
    write the aged record straight to disk after, same as
    test_attention_queue.py's helper of the same name."""
    store.save(rec)
    rec.updated_at = updated_at
    with open(os.path.join(store.root, f"{rec.label}.json"), "w") as f:
        json.dump(asdict(rec), f)


HOUR = 3600.0
NOW = time.time()

print("\n  clear_finished: FAILED/ORPHANED now enter the sweep (a)\n")

store = tasks.TaskStore(root=tempfile.mkdtemp())
# Old enough to clear BOTH the ordinary 72h cutoff and the new attention
# ceiling (168h) at once — "older than 72h" per the brief, made unambiguous
# by also being past the ceiling, so this test doesn't depend on exactly
# which of the two cutoffs applies to an unclosed record.
very_old = NOW - 200 * HOUR
save_aged(store, tasks.TaskRecord(label="failed-old", status=tasks.FAILED,
                                  pid=1, spawned_at=1.0), very_old)
save_aged(store, tasks.TaskRecord(label="orphaned-old", status=tasks.ORPHANED,
                                  pid=1, spawned_at=1.0), very_old)
janitor.clear_finished(store)
check("a FAILED record past both cutoffs archives (it did not before)",
      store.load("failed-old") is None, True)
check("an ORPHANED record likewise",
      store.load("orphaned-old") is None, True)
check("both landed in the archive, not deleted",
      {r.label for r in store.archived()} >= {"failed-old", "orphaned-old"},
      True)

print("\n  clear_finished: the attention exemption gets a ceiling, not none (b)\n")

store2 = tasks.TaskStore(root=tempfile.mkdtemp())
save_aged(store2, tasks.TaskRecord(label="finished-1h", status=tasks.FINISHED,
                                   pid=1, spawned_at=1.0), NOW - 1 * HOUR)
save_aged(store2, tasks.TaskRecord(label="finished-4d", status=tasks.FINISHED,
                                   pid=1, spawned_at=1.0), NOW - 4 * 24 * HOUR)
save_aged(store2, tasks.TaskRecord(label="finished-8d", status=tasks.FINISHED,
                                   pid=1, spawned_at=1.0), NOW - 8 * 24 * HOUR)
check("JANITOR_ATTENTION_PRUNE_H defaults to a week",
      CFG.JANITOR_ATTENTION_PRUNE_H, 168)
janitor.clear_finished(store2)
check("1 hour old, unclosed: not archived",
      store2.load("finished-1h") is not None, True)
check("4 days old, unclosed: not archived (between the two bounds)",
      store2.load("finished-4d") is not None, True)
check("8 days old, unclosed: archived (the new ceiling)",
      store2.load("finished-8d") is None, True)

print("\n  clear_finished: a running or queued record never archives, at any age (b, guard)\n")

store3 = tasks.TaskStore(root=tempfile.mkdtemp())
save_aged(store3, tasks.TaskRecord(label="running-ancient", status=tasks.RUNNING,
                                   pid=1, spawned_at=1.0), NOW - 400 * 24 * HOUR)
save_aged(store3, tasks.TaskRecord(label="queued-ancient", status=tasks.QUEUED),
          NOW - 400 * 24 * HOUR)
janitor.clear_finished(store3)
check("a running record survives no matter how old",
      store3.load("running-ancient") is not None, True)
check("a queued record survives no matter how old",
      store3.load("queued-ancient") is not None, True)

print("\n  Work.archive() actually fires the project sweep, by task_line_id\n")

# The `project`/`stream` fields no longer drive this sweep at all (unified-
# state Phase 1, row 2): `archive_project_tasks` resolves through
# `Work.project_of_line` alone, so every fixture below binds by id.
with tempfile.TemporaryDirectory() as tmp:
    os.environ["VORI_HOME"] = tmp
    from vori import work as work_mod
    from vori.storage import bootstrap, secrets
    from vori.storage.index import Index
    from vori.storage.writer import VaultWriter

    v = bootstrap.start(skip_lock=True).vault
    idx = Index.load_or_rebuild(v)
    w = VaultWriter(v, index=idx, content_lint=secrets.lint_content)
    work = work_mod.Work(vault=v, writer=w, index=idx)
    work_mod.set_current(work)

    ok, slug = work.project_create(name="Wired Sweep Project")
    check("the fixture project was created", ok, True)
    work.section_write(scope=f"projects/{slug}", file="tasks.md",
                       content="# Tasks\n\n- [ ] Sweep me by id\n")
    work.stamp_task_lines(slug)
    wired_line = next(r["task_line_id"] for r in work.task_lines(slug)
                      if r["title"] == "Sweep me by id")

    tstore = tasks.TaskStore(root=os.path.join(tmp, "tasks"))
    old_dir = tasks._DIR
    tasks._DIR = tstore.root
    try:
        tstore.save(tasks.TaskRecord(label="wired-finished", status=tasks.FINISHED,
                                     task_line_id=wired_line, pid=1, spawned_at=1.0))
        tstore.save(tasks.TaskRecord(label="wired-running", status=tasks.RUNNING,
                                     task_line_id=wired_line, pid=1, spawned_at=1.0))
        ok2, _ = work.archive(scope=f"projects/{slug}")
        check("Work.archive() on the project itself succeeds", ok2, True)
        check("...and the finished record was swept off the board",
              tstore.load("wired-finished") is None, True)
        check("...the running one was left alone",
              tstore.load("wired-running") is not None, True)
    finally:
        tasks._DIR = old_dir
        work_mod.set_current(None)

print("\n  archive_project_tasks: task_line_id alone resolves the project "
      "(continuity step 7's gap — the third site, after done_event and the "
      "checkbox tick)\n")

with tempfile.TemporaryDirectory() as tmp2:
    os.environ["VORI_HOME"] = tmp2
    v2 = bootstrap.start(skip_lock=True).vault
    idx2 = Index.load_or_rebuild(v2)
    writer2 = VaultWriter(v2, index=idx2, content_lint=secrets.lint_content)
    work2 = work_mod.Work(vault=v2, writer=writer2, index=idx2)
    work_mod.set_current(work2)

    ok, id_slug = work2.project_create(name="Id Only Sweep Project")
    check("the id-only fixture project was created", ok, True)
    work2.section_write(scope=f"projects/{id_slug}", file="tasks.md",
                        content="# Tasks\n\n- [ ] Sweep me by id\n")
    work2.stamp_task_lines(id_slug)
    id_line = next(r["task_line_id"] for r in work2.task_lines(id_slug)
                   if r["title"] == "Sweep me by id")
    check("the line minted an id", bool(id_line), True)

    ok, other_slug = work2.project_create(name="Other Sweep Project")
    work2.section_write(scope=f"projects/{other_slug}", file="tasks.md",
                        content="# Tasks\n\n- [ ] Not this project's line\n")
    work2.stamp_task_lines(other_slug)
    other_line = next(r["task_line_id"] for r in work2.task_lines(other_slug)
                      if r["title"] == "Not this project's line")
    check("the other project's line minted a different id",
          other_line != id_line, True)

    tstore2 = tasks.TaskStore(root=os.path.join(tmp2, "tasks2"))
    old_dir2 = tasks._DIR
    tasks._DIR = tstore2.root
    try:
        tstore2.save(tasks.TaskRecord(label="id-only-finished", status=tasks.FINISHED,
                                      task_line_id=id_line, pid=1, spawned_at=1.0))
        check("(a) the record carries no stream at all, only the id "
              "(the production shape spawn --project/queue --project leave "
              "behind; TaskRecord.project is gone entirely, Phase 6)",
              tstore2.load("id-only-finished").stream,
              "")
        tstore2.save(tasks.TaskRecord(label="foreign-id-finished", status=tasks.FINISHED,
                                      task_line_id=other_line, pid=1, spawned_at=1.0))
        tstore2.save(tasks.TaskRecord(label="id-only-running", status=tasks.RUNNING,
                                      task_line_id=id_line, pid=1, spawned_at=1.0))
        # A closed record whose id doesn't resolve at all (deleted line,
        # typo, never stamped anywhere) — not this project's debris either.
        tstore2.save(tasks.TaskRecord(label="dangling-id-finished",
                                      status=tasks.FINISHED,
                                      task_line_id="ffffffffffff",
                                      pid=1, spawned_at=1.0))

        n = janitor.archive_project_tasks(tstore2, id_slug)
        check("archiving the id-only project takes exactly its own one "
              "terminal record with it", n, 1)
        check("(a) a finished record bound by task_line_id alone IS archived "
              "when its own project closes — this was the bug: it used to "
              "be left on the board forever",
              tstore2.load("id-only-finished") is None, True)
        check("(b) a finished record whose task_line_id belongs to a "
              "DIFFERENT project is NOT archived (decision 0035: a miss "
              "refuses)",
              tstore2.load("foreign-id-finished") is not None, True)
        check("(c) a finished record with an UNRESOLVABLE id is NOT "
              "archived by a project close (decision 0035: refuse, don't "
              "widen)",
              tstore2.load("dangling-id-finished") is not None, True)
        check("(d) a running record bound by task_line_id is still left "
              "alone, same as the old shape",
              tstore2.load("id-only-running") is not None, True)
    finally:
        tasks._DIR = old_dir2
        work_mod.set_current(None)

print("\n  archive_project_tasks: no Work handle at all archives nothing — "
      "fail closed, not the old stream/project guess\n")

# The old free-text `TaskRecord.project` shape this used to fall back to
# can no longer even be constructed — the field is gone (Phase 6). What's
# left to prove is that a Work-less call archives nothing at all, not even
# a record whose id would resolve if a Work handle were present.
store4c = tasks.TaskStore(root=tempfile.mkdtemp())
store4c.save(tasks.TaskRecord(label="no-work-id-only", status=tasks.FINISHED,
                              task_line_id="deadbeefcafe", pid=1, spawned_at=1.0))
n4c = janitor.archive_project_tasks(store4c, "proj-a")
check("...and an id-only record simply can't be resolved without a Work "
      "handle, so it's left alone rather than guessed at",
      store4c.load("no-work-id-only") is not None, True)
check("archive_project_tasks reports nothing matched — fail closed",
      n4c, 0)

print("\n  reconcile_twins: a live record duplicating an archived one (d)\n")

store5 = tasks.TaskStore(root=tempfile.mkdtemp())

# same terminal status both places -> live copy removed, archive kept
live = tasks.TaskRecord(label="twin-clean", status=tasks.FINISHED,
                        pid=1, spawned_at=1.0, summary="did the thing")
store5.save(live)
arc_dir = os.path.join(store5.root, "archive")
os.makedirs(arc_dir, exist_ok=True)
arc = tasks.TaskRecord(label="twin-clean", status=tasks.FINISHED,
                       pid=1, spawned_at=1.0, summary="did the thing")
with open(os.path.join(arc_dir, "twin-clean.json"), "w") as f:
    json.dump(asdict(arc), f)

result = janitor.reconcile_twins(store5)
check("a clean twin is removed from the live side", result["removed"], 1)
check("...the archived copy survives",
      any(r.label == "twin-clean" for r in store5.archived()), True)
check("...reconcile_twins reports 0 conflicts here", result["conflicts"], 0)

result_again = janitor.reconcile_twins(store5)
check("running it again changes nothing — the live copy is already gone",
      result_again["removed"], 0)

# disagreeing statuses -> both left alone, logged as a conflict
store6 = tasks.TaskStore(root=tempfile.mkdtemp())
store6.save(tasks.TaskRecord(label="twin-conflict", status=tasks.FAILED,
                             pid=1, spawned_at=1.0))
arc_dir6 = os.path.join(store6.root, "archive")
os.makedirs(arc_dir6, exist_ok=True)
with open(os.path.join(arc_dir6, "twin-conflict.json"), "w") as f:
    json.dump(asdict(tasks.TaskRecord(label="twin-conflict",
                                      status=tasks.CANCELLED)), f)
result_conflict = janitor.reconcile_twins(store6)
check("a status disagreement removes nothing", result_conflict["removed"], 0)
check("...and is counted as a conflict", result_conflict["conflicts"], 1)
check("the live copy is still there",
      store6.load("twin-conflict") is not None, True)
check("the archived copy is still there, untouched",
      any(r.label == "twin-conflict" for r in store6.archived()), True)

# a field only the live twin carries (closed_at) must land on the archived
# record before the live one is removed
store7 = tasks.TaskStore(root=tempfile.mkdtemp())
store7.save(tasks.TaskRecord(label="twin-closed", status=tasks.FINISHED,
                             pid=1, spawned_at=1.0, closed_at=NOW,
                             closed_note="closed after archiving"))
arc_dir7 = os.path.join(store7.root, "archive")
os.makedirs(arc_dir7, exist_ok=True)
with open(os.path.join(arc_dir7, "twin-closed.json"), "w") as f:
    json.dump(asdict(tasks.TaskRecord(label="twin-closed",
                                      status=tasks.FINISHED)), f)
result_closed = janitor.reconcile_twins(store7)
check("the closed twin is removed from the live side",
      result_closed["removed"], 1)
archived_closed = next(r for r in store7.archived() if r.label == "twin-closed")
check("closed_at made it onto the archived record before removal",
      archived_closed.closed_at, NOW)
check("closed_note came with it",
      archived_closed.closed_note, "closed after archiving")

# no archive copy at all -> completely untouched
store8 = tasks.TaskStore(root=tempfile.mkdtemp())
store8.save(tasks.TaskRecord(label="solo-live", status=tasks.FINISHED,
                             pid=1, spawned_at=1.0))
result_solo = janitor.reconcile_twins(store8)
check("a live record with no archive copy is left alone", result_solo["removed"], 0)
check("...and it's still live", store8.load("solo-live") is not None, True)

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
