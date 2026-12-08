#!/usr/bin/env python3
"""Archive history (archive-history): a label can own many runs, not one.

Before this, `TaskStore.archive()` filed every run under
`archive/<slug(label)>.json` — re-running the same label overwrote its own
previous archive entry via `os.replace`, so only the most recent run per
label ever survived, and `session.archived_list`'s `seen = {r["label"] ...}`
dedup would have hidden the rest even if the files had lived.

Four things proven here:

  1. Two runs of the same label BOTH survive in the archive — keyed on
     `run_id`, not the label.
  2. A run_id-less legacy record — and a pre-existing label-keyed archive
     file on disk, the shape every file predating this change actually
     has — still archives, still loads, and `save_archived` rewrites it in
     place rather than forking a second file.
  3. The per-label cap evicts within a busy label without touching another
     label's history; the per-agent cap does the same across labels for one
     noisy agent.
  4. `TaskStore.archived_list()` (what the `archived_list` act now calls)
     returns every run rather than collapsing them onto one per label.
  5. The resurrection guard in `save()` still refuses to un-archive a
     LABEL-keyed legacy file whose record carries a run_id — the shape
     every file currently in `archive/` has — while still letting a
     genuinely new run of that same label spawn.

Run:  .venv/bin/python scripts/test_task_archive.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from dataclasses import asdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["VORI_TASK_LOG_PATH"] = os.path.join(tempfile.mkdtemp(),
                                                "task-log.jsonl")

from vori import tasks  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def fresh_store() -> tasks.TaskStore:
    return tasks.TaskStore(root=tempfile.mkdtemp())


def archive_dir(store: tasks.TaskStore) -> str:
    return os.path.join(store.root, "archive")


print("\n  (1) two runs of the same label both survive\n")

store = fresh_store()
rec1 = tasks.TaskRecord(label="build", status=tasks.FINISHED,
                        pid=1, spawned_at=1.0, run_id="build@1",
                        summary="first run")
store.save(rec1)
store.archive("build")
check("the first run is off the live board", store.load("build") is None, True)

# a fresh run reuses the SAME label, as a re-run genuinely does
rec2 = tasks.TaskRecord(label="build", status=tasks.FINISHED,
                        pid=2, spawned_at=2.0, run_id="build@2",
                        summary="second run")
store.save(rec2)
check("re-running the same label is not blocked by its own archived past",
      store.load("build") is not None, True)
store.archive("build")

archived_builds = sorted((r.run_id, r.summary) for r in store.archived()
                         if r.label == "build")
check("both runs of 'build' are in the archive, not just the latest",
      archived_builds, [("build@1", "first run"), ("build@2", "second run")])
check("...as two distinct files on disk",
      len([n for n in os.listdir(archive_dir(store)) if "build" in n]), 2)


print("\n  (2) a run_id-less legacy record still archives and still loads\n")

store2 = fresh_store()
legacy = tasks.TaskRecord(label="old-shape", status=tasks.FINISHED,
                          pid=1, spawned_at=1.0, summary="predates run_id")
check("the fixture really has no run_id", legacy.run_id, "")
store2.save(legacy)
store2.archive("old-shape")
check("it landed at the legacy label-keyed path (no rename)",
      os.path.exists(os.path.join(archive_dir(store2), "old-shape.json")),
      True)
loaded = next(r for r in store2.archived() if r.label == "old-shape")
check("...and reads back intact", loaded.summary, "predates run_id")

# The shape every file on disk before this change actually has: run_id
# WAS already being stamped at spawn (it just was never used as the archive
# key), so a genuinely old archived file can carry a populated run_id field
# yet still sit under a bare-label filename. save_archived must find it by
# that filename, not assume `_archive_key`'s (run_id-first) path.
store3 = fresh_store()
os.makedirs(archive_dir(store3), exist_ok=True)
pre_existing = tasks.TaskRecord(label="pre-existing", status=tasks.FINISHED,
                                run_id="pre-existing@9", summary="v1")
with open(os.path.join(archive_dir(store3), "pre-existing.json"), "w") as f:
    json.dump(asdict(pre_existing), f)
check("archived() finds the pre-existing label-keyed file",
      len(store3.archived()), 1)

rec_to_update = store3.archived()[0]
rec_to_update.summary = "v2"
store3.save_archived(rec_to_update)
check("save_archived rewrites the SAME file rather than forking a new one",
      len(os.listdir(archive_dir(store3))), 1)
check("...with the update applied",
      store3.archived()[0].summary, "v2")


print("\n  (3) per-label and per-agent caps evict without cross-contamination\n")

old_label_cap, old_agent_cap, old_global_cap = (
    tasks._PER_LABEL_CAP, tasks._PER_AGENT_CAP, tasks._GLOBAL_CAP)
tasks._PER_LABEL_CAP = 3
tasks._PER_AGENT_CAP = 100
tasks._GLOBAL_CAP = 100
try:
    store4 = fresh_store()
    # five runs of a busy label, oldest first
    for i in range(5):
        r = tasks.TaskRecord(label="busy", status=tasks.FINISHED,
                             run_id=f"busy@{i}", spawned_at=float(i))
        store4.save(r)
        store4.archive("busy")
        # each archive() call re-scans mtimes; without a real gap the sort
        # is unstable, so stamp mtimes explicitly, oldest for the earliest
        os.utime(os.path.join(archive_dir(store4), f"busy-{i}.json"),
                 (float(i), float(i)))
    # a quiet, unrelated label with a single run of its own
    q = tasks.TaskRecord(label="quiet", status=tasks.FINISHED, run_id="quiet@0")
    store4.save(q)
    store4.archive("quiet")

    busy_ids = sorted(r.run_id for r in store4.archived() if r.label == "busy")
    check("only the 3 most recent 'busy' runs survive the per-label cap",
          busy_ids, ["busy@2", "busy@3", "busy@4"])
    check("the unrelated label's history is untouched by 'busy's churn",
          any(r.label == "quiet" for r in store4.archived()), True)

    # per-agent cap: one agent spread across many one-off labels
    tasks._PER_LABEL_CAP = 1   # each label only ever has one run here
    store5 = fresh_store()
    for i in range(6):
        r = tasks.TaskRecord(label=f"oneoff-{i}", status=tasks.FINISHED,
                             run_id=f"oneoff-{i}@0", agent="dana",
                             spawned_at=float(i))
        store5.save(r)
        store5.archive(f"oneoff-{i}")
        os.utime(os.path.join(archive_dir(store5), f"oneoff-{i}-0.json"),
                 (float(i), float(i)))
    tasks._PER_AGENT_CAP = 4
    tasks._prune_archive(archive_dir(store5))
    dana_runs = [r for r in store5.archived() if r.agent == "dana"]
    check("the per-agent cap trims a busy agent's own history across labels",
          len(dana_runs), 4)
    check("...keeping the most recent ones",
          sorted(r.run_id for r in dana_runs),
          ["oneoff-2@0", "oneoff-3@0", "oneoff-4@0", "oneoff-5@0"])
finally:
    tasks._PER_LABEL_CAP, tasks._PER_AGENT_CAP, tasks._GLOBAL_CAP = (
        old_label_cap, old_agent_cap, old_global_cap)


print("\n  (4) archived_list: both runs, not one\n")

store6 = fresh_store()
store6.save(tasks.TaskRecord(label="ship", status=tasks.FINISHED,
                             run_id="ship@1", spawned_at=1.0))
store6.archive("ship")
store6.save(tasks.TaskRecord(label="ship", status=tasks.FINISHED,
                             run_id="ship@2", spawned_at=2.0))
store6.archive("ship")
# a third run of the SAME label, closed but not yet swept by the janitor
store6.save(tasks.TaskRecord(label="ship", status=tasks.FINISHED,
                             run_id="ship@3", spawned_at=3.0))

rows = store6.archived_list()
ship_ids = sorted(r.run_id for r in rows if r.label == "ship")
check("all three runs of 'ship' come back — two archived, one still live",
      ship_ids, ["ship@1", "ship@2", "ship@3"])

# a `me` reminder ticked done is not a run and must never appear
store6.save(tasks.TaskRecord(label="reminder", status=tasks.DONE,
                             executor="me", queued_at=1.0))
check("a done reminder is not a run",
      any(r.label == "reminder" for r in store6.archived_list()), False)

print("\n  (5) the resurrection guard still holds for legacy files\n")

# Every one of the ~200 files already in `archive/` is LABEL-keyed while
# its record carries a `run_id` — the old `archive()` never consulted the
# field. Matching the guard on the run_id path alone misses all of them,
# and a boot backfill saving those records un-archives the lot: the bug
# bootfix closed. The guard has to fall back to the label path AND check
# the file is the same run, so an honest re-run is still allowed through.

store7 = fresh_store()
legacy = tasks.TaskRecord(label="old", status=tasks.FINISHED,
                          run_id="old@111", spawned_at=111.0)
os.makedirs(os.path.join(store7.root, "archive"), exist_ok=True)
with open(os.path.join(store7.root, "archive", "old.json"), "w") as f:
    json.dump(asdict(legacy), f)

store7.save(legacy, touch=False)
check("a label-keyed legacy archive entry is not resurrected by a save",
      os.path.exists(os.path.join(store7.root, "old.json")), False)

fresh_run = tasks.TaskRecord(label="old", status=tasks.RUNNING,
                             run_id="old@222", spawned_at=222.0)
store7.save(fresh_run, touch=False)
check("but a NEW run of that same label still spawns",
      os.path.exists(os.path.join(store7.root, "old.json")), True)

store8 = fresh_store()
noid = tasks.TaskRecord(label="ancient", status=tasks.FINISHED,
                        spawned_at=111.0)
os.makedirs(os.path.join(store8.root, "archive"), exist_ok=True)
with open(os.path.join(store8.root, "archive", "ancient.json"), "w") as f:
    json.dump(asdict(noid), f)
store8.save(noid, touch=False)
check("a run_id-less legacy record is not resurrected either",
      os.path.exists(os.path.join(store8.root, "ancient.json")), False)

store8.save(noid, touch=False, unarchive=True)
check("unarchive=True is still the one way back",
      os.path.exists(os.path.join(store8.root, "ancient.json")), True)

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
