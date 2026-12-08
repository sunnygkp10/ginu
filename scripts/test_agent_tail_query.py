#!/usr/bin/env python3
"""`agent.tail` query (on-demand remote design, T4).

    python scripts/test_agent_tail_query.py
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import workers as W  # noqa: E402
from vori.screen import LineBuffer  # noqa: E402
from vori.state.registry import HandlerError, Registry  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, label: str) -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {label}")
    if not ok:
        FAILS.append(label)


def pool_with(live: dict, records: dict):
    p = object.__new__(W.WorkerPool)
    p.workers = live
    p.store = SimpleNamespace(load=lambda label: records.get(label))
    return p


def live_worker(run: str, n: int, width: int = 10):
    w = SimpleNamespace(rec=SimpleNamespace(run_id=run), tail=LineBuffer(maxlen=500))
    for i in range(n):
        w.tail.append(f"{i:0{width}d}")
    return w


def main() -> int:
    W._record_view = lambda rec, tail: {"label": rec.label, "tail": list(tail)}
    w = live_worker("a@1", 400)          # 11 bytes a line with the newline
    pool = pool_with({"a": w}, {"a": w.rec})
    w.rec.label = "a"

    snap = pool.agent_tail("a", max_bytes=1100)
    check(len(snap["lines"]) == 100 and snap["lines"][-1] == f"{399:010d}",
          "snapshot keeps the newest lines under the byte cap")
    check(sum(len(x) + 1 for x in snap["lines"]) <= 1100, "snapshot stays within max_bytes")
    check(snap["truncated"] is True and snap["seq"] == 400 and snap["run"] == "a@1",
          "snapshot is truncated, seq is the buffer total, run is the record's")
    check(snap["record"]["label"] == "a", "snapshot carries the record")
    small = pool.agent_tail("a", max_bytes=10**6)
    check(len(small["lines"]) == 400 and small["truncated"] is False, "a roomy cap is not truncated")
    check(len(pool.agent_tail("a", max_bytes=1)["lines"]) == 1,
          "a cap below one line still returns the newest line")

    gap = pool.agent_tail("a", since=395, run="a@1")
    check(gap["lines"] == [f"{i:010d}" for i in range(395, 400)] and gap["seq"] == 400
          and gap["truncated"] is False, "since + matching run is a gap fill")
    check(pool.agent_tail("a", since=400, run="a@1")["lines"] == [], "caught up -> empty fill")
    old = pool.agent_tail("a", since=395, run="a@0", max_bytes=1100)
    check(len(old["lines"]) == 100 and old["truncated"], "run mismatch -> snapshot")
    check(len(pool.agent_tail("a", since=395, max_bytes=1100)["lines"]) == 100,
          "since without run -> snapshot")

    # history beyond the first snapshot stays fetchable (design §1.6)
    older = pool.agent_tail("a", since=0, run="a@1")
    check(len(older["lines"]) == 400, "since=0 with the run fetches the whole buffer")

    rec = SimpleNamespace(label="done", run_id="done@5")
    cold = pool_with({}, {"done": rec}).agent_tail("done")
    check(cold["lines"] == [] and cold["truncated"] is True and cold["run"] == "done@5"
          and cold["seq"] == 0 and cold["record"]["label"] == "done",
          "no worker -> record and its tail, truncated")
    check(pool.agent_tail("nope") is None, "unknown label -> None")

    reg = Registry()
    W.register_agent_queries(reg, lambda: pool)
    check("agent.tail" in reg.queries, "registered as a query")
    r = reg.run_query("agent.tail", {"label": "a", "since": 398, "run": "a@1"})
    check(r["lines"] == ["0000000398", "0000000399"], "dispatch through the registry")
    try:
        reg.run_query("agent.tail", {"label": "nope"})
        check(False, "unknown label refuses")
    except HandlerError as e:
        check(e.code == "not_found", "unknown label refuses with not_found")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
