#!/usr/bin/env python3
"""A queued task must survive being read, and it must be born bound.

Two things live here. The original one first:
The bug this covers: `QUEUED` was added to `OPEN_STATES`, and
`WorkerPool._is_dead` read `OPEN_STATES` as "this record claims a process".
A queued record has `pid = 0` by design, `pid_alive(0)` is False, so every
queued record was judged dead and `_reconcile` wrote ORPHANED to disk — and
`listing()` runs `_reconcile` over every record, so merely LISTING the board
bricked eleven of the user's queued tasks. Every door out of the queue
(`run_queued`, `mark_done`, `reorder_queued`) is gated on `status == QUEUED`,
so a one-field corruption was a dead task.

Nothing tested that a queued record survived a read, which is how it shipped.

And the creation door (task-core-design.md §A, step 2). Filing a card under
a project whose title is not a line in that project's `tasks.md` used to
succeed, and the disagreement surfaced forty minutes later at finish, when
the tick found no line (the `appsign` card, tasksync-diagnosis §1.2). It is
now refused AT CREATION, and the refusal names the lines that are open, so
picking one is faster than working around it. Three outcomes and no fourth:
bound to a line, explicitly no project, or refused.

Run:  .venv/bin/python scripts/test_task_queue.py
"""
from __future__ import annotations

import os
import pathlib
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lane_repo  # noqa: E402

# A fixture label has no business in the real ~/.vori/task-log.jsonl —
# routed before anything under vori/ is imported, as test_workers.py does.
os.environ["VORI_TASK_LOG_PATH"] = os.path.join(tempfile.mkdtemp(),
                                                "task-log.jsonl")

from vori import tasks, workers                             # noqa: E402
from vori.config import CFG                                 # noqa: E402
from vori.state import runtime as _state_runtime            # noqa: E402

# The refusal path below writes a `tasks.note()` line, and a test has no
# business appending to the real session note.
CFG.INCOGNITO = True

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def fresh_pool() -> workers.WorkerPool:
    _state_runtime.reset()
    pool = workers.WorkerPool(on_event=lambda *a: None,
                              store=tasks.TaskStore(root=tempfile.mkdtemp()))
    lane_repo.bind(pool)
    return pool


# -- the two meanings of "open" ----------------------------------------------

print("\n  OPEN_STATES vs LIVE_STATES\n")

check("queued is open", tasks.QUEUED in tasks.OPEN_STATES, True)
check("queued is NOT live — it has no process by design",
      tasks.QUEUED in tasks.LIVE_STATES, False)
check("live states are exactly the ones with a process",
      tasks.LIVE_STATES,
      {tasks.SPAWNED, tasks.RUNNING, tasks.BLOCKED, tasks.IDLE})

store = tasks.TaskStore(root=tempfile.mkdtemp())
store.save(tasks.TaskRecord(label="reminder", status=tasks.QUEUED,
                            queued_at=1.0, executor="me"))
store.save(tasks.TaskRecord(label="agent", status=tasks.RUNNING,
                            pid=1, spawned_at=1.0))
check("open_tasks() sees both", sorted(r.label for r in store.open_tasks()),
      ["agent", "reminder"])
check("live_tasks() sees only the one with a process",
      [r.label for r in store.live_tasks()], ["agent"])


# -- the regression: reading the board must not write to it ------------------

print("\n  a queued task survives a read\n")

pool = fresh_pool()
ok, label = pool.queue_task("padlag", "the scratchpad lags the announcement",
                            title="Scratchpad lag", executor="analyst")
check("queueing succeeds", ok, True)

board = pool.listing()
check("the record is on the board", len(board), 1)
check("listing() left it queued ON DISK",
      pool.store.load(label).status, tasks.QUEUED)
check("listing() reports it as queued", board[0]["status"], tasks.QUEUED)

# and again — the corruption fired on the FIRST list, so a second read
# proves the fix is not just a one-shot ordering accident
pool.listing()
pool.query(label)
check("a second list, and a direct query, still leave it queued",
      pool.store.load(label).status, tasks.QUEUED)

