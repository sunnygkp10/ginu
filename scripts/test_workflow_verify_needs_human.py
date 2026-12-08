#!/usr/bin/env python3
"""A verify step that cannot finish its visual check ends the run
`needs-human` and says so in the task news — it never holds the run
silently at its cursor.

Run:  python scripts/test_workflow_verify_needs_human.py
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
        from vori.extensions import workflow_step_agent as sa

        wf._register_step_runners()
        t.write_workflow("chain", start="b", steps=[
            {"id": "b", "kind": "agent", "agent": "verify", "prompt": "look at it", "next": "c"},
            {"id": "c", "kind": "agent", "agent": "builder", "prompt": "ship it"},
        ])
        pool, out, clk = t.FakePool(), t.FakeOutbound(), t.FakeClock()
        r = wf.WorkflowRunner(pool=pool, outbound=out, now=clk)
        run = r.begin("chain")
        label = pool.spawned[0][0]
        check("the worker brief tells a verify step how to ask for a person",
              "NEEDS-HUMAN:" in pool.spawned[0][1])
        pool.finish(label, "Opened the dev server.\nNEEDS-HUMAN: the Work screen needs the live backend, which refused my origin")
        r.adopt()
        stored = wf.load_run(run.run_id)
        check("the run ends needs-human, not parked at the cursor",
              stored.status == "needs-human", stored.status)
        check("…and does not walk on to the next step", len(pool.spawned) == 1, pool.spawned)
        news = [p for p in out.pushed if "needs a human" in p[0]]
        check("…with one notice in the task news carrying the reason",
              len(news) == 1 and news[0][1] == "task" and "refused my origin" in news[0][0], out.pushed)

        # prose that merely mentions the marker is not the worker raising it
        check("a mention mid-line is not a request for a person",
              sa.needs_human_reason("I did not need NEEDS-HUMAN: here") is None)

        # a clean verify still walks on
        run2 = r.begin("chain")
        label2 = [l for l, _ in pool.spawned if l != label][0]
        pool.finish(label2, "verified: all good")
        r.adopt()
        check("a verify that finished its check carries on",
              wf.load_run(run2.run_id).status != "needs-human")
        reopen_and_notify()
    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


def reopen_and_notify() -> None:
    """The halted-run half: a verdict-less verify is needs-human, not a silent
    failure branch; an ended run reopens from its step; a notify never expires."""
    import test_extensions_workflow_runner as t
    from vori.extensions import workflow_runner as wf

    t.write_workflow("gated", start="v", steps=[
        {"id": "v", "kind": "agent", "agent": "verify", "output": True, "next": "g",
         "prompt": "check"},
        {"id": "g", "kind": "branch", "cases": [{"when": {
            "left": "{{steps.v.json.pass}}", "op": "is", "right": "yes"}, "next": "b"}],
         "else": "fail"},
        {"id": "fail", "kind": "notify", "message": "stopped: {{steps.v.json.why}}", "next": "halt"},
        {"id": "halt", "kind": "stop"},
        {"id": "b", "kind": "agent", "agent": "builder", "prompt": "next phase"},
    ])
    pool, out, clk = t.FakePool(), t.FakeOutbound(), t.FakeClock()
    r = wf.WorkflowRunner(pool=pool, outbound=out, now=clk)
    run = r.begin("gated")
    pool.finish(pool.spawned[0][0], "I could not open the screen")      # no verdict line
    r.tick()
    check("a verify with no verdict ends needs-human, not down the failure branch",
          wf.load_run(run.run_id).status == "needs-human", wf.load_run(run.run_id).status)
    check("…and the failure notify never ran", not any("stopped:" in p[0] for p in out.pushed))

    r.reopen(run.run_id)
    check("an ended run reopens at the step that stopped it",
          len(pool.spawned) == 2 and "-r1" in pool.spawned[1][0], pool.spawned)
    pool.finish(pool.spawned[1][0], 'looks right\n{"pass": "yes", "why": ""}')
    r.tick()
    check("…and a pass on re-verify carries it on to the next phase",
          len(pool.spawned) == 3 and pool.spawned[2][0].startswith("wf-gated-b-"), pool.spawned)

    pool.finish(pool.spawned[2][0], "built")
    r.tick()
    run3 = r.begin("gated")
    pool.finish(pool.spawned[3][0], '{"pass": "no", "why": "the panel is blank"}')
    r.tick()
    halted = wf.load_run(run3.run_id)
    check("a failed verify still halts through its notify", halted.status == "done"
          and any("the panel is blank" in p[0] for p in out.pushed), out.pushed)
    news = [(p, kw) for p, kw in zip(out.pushed, out.kwargs)
            if "halts the run" in p[0] and "the panel is blank" in p[0]]
    check("…and that halt notice also goes into the never-expiring task news",
          len(news) == 1 and news[0][0][1] == "task" and news[0][1].get("ttl") == 0.0
          and news[0][1].get("via_model") is True, out.pushed)
    r.reopen(run3.run_id)
    check("…and the halted run can be resumed from the verify once re-verified",
          wf.load_run(run3.run_id).status == "running" and len(pool.spawned) == 5, pool.spawned)
    try:
        r.cancel(run3.run_id)
        r.reopen(run3.run_id)
        refused = False
    except ValueError:
        refused = True
    check("a cancelled run is not reopened", refused)


def test_verify_needs_human() -> None:
    assert main() == 0


if __name__ == "__main__":
    sys.exit(main())
