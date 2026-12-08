#!/usr/bin/env python3
"""`tasks.page` query: slim board rows, paged, filtered (on-demand remote T19,
server half). Covers the load-more path, not just the first page (design §1.6).

    python scripts/test_tasks_page.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, ROOT)
os.environ.setdefault("VORI_HOME", tempfile.mkdtemp())

from vori import tasklog, tasks  # noqa: E402
from vori import workers as W  # noqa: E402
from vori.state.registry import Registry  # noqa: E402

assert os.path.realpath(W.__file__).startswith(os.path.realpath(ROOT))
tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")

FAILS: list[str] = []


def check(what, ok):
    print(("  ok  " if ok else "FAIL  ") + what)
    if not ok:
        FAILS.append(what)


store = tasks.TaskStore(root=tempfile.mkdtemp())
now = time.time()


def add(label, status, **kw):
    store.save(tasks.TaskRecord(label=label, prompt="a prompt " * 200, spawned_at=kw.pop("spawned_at", 1.0),
                                status=status, **kw))


for i in range(30):
    add(f"run{i:02d}", tasks.RUNNING, spawned_at=100.0 + i)
add("blk", tasks.BLOCKED, question="may I?", blocked_since=5.0)
for i in range(7):
    add(f"q{i}", tasks.QUEUED, queued_at=10.0 + i, spawned_at=0.0,
        priority="low" if i == 0 else "normal")
add("qhigh", tasks.QUEUED, queued_at=99.0, priority="high")
add("fresh", tasks.FINISHED, terminal_at=now - 60, updated_at=now - 60)
add("seen", tasks.FINISHED, terminal_at=now - 30, updated_at=now - 30, seen_at=now - 10)
add("old", tasks.FINISHED, terminal_at=now - 10 * 86400, updated_at=now - 10 * 86400)
add("ticked", tasks.DONE, terminal_at=now - 20, updated_at=now - 20, executor="me")
add("wf", tasks.RUNNING, source="workflow:nightly", spawned_at=500.0)
add("tab", tasks.IDLE, kind=W.IDE_KIND)

pool = object.__new__(W.WorkerPool)
pool.workers = {}
pool.store = store

reg = Registry()
W.register_agent_queries(reg, lambda: pool)
check("tasks.page is registered", "tasks.page" in reg.queries)


def page(**kw):
    return reg.run_query("tasks.page", kw)


print("\nthe first page, slim")
r = page(page=0, size=10, filter={"lane": "running"})
check("ten rows, true total (workflow and IDE tab excluded)",
      len(r["rows"]) == 10 and r["total"] == 30)
check("newest spawned first", r["rows"][0]["label"] == "run29")
check("rows hold only the card's fields",
      all(set(row) <= set(W.TASK_ROW_FIELDS) for row in r["rows"])
      and "prompt" not in r["rows"][0] and "tail" not in r["rows"][0])
import json  # noqa: E402
full = W._record_view(store.load("run29"), [])
check("a row is a small fraction of the full record",
      len(json.dumps(r["rows"][0])) * 2 < len(json.dumps(full)))
check("counts are per lane, header-true",
      r["counts"]["running"] == 30 and r["counts"]["blocked"] == 1
      and r["counts"]["queued"] == 8)

print("\nload more: paging walks every row once")
seen: list[str] = []
pg = 0
while True:
    r = page(page=pg, size=8, filter={"lane": "running"})
    if not r["rows"]:
        break
    seen += [x["label"] for x in r["rows"]]
    pg += 1
    assert pg < 20
check("all 30 reached, no duplicates, none missing",
      len(seen) == 30 and len(set(seen)) == 30
      and set(seen) == {f"run{i:02d}" for i in range(30)})
check("past the end: empty rows, true total (not an error)",
      page(page=99, size=8, filter={"lane": "running"})["total"] == 30
      and page(page=99, size=8, filter={"lane": "running"})["rows"] == [])
check("size is bounded", page(size=10_000)["size"] == W.TASKS_PAGE_MAX
      and page(size=-4)["size"] == 1 and page(page=-3)["page"] == 0)
try:
    page(page="x", size="y", filter="nope")
    check("malformed params are refused by the registry", False)
except Exception as e:  # noqa: BLE001
    check("malformed params are refused by the registry (invalid)",
          getattr(e, "code", "") == "invalid")
check("a non-dict filter handed straight to the pool degrades to no filter",
      pool.tasks_page(0, 5, "nope")["total"] > 30)

print("\nlanes and order")
q = page(size=50, filter={"lane": "queued"})
check("queued: priority band, then queued_at",
      [x["label"] for x in q["rows"]][:3] == ["qhigh", "q1", "q2"]
      and q["rows"][-1]["label"] == "q0")
d = page(size=50, filter={"lane": "done"})
dl = [x["label"] for x in d["rows"]]
ups = [x["updated_at"] for x in d["rows"]]
# `store.save` stamps updated_at itself, so the order among equals is the
# save order: assert the rule, not a hand-set timestamp.
check("done: unseen block first, then the rest; a ticked reminder is not in it",
      set(dl[:2]) == {"fresh", "old"} and set(dl[2:]) == {"seen"})
check("done: newest updated_at first within the unseen block",
      ups[0] >= ups[1])
check("done: window_s drops what aged off, keeps the rest",
      "old" not in [x["label"] for x in page(size=50, filter={"lane": "done", "window_s": 86400})["rows"]]
      and "old" in [x["label"] for x in d["rows"]])
check("`new` counts unseen finished work in the window only",
      page(filter={"window_s": 86400})["new"] == 1)
check("blocked row carries its question",
      page(filter={"lane": "blocked"})["rows"][0]["question"] == "may I?")

print("\nfilters")
check("workflow-spawned hidden by default, shown on request",
      "wf" not in [x["label"] for x in page(size=100, filter={"lane": "running"})["rows"]]
      and page(filter={"lane": "running", "workflow": True})["total"] == 31)
check("an unknown lane means no lane filter, not an empty page",
      page(size=100, filter={"lane": "bogus"})["total"] > 30)
p0 = page(filter={"project": "no-such-project"})
check("a project filter applies before paging (nothing matches)",
      p0["total"] == 0 and p0["rows"] == [])
check("…and `projects` still lists the board's own slugs", isinstance(p0["projects"], list))

reg2 = Registry()
W.register_agent_queries(reg2, lambda: None)
try:
    reg2.run_query("tasks.page", {})
    check("no pool refuses", False)
except Exception as e:  # noqa: BLE001
    check("no pool refuses with unavailable", getattr(e, "code", "") == "unavailable")

print("\nB3: the Done window")
add("stamped_only_updated", tasks.FINISHED)          # no terminal_at/done_at
rec_u = store.load("stamped_only_updated")
rec_u.updated_at = now - 3 * 86400
rec_u.terminal_at = rec_u.done_at = 0.0     # save() stamps terminal_at
store.save(rec_u, touch=False)
add("nostamp", tasks.FINISHED)
rec_n = store.load("nostamp")
rec_n.updated_at = 0.0
rec_n.terminal_at = rec_n.done_at = 0.0
store.save(rec_n, touch=False)
win = page(size=100, filter={"lane": "done", "window_s": 86400})
wl = [x["label"] for x in win["rows"]]
check("a ticked reminder is excluded from the Done lane", "ticked" not in wl)
check("...and from counts.done", win["counts"]["done"] == len(wl))
check("a record with only updated_at ages out by it",
      "stamped_only_updated" not in wl)
check("a record with no timestamp at all ages out", "nostamp" not in wl)
check("a fresh one is kept", "fresh" in wl and "seen" in wl)
check("without a window nothing is dropped but the reminder",
      "nostamp" in [x["label"] for x in page(size=100, filter={"lane": "done"})["rows"]])

print("\nB3: the next_up filter")
from vori import work as work_mod  # noqa: E402
import datetime as _dt  # noqa: E402
iso = lambda d: (_dt.date.today() + _dt.timedelta(days=d)).isoformat()  # noqa: E731
add("p1a", tasks.QUEUED, queued_at=1.0, spawned_at=0.0, task_line_id="L1")
add("p1b", tasks.QUEUED, queued_at=2.0, spawned_at=0.0, task_line_id="L2")
add("p1me", tasks.QUEUED, queued_at=2.0, spawned_at=0.0, task_line_id="L0", executor="me")
add("p2a", tasks.QUEUED, queued_at=3.0, spawned_at=0.0, task_line_id="L3")
add("pclosed", tasks.QUEUED, queued_at=3.0, spawned_at=0.0, task_line_id="L4")
add("loose_due_old", tasks.QUEUED, queued_at=1000.0, spawned_at=0.0, due=iso(2))
add("loose_due_new", tasks.QUEUED, queued_at=2000.0, spawned_at=0.0, due=iso(-3))
add("loose_far", tasks.QUEUED, queued_at=3000.0, spawned_at=0.0, due=iso(30))
add("loose_nodue", tasks.QUEUED, queued_at=4000.0, spawned_at=0.0)


class _FakeWork:
    def projects(self):
        row = lambda i, done=False: {"task_line_id": i, "done": done}  # noqa: E731
        return [
            {"status": "active", "tasks": {"rows": [row("L9", True), row("L0"), row("L1"), row("L2")]}},
            {"status": "active", "tasks": {"rows": [row("L3")]}},
            {"status": "closed", "tasks": {"rows": [row("L4")]}},
        ]


work_mod._current = _FakeWork()
nu = page(size=50, filter={"lane": "queued", "next_up": True})
nl = [x["label"] for x in nu["rows"]]
check("next up = each active project's run-next row + loose due within 7 days",
      set(nl) == {"p1a", "p2a", "loose_due_old", "loose_due_new"})
check("...a user's own reminder is skipped as run-next (p1me), as in Work",
      "p1me" not in nl and "p1b" not in nl)
check("...a closed project contributes nothing", "pclosed" not in nl)
check("run-next rows first, then loose newest created first",
      nl[2:] == ["loose_due_new", "loose_due_old"])
check("counts.next_up follows the same set", nu["counts"]["next_up"] == 4)
work_mod._current = None
check("with Work down, only loose due rows are next up",
      {x["label"] for x in page(size=50, filter={"lane": "queued", "next_up": True})["rows"]}
      == {"loose_due_old", "loose_due_new"})

print("\nthe classifier matches the board's `lane()`")
check("statuses fold the way shared.tsx does",
      W._task_lane("spawned") == "running" and W._task_lane("running") == "running"
      and W._task_lane("blocked") == "blocked" and W._task_lane("queued") == "queued"
      and W._task_lane("finished") == "done" and W._task_lane("something-new") == "done")
print()
sys.exit(1 if FAILS else 0)
