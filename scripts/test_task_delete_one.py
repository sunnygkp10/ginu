#!/usr/bin/env python3
"""One `task_delete` (tasks-board design §7, B6): the board's delete of a
queued, project-bound task goes through Work's `task_line_delete`, so the
`tasks.md` line and the card leave together and the undo payload comes back.
Loose and closed records delete the record only; a live one is refused.

Run:  python scripts/test_task_delete_one.py
"""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile

os.environ["VORI_VERIFY"] = "0"
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
TMP = tempfile.mkdtemp(prefix="vori-delone-")
os.environ["VORI_HOME"] = TMP

from vori import tasklog, tasks, workers  # noqa: E402
from vori import work as work_mod  # noqa: E402
from vori.storage import bootstrap, secrets  # noqa: E402
from vori.storage.index import Index  # noqa: E402
from vori.storage.writer import VaultWriter  # noqa: E402

tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")
FAILED = 0


def check(name, ok, detail=""):
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    FAILED += 0 if ok else 1


v = bootstrap.start(skip_lock=True).vault
idx = Index.load_or_rebuild(v)
work = work_mod.Work(vault=v, writer=VaultWriter(v, index=idx, content_lint=secrets.lint_content),
                     index=idx)
store = tasks.TaskStore(root=tempfile.mkdtemp(prefix="vori-delone-store-"))
pool = workers.WorkerPool(on_event=lambda *a: None, store=store)

# wire Work to the pool the way the session does
def by_line(lid):
    return next((r for r in store.all() if r.task_line_id == lid), None)


work.board_status = lambda slug, title, lid: (by_line(lid).status if by_line(lid) else "")
work.board_remove = lambda lid: pool.delete_task(by_line(lid).label) if by_line(lid) else (True, "")

ok, slug = work.project_create(name="Deleter", problem="d")
work.section_write(scope=f"projects/{slug}", file="tasks.md",
                   content="## Build\n\n- [ ] first\n- [ ] second\n- [ ] third\n- [ ] fourth\n")
work.stamp_task_lines(slug)
ids = [r["task_line_id"] for r in work.project(slug)["tasks"]["rows"]]
TASKS = work_mod.stage_path(slug, "tasks")


def bound(label, line, status="queued", **kw):
    store.save(tasks.TaskRecord(label=label, status=status, prompt="p",
                                executor="engineer", task_line_id=line, **kw))


bound("c1", ids[0])
bound("c2", ids[1], status="running", pid=1)
bound("c3", ids[2], status="finished", spawned_at=1.0)
store.save(tasks.TaskRecord(label="loose", status="queued", prompt="p", executor="engineer"))
bound("stale", "ffffffffffff")
before = v.read(TASKS)

# bound + queued: line and card go together
ok, why, data = workers.delete_task_act(pool, work, {"label": "c1"})
after = v.read(TASKS)
check("a queued bound task deletes", ok, why)
check("...its tasks.md line is gone", ids[0] not in after and "first" not in after, after)
check("...its card is gone", store.load("c1") is None)
check("...the reply carries Work's undo payload",
      data.get("previous_content") == before and "content_hash" in data and "removed" in data, str(data))
ok2, why2 = work.section_write(scope=f"projects/{slug}", file="tasks.md",
                               content=data["previous_content"], expected_hash=data["content_hash"])
check("...and that payload restores the file", ok2 and v.read(TASKS) == before, str(why2))

# the same act by project + line id (Work's form)
ok, why, data = workers.delete_task_act(pool, work, {"project": slug, "task_line_id": ids[3]})
check("{project, task_line_id} deletes the line", ok and ids[3] not in v.read(TASKS), why)

# live: refused, nothing touched
t0 = v.read(TASKS)
ok, why, _ = workers.delete_task_act(pool, work, {"label": "c2"})
check("a running task is refused", not ok, why)
check("...line and card untouched", v.read(TASKS) == t0 and store.load("c2") is not None)

# closed bound: record only
ok, why, data = workers.delete_task_act(pool, work, {"label": "c3"})
check("a closed record deletes the record only",
      ok and store.load("c3") is None and v.read(TASKS) == t0 and data == {}, why)

# loose: record only
ok, why, _ = workers.delete_task_act(pool, work, {"label": "loose"})
check("a loose queued task deletes the record only", ok and store.load("loose") is None
      and v.read(TASKS) == t0)

# bound to an id that resolves to nothing: never widens, record only
ok, why, _ = workers.delete_task_act(pool, work, {"label": "stale"})
check("an unresolvable binding deletes the record only", ok and store.load("stale") is None
      and v.read(TASKS) == t0, why)

check("an unknown label refuses", not workers.delete_task_act(pool, work, {"label": "ghost"})[0])
check("no label and no line id refuses", not workers.delete_task_act(pool, work, {})[0])
ok, why, _ = workers.delete_task_act(pool, work, {"project": slug, "task_line_id": "ffffffffffff"})
check("Work's form with a stale id refuses", not ok, why)

print(f"\n  {'all passed' if not FAILED else str(FAILED) + ' FAILED'}\n")
sys.exit(1 if FAILED else 0)