# _is_dead is the exact line that was wrong; ask it directly
check("_is_dead says no about a queued record",
      pool._is_dead(pool.store.load(label)), False)

# the door out of the queue still opens. run_queued's ONLY gate before it
# reaches spawn() is the status check, so a False here would be the bug
# back; we stop at the gate rather than starting a real claude process.
rec = pool.store.load(label)
check("run_queued's status gate passes", rec.status == tasks.QUEUED, True)
ok, why = pool.run_queued("no-such-label")
check("run_queued still refuses a label it does not have",
      (ok, why), (False, "no task 'no-such-label'"))

# mark_done is gated the same way — the other half of "the record is usable"
pool2 = fresh_pool()
_, mlabel = pool2.queue_task("worksurface", "", title="Work surface",
                             executor="me")
pool2.listing()
ok, detail = pool2.mark_done(mlabel)
check("a reminder can still be checked off after a list", ok, True)
check("done is the status it lands in",
      pool2.store.load(mlabel).status, tasks.DONE)


# -- belt and braces: an orphan is observed, never inferred ------------------

print("\n  _reconcile refuses to infer a death\n")

pool3 = fresh_pool()
# A record with no evidence a process ever existed, wearing a live status —
# the shape that must never be written off, whatever _is_dead thinks.
pool3.store.save(tasks.TaskRecord(label="ghost", status=tasks.RUNNING,
                                  queued_at=2.0))
ghost = pool3.store.load("ghost")
check("_is_dead does judge it dead (no pid to find)",
      pool3._is_dead(ghost), True)
check("_reconcile refuses to write the verdict",
      pool3._reconcile(ghost, harvest=False), False)
check("the record is untouched on disk",
      pool3.store.load("ghost").status, tasks.RUNNING)

# a REAL orphan still gets its verdict: it has a pid, so there is a death
# to observe. This is what proves the guard is not a blanket amnesty.
pool3.store.save(tasks.TaskRecord(label="real", status=tasks.RUNNING,
                                  pid=999999, spawned_at=1.0))
real = pool3.store.load("real")
check("a record with a recorded pid is still orphanable",
      pool3._reconcile(real, harvest=False), True)
check("and lands orphaned on disk",
      pool3.store.load("real").status, tasks.ORPHANED)


# -- the repair migration ----------------------------------------------------

print("\n  repair: orphaned -> queued, for records that were never born\n")

rstore = tasks.TaskStore(root=tempfile.mkdtemp())
# the damage, exactly as it sits on disk: one field wrong, payload intact
rstore.save(tasks.TaskRecord(
    label="memwire", title="Wire the vault memory in", prompt="the brief",
    status=tasks.ORPHANED, executor="lead", priority="normal",
    queued_at=1788407245.7))
# a real orphan from the same registry — must NOT be touched
rstore.save(tasks.TaskRecord(
    label="split", status=tasks.ORPHANED, spawned_at=1787117872.0,
    worktree_path="/Users/alex/.vori/worktrees/split"))
# a real orphan that lost its pid but kept its worktree — the near miss
rstore.save(tasks.TaskRecord(
    label="ackfix", status=tasks.ORPHANED, pid=49014, spawned_at=1787732104.5,
    worktree_path="/Users/alex/.vori/worktrees/ackfix"))
# something legitimately finished
rstore.save(tasks.TaskRecord(label="done-one", status=tasks.FINISHED,
                             pid=1, spawned_at=1.0))

repaired = tasks.repair_queue_orphans(rstore)
check("only the never-born record is repaired", repaired, ["memwire"])
check("it is queued again", rstore.load("memwire").status, tasks.QUEUED)
check("the payload was never the damage",
      (rstore.load("memwire").prompt, rstore.load("memwire").executor,
       rstore.load("memwire").title),
      ("the brief", "lead", "Wire the vault memory in"))
check("a real orphan with a worktree is left alone",
      rstore.load("split").status, tasks.ORPHANED)
