#!/usr/bin/env python3
"""R6 — `query()` is derived from TaskRecord, and says so at import.

    python scripts/test_query_derived.py
`WorkerPool.query()` was a hand-built dict of 22 keys with nothing
connecting it to the dataclass. A field added to `TaskRecord` simply never
appeared in `taskctl list`, and the only way to find out was to miss it —
which is how the whole queue half (title, executor, priority, queued_at)
stayed invisible from the CLI previously. N1 asks for the mismatch to
be impossible at build time; §7 settles that by removing the category
rather than adding a checker, so `query()` reads `asdict(rec)` through
three tables that partition the record.

A checker that has never been seen to fail is not evidence, so most of this
file makes `_query_table_error` go RED on purpose — an unclassified field,
a field classified twice, a name left behind after a field is deleted, a
rename of something nobody emits. The green case is one line and proves
almost nothing on its own.
"""
from __future__ import annotations

import dataclasses
import os
import pathlib
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["VORI_TASK_LOG_PATH"] = os.path.join(tempfile.mkdtemp(),
                                                "task-log.jsonl")

from vori import tasks, workers                             # noqa: E402
from vori.config import CFG                                 # noqa: E402
from vori.state import runtime as _state_runtime            # noqa: E402

CFG.INCOGNITO = True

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


def fresh_pool() -> workers.WorkerPool:
    _state_runtime.reset()
    return workers.WorkerPool(on_event=lambda *a: None,
                              store=tasks.TaskStore(root=tempfile.mkdtemp()))


