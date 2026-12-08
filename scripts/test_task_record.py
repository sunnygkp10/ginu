"""state/5 — TaskRecord grows up: tolerance, pid, base provenance.

    python scripts/test_task_record.py
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori import tasklog, tasks  # noqa: E402
from vori.workers import _repo_base  # noqa: E402

# TaskStore.save() appends to tasklog.PATH (default ~/.vori/task-log.jsonl)
# on every status change — route it to scratch so this doesn't leave fake
# rows in the user's real log.
tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


# A record exactly as a pre-state/5 vori wrote it — no pid, no base fields,
# no schema_version. Field set copied from a real 2026-08 file.
OLD_RECORD = {
    "label": "backchannel", "prompt": "Investigate a bug…", "status": "finished",
    "session_id": "f5a55d08-2c01-47f3-aa25-7ad9a456eceb",
    "transcript_path": "/tmp/x.jsonl", "worktree_path": "/tmp/wt",
    "spawned_at": 1787117599.8, "updated_at": 1787118866.5,
    "blocked_since": 0.0, "question": "", "dependents": 0,
    "irreversible_pending": False, "result": "…", "summary": "…",
    "tool_uses": 48, "model": "sonnet", "role": "specialist", "narrate": False,
}


def main() -> int:
    print("\n\033[1mTaskRecord hardening (state/5)\033[0m\n")
    with tempfile.TemporaryDirectory() as td:
        store = tasks.TaskStore(root=td)

        # old records load, new fields default
        with open(os.path.join(td, "backchannel.json"), "w") as f:
            json.dump(OLD_RECORD, f)
        rec = store.load("backchannel")
        check(rec is not None and rec.status == "finished",
              "a pre-state/5 record loads")
        check(rec.pid == 0 and rec.base_branch == "" and rec.schema_version == 1,
              "…with the new fields at their defaults")

        # a record from a FUTURE vori (unknown keys) loads too
        future = dict(OLD_RECORD, label="future", from_the_future=True,
                      another_new_thing={"x": 1})
        with open(os.path.join(td, "future.json"), "w") as f:
            json.dump(future, f)
        check(store.load("future") is not None,
              "a record with unknown keys loads instead of crashing")
        check(len(store.all()) == 2, "store.all() sees both")

        # new fields persist through save/load
        rec.pid = 48112
        rec.base_branch = "interface"
        rec.base_commit = "8ae45ee"
        store.save(rec)
        back = store.load("backchannel")
        check(back.pid == 48112 and back.base_branch == "interface"
              and back.base_commit == "8ae45ee",
              "pid and base provenance round-trip through the registry")

    print()
    with tempfile.TemporaryDirectory() as td:
        store = tasks.TaskStore(root=td)
        archive_dir = os.path.join(td, "archive")
        os.makedirs(archive_dir, exist_ok=True)

        # a record read from archived() and saved does NOT appear live
        # (Fix 1)
        with open(os.path.join(archive_dir, "nightwatch.json"), "w") as f:
            json.dump({"label": "nightwatch", "status": "cancelled",
                      "agent": "", "role": "specialist",
                      "updated_at": 111.0}, f)
        rec = store.archived()[0]
        rec.agent = "standard"
        store.save_archived(rec)
        check(store.load("nightwatch") is None,
              "save_archived() never creates a live copy")
        check(store.archived()[0].agent == "standard",
              "save_archived() writes the archive copy")
        check(store.archived()[0].updated_at == 111.0,
              "save_archived() does not touch the clock")

        # save_archived() refuses to CREATE an entry that doesn't exist
        ghost = tasks.TaskRecord(label="ghost", agent="standard")
        store.save_archived(ghost)
        check(not os.path.exists(os.path.join(archive_dir, "ghost.json")),
              "save_archived() refuses to create a new archive entry")

        # save() refuses to resurrect an archived record with no live twin
        resurrect = store.archived()[0]
        resurrect.agent = "hard"
        store.save(resurrect)
        check(store.load("nightwatch") is None,
              "save() refuses to resurrect an archived-only record")
        check(store.archived()[0].agent == "standard",
              "...the archive copy is untouched by the refused save")

        # unarchive=True is the explicit door out
        store.save(resurrect, unarchive=True)
        check(store.load("nightwatch") is not None,
              "save(unarchive=True) is the explicit resurrection door")

        # save(touch=False) leaves updated_at untouched
        with_live = store.load("nightwatch")
        with_live.updated_at = 555.0
        store.save(with_live, touch=False)
        check(store.load("nightwatch").updated_at == 555.0,
              "save(touch=False) does not stamp updated_at")
        store.save(with_live)
        check(store.load("nightwatch").updated_at != 555.0,
              "...but a normal save() still does")

    # _repo_base against this very repo
    here = str(pathlib.Path(__file__).resolve().parent.parent)
    branch, commit = _repo_base(here)
    check(branch != "" and len(commit) >= 7,
          f"_repo_base reads a real repo (branch={branch!r}, commit={commit!r})")
    branch, commit = _repo_base(tempfile.gettempdir())
    check(branch == "" and commit == "",
          "…and degrades to empty outside a repo, never an error")

    n = 15
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