check("a real orphan with a pid is left alone",
      rstore.load("ackfix").status, tasks.ORPHANED)
check("a finished record is left alone",
      rstore.load("done-one").status, tasks.FINISHED)
check("the repair is idempotent — a second pass finds nothing",
      tasks.repair_queue_orphans(rstore), [])

check("a repaired record can be run again (the gate it was bricked by)",
      rstore.load("memwire").status == tasks.QUEUED, True)


# -- the queue is readable from the shell ------------------------------------

print("\n  query() surfaces the queue half of the record\n")

pool4 = fresh_pool()
_, elabel = pool4.queue_task("extagents", "", title="Extensions: agents",
                             executor="me", priority="high")
q = pool4.query(elabel)
check("executor is in the dict", q["executor"], "me")
check("title is in the dict", q["title"], "Extensions: agents")
check("priority is in the dict", q["priority"], "high")
check("queued_at is in the dict", q["queued_at"] > 0, True)
check("a reminder is NOT back-filled with a fabricated role", q["role"], "")

_, alabel = pool4.queue_task("navwork", "do the nav work", title="Nav work",
                             executor="assistant")
qa = pool4.query(alabel)
check("an agent task keeps its stored role", qa["role"], "assistant")
check("and reports its executor", qa["executor"], "assistant")


# -- the creation door: no unbound cards (task-core-design.md §A) ------------

print("\n  the creation door binds a card to a line, or refuses\n")

_ID_RE = re.compile(r"\s\^([0-9a-f]{12})$")

