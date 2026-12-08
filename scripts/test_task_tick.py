#!/usr/bin/env python3
"""The save hook fans out, the tick is a renderer bound by id, and the
project page reads the board back by that same id.

task-core-design.md steps 3, 4 and 6 — the two directions of one binding,
so they are pinned against one fixture. What a person actually sees, which
is what this pins:
  - a finished task ticks its line in tasks.md — and a line that was
    REWORDED after it was stamped still ticks, because the binding is the
    line's id and not its prose. That is the headline of the whole design:
    before it, rewording a line meant it never ticked again, silently.
  - a task that goes back to work un-ticks its line, so the file follows
    the record both ways
  - a record with no `task_line_id` at all is skipped, not ticked by
    title — the title fallback is gone (decision 0035, GATE answered): a
    binding joins by id or not at all
  - a record with NO project still ticks, found by id across the projects
    — this is what makes continuity step 7 (which stops writing
    `rec.project`) safe to unpark
  - a save of an already-finished record writes nothing: no second vault
    commit, no churn in git for a box that is already ticked
  - accepting a tasks file leaves the project page showing the board tasks
    it just created, not zero

and, reading the other way (step 6), the project page's own status marks:

  - a line REWORDED after its card exists still shows that card's status,
    because the page resolves by the line's id and not by its prose
  - a pre-backfill line with no id shows no card — same fallback removal,
    read side
  - an id that resolves to nothing shows blank rather than falling back to
    a same-titled card — decision 0035, an id refuses rather than widening
  - two cards claiming one id show blank; nothing is guessed
  - the open-task count includes a card whose `project` field is empty but
    whose line lives in this project's file

and, underneath all of that, the registry's save hook being a LIST: two
listeners both fire, in order, registering twice does not double up, and
one listener raising costs neither the other listener nor the save.

Run:  python scripts/test_task_tick.py
"""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

# scratch, before anything under vori/ is imported: a fixture label must
# never land in the real ~/.vori/task-log.jsonl
_TASKLOG_PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")
os.environ["VORI_TASK_LOG_PATH"] = _TASKLOG_PATH
os.environ["VORI_VERIFY"] = "0"

from vori import tasklog, tasks  # noqa: E402
from vori import work as work_mod  # noqa: E402
from vori.config import CFG  # noqa: E402

tasklog.PATH = _TASKLOG_PATH
CFG.WORKER_WORKTREES = False        # no git worktrees in this test
CFG.WORKER_PERMISSIONS = False

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


print("\n  the save hook is a list of listeners\n")

store = tasks.TaskStore(root=tempfile.mkdtemp())
calls: list[tuple] = []


def first(rec, previous):
    calls.append(("first", rec.label, previous, rec.status))


def second(rec, previous):
    calls.append(("second", rec.label, previous, rec.status))


def boom(rec, previous):
    calls.append(("boom", rec.label, previous, rec.status))
    raise RuntimeError("a listener with a bug in it")


tasks._record_saved.clear()
tasks.register_record_saved(first)
tasks.register_record_saved(second)
tasks.register_record_saved(first)      # the same listener, again

store.save(tasks.TaskRecord(label="t1", status=tasks.QUEUED))
check("two listeners both fire, in registration order",
      [c[0] for c in calls], ["first", "second"])
check("...and registering one twice does not fire it twice",
      [c[0] for c in calls].count("first"), 1)
check("previous is '' for a record that is new", calls[0][2], "")

calls.clear()
rec = store.load("t1")
rec.status = tasks.RUNNING
store.save(rec)
check("...and the pre-save status on every save after that",
      (calls[0][2], calls[0][3]), (tasks.QUEUED, tasks.RUNNING))

tasks.unregister_record_saved(first)
calls.clear()
store.save(tasks.TaskRecord(label="t2", status=tasks.QUEUED))
check("an unregistered listener stops hearing", [c[0] for c in calls], ["second"])
tasks.unregister_record_saved(first)    # never registered now: must not raise
check("unregistering something that was never registered does not raise", True)

tasks._record_saved.clear()
tasks.register_record_saved(boom)
tasks.register_record_saved(second)
calls.clear()
store.save(tasks.TaskRecord(label="t3", status=tasks.QUEUED))
check("one listener raising still lets the next one run",
      [c[0] for c in calls], ["boom", "second"])
check("...and the save itself still landed on disk",
      store.load("t3") is not None)

print("\n  the tick renders the record into the line, matched by id\n")

