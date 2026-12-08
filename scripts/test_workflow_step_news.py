#!/usr/bin/env python3
"""Each agent/skill step finishing is one concise notice in the task news.

Run:  python scripts/test_workflow_step_news.py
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



        pool.finish(label_a, "built the thing")
        r.adopt()
        label_b = pool.spawned[1][0]
        pushed_a = [p for p in out.pushed if "step a" in p[0]]
        check("step a ok is one notice in the task news, naming the step",
              len(pushed_a) == 1 and pushed_a[0][1] == "task"
              and pushed_a[0][0].startswith("chain: step a ok"), out.pushed)
        k = [kw for p, kw in zip(out.pushed, out.kwargs) if "step a" in p[0]][0]
        check("…delivered to the conversation and never expiring",
              k.get("via_model") is True and k.get("ttl") == 0.0, k)
        pool.finish(label_b, "verified: all good")
        wf.WorkflowRunner(pool=pool, outbound=out, now=clk).adopt()
        check("step b ok is a second, separate notice with its verdict line",
              any(p[0].startswith("chain: step b ok — verified") for p in out.pushed), out.pushed)
        check("a step does not announce itself twice",
              len([p for p in out.pushed if "step a ok" in p[0]]) == 1)
    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
