#!/usr/bin/env python3
"""`taskctl attention stats` (R12, task 3.5):
close counts by who closed and by source, from a fixture log, with the two
R12 ratios; and the verb served end to end.

Run:  python scripts/test_attention_stats.py
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import attention, taskctl, tasklog, tasks, workers    # noqa: E402
from vori.config import CFG                                      # noqa: E402
from vori.state import runtime as _state_runtime                 # noqa: E402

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


NOW = 1_800_000_000.0
DAY = 86400.0


def row(to, by, source, age_days=1.0):
    return {"ts": NOW - age_days * DAY, "label": "att_x", "to": f"attention_item_{to}",
            "by": by, "source": source, "reason": "r"}


FIXTURE = (
    [row("done", "user", "lane")] * 5
    + [row("done", "auto", "lane")] * 2
    + [row("done", "conversation", "conversation")]
    + [row("dropped", "conversation", "janitor")]
    + [row("expired", "auto", "lane")]
    # outside the window, and not an item row at all: neither counts
    + [row("done", "user", "lane", age_days=9.0)]
    + [{"ts": NOW - DAY, "label": "t", "from": "running", "to": "finished"}]
)
st = attention.stats(FIXTURE, now=NOW)
check("closes in the window are counted, the old one and the lane row are not",
      st["closed"], 10)
check("split by closed_by", st["by_closed_by"],
      {"user": 5, "auto": 3, "conversation": 2})
check("split by source", st["by_source"],
      {"lane": 8, "conversation": 1, "janitor": 1})
check("split by final state", st["by_state"],
      {"done": 8, "dropped": 1, "expired": 1})
check("own-action share counts the user's acts and evidence of them", st["own_action_share"], 0.8)
check("not-needed share counts Ginu dropping or expiring", st["not_needed_share"], 0.2)
check("exactly 20 percent not needed fails the under-20 bar", st["ok"], False)

good = attention.stats([row("done", "user", "lane")] * 9
                       + [row("dropped", "conversation", "lane")], now=NOW)
check("90 percent the user's, 10 percent not needed passes", (good["ok"], good["own_action_share"]),
      (True, 0.9))
bad = attention.stats([row("dropped", "conversation", "lane")] * 3
                      + [row("done", "user", "lane")], now=NOW)
check("mostly dropped by Ginu fails", bad["ok"], False)
mine = attention.stats([row("dropped", "user", "lane")] * 3
                       + [row("done", "user", "lane")] * 7, now=NOW)
check("an item the user dropped themselves is not 'not needed by Ginu'",
      (mine["not_needed_share"], mine["ok"]), (0.0, True))
none = attention.stats([], now=NOW)
check("no closes is no verdict, not a pass", (none["closed"], none["ok"]), (0, None))
old_row = attention.stats([{"ts": NOW - DAY, "to": "attention_item_done"}], now=NOW)
check("a row from before sources were logged files under unknown",
      old_row["by_source"], {"unknown": 1})

# end to end: taskctl -> verb server -> the log
_state_runtime.reset()
pool = workers.WorkerPool(on_event=lambda *a: None,
                          store=tasks.TaskStore(root=tempfile.mkdtemp()))
pool._attention_store = attention.AttentionStore(
    root=os.path.join(tempfile.mkdtemp(), "attention"))
srv = workers.VerbServer(pool)
taskctl.request = lambda payload: srv._dispatch(payload)  # type: ignore


def ctl(*argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = taskctl.main(list(argv))
    return rc, json.loads(buf.getvalue().strip().splitlines()[-1])


rc, out = ctl("attention", "raise", "--action", "Review the research")
rc2, _ = ctl("attention", "resolve", out["id"], "the user walked it")
rc, out = ctl("attention", "stats")
check("the stats verb reports the close it just logged",
      (rc, out["ok"], out["closed"], out["by_closed_by"], out["by_source"]),
      (0, True, 1, {"conversation": 1}, {"conversation": 1}))

print(f"\n{sum(_results)}/{len(_results)} passed")
sys.exit(0 if all(_results) else 1)
