#!/usr/bin/env python3
"""`taskctl attention raise/items/resolve/drop/snooze/merge`, driven from argv
through taskctl and the verb server's dispatch into a pool with its own attention store.

Run:  python scripts/test_attention_verbs.py
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import attention, taskctl, tasklog, tasks, workers          # noqa: E402
from vori.config import CFG                                            # noqa: E402
from vori.state import runtime as _state_runtime                       # noqa: E402

CFG.INCOGNITO = True
tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


_state_runtime.reset()
pool = workers.WorkerPool(on_event=lambda *a: None,
                          store=tasks.TaskStore(root=tempfile.mkdtemp()))
pool._attention_store = attention.AttentionStore(
    root=os.path.join(tempfile.mkdtemp(), "attention"))
srv = workers.VerbServer(pool)
# no stream or project is registered in this test: goals resolve through the
# real default resolver, which finds none
taskctl.request = lambda payload: srv._dispatch(payload)  # type: ignore


def ctl(*argv: str) -> tuple[int, dict]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = taskctl.main(list(argv))
    return rc, json.loads(buf.getvalue().strip().splitlines()[-1])


# raise
rc, out = ctl("attention", "raise", "--action", "Review the engine-switching research",
              "--why", "the scan landed")
check("raise accepts an action", (rc, out["ok"], out["kind"]), (0, True, "review"))
first = out["id"]
check("the id is an att_ id", attention.is_id(first), True)

rc, out = ctl("attention", "raise", "--action", "recwire finished")
check("raise refuses a report, naming the reason",
      (rc, out["ok"], "reports what happened" in out["error"]), (1, False, True))
rc, out = ctl("attention", "raise", "--action", "Review x", "--goal", "nosuchstream")
check("raise refuses a goal that does not resolve",
      (rc, out["ok"], "nosuchstream" in out["error"]), (1, False, True))
rc, out = ctl("attention", "raise", "--action", "Review x", "--done-when", "whenever")
check("raise refuses an unknown done-when", (rc, out["ok"]), (1, False))
rc, out = ctl("attention", "raise", "--action", "Review x", "--due", "tomorrow-ish")
check("raise refuses a due that is not an ISO time", (rc, out["ok"]), (1, False))
rc, out = ctl("attention", "raise")
check("raise with no action is a usage error", rc, 2)

rc, out = ctl("attention", "raise", "--action", "Book the piano tuner",
              "--due", "2026-01-02T09:00", "--done-when", "manual")
check("raise takes --due", (out["ok"], pool.attention_store().load(out["id"]).due_at > 0),
      (True, True))
job = out["id"]

# items
rc, out = ctl("attention", "items")
check("items lists what the user sees, ranked (do with a due date before review)",
      [i["action"] for i in out["items"]],
      ["Book the piano tuner", "Review the engine-switching research"])

# snooze
rc, out = ctl("attention", "snooze", first, "2999-01-01T00:00")
check("snooze accepts an ISO time", (rc, out["ok"]), (0, True))
rc, out = ctl("attention", "items")
check("a snoozed item is hidden from items", [i["id"] for i in out["items"]], [job])
rc, out = ctl("attention", "snooze", first, "soon")
check("snooze refuses a time it cannot parse", (rc, out["ok"]), (1, False))

# resolve / drop
rc, out = ctl("attention", "resolve", job)
check("resolve with no note is a usage error", rc, 2)
blank = srv._dispatch({"verb": "attention", "action": "resolve", "id": job, "note": "  "})
check("the server refuses a close with a blank note even past the CLI",
      (blank["ok"], pool.attention_store().load(job).state), (False, "open"))
rc, out = ctl("attention", "resolve", "att_000000000000", "applied")
check("resolve refuses an id that does not exist", (rc, out["ok"]), (1, False))
rc, out = ctl("attention", "resolve", job, "the", "tuner", "is", "booked")
check("resolve closes with the note", (rc, out["ok"]), (0, True))
it = pool.attention_store().load(job)
check("a resolved item records state, closer and note",
      (it.state, it.closed_by, it.closed_note), ("done", "conversation", "the tuner is booked"))
rc, out = ctl("attention", "resolve", job, "again")
check("resolving a closed item is refused", (rc, out["ok"]), (1, False))
log = [r for r in tasklog.read(job)]
check("the close wrote a log row with who and why",
      [(r["to"], r["by"], r["reason"]) for r in log],
      [("attention_item_done", "conversation", "the tuner is booked")])

rc, out = ctl("attention", "raise", "--action", "Review the site copy")
site = out["id"]
rc, out = ctl("attention", "drop", site, "not", "needed")
check("drop closes as dropped",
      (out["ok"], pool.attention_store().load(site).state), (True, "dropped"))

# merge
rc, a = ctl("attention", "raise", "--action", "Approve the spend")
rc, b = ctl("attention", "raise", "--action", "Decide on the model")
rc, out = ctl("attention", "merge", b["id"], a["id"])
check("merge folds one open item into another", (out["ok"], out["parts"]), (True, 2))
rc, out = ctl("attention", "merge", b["id"], a["id"])
check("merge refuses a superseded source", (rc, out["ok"]), (1, False))

# the old verbs are untouched
rc, out = ctl("attention", "count")
check("the old count verb still answers", (rc, out["ok"], out["count"]), (0, True, 0))
rc, out = ctl("attention", "list")
check("the old list verb still answers", (rc, out["ok"]), (0, True))
rc, out = ctl("attention", "frobnicate")
check("an unknown attention action is a usage error", rc, 2)

print(f"\n{sum(_results)}/{len(_results)} passed")
sys.exit(0 if all(_results) else 1)
