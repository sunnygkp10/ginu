#!/usr/bin/env python3
"""A workflow start runs the on-switch's full validation pass before a run
id exists (workflow redesign plan E1, decision D2). A start the pass
refuses is refused with the reason and writes nothing: no run-state file
under `workflows/runs/`, no log under `logs/workflows/<slug>/`.

The case that made this necessary: three real starts of the attention
rebuild that each died in their first second on "Which repo should this go
in?", leaving three failed runs in the history.

Run:  python scripts/test_workflow_preflight.py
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


def _files(slug: str) -> tuple[list[str], list[str]]:
    from vori.extensions import workflow_runner as wf
    from vori.storage import paths as storage_paths

    runs = sorted(p.name for p in wf.runs_dir().glob(f"{slug}@*.json")) \
        if wf.runs_dir().is_dir() else []
    logdir = storage_paths.logs() / "workflows" / slug
    logs = sorted(p.name for p in logdir.glob("*.jsonl")) if logdir.is_dir() else []
    return runs, logs


def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ["VORI_HOME"] = tmp
        # This file may itself run inside a lane, whose marker would make
        # the verb door refuse for that reason instead.
        os.environ.pop("VORI_WORKER", None)
        import test_extensions_workflow_runner as t
        from vori import placement, work as work_mod
        from vori.extensions import workflow_runner as wf
        from vori.extensions import workflow_step_agent, workflow_validate

        wf._register_step_runners()
        workflow_step_agent.register()

        # A session with a project vault, where the worker step's repo
        # cannot be resolved — what `placement.resolve` answered for the
        # three failed starts.
        real_current, real_resolve = work_mod.current, placement.resolve
        work_mod.current = lambda: object()
        placement.resolve = lambda **kw: placement.Placement(ask=placement.ASK_WHICH_REPO)
        try:
            t.write_workflow("norepo", start="a", steps=[
                {"id": "a", "kind": "agent", "agent": "builder", "prompt": "build it"},
            ])
            pool = t.FakePool()
            r = wf.WorkflowRunner(pool=pool, outbound=t.FakeOutbound(), now=t.FakeClock())
            print("\na start whose first step has no repo")
            try:
                r.begin("norepo")
                err = ""
            except ValueError as e:
                err = str(e)
            check("run refuses a start the preflight fails", bool(err), "begin returned")
            check("…naming the step and the repo problem",
                  "step `a`.project" in err and "Which repo" in err, err)
            runs, logs = _files("norepo")
            check("…and no run-state file is written", runs == [], runs)
            check("…and no run log is written", logs == [], logs)
            check("…and nothing was spawned", pool.spawned == [], pool.spawned)

            print("\nthe verb door says the same")
            from vori.extensions import workflow_verbs
            from vori.state.registry import HandlerError
            wf._runner = r
            try:
                workflow_verbs.WorkflowVerbs(writer=None).run("norepo")
                door = ""
            except HandlerError as e:
                door = str(e)
            finally:
                wf._runner = None
            check("ext workflow run refuses with the same reason",
                  "Which repo" in door, door)
            check("…and still nothing on disk", _files("norepo") == ([], []), _files("norepo"))
        finally:
            work_mod.current, placement.resolve = real_current, real_resolve

        print("\na reference deleted while the workflow sat switched on")
        # An agent named by a step is checked fresh at every start: the
        # index knows agents and this one is not there.
        from vori.extensions import index as ext_index
        real_knows, real_get = ext_index.knows, ext_index.get
        ext_index.knows = lambda kind: kind == "agent"
        ext_index.get = lambda kind, slug: None
        try:
            t.write_workflow("gone-agent", start="a", steps=[
                {"id": "a", "kind": "agent", "agent": "deleted", "prompt": "x"},
            ])
            try:
                wf.WorkflowRunner(pool=t.FakePool(), now=t.FakeClock()).begin("gone-agent")
                err = ""
            except ValueError as e:
                err = str(e)
            check("a start naming a deleted agent is refused",
                  "names the agent `deleted`" in err, err)
            check("…with nothing written", _files("gone-agent") == ([], []))
        finally:
            ext_index.knows, ext_index.get = real_knows, real_get

        print("\na valid workflow still starts")
        t.write_workflow("fine", start="a", steps=[
            {"id": "a", "kind": "notify", "message": "hello"},
        ])
        run = wf.WorkflowRunner(pool=t.FakePool(), now=t.FakeClock()).begin("fine")
        check("it runs to done", run.status == wf.DONE, (run.status, run.error))
        runs, logs = _files("fine")
        check("…and its run is on disk", len(runs) == 1 and len(logs) == 1, (runs, logs))

        print("\nthe pass is the on-switch's own")
        env = {"slug": "x", "start": "a", "steps": [{"id": "a", "kind": "telepathy"}]}
        check("preflight_problems is enable_problems for the ten kinds",
              wf.preflight_problems(env) == workflow_validate.enable_problems(env),
              wf.preflight_problems(env))

    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