with tempfile.TemporaryDirectory() as tmp:
    os.environ["VORI_HOME"] = tmp
    CFG.VAULT = True
    CFG.VERIFY = False
    CFG.WORKDIR = tmp
    CFG.STATE_STORE = True
    CFG.STATE_DIR = os.path.join(tmp, "state")

    from vori.session import VoiceSession
    from vori.state import runtime
    from vori.storage import bootstrap, secrets
    from vori.storage.index import Index
    from vori.storage.writer import VaultWriter

    v = bootstrap.start(skip_lock=True).vault
    idx = Index.load_or_rebuild(v)
    writer = VaultWriter(v, index=idx, content_lint=secrets.lint_content)

    # a bare session shell, wired exactly as `_start_workers` wires it
    sess = VoiceSession.__new__(VoiceSession)
    sess._state_projects = None
    sess._pool = None
    work = work_mod.Work(vault=v, writer=writer, index=idx,
                         board_open=sess._board_open_for,
                         board_status=sess._board_status_for,
                         on_change=sess._state_projects_sync)
    sess._work = work
    work_mod.set_current(work)

    tasks._record_saved.clear()
    tasks.register_record_saved(sess._on_task_record_saved)
    board = tasks.TaskStore(root=os.path.join(tmp, "board"))

    ok, slug = work.project_create(name="tick project", problem="x")
    check("the project exists", ok)
    work.section_write(scope=f"projects/{slug}", file="tasks.md",
                       content=("# Tasks\n\n"
                                "- [ ] Ship the first thing\n"
                                "- [ ] Ship the second thing\n"
                                "- [ ] Ship the third thing\n"
                                "- [ ] Ship the fourth thing\n"))
    work.stamp_task_lines(slug)
    ids = {r["title"]: r["task_line_id"] for r in work.task_lines(slug)}

    def done_by_id(line_id: str):
        for r in work.task_lines(slug):
            if r["task_line_id"] == line_id:
                return r["done"]
        return None

    # ── queued → finished ticks the line, once ───────────────────────────
    one = tasks.TaskRecord(label="one", title="Ship the first thing",
                           task_line_id=ids["Ship the first thing"],
                           status=tasks.QUEUED, queued_at=1.0)
    board.save(one)
    check("a queued record ticks nothing", done_by_id(one.task_line_id), False)

    before = v.head()
    one.status = tasks.FINISHED
    board.save(one)
    check("queued -> finished ticks its line", done_by_id(one.task_line_id), True)
    check("...as a vault commit", v.head() != before, True)
    ticked_head = v.head()

    board.save(one)
    board.save(one)
    check("a save of an already-finished record does NOT rewrite the line",
          v.head(), ticked_head)
    check("...so the box is ticked exactly once",
          work.vault.read(work_mod.stage_path(slug, "tasks")).count("[x]"), 1)

    # ── THE HEADLINE: the line is reworded, the id survives ──────────────
    text = work.vault.read(work_mod.stage_path(slug, "tasks"))
    reworded = text.replace("Ship the second thing",
                            "Rewrite the second thing completely, in other words")
    work.section_write(scope=f"projects/{slug}", file="tasks.md", content=reworded)
    check("the reworded line kept its id",
          done_by_id(ids["Ship the second thing"]), False)

    two = tasks.TaskRecord(label="two", title="Ship the second thing",
                           task_line_id=ids["Ship the second thing"],
                           status=tasks.RUNNING, queued_at=1.0)
    board.save(two)
    two.status = tasks.FINISHED
    board.save(two)
    check("A LINE REWORDED AFTER STAMPING STILL TICKS — the id survived the "
          "reword", done_by_id(ids["Ship the second thing"]), True)
    check("...and its title matches nothing in the file any more, so only "
          "the id can have found it",
          work.tick_task(slug, "Ship the second thing"), False)

    # ── a record with no task_line_id at all: refuses, does not widen ────
    three = tasks.TaskRecord(label="three", title="Ship the third thing",
                             task_line_id="",
                             status=tasks.RUNNING, queued_at=1.0)
    board.save(three)
    three.status = tasks.FINISHED
    board.save(three)
    check("a record with no task_line_id is NOT ticked by title — the "
          "fallback is gone (decision 0035)",
          done_by_id(ids["Ship the third thing"]), False)

    # ── no project at all: found by id (continuity step 7's safety) ──────
    four = tasks.TaskRecord(label="four", title="Ship the fourth thing",
                            task_line_id=ids["Ship the fourth thing"],
                            status=tasks.RUNNING, queued_at=1.0)
    board.save(four)
    four.status = tasks.FINISHED
    board.save(four)
    check("a record carrying NO project still ticks, found by its line id",
          done_by_id(ids["Ship the fourth thing"]), True)

    # ── back to work: the file follows the record both ways ──────────────
    one.status = tasks.QUEUED
    board.save(one)
    check("a finished record returning to a non-terminal status un-ticks "
          "its line", done_by_id(ids["Ship the first thing"]), False)

    rows = [r for r in tasklog.read(path=_TASKLOG_PATH)
            if r.get("kind") == "tick_task"]
    check("every attempt with an id is logged, matched or not — "
          "'three' never reached the log at all, refused before it tried",
          [r["outcome"] for r in rows],
          ["matched"] * 4)
    check("...naming what it matched on: id, always",
          [r["matched_by"] for r in rows],
          ["id", "id", "id", "id"])

    print("\n  T0.3: the projects-slice resync is not gated on rec.project\n")

    # session.py:2327 used to require `rec.project` truthy before pushing
    # job 2 (the projects-slice resync) — dead weight, since job 1 five
    # lines above already resolves by id, not by `rec.project`. A queued
    # -> running transition never ticks anything (no vault write), so the
    # resync's OTHER trigger (the writer's post-commit hook) never fires
    # either — this is the only path that can push that transition, and
    # the old gate silently dropped it for the 253 records with no project.
    sync_calls: list[None] = []
    sess._state_projects_sync = lambda: sync_calls.append(None)

    work.section_write(
        scope=f"projects/{slug}", file="tasks.md",
        content=(work.vault.read(work_mod.stage_path(slug, "tasks"))
                 + "- [ ] Ship the fifth thing\n"))
    work.stamp_task_lines(slug)
    fifth_id = next(r["task_line_id"] for r in work.task_lines(slug)
                    if r["title"] == "Ship the fifth thing")

    five = tasks.TaskRecord(label="five", title="Ship the fifth thing",
                            task_line_id=fifth_id,
                            status=tasks.QUEUED, queued_at=1.0)
    board.save(five)
    sync_calls.clear()
    head_before_transition = v.head()
    five.status = tasks.RUNNING
    board.save(five)
    check("a queued -> running record with NO project still fires the "
          "resync", len(sync_calls) > 0, True)
    check("...even though nothing was ticked, so no vault write happened "
          "to trigger it the other way", v.head(), head_before_transition)

    del sess._state_projects_sync   # instance override off; class method back

    print("\n  the project page reads the board by id, not by title\n")

    # A fixture file written with its ids already in place, one line left
    # deliberately unstamped — the pre-backfill case has to keep working.
    A, B, C, D = ("a1a1a1a1a1a1", "b2b2b2b2b2b2",
                  "c3c3c3c3c3c3", "d4d4d4d4d4d4")
    ok, slug3 = work.project_create(name="read project", problem="x")
    check("the read-side project exists", ok)
    work.section_write(scope=f"projects/{slug3}", file="tasks.md",
                       content=("# Tasks\n\n"
                                f"- [ ] Land the fifth thing ^{A}\n"
                                f"- [ ] Land the sixth thing ^{B}\n"
                                "- [ ] A legacy line the backfill never stamped\n"
                                f"- [ ] Land the eighth thing ^{C}\n"
                                f"- [ ] Land the ninth thing ^{D}\n"))

    class _PoolShim:
        def __init__(self, store):
            self.store = store

    read_board = tasks.TaskStore(root=os.path.join(tmp, "read-board"))
    sess._pool = _PoolShim(read_board)

    def rows3() -> list[dict]:
        return work.project(slug3)["tasks"]["rows"]

    def board_of(line_id: str):
        return next((r["board"] for r in rows3()
                     if r["task_line_id"] == line_id), None)

    read_board.save(tasks.TaskRecord(
        label="r-fifth", title="Land the fifth thing",
        task_line_id=A, status=tasks.RUNNING, queued_at=1.0))
    check("a card's status shows on its line", board_of(A), tasks.RUNNING)

    # The resolver reads the registry through an index built once per pass
    # rather than once per row (400 records is 16 ms a read, and the page
    # asks per row, per project). A status the page shows one moment and
    # not the next is the whole risk of holding one, so: change it and
    # look again, with no sleep in between.
    read_board.save(tasks.TaskRecord(
        label="r-fifth", title="Land the fifth thing",
        task_line_id=A, status=tasks.FINISHED, queued_at=1.0))
    check("a status changed a moment ago is the one the page shows, never "
          "the stale one", board_of(A), tasks.FINISHED)
    read_board.save(tasks.TaskRecord(
        label="r-fifth", title="Land the fifth thing",
        task_line_id=A, status=tasks.RUNNING, queued_at=1.0))
    check("...and it follows the record back again", board_of(A), tasks.RUNNING)

    # ── THE HEADLINE: reword the line, the status stays put ──────────────
    text3 = work.vault.read(work_mod.stage_path(slug3, "tasks"))
    work.section_write(scope=f"projects/{slug3}", file="tasks.md",
                       content=text3.replace(
                           "Land the fifth thing",
                           "Reworded entirely after the card was made"))
    check("A LINE REWORDED AFTER ITS CARD EXISTS STILL SHOWS THAT CARD'S "
          "STATUS ON THE PROJECT PAGE", board_of(A), tasks.RUNNING)
    check("...and the card's old title is nowhere in the file any more, so "
          "only the id can have found it",
          any(r["title"] == "Land the fifth thing" for r in rows3()), False)

    # ── a pre-backfill line: no id, so it shows no card at all ───────────
    read_board.save(tasks.TaskRecord(
        label="r-legacy", title="A legacy line the backfill never stamped",
        task_line_id="", status=tasks.QUEUED, queued_at=1.0))
    check("a line with NO id shows no card — the title fallback in "
          "_board_status_for is gone (decision 0035, GATE 2026-09-21)",
          board_of(""), "")

    # ── an id that resolves to nothing refuses; it does not widen ────────
    read_board.save(tasks.TaskRecord(
        label="r-decoy", title="Land the sixth thing",
        task_line_id="", status=tasks.RUNNING, queued_at=1.0))
    check("an id matching no card shows blank, NOT the same-titled card's "
          "status (decision 0035)", board_of(B), "")

    # ── two cards on one id is broken, not a tie to break ────────────────
    for label in ("r-eighth-a", "r-eighth-b"):
        read_board.save(tasks.TaskRecord(
            label=label, title="Land the eighth thing",
            task_line_id=C, status=tasks.RUNNING, queued_at=1.0))
    check("two cards claiming one id show blank rather than a guess",
          board_of(C), "")

    # ── the id resolves with no project field at all (TaskRecord.project
    #    is gone entirely, Phase 6) ───────────────────────────────────────
    before_open = work.project(slug3)["tasks"]["board_open"]
    read_board.save(tasks.TaskRecord(
        label="r-ninth", title="Land the ninth thing",
        task_line_id=D, status=tasks.QUEUED, queued_at=1.0))
    check("a card carrying NO project still shows its status, found by id",
          board_of(D), tasks.QUEUED)
    check("...and the open count includes it, because its line is in this "
          "project's file",
          work.project(slug3)["tasks"]["board_open"], before_open + 1)

    read_board.save(tasks.TaskRecord(
        label="r-stranger", title="Someone else's work",
        task_line_id="ffffffffffff", status=tasks.QUEUED, queued_at=1.0))
    check("...but a card whose line is in no file of ours is not counted",
          work.project(slug3)["tasks"]["board_open"], before_open + 1)

    print("\n  accepting a tasks file leaves the board showing its tasks\n")

    runtime.reset()
    rt = runtime.get()
    sess._state_projects = rt.claim("projects", by="work")
    from vori.workers import WorkerPool
    sess._pool = WorkerPool(on_event=lambda *a: None,
                            store=tasks.TaskStore(root=os.path.join(tmp, "accept")))

    class FakeOutbound:
        def __init__(self):
            self.pushed = []

        def push(self, line, **kw):
            self.pushed.append(line)

    sess._outbound = FakeOutbound()

    ok, slug2 = work.project_create(name="accept project", problem="x")
    work.section_write(scope=f"projects/{slug2}", file="tasks.md",
                       content=("# Tasks\n\n"
                                "- [ ] Build the door\n"
                                "- [ ] Wire the door\n"))
    VoiceSession._work_review_closed(sess, f"vori:projects/{slug2}/tasks.md", True)

    data, _ = rt.snapshot("projects")
    row = next(p for p in data["projects"] if p["slug"] == slug2)
    check("the board tasks were created", row["tasks"]["board_open"], 2)

    # This loop already HAS the line, so it files by id rather than handing
    # the door a title to re-resolve (task-core-design.md §A). The accept
    # stamps the file, and every card carries the id of the line it is.
    accepted_ids = {r["title"]: r["task_line_id"]
                    for r in work.task_lines(slug2)}
    check("accepting stamped every line in the file",
          all(accepted_ids.values()), True)
    made = {r.title: r.task_line_id for r in sess._pool.store.all()}
    check("...and each card carries its own line's id", made, accepted_ids)

    # accepting the same file twice must not file a second card per line
    VoiceSession._work_review_closed(sess, f"vori:projects/{slug2}/tasks.md", True)
    check("a second accept files nothing new — the id is already on the board",
          len(sess._pool.store.all()), 2)
    check("...and the slice the screen renders says so, with no further "
          "vault write to wake it", row["tasks"]["board_open"] > 0, True)
    check("...so the project reads as building, not as the tasks stage",
          row["stage_label"], "building")

    tasks._record_saved.clear()
    runtime.reset()

print(f"\n  {'all passed' if all(_results) else f'{_results.count(False)} failed'}")
sys.exit(0 if all(_results) else 1)