with tempfile.TemporaryDirectory() as tmp:
    os.environ["VORI_HOME"] = tmp
    from vori import work as work_mod                        # noqa: E402
    from vori.storage import bootstrap, secrets              # noqa: E402
    from vori.storage.index import Index                     # noqa: E402
    from vori.storage.writer import VaultWriter              # noqa: E402

    v = bootstrap.start(skip_lock=True).vault
    idx = Index.load_or_rebuild(v)
    writer = VaultWriter(v, index=idx, content_lint=secrets.lint_content)
    work = work_mod.Work(vault=v, writer=writer, index=idx)
    work_mod.set_current(work)

    ok, slug = work.project_create(name="browser audio", problem="x")
    work.section_write(scope=f"projects/{slug}", file="tasks.md",
                       content=("# Tasks\n\n"
                                "- [ ] Move the echo gate to the browser\n"
                                "- [ ] Duplicate line\n"
                                "- [ ] Duplicate line\n"
                                "- [x] Already done and ticked\n"))

    def fresh(name):
        _state_runtime.reset()
        pool = workers.WorkerPool(
            on_event=lambda *a: None,
            store=tasks.TaskStore(root=str(pathlib.Path(tmp) / name)))
        lane_repo.bind(pool)
        return pool

    def line_id_of(title, in_project=None):
        return next((r["task_line_id"]
                     for r in work.task_lines(in_project or slug)
                     if r["title"] == title), "")

    def line_on_disk(title, in_project=None):
        text = v.read(work_mod.stage_path(in_project or slug, "tasks"))
        return next(l for l in text.splitlines() if title in l)

    # ── THE HEADLINE ────────────────────────────────────────────────────
    pool = fresh("door")
    ok, why = pool.queue_task("appsign", "sign the app", title="Sign the app",
                              project="browser audio")
    check("A TITLE THAT IS NOT A LINE IN THE PROJECT'S tasks.md IS REFUSED "
          "AT CREATION", ok, False)
    check("...and nothing was filed", pool.store.all(), [])
    check("...the refusal names the project and the title it could not find",
          "browser-audio" in why and "Sign the app" in why, True)
    check("...and LISTS the open lines, so the caller can pick one",
          all(t in why for t in ("Move the echo gate to the browser",
                                 "Duplicate line")), True)
    check("...without offering a line that is already ticked",
          "Already done and ticked" in why, False)

    # ── a title that IS a line binds ───────────────────────────────────
    ok, label = pool.queue_task("echomove", "do it",
                                title="Move the echo gate to the browser",
                                project="browser audio")
    check("a title matching exactly one open line files", ok, True)
    minted = line_id_of("Move the echo gate to the browser")
    check("...and the record carries that line's id",
          pool.store.load(label).task_line_id, minted)
    check("...and the title never picks up the id",
          pool.store.load(label).title, "Move the echo gate to the browser")

    # ── a line that predates stamping is stamped BY the door ───────────
    # every file that existed at boot was stamped by the migration, so the
    # unstamped case is a tasks.md written during the session — which is
    # exactly when someone files against a line they just wrote.
    _, late = work.project_create(name="late arrival", problem="x")
    work.section_write(scope=f"projects/{late}", file="tasks.md",
                       content="# Tasks\n\n- [ ] Ship the late line\n")
    check("a line written after boot carries no id yet",
          line_id_of("Ship the late line", late), "")
    ok, late_label = pool.queue_task("lateline", "do it",
                                     title="Ship the late line", project=late)
    check("filing against it still binds", ok, True)
    late_id = line_id_of("Ship the late line", late)
    check("...and THE FILE ON DISK now carries a freshly minted id",
          bool(_ID_RE.search(line_on_disk("Ship the late line", late))), True)
    check("...the same id the record was created with",
          pool.store.load(late_label).task_line_id, late_id)
    check("...and the line's prose is otherwise untouched",
          _ID_RE.sub("", line_on_disk("Ship the late line", late)),
          "- [ ] Ship the late line")

    # ...and two unstamped lines wearing one title: the refusal stamps them
    # so it has something to offer that tells them apart
    work.section_write(scope=f"projects/{late}", file="tasks.md",
                       content=("# Tasks\n\n- [ ] Twin line\n"
                                "- [ ] Twin line\n"))
    ok, why = pool.queue_task("twins", "do it", title="Twin line",
                              project=late)
    check("two unstamped lines with one title refuse", ok, False)
    twin_ids = [r["task_line_id"] for r in work.task_lines(late)]
    check("...having stamped both, so the refusal names them",
          all(t and f"^{t}" in why for t in twin_ids), True)

    # binding a second card to the same, now-stamped line re-uses the id
    # rather than minting a second one — an id is minted once (0035)
    ok2, label2 = pool.queue_task("echomove2", "do it again",
                                  title="Move the echo gate to the browser",
                                  project=slug)
    check("a second card on the same line re-uses that line's id, never "
          "mints a second", pool.store.load(label2).task_line_id, minted)

    # ── an explicit id is exact, and never widens to a title ────────────
    pool2 = fresh("explicit")
    ok, why = pool2.queue_task("byid", "do it",
                               title="Move the echo gate to the browser",
                               project=slug, task_line_id="ffffffffffff")
    check("an explicit line id matching nothing is REFUSED", ok, False)
    check("...even though the title alone would have matched — an id that "
          "fails to resolve never falls back wider (0035)",
          "ffffffffffff" in why, True)
    check("...and nothing was filed", pool2.store.all(), [])

    ok, label = pool2.queue_task("byid2", "do it", title="whatever the card "
                                 "is called", project=slug,
                                 task_line_id=minted)
    check("an explicit id matching one open line files, title unread", ok, True)
    check("...and binds to exactly that line",
          pool2.store.load(label).task_line_id, minted)

    ok, why = pool2.queue_task("noproj", "do it", title="x",
                               task_line_id=minted)
    check("a line id with no project at all is refused — a line lives in a "
          "project", ok, False)

    # ── ambiguity refuses rather than picking the first ─────────────────
    ok, why = pool2.queue_task("dupe", "do it", title="Duplicate line",
                               project=slug)
    check("a title matching two open lines refuses rather than taking the "
          "first", ok, False)
    check("...and says how many it matched", "2 open task lines" in why, True)
    check("...and names them by id, so the refusal can be acted on",
          all(f"^{r['task_line_id']}" in why for r in work.task_lines(slug)
              if r["title"] == "Duplicate line"), True)

    # ── a ticked line is not an open line ──────────────────────────────
    work.stamp_task_lines(slug)          # the rest of the file, ids and all
    ticked = line_id_of("Already done and ticked")
    check("the ticked line has an id of its own", bool(ticked), True)
    ok, why = pool2.queue_task("done-line", "do it",
                               title="Already done and ticked", project=slug,
                               task_line_id=ticked)
    check("an id naming a line that is already ticked is refused, not bound",
          ok, False)
    check("...and says so rather than just 'not found'", "ticked" in why, True)
    ok, why = pool2.queue_task("done-title", "do it",
                               title="Already done and ticked", project=slug)
    check("...and its title is not a way in either", ok, False)

    # ── explicitly no project: the one-argument path, unchanged ────────
    pool3 = fresh("loose")
    ok, loose = pool3.queue_task("sc5b", "write the draft", title="Draft sc5b",
                                 executor="assistant")
    check("filing with no project files, with no extra argument", ok, True)
    check("...and carries no line id", pool3.store.load(loose).task_line_id, "")
    ok, rem = pool3.queue_task("milk", "", title="Buy milk", executor="me")
    check("a `me` reminder is untouched by any of this", ok, True)
    check("...still a reminder", pool3.store.load(rem).executor, "me")
    ok, empty = pool3.queue_task("explicit-none", "x", title="Explicitly none",
                                 project="")
    check("project='' is a declared choice, not a refusal", ok, True)

    # ── the other door enforces the same rule, from the same validator ──
    ok, why, ran = pool3.file_task("appsign2", "sign it", title="Sign the app",
                                   project=slug)
    check("file_task — the socket's task_queue act — refuses it too", ok, False)
    check("...with the same listing, because there is one validator",
          "Duplicate line" in why, True)
    dupe_id = next(r["task_line_id"] for r in work.task_lines(slug)
                   if r["title"] == "Duplicate line")
    ok, lbl, ran = pool3.file_task("echofile", "do it", title="Duplicate line",
                                   project=slug, task_line_id=dupe_id)
    check("...and binds by id when given one — the ambiguity the title "
          "could not resolve", ok, True)
    check("...to the line that id names", pool3.store.load(lbl).task_line_id,
          dupe_id)

    # ── the edit door: A holds here too, or filing loose then editing a
    #    project in is a back door straight past the creation rule ───────
    pool4 = fresh("edit-door")
    ok, loose = pool4.queue_task("loose", "do a thing", title="Sign the app",
                                 project="")
    check("a loose task files with no friction", ok, True)
    ok, why = pool4.edit_queued(loose, project="browser audio")
    check("MOVING A QUEUED CARD ONTO A PROJECT IS REFUSED WHEN ITS TITLE "
          "IS NOT A LINE THERE", ok, False)
    check("...with the same listing the creation door gives",
          "Move the echo gate to the browser" in why, True)
    check("...and the record did not move", pool4.store.load(loose).task_line_id, "")

    echo_id = line_id_of("Move the echo gate to the browser")
    ok, _ = pool4.edit_queued(loose, project="browser audio",
                              task_line_id=echo_id)
    check("...and an explicit line id moves it", ok, True)
    check("...binding the record to that line",
          pool4.store.load(loose).task_line_id, echo_id)

    ok, _ = pool4.edit_queued(loose, priority="high")
    check("an edit that does not touch the project leaves the binding "
          "alone", pool4.store.load(loose).task_line_id, echo_id)

    ok, _ = pool4.edit_queued(loose, project="")
    check("clearing the project clears the line id with it — an id cannot "
          "outlive the file it lives in",
          (ok, pool4.store.load(loose).task_line_id), (True, ""))

    ok, why = pool4.edit_queued(loose, task_line_id=echo_id)
    check("a line id with no project is refused rather than guessed",
          ok, False)

    # ── spawn gets the same door (the browser-audio Steps 4a/4b bug) ────
    # `spawn` used to take no --project/--task at all, so a task could be
    # spawned, finished, merged — and the checkbox stayed unticked because
    # nothing ever bound it to a line. `_resolve_project_task` is the one
    # validator queue_task already uses; this proves spawn reaches it too,
    # not a second copy of the rule.
    print("\n  spawn: --project/--task reach the same validator as queue\n")

    from vori import janitor                                  # noqa: E402

    CFG.WORKER_WORKTREES = False
    real_bridge = workers.bridge_for

    class _FakeBridge:
        def __init__(self, **kw):
            self.session_id = "fake-session-spawn"
            self.alive = True

        def start(self):
            pass

        def send(self, text):
            pass

        def wait_for_turn(self, timeout=0, turn=None):
            return None

        def interrupt(self):
            pass

        def stop(self):
            self.alive = False

    workers.bridge_for = lambda **kw: _FakeBridge(**kw)

    try:
        pool5 = fresh("spawn-door")
        # realistic setup: this session's active work IS the project being
        # spawned into, exactly the shape the real Steps 4a/4b loss had.
        work.set_active_stream(slug)

        ok, why = pool5.spawn("spappsign", "sign the app", title="Sign the app",
                              project="browser audio")
        check("spawn refuses a title that is not an open line, same as "
              "queue_task", ok, False)
        check("...naming the project and the title it could not find",
              "browser-audio" in why and "Sign the app" in why, True)
        check("...and listing the open lines, same shape as queue's refusal",
              all(t in why for t in ("Move the echo gate to the browser",
                                     "Duplicate line")), True)
        check("...and nothing was spawned", pool5.store.all(), [])

        ok, slabel = pool5.spawn("spechomove", "do it",
                                 title="Move the echo gate to the browser",
                                 project="browser audio")
        check("spawn with a title matching one open line binds", ok, True)
        check("...to that line's id",
              pool5.store.load(slabel).task_line_id, minted)

        # --task ^id takes precedence over title, exactly like queue: a
        # title that does NOT match the line's prose still binds when the
        # id is given directly — this is the exact shape of the real bug,
        # where the spawn's short --title never matched the checklist
        # line's exact wording.
        ok, ilabel = pool5.spawn("spbyid", "do it",
                                 title="whatever this card is called",
                                 project=slug, task_line_id=minted)
        check("spawn --task binds by id, title unread", ok, True)
        check("...to exactly that line",
              pool5.store.load(ilabel).task_line_id, minted)

        ok, why = pool5.spawn("spbadid", "do it", title="x", project=slug,
                              task_line_id="ffffffffffff")
        check("an explicit --task matching nothing is refused, never "
              "falls back to title (0035)", ok, False)

        ok, loose_label = pool5.spawn("looseSpawn", "do it",
                                      title="Loose spawn")
        check("spawn with no project still works, unchanged", ok, True)
        check("...and carries no line id",
              pool5.store.load(loose_label).task_line_id, "")

        # ── the other half: the finish path actually ticks the box ──────
        # `ilabel` is bound by id alone, with a title that does not match
        # the checkbox line's prose — the exact shape that proves the tick
        # keys off task_line_id, not off a title guess.
        irec = pool5.store.load(ilabel)
        irec.status = tasks.FINISHED
        irec.worktree_path = ""
        pool5.store.save(irec)
        check("the record carries what done_event needs before the tick",
              (irec.stream, irec.task_line_id, bool(irec.title)),
              (slug, minted, True))
        janitor.done_event(irec)
        check("the janitor ticks the checkbox for a directly-spawned, "
              "bound task",
              _ID_RE.sub("", line_on_disk("Move the echo gate to the browser")),
              "- [x] Move the echo gate to the browser")
        check("...and done_event records it done",
              irec.done_at > 0, True)
    finally:
        workers.bridge_for = real_bridge

    # ── the remaining half of the gap: `irec` above only ticked because
    # `work.set_active_stream(slug)` gave it a `stream` — on a real machine
    # with no streams filed, `spawn --project` binds `task_line_id` alone
    # (`rec.stream` stays "", and `TaskRecord.project` doesn't exist at
    # all any more) and the old `stream or project` gate in `done_event`
    # never ticks. These drive `done_event` directly against that exact
    # shape, with no stream at all. ──
    print("\n  done_event: task_line_id alone resolves the project "
          "(the second half of Steps 4a/4b)\n")

    # Line 485 set the active stream and never cleared it. Before R7 that
    # was invisible here, because `queue_task` did not read the stream at
    # all; now it does, so the rig has to be put back into the shape the
    # block above describes — no stream filed — or it proves nothing.
    work.set_active_stream("")

    _, idonly_proj = work.project_create(name="id only project", problem="x")
    work.section_write(scope=f"projects/{idonly_proj}", file="tasks.md",
                       content="# Tasks\n\n- [ ] Bind by id only\n")
    ok, id_only_label = pool.queue_task(
        "idonlybind", "do it", title="Bind by id only", project=idonly_proj)
    check("bound to a fresh project's line", ok, True)
    id_only_id = line_id_of("Bind by id only", idonly_proj)
    check("bound with task_line_id, its only identity now",
          pool.store.load(id_only_label).task_line_id,
          id_only_id)
    id_only = pool.store.load(id_only_label)
    check("...and rec.stream is empty too — no active stream on this rig, "
          "exactly the production shape",
          id_only.stream, "")
    id_only.status = tasks.FINISHED
    pool.store.save(id_only)
    janitor.done_event(id_only)
    check("done_event ticks the line by task_line_id alone, stream and "
          "project both blank",
          _ID_RE.sub("", line_on_disk("Bind by id only", idonly_proj)),
          "- [x] Bind by id only")
    check("...and records the event as done",
          id_only.done_at > 0, True)

    before_slug = v.read(work_mod.stage_path(slug, "tasks"))
    before_late = v.read(work_mod.stage_path(late, "tasks"))
    # Creation itself refuses an id matching nothing (already covered
    # above for spawn); built by hand here to drive `done_event` straight
    # at the case where a record somehow carries one anyway.
    bad_id_rec = tasks.TaskRecord(label="unresolvable", status=tasks.FINISHED,
                                  title="whatever title", task_line_id="ffffffffffff",
                                  stream="")
    pool.store.save(bad_id_rec)
    try:
        janitor.done_event(bad_id_rec)
        raised = False
    except Exception as e:
        raised = True
        print(f"        raised: {e!r}")
    check("an id that resolves to no project does not raise", raised, False)
    check("...and done_event still records it done (the tick is what's "
          "skipped, not the event)", bad_id_rec.done_at > 0, True)
    check("...and it refused rather than defaulting wider: neither "
          "project's tasks.md was touched",
          (v.read(work_mod.stage_path(slug, "tasks")),
           v.read(work_mod.stage_path(late, "tasks"))),
          (before_slug, before_late))

    # The `rec.project`/`stream or project` fallback is gone with no
    # replacement (row 2), and the field itself is gone too (row 5): a
    # record with a title but no task_line_id no longer ticks by title
    # here — it refuses, same as an unresolvable id above. Resolution is
    # `task_line_id` alone, always.
    _, legacy_slug = work.project_create(name="legacy project", problem="x")
    work.section_write(scope=f"projects/{legacy_slug}", file="tasks.md",
                       content="# Tasks\n\n- [ ] Legacy task no id\n")
    legacy_rec = tasks.TaskRecord(label="legacyrec", status=tasks.FINISHED,
                                  title="Legacy task no id",
                                  stream="", task_line_id="")
    janitor.done_event(legacy_rec)
    check("a record with a project field but NO task_line_id is not "
          "ticked by title — the project/stream fallback is gone "
          "(decision 0035: refuse, don't widen)",
          line_on_disk("Legacy task no id", legacy_slug),
          "- [ ] Legacy task no id")
    check("...but the event is still recorded done — the tick is what's "
          "skipped, not the event",
          legacy_rec.done_at > 0, True)

    work_mod.set_current(None)

print(f"\n  {sum(_results)}/{len(_results)} checks passed\n")
sys.exit(0 if all(_results) else 1)
