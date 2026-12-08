#!/usr/bin/env python3
"""Task comments (tasks-board design §7, B4): store, count, archive, delete,
and the brief a queued agent task is spawned with.
Run:  python scripts/test_task_comments.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-comments-")

from vori import tasklog, tasks, workers  # noqa: E402
from vori.state.registry import Registry  # noqa: E402

tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")
_results: list[bool] = []


def check(name, got, want):
    ok = got == want
    _results.append(ok)
    print(f"{'  ok' if ok else 'FAIL'}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


store = tasks.TaskStore(tempfile.mkdtemp(prefix="vori-comments-store-"))
pool = workers.WorkerPool(on_event=lambda *a: None, store=store)
store.save(tasks.TaskRecord(label="job", status="queued", prompt="do the thing",
                            executor="engineer", title="Job", run_id="run-1"))

check("no comments yet", pool.store.comments("job"), [])
ok, why, row = pool.add_comment("job", "  use the v2 endpoint  ")
check("a comment is filed", ok, True)
check("...trimmed, with an id, a time and an author",
      (row["text"], row["by"], bool(row["id"]), row["at"] > 0),
      ("use the v2 endpoint", "user", True, True))
pool.add_comment("job", "and keep it small", by="me")
got = store.comments("job")
check("oldest first", [c["text"] for c in got],
      ["use the v2 endpoint", "and keep it small"])
check("the record carries the count", store.load("job").comment_count, 2)
check("...and the wire view does", workers._record_view(store.load("job"), [])["comment_count"], 2)
check("empty text refuses", pool.add_comment("job", "   ")[0], False)
check("an unknown task refuses", pool.add_comment("ghost", "hi")[0], False)
check("an over-long comment refuses",
      pool.add_comment("job", "x" * (store.COMMENT_MAX + 1))[0], False)
check("a refused comment adds nothing", len(store.comments("job")), 2)

reg = Registry()
workers.register_agent_queries(reg, lambda: pool)
check("task.comments query returns the thread",
      [c["text"] for c in reg.run_query("task.comments", {"label": "job"})["comments"]],
      ["use the v2 endpoint", "and keep it small"])

seen = {}
pool.spawn = lambda label, prompt, **kw: (seen.update(prompt=prompt) or (True, "ok"))
pool.run_queued("job")
check("spawn prompt keeps the brief", seen["prompt"].startswith("do the thing"), True)
check("...and appends the comments under Notes",
      seen["prompt"].endswith("Notes\n- use the v2 endpoint\n- and keep it small"), True)
store.save(tasks.TaskRecord(label="bare", status="queued", prompt="plain",
                            executor="engineer"))
pool.run_queued("bare")
check("no comments: the brief is untouched", seen["prompt"], "plain")

# archive: the thread follows the record
store.save(tasks.TaskRecord(label="done1", status="cancelled", prompt="p",
                            run_id="run-9"))
pool.add_comment("done1", "kept for history")
store.archive("done1")
check("archived: live file gone", store.comments("done1"), [])
check("...the thread is found by run id",
      [c["text"] for c in store.comments("done1", "run-9")], ["kept for history"])

# delete removes it
ok, _ = pool.delete_task("job")
check("delete succeeded", ok, True)
check("delete removes the comments file",
      os.path.exists(store._comments_path("job")), False)

# the voice verb
store.save(tasks.TaskRecord(label="v", status="queued", prompt="p", executor="engineer"))
srv = workers.VerbServer(pool)
res = srv._dispatch({"verb": "comment", "label": "v", "text": "from the shell"})
check("the voice/shell verb files a comment", (res["ok"], len(store.comments("v"))), (True, 1))
check("...and refuses empty text in words",
      srv._dispatch({"verb": "comment", "label": "v", "text": " "})["ok"], False)
print(f"\n  {sum(_results)}/{len(_results)} passed\n")
sys.exit(0 if all(_results) else 1)
