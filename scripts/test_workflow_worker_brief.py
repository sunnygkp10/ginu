#!/usr/bin/env python3
"""Every workflow worker brief says what the lane cannot see: the dev server
on 5173 serves the main checkout, not the step's branch.

Run:  python scripts/test_workflow_worker_brief.py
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


        check("the first brief says 5173 is not the branch and must not be touched",
              "not your worktree branch" in brief_a and "never start, stop or touch" in brief_a, brief_a)
        check("…and points UI verification at the shared serve-your-own-worktree helper",
              "vori-web/scripts/verify-serve.mjs" in brief_a and "withVerifyApp" in brief_a
              and "injectState" in brief_a and "no backend" in brief_a)
        check("…which exists in the repo",
              os.path.exists(os.path.join(os.path.dirname(HERE), "vori-web", "scripts", "verify-serve.mjs")))
        check("…and that live click tests go through the shared denylist helper",
              "scripts/ui_click_denylist.mjs" in brief_a and "safeClick" in brief_a)
        check("…which exists in the repo",
              os.path.exists(os.path.join(HERE, "ui_click_denylist.mjs")))

    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