def main() -> int:
    print("\n\033[1mR6 — query() derived from the dataclass\033[0m\n")

    # -- the tables really do partition the record ---------------------
    check("the module imported, so the tables are complete right now",
          workers._QUERY_TABLE_ERROR, "")
    names = {f.name for f in dataclasses.fields(tasks.TaskRecord)}
    listed = (set(workers._QUERY_FIELDS) | set(workers._QUERY_COMPUTED)
              | set(workers._QUERY_OMITTED))
    check("every TaskRecord field is classified", sorted(names - listed), [])
    check("...and nothing is classified that is not a field",
          sorted(listed - names), [])
    check("...exactly once each",
          len(workers._QUERY_FIELDS) + len(workers._QUERY_COMPUTED)
          + len(workers._QUERY_OMITTED), len(names))
    check("renames annotate a passthrough, they are not a fourth bucket",
          sorted(set(workers._QUERY_RENAMED) - set(workers._QUERY_FIELDS)), [])

    # -- MAKE IT GO RED: a new field nobody classified -----------------
    # The thing the guard exists for. A subclass is the only honest way to
    # add a field to the dataclass from outside it.
    @dataclasses.dataclass
    class _Grown(tasks.TaskRecord):
        brand_new_field: str = ""

    was = tasks.TaskRecord
    try:
        tasks.TaskRecord = _Grown            # type: ignore[misc]
        err = workers._query_table_error()
    finally:
        tasks.TaskRecord = was               # type: ignore[misc]
    check_true("an unclassified field turns the checker RED", bool(err))
    check_true("...and the message names the field, for the person who "
               "just added it", "brand_new_field" in err)
    check_true("...and names the four places it could go",
               "_QUERY_FIELDS" in err and "_QUERY_COMPUTED" in err
               and "_QUERY_OMITTED" in err)
    check("the checker is green again once it is put back",
          workers._query_table_error(), "")

    # -- MAKE IT GO RED: a field with two homes ------------------------
    # Without a disjointness check this passes: the union still covers
    # every field, while some OTHER field goes missing unnoticed.
    was_om = workers._QUERY_OMITTED
    try:
        workers._QUERY_OMITTED = set(was_om) | {"label"}
        err = workers._query_table_error()
    finally:
        workers._QUERY_OMITTED = was_om
    check_true("a field listed twice turns the checker RED", bool(err))
    check_true("...naming it", "label" in err)

    # -- MAKE IT GO RED: a name left behind ----------------------------
    # This is the arm that made it impossible for Phase 6 to delete
    # TaskRecord.project and leave its _QUERY_OMITTED entry behind —
    # proven now with a stand-in name, since `project` itself is gone.
    try:
        workers._QUERY_OMITTED = set(was_om) | {"a_field_that_went_away"}
        err = workers._query_table_error()
    finally:
        workers._QUERY_OMITTED = was_om
    check_true("a stale entry turns the checker RED", bool(err))
    check_true("...and says to delete it",
               "a_field_that_went_away" in err and "delete" in err)
    check_true("project is gone from TaskRecord, and from _QUERY_OMITTED with it",
               "project" not in {f.name for f in dataclasses.fields(tasks.TaskRecord)}
               and "project" not in workers._QUERY_OMITTED)

    # -- MAKE IT GO RED: a rename of something nobody emits ------------
    was_ren = workers._QUERY_RENAMED
    try:
        workers._QUERY_RENAMED = dict(was_ren, prompt="brief")
        err = workers._query_table_error()
    finally:
        workers._QUERY_RENAMED = was_ren
    check_true("renaming a field that is not passed through is RED",
               bool(err) and "prompt" in err)

    # -- it is a raise, not an assert ----------------------------------
    # `python -O` strips asserts, and this is precisely the guard that
    # must not evaporate under a flag nobody remembers setting.
    src = (pathlib.Path(__file__).resolve().parent.parent
           / "vori" / "workers.py").read_text()
    check_true("the import-time guard raises rather than asserts",
               "raise RuntimeError(f\"vori.workers query tables are out of "
               "date" in src)

    # -- the output itself ---------------------------------------------
    pool = fresh_pool()
    rec = tasks.TaskRecord(
        label="derived", title="A derived thing", prompt="the brief",
        status=tasks.QUEUED, executor="me", priority="high",
        queued_at=1234.5, task_line_id="abc123abc123",
        source="project:whatever", done_at=99.0, terminal_at=98.0,
        closed_note="dealt with", stream="s", agent="ag")
    pool.store.save(rec)
    d = pool.query("derived", reconcile=False)
    assert d is not None

    check("a plain passthrough survives", d["label"], "derived")
    check("...including the queue half the hand-built dict kept losing",
          (d["title"], d["executor"], d["priority"], d["queued_at"]),
          ("A derived thing", "me", "high", 1234.5))
    check("R6's checkable: the binding is now READABLE from the CLI",
          d["task_line_id"], "abc123abc123")
    check("a rename lands under its output name, not its field name",
          ("worktree" in d, "worktree_path" in d), (True, False))
    check("a 'me' reminder still gets no inferred role", d["role"], "")

    # The refusal that the whole table exists for: nothing in _QUERY_OMITTED
    # reaches the CLI, however it got onto the record.
    check("REFUSES every omitted field, by name",
          sorted(set(d) & set(workers._QUERY_OMITTED)), [])
    check("...so the brief, the clocks and the dead `project` are all absent",
          [k for k in ("prompt", "done_at", "terminal_at", "reaped_at",
                       "project", "closed_note", "source", "stream", "agent")
           if k in d], [])

    # -- the conditionals are still conditional ------------------------
    check("no harvest note, no commit_note key", "commit_note" in d, False)
    check("nothing dirty, no uncommitted key", "uncommitted" in d, False)
    check("not narrating, no narrate key", "narrate" in d, False)
    check("not blocked, no question and no blocked_for_s",
          ("question" in d, "blocked_for_s" in d), (False, False))
    check("queued, so no platform resolved yet", "platform" in d, False)
    check("nothing said yet, so no summary", "summary" in d, False)

    rich = tasks.TaskRecord(
        label="rich", title="A finished thing", status=tasks.FINISHED,
        role="specialist", harvest_note="committed 3 files", dirty_files=2,
        platform="claude", platform_override="codex",
        platform_fallback="codex unavailable", narrate=True,
        result="x" * 500, worktree_path="/tmp/wt-rich")
    pool.store.save(rich)
    r = pool.query("rich", reconcile=False)
    assert r is not None
    check("a harvest note shows as commit_note", r["commit_note"],
          "committed 3 files")
    check("loose work shows as uncommitted", r["uncommitted"], 2)
    check("the engine trio shows when resolved",
          (r["platform"], r["platform_override"], r["platform_fallback"]),
          ("claude", "codex", "codex unavailable"))
    check("narrate shows when on", r["narrate"], True)
    check("a long result is clipped into summary", len(r["summary"]), 400)
    check("an explicit role is passed through, not inferred", r["role"],
          "specialist")
    check("the worktree comes through the rename", r["worktree"],
          "/tmp/wt-rich")

    blocked = tasks.TaskRecord(label="stuck", title="Waiting",
                               status=tasks.BLOCKED,
                               question="may I delete it?",
                               blocked_since=1.0, role="specialist")
    pool.store.save(blocked)
    b = pool.query("stuck", reconcile=False)
    assert b is not None
    check("a blocked task reports what it is blocked on", b["question"],
          "may I delete it?")
    check_true("...and for how long", b["blocked_for_s"] > 0)

    ok_n = sum(_results)
    print(f"\n  {ok_n}/{len(_results)} passed"
          + ("" if ok_n == len(_results)
             else f" — \033[31m{len(_results) - ok_n} FAILED\033[0m") + "\n")
    return 0 if ok_n == len(_results) else 1


if __name__ == "__main__":
    sys.exit(main())
