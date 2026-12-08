#!/usr/bin/env python3
"""extensions/63 — step kind 7: `subflow`
(`vori/extensions/workflow_step_subflow.py`, Extensions design §3.5.2,
implementation task 63 `workflowsubflow`).

Guards, the task's own list:
  - a cyclic subflow reference is refused at save
  - a chain past depth 3 is refused at save
  - a missing required child input is a save-time error, never a runtime
    ask
  - a checkpoint inside a subflow suspends the parent correctly

Plus: the step's own shape (`workflow`, `inputs`), a target that doesn't
exist, a subflow nested inside a `loop` body, and the references scanner
answering "what references this workflow".

The last guard is a confirmation, not new machinery — see the module
docstring on why a `subflow` step is the same run recursing, not a second
one. The dispatcher below is a small stand-in for task 65's real runner
and task 60's real `checkpoint` step (neither exists on this branch, and
this file must not build a rival implementation of either); it exists
only to demonstrate that ordinary recursion suspends the whole chain the
moment the innermost frame does, with nothing subflow-specific added.

Run:  python scripts/test_extensions_workflow_subflow.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def _workflow(slug: str, steps: list, *, inputs: list | None = None) -> dict:
    return {
        "kind": "workflow", "slug": slug, "name": slug, "use_when": "fixture",
        "enabled": False, "system": False, "products": [], "source": None,
        "auto_update": "inherit", "description": "", "inputs": inputs or [],
        "outputs": [], "vars": [], "trigger": None, "settings": {},
        "start": steps[0]["id"] if steps else None, "steps": steps,
    }


def main() -> int:
    from vori.extensions import workflow_step_subflow as wfs

    # ── the step's own shape ─────────────────────────────────────────────

    print("shape: validate_subflow_step")
    valid_step = {"id": "s1", "kind": "subflow", "workflow": "child", "inputs": {"a": 1}}
    check("a valid step has no problems", wfs.validate_subflow_step(valid_step) == [],
          wfs.validate_subflow_step(valid_step))
    check("wrong kind is named",
          any("kind" in p for p in wfs.validate_subflow_step({**valid_step, "kind": "agent"})))
    check("missing workflow is refused",
          any("workflow" in p for p in wfs.validate_subflow_step(
              {"id": "s1", "kind": "subflow"})))
    check("blank workflow is refused",
          any("workflow" in p for p in wfs.validate_subflow_step(
              {"id": "s1", "kind": "subflow", "workflow": "  "})))
    check("inputs must be a map",
          any("inputs" in p for p in wfs.validate_subflow_step(
              {"id": "s1", "kind": "subflow", "workflow": "child", "inputs": ["a"]})))
    check("inputs may be omitted",
          wfs.validate_subflow_step({"id": "s1", "kind": "subflow", "workflow": "child"}) == [])

    # ── the graph walk: existence ────────────────────────────────────────

    print("graph: a target that doesn't exist")
    root = _workflow("root", [
        {"id": "s1", "kind": "subflow", "workflow": "nowhere", "inputs": {}},
    ])
    problems = wfs.check_subflow_graph(root, loader=lambda slug: None)
    check("a missing target is refused", any("doesn't exist" in p for p in problems), problems)

    # ── the graph walk: cycles ───────────────────────────────────────────

    print("graph: a cyclic subflow reference is refused")
    a = _workflow("a", [{"id": "s1", "kind": "subflow", "workflow": "b", "inputs": {}}])
    b = _workflow("b", [{"id": "s1", "kind": "subflow", "workflow": "a", "inputs": {}}])
    table = {"a": a, "b": b}
    problems = wfs.check_subflow_graph(a, loader=lambda slug: table.get(slug))
    check("a → b → a is refused as a cycle",
          any("comes back round to itself" in p for p in problems), problems)
    check("the cycle message names the loop",
          any("a → b → a" in p for p in problems), problems)

    print("graph: a workflow calling itself directly is a cycle")
    self_ref = _workflow("self", [
        {"id": "s1", "kind": "subflow", "workflow": "self", "inputs": {}},
    ])
    problems = wfs.check_subflow_graph(self_ref, loader=lambda slug: {"self": self_ref}.get(slug))
    check("self-reference is refused", any("cannot contain itself" in p for p in problems), problems)

    # ── the graph walk: depth ────────────────────────────────────────────

    print("graph: depth exactly 3 (root, child, grandchild) is allowed")
    grandchild = _workflow("grandchild", [])
    child = _workflow("child", [
        {"id": "s1", "kind": "subflow", "workflow": "grandchild", "inputs": {}},
    ])
    depth_root = _workflow("depthroot", [
        {"id": "s1", "kind": "subflow", "workflow": "child", "inputs": {}},
    ])
    table3 = {"child": child, "grandchild": grandchild}
    problems = wfs.check_subflow_graph(depth_root, loader=lambda slug: table3.get(slug))
    check("depth 3 has no depth problem",
          not any("nests workflows" in p for p in problems), problems)

    print("graph: a chain past depth 3 is refused")
    great_grandchild = _workflow("greatgrandchild", [])
    grandchild4 = _workflow("grandchild4", [
        {"id": "s1", "kind": "subflow", "workflow": "greatgrandchild", "inputs": {}},
    ])
    child4 = _workflow("child4", [
        {"id": "s1", "kind": "subflow", "workflow": "grandchild4", "inputs": {}},
    ])
    depth_root4 = _workflow("depthroot4", [
        {"id": "s1", "kind": "subflow", "workflow": "child4", "inputs": {}},
    ])
    table4 = {"child4": child4, "grandchild4": grandchild4, "greatgrandchild": great_grandchild}
    problems = wfs.check_subflow_graph(depth_root4, loader=lambda slug: table4.get(slug))
    check("depth 4 is refused", any("nests workflows 4 deep" in p for p in problems), problems)
    check("the limit is named as 3", any("limit is 3" in p for p in problems), problems)

    # ── the graph walk: missing required child inputs ────────────────────

    print("graph: a missing required child input is a save-time error, never a runtime ask")
    needy_child = _workflow("needy", [], inputs=[
        {"name": "ticket", "type": "string", "required": True,
         "ask": "which ticket?"},
        {"name": "priority", "type": "string", "required": True, "default": "normal"},
        {"name": "note", "type": "string", "required": False},
    ])

    unbound_root = _workflow("unbound-root", [
        {"id": "s1", "kind": "subflow", "workflow": "needy", "inputs": {}},
    ])
    problems = wfs.check_subflow_graph(
        unbound_root, loader=lambda slug: {"needy": needy_child}.get(slug))
    check("an unbound required input with no default is refused",
          any("ticket" in p and "must never stop to interview" in p for p in problems),
          problems)
    check("a required input WITH a default is not refused even when unbound",
          not any("priority" in p for p in problems), problems)
    check("a non-required input is never mentioned",
          not any("note" in p for p in problems), problems)
    check("the refusal never mentions the child's own `ask` text",
          not any("which ticket?" in p for p in problems), problems)

    bound_root = _workflow("bound-root", [
        {"id": "s1", "kind": "subflow", "workflow": "needy", "inputs": {"ticket": "ABC-1"}},
    ])
    problems = wfs.check_subflow_graph(
        bound_root, loader=lambda slug: {"needy": needy_child}.get(slug))
    check("binding the required input clears the refusal",
          not any("ticket" in p for p in problems), problems)

    check("every problem is a plain string — a save-time refusal, not an "
          "interactive question object",
          all(isinstance(p, str) for p in
              wfs.check_subflow_graph(unbound_root,
                                      loader=lambda slug: {"needy": needy_child}.get(slug))))

    # ── nested inside a loop body ─────────────────────────────────────────

    print("graph: a subflow nested inside a loop body is walked too")
    looped_root = _workflow("looped-root", [
        {"id": "sweep", "kind": "loop", "over": "{{input.items}}", "mode": "sequential",
         "body": [
             {"id": "sweep.sub", "kind": "subflow", "workflow": "nowhere", "inputs": {}},
         ]},
    ])
    problems = wfs.check_subflow_graph(looped_root, loader=lambda slug: None)
    check("a subflow inside a loop body is still checked",
          any("doesn't exist" in p for p in problems), problems)

    # ── step_path ─────────────────────────────────────────────────────────

    print("step_path: a plain root-down address")
    check("root-level path", wfs.step_path((), "s1") == ("s1",))
    check("nested path", wfs.step_path(("s1",), "sweep.sub") == ("s1", "sweep.sub"))

    # ── the references scanner (task 14's mechanism) ─────────────────────

    print("references scanner")
    from vori.extensions import envelope, references, workflows
    from vori.storage import bootstrap

    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        report = bootstrap.start(skip_lock=True, seed=False)

        def _write_workflow(slug: str, steps: list) -> None:
            env = _workflow(slug, steps)
            path = report.vault.path / "extensions" / "workflows" / f"{slug}.yaml"
            envelope.write(path, env)

        _write_workflow("wf-calls-child", [
            {"id": "s1", "kind": "subflow", "workflow": "the-child", "inputs": {}},
        ])
        _write_workflow("wf-calls-nested", [
            {"id": "s1", "kind": "loop", "over": "{{input.items}}", "next": None,
             "body": [
                 {"id": "s1.1", "kind": "subflow", "workflow": "the-child", "inputs": {}},
             ]},
        ])
        _write_workflow("wf-no-subflow", [
            {"id": "s1", "kind": "notify", "message": "hi", "next": None},
        ])

        written = {"wf-calls-child", "wf-calls-nested", "wf-no-subflow"}
        listed = {r["slug"] for r in workflows.list_workflows()}
        check("the three workflows just written are readable back with steps intact",
              listed == written, listed)

        wfs.register()

        found = set(references.what_references("workflow", "the-child"))
        check("the top-level referrer is found", "workflow:wf-calls-child" in found, found)
        check("the loop-nested referrer is found too", "workflow:wf-calls-nested" in found, found)
        check("the non-referring workflow is absent", "workflow:wf-no-subflow" not in found, found)
        check("a slug nothing names comes back empty",
              references.what_references("workflow", "nobody-calls-this") == [])

    # ── checkpoint inside a subflow suspends the parent — confirmed ──────

    print("confirmation: a checkpoint inside a subflow suspends the whole "
          "run via ordinary recursion, nothing subflow-specific added")

    # A minimal stand-in for task 65's runner: dispatch one step list by
    # kind, recursing into a `subflow` step's child steps the same way it
    # would recurse into a `loop` body. `checkpoint` is faked here (task 60
    # owns the real step) purely to show that a step kind which returns
    # "waiting" unwinds the whole call chain unchanged by how deep it is.
    def _dispatch(steps: list, path: tuple, loader) -> tuple:
        for step in steps:
            here = wfs.step_path(path, step["id"])
            kind = step["kind"]
            if kind == "checkpoint":
                return "waiting", here
            if kind == "subflow":
                child_env = loader(step["workflow"])
                outcome, where = _dispatch(child_env["steps"], here, loader)
                if outcome == "waiting":
                    return "waiting", where
                continue
            # agent/skill/notify/etc. — the stand-in treats them as
            # immediately-successful, which is all this confirmation needs.
        return "done", path

    approver = _workflow("approver", [
        {"id": "ask", "kind": "checkpoint", "ask": "approve?", "options": ["yes", "no"]},
    ])
    parent = _workflow("parent", [
        {"id": "review", "kind": "subflow", "workflow": "approver", "inputs": {}},
    ])
    table_cp = {"approver": approver}
    outcome, where = _dispatch(parent["steps"], (), lambda slug: table_cp.get(slug))
    check("the run reports waiting, not done, the moment the nested step is a checkpoint",
          outcome == "waiting", outcome)
    check("the pause address names the full path down into the subflow",
          where == ("review", "ask"), where)
    check("no subflow-specific 'suspend the parent' call exists in this module",
          not hasattr(wfs, "suspend_parent") and not hasattr(wfs, "notify_parent_waiting"))

    print(f"\n{'PASSED' if FAILED == 0 else f'FAILED ({FAILED})'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
