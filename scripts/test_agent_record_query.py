#!/usr/bin/env python3
"""`agent.record` query (on-demand remote design, T5).

    python scripts/test_agent_record_query.py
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


def main() -> int:
    W._record_view = lambda rec, tail: {"label": rec.label, "tail": list(tail)}
    tail = LineBuffer(maxlen=500)
    for i in range(5):
        tail.append(f"line{i}")
    live = SimpleNamespace(label="a", run_id="a@1")
    cold = SimpleNamespace(label="done", run_id="done@5")
    pool = object.__new__(W.WorkerPool)
    pool.workers = {"a": SimpleNamespace(rec=live, tail=tail)}
    pool.store = SimpleNamespace(load=lambda label: {"a": live, "done": cold}.get(label))

    check(pool.agent_record("a") == {"label": "a", "tail": ["line2", "line3", "line4"]},
          "live worker -> record with its last three lines")
    check(pool.agent_record("done") == {"label": "done", "tail": []}, "no worker -> record, empty tail")
    check(pool.agent_record("nope") is None, "unknown label -> None")

    reg = Registry()
    W.register_agent_queries(reg, lambda: pool)
    check("agent.record" in reg.queries, "registered as a query")
    check(reg.run_query("agent.record", {"label": "done"})["label"] == "done",
          "dispatch through the registry")
    try:
        reg.run_query("agent.record", {"label": "nope"})
        check(False, "unknown label refuses")
    except HandlerError as e:
        check(e.code == "not_found", "unknown label refuses with not_found")
    reg2 = Registry()
    W.register_agent_queries(reg2, lambda: None)
    try:
        reg2.run_query("agent.record", {"label": "a"})
        check(False, "no pool refuses")
    except HandlerError as e:
        check(e.code == "unavailable", "no pool refuses with unavailable")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
