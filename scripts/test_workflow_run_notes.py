#!/usr/bin/env python3
"""A rule added to a run mid-flight (`ext workflow note`) is in the brief of
every step that starts later.

Run:  python scripts/test_workflow_run_notes.py
"""
from __future__ import annotations

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

FAILED = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ["VORI_HOME"] = tmp
        import test_extensions_workflow_runner as t
        from vori.extensions import workflow_runner as wf

        wf._register_step_runners()
        t.write_workflow("chain", start="a", steps=[
            {"id": "a", "kind": "agent", "agent": "builder", "prompt": "build it", "next": "b"},
            {"id": "b", "kind": "agent", "agent": "builder", "prompt": "verify it", "next": "c"},
            {"id": "c", "kind": "agent", "agent": "builder", "prompt": "ship it"},
        ])
        pool, out, clk = t.FakePool(), t.FakeOutbound(), t.FakeClock()
        r = wf.WorkflowRunner(pool=pool, outbound=out, now=clk)
        run = r.begin("chain")
        label_a, brief_a = pool.spawned[0]



        check("no notes yet, so the first brief has no notes block",
              "Standing notes" not in brief_a)
        r.add_note(run.run_id, "use 5173 only")
        r.add_note(run.run_id, "never click session controls")
        r.add_note(run.run_id, "use 5173 only")
        check("notes are kept, once each, on the persisted run",
              wf.load_run(run.run_id).notes == ["use 5173 only", "never click session controls"],
              wf.load_run(run.run_id).notes)
        pool.finish(label_a, "built the thing")
        r.adopt()
        label_b, brief_b = pool.spawned[1]
        check("a step starting after the note is briefed with both rules, first",
              brief_b.startswith("Standing notes") and "use 5173 only" in brief_b
              and "never click session controls" in brief_b, brief_b[:200])
        check("the step already in flight kept its brief",
              "Standing notes" not in brief_a)
        try:
            r.add_note(run.run_id, "   ")
            check("an empty note is refused", False)
        except ValueError:
            check("an empty note is refused", True)

    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
