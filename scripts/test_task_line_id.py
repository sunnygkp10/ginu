#!/usr/bin/env python3
"""task_line_id: the checkbox line's own id (task-core-design.md, step 1).

Guards the step-1 acceptance list:
  - `task_line_id` round-trips through the record's JSON persistence,
    defaulting to "" for a record written before the field existed
  - stamping a tasks.md file is a no-op except for the trailing ids, and
    running it twice mints nothing new
  - a line's id survives a reword of its prose
  - the id never leaks into a checkbox row's displayed title

The boot-time backfill migration (`workers._migrate_task_line_ids`, which
matched a record to a line by exact title against its `rec.project`) was
deleted with the field itself (unified-state row 5) — there is no `project`
left to match from. The stamp sweep it also used to trigger survives on
its own as `workers._stamp_all_task_lines`, exercised below.

Run:  .venv/bin/python scripts/test_task_line_id.py
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

# Route the task log to scratch before anything under vori/ is imported —
# same rule test_workers.py follows: a fixture label must never land in the
# real ~/.vori/task-log.jsonl.
_TASKLOG_PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")
os.environ["VORI_TASK_LOG_PATH"] = _TASKLOG_PATH
os.environ["VORI_VERIFY"] = "0"

from vori import tasklog, tasks, workers  # noqa: E402
from vori import work as work_mod  # noqa: E402

tasklog.PATH = _TASKLOG_PATH

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


_ID_RE = re.compile(r"\s\^[0-9a-f]{12}$", re.M)

print("\n  TaskRecord.task_line_id\n")

check("defaults to ''", tasks.TaskRecord(label="x").task_line_id, "")

# a record written before the field existed: no key at all in the dict
old_dict = {"label": "old", "title": "t", "status": "finished"}
loaded = tasks._from_dict(old_dict)
check("a dict with no task_line_id key loads with the default",
      loaded.task_line_id, "")

store = tasks.TaskStore(root=tempfile.mkdtemp())
rec = tasks.TaskRecord(label="auth", title="fix the router",
                       task_line_id="abc123def456")
store.save(rec)
back = store.load("auth")
check("a set task_line_id round-trips through disk", back.task_line_id, "abc123def456")

print("\n  stamping (work._stamp_line_ids / _split_line_id)\n")

original = ("# Tasks\n\n"
           "- [ ] Ship the first thing\n"
           "- [x] Write the ADR\n"
           "  a note indented under it\n"
           "- [ ] Duplicate title\n"
           "- [ ] Duplicate title\n")
stamped, n = work_mod._stamp_line_ids(original)
check("stamps every checkbox line", n, 4)

ids = _ID_RE.findall(stamped)
check("one id minted per checkbox line", len(ids), 4)
check("ids are 12 lowercase hex chars, distinct",
      len(set(m.strip().lstrip("^") for m in ids)), 4)

stripped = "\n".join(_ID_RE.sub("", line) for line in stamped.splitlines())
check("stripping the ids gives back the original text",
      stripped + "\n", original)

restamped, n2 = work_mod._stamp_line_ids(stamped)
check("a second pass mints nothing new", n2, 0)
check("...and the bytes are unchanged", restamped, stamped)

# reword one line's prose, keeping its id — the id must survive
lines = stamped.splitlines()
target = next(i for i, l in enumerate(lines) if l.startswith("- [ ] Ship"))
m = _ID_RE.search(lines[target])
first_id = m.group(0).strip().lstrip("^")
lines[target] = "- [ ] Ship the FIRST thing, reworded" + m.group(0)
reworded_text = "\n".join(lines) + "\n"
prose, line_id = work_mod._split_line_id(
    work_mod._CHECKBOX_RE.match(lines[target]).group(2))
check("the reword keeps the prose separable from the id",
      prose, "Ship the FIRST thing, reworded")
check("...and the id itself is untouched by the reword", line_id, first_id)
_, n3 = work_mod._stamp_line_ids(reworded_text)
check("re-stamping a reworded-but-still-id-bearing file mints nothing new", n3, 0)

print("\n  _task_rows never leaks the id into the displayed title\n")

rows = work_mod._task_rows(stamped)
check("four rows", len(rows), 4)
for r in rows:
    check(f"row {r['n']!r} title carries no '^'", "^" in r["title"], False)
    check(f"row {r['n']!r} carries its own task_line_id", bool(r["task_line_id"]), True)
check("row titles match the original prose",
      [r["title"] for r in rows],
      ["Ship the first thing", "Write the ADR", "Duplicate title", "Duplicate title"])

print("\n  Work.stamp_task_lines writes through the vault writer, one commit\n")

with tempfile.TemporaryDirectory() as tmp:
    os.environ["VORI_HOME"] = tmp
    from vori.storage import bootstrap, secrets
    from vori.storage.index import Index
    from vori.storage.writer import VaultWriter

    v = bootstrap.start(skip_lock=True).vault
    idx = Index.load_or_rebuild(v)
    w = VaultWriter(v, index=idx, content_lint=secrets.lint_content)
    work = work_mod.Work(vault=v, writer=w, index=idx)
    work_mod.set_current(work)

    ok, alpha = work.project_create(name="alpha project", problem="x")
    check("alpha project created", ok, True)
    ok, beta = work.project_create(name="beta project", problem="x")
    check("beta project created", ok, True)

    work.section_write(scope=f"projects/{alpha}", file="tasks.md",
                       content=("# Tasks\n\n"
                                "- [ ] Ship the first thing\n"
                                "- [ ] Duplicate title\n"
                                "- [ ] Duplicate title\n"
                                "- [ ] Never referenced by any record\n"))
    work.section_write(scope=f"projects/{beta}", file="tasks.md",
                       content="# Tasks\n\n- [ ] Fix the thing\n")

    before_head = v.head()
    n_alpha = work.stamp_task_lines(alpha)
    check("stamps alpha's four lines", n_alpha, 4)
    check("...as one commit", v.head() != before_head, True)
    head_after_first_stamp = v.head()

    n_alpha_again = work.stamp_task_lines(alpha)
    check("a second stamp of the same file writes nothing", n_alpha_again, 0)
    check("...no new commit", v.head(), head_after_first_stamp)

    n_beta = work.stamp_task_lines(beta)
    check("stamps beta's one line", n_beta, 1)

    print("\n  workers._stamp_all_task_lines: the sweep the deleted "
          "migration used to trigger, now standing on its own\n")

    ok, gamma = work.project_create(name="gamma project", problem="x")
    check("gamma project created", ok, True)
    work.section_write(scope=f"projects/{gamma}", file="tasks.md",
                       content="# Tasks\n\n- [ ] Ship gamma\n")

    n_sweep = workers._stamp_all_task_lines(work)
    check("sweeps gamma's one still-unstamped line", n_sweep, 1)
    check("...leaving alpha's already-stamped lines untouched",
          all(r["task_line_id"] for r in work.task_lines(alpha)), True)

    n_sweep2 = workers._stamp_all_task_lines(work)
    check("a second sweep, with nothing left unstamped anywhere, stamps nothing",
          n_sweep2, 0)

print(f"\n  {'all passed' if all(_results) else f'{_results.count(False)} failed'}")
sys.exit(0 if all(_results) else 1)
