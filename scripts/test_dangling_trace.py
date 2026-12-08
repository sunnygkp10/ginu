#!/usr/bin/env python3
"""R8 — deleting a project makes its orphaned bindings audible.

    python scripts/test_dangling_trace.py

`_work_unlabel_tasks` used to clear `rec.project == slug`. `rec.project` is
`""` on 264 of 265 live records, so deleting a project cleared nothing and
logged nothing, while every record bound to one of that project's
`tasks.md` lines quietly started holding an id that resolved to no project.
The refusal was not merely silent — the cleanup paired with it never ran.

Most of this file is about what the new version must NOT do, because the
easy version of "make it visible" is a version that also tidies up, and
tidying up here destroys evidence:

  * the `task_line_id` is NOT cleared (decision 0035 — a binding that
    cannot resolve refuses rather than being erased; and a project restored
    from vault git with its ids intact makes the record tick again);
  * the record is not written at all — no save, no `updated_at` bump, no
    status row in the log;
  * a record with no id at all is not "orphaned" — nothing was ever bound
    to break (§3.1 case 1);
  * a record whose id still resolves is not named;
  * a scope that is not `projects/<slug>` does nothing;
  * nothing orphaned writes no row. Silence when nothing happened.

Run against a REAL vault and the real `Work.project_of_line`, not a stub:
the ordering — the files are already gone when this runs, so the answer has
to come from the records rather than from the project — is the whole design
and a stubbed resolver would not exercise it.
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_TMP = tempfile.mkdtemp(prefix="vori-dangling-")
os.environ["VORI_HOME"] = _TMP
os.environ["VORI_TASK_LOG_PATH"] = os.path.join(_TMP, "task-log.jsonl")

from vori import tasklog, tasks, work as work_mod            # noqa: E402
from vori.config import CFG                                  # noqa: E402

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


class FakePool:
    def __init__(self, store) -> None:
        self.store = store


def rows(kind: str = "project-deleted") -> list[dict]:
    out = []
    try:
        with open(tasklog.PATH) as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("kind") == kind:
                    out.append(r)
    except OSError:
        pass
    return out


def main() -> int:
    print("\n\033[1mR8 — a dangling id becomes diagnosable\033[0m\n")

    CFG.VAULT = True
    CFG.VERIFY = False
    CFG.WORKDIR = _TMP
    CFG.STATE_STORE = True
    CFG.STATE_DIR = os.path.join(_TMP, "state")

    from vori.session import VoiceSession
    from vori.storage import bootstrap, secrets
    from vori.storage.index import Index
    from vori.storage.writer import VaultWriter

    v = bootstrap.start(skip_lock=True).vault
    idx = Index.load_or_rebuild(v)
    writer = VaultWriter(v, index=idx, content_lint=secrets.lint_content)

    sess = VoiceSession.__new__(VoiceSession)
    sess._state_projects = None
    sess._pool = None
    work = work_mod.Work(vault=v, writer=writer, index=idx)
    sess._work = work
    work_mod.set_current(work)

    tasks._record_saved.clear()
    store = tasks.TaskStore(root=os.path.join(_TMP, "board"))
    sess._pool = FakePool(store)

    # Two projects, so the sweep has something it must NOT name.
    ok, doomed = work.project_create(name="doomed project", problem="x")
    check("the doomed project exists", ok, True)
    ok, keeper = work.project_create(name="keeper project", problem="x")
    check("the surviving project exists", ok, True)
    work.section_write(scope=f"projects/{doomed}", file="tasks.md",
                       content="# Tasks\n\n- [ ] Do the doomed thing\n")
    work.section_write(scope=f"projects/{keeper}", file="tasks.md",
                       content="# Tasks\n\n- [ ] Do the surviving thing\n")
    work.stamp_task_lines(doomed)
    work.stamp_task_lines(keeper)
    doomed_id = work.task_lines(doomed)[0]["task_line_id"]
    keeper_id = work.task_lines(keeper)[0]["task_line_id"]
    check_true("both lines were stamped", bool(doomed_id) and bool(keeper_id))

    bound = tasks.TaskRecord(label="bound", title="Do the doomed thing",
                             task_line_id=doomed_id, status=tasks.QUEUED,
                             queued_at=1.0)
    store.save(bound)
    survivor = tasks.TaskRecord(label="survivor", title="Do the surviving thing",
                                task_line_id=keeper_id, status=tasks.QUEUED,
                                queued_at=1.0)
    store.save(survivor)
    loose = tasks.TaskRecord(label="loose", title="Just a reminder",
                             task_line_id="", status=tasks.QUEUED,
                             executor="me", queued_at=1.0)
    store.save(loose)

    check("before anything is deleted, every binding resolves",
          (work.project_of_line(doomed_id), work.project_of_line(keeper_id)),
          (doomed, keeper))

    # -- REFUSAL: a scope that is not a project ------------------------
    before = len(rows())
    sess._work_unlabel_tasks("streams/whatever")
    sess._work_unlabel_tasks("products/something")
    sess._work_unlabel_tasks("")
    check("a non-project scope writes no row", len(rows()), before)

    # -- REFUSAL: nothing orphaned, nothing said -----------------------
    # The project has NOT been deleted yet, so every id still resolves.
    sess._work_unlabel_tasks(f"projects/{doomed}")
    check("a sweep that finds nothing dangling stays silent",
          len(rows()), before)

    # -- the real thing ------------------------------------------------
    updated_before = store.load("bound").updated_at
    ok, _ = work.delete(scope=f"projects/{doomed}", actor="test")
    check("the project really was deleted", ok, True)
    check("...so its line no longer resolves",
          work.project_of_line(doomed_id), "")
    sess._work_unlabel_tasks(f"projects/{doomed}")

    got = rows()
    check("exactly one row was written", len(got) - before, 1)
    row = got[-1]
    check("...naming the deletion that prompted the sweep",
          row.get("project"), doomed)
    check("...and the record whose binding died", row.get("orphaned"),
          ["bound"])
    check("...with a count that agrees with the list", row.get("count"), 1)
    check_true("...and a timestamp", float(row.get("ts") or 0) > 0)

    # -- what it must NOT have done ------------------------------------
    after = store.load("bound")
    check("REFUSES to erase the evidence: the id is still there",
          after.task_line_id, doomed_id)
    check("...and the record was not written at all", after.updated_at,
          updated_before)
    check("the surviving project's record is untouched and unnamed",
          (store.load("survivor").task_line_id, "survivor" in
           (row.get("orphaned") or [])),
          (keeper_id, False))
    check("a record with NO id is not 'orphaned' — nothing was ever bound",
          "loose" in (row.get("orphaned") or []), False)

    # -- it ticks again if the project comes back ----------------------
    # The point of NOT clearing: restoring the files (vault git, an undo,
    # a re-create) re-resolves the same record with no repair step. Had
    # the id been erased, this record would be unrecoverable.
    ok, restored = work.project_create(name="doomed project", problem="x")
    check("the project can be brought back", ok, True)
    work.section_write(
        scope=f"projects/{restored}", file="tasks.md",
        content=f"# Tasks\n\n- [ ] Do the doomed thing ^{doomed_id}\n")
    check("the restored line re-resolves the untouched id",
          work.project_of_line(doomed_id), restored)

    # -- REFUSAL: no Work handle ---------------------------------------
    n = len(rows())
    saved_work, sess._work = sess._work, None
    sess._work_unlabel_tasks(f"projects/{doomed}")
    check("no Work handle writes no row and does not raise", len(rows()), n)
    sess._work = saved_work

    # -- the call sites still hand it `projects/<slug>` -----------------
    # Checked in the source rather than by driving a whole session: both
    # sites pass the same `scope` string they just handed `work.delete`,
    # which refuses anything that is not `products/<slug>` or
    # `projects/<slug>` (work.py:1537).
    src = pathlib.Path(__file__).resolve().parent.parent / "vori" / "session.py"
    text = src.read_text()
    check("both call sites still exist", text.count("_work_unlabel_tasks("), 3)
    check_true("...and both pass the scope they deleted",
               'self._work_unlabel_tasks(str(getattr(params, "scope", "")))'
               in text
               and "self._work_unlabel_tasks(scope)" in text)

    ok_n = sum(_results)
    print(f"\n  {ok_n}/{len(_results)} passed"
          + ("" if ok_n == len(_results)
             else f" — \033[31m{len(_results) - ok_n} FAILED\033[0m") + "\n")
    return 0 if ok_n == len(_results) else 1


if __name__ == "__main__":
    sys.exit(main())
