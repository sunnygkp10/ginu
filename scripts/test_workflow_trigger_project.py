#!/usr/bin/env python3
"""workspace-boundaries T6b — workflow steps and trigger actions name a project.

Guards:
  - a workflow agent step's and skill step's `project` reaches the spawned
    record as `place_project`, resolved to the slug from a name
  - a trigger action's `project` reaches the queued record, and survives
    `run_queued` (act_now)
  - an unknown or ambiguous project refuses: the workflow step raises, the
    trigger files nothing — never a spawn without the binding
  - the binding claims no `tasks.md` line (a workflow runs again and again)
  - a step with no `project` binds nothing (since T7 a code step is then asked where)
  - a non-string `project` is a validation problem in both schemas

Run:  python scripts/test_workflow_trigger_project.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import placement_testkit as kit  # noqa: E402  (sets VORI_HOME first)

from vori import tasks  # noqa: E402
from vori.extensions import trigger_action, triggers, workflow_step_agent, workflow_validate  # noqa: E402

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    kit.CFG.WORKDIR = kit.git_repo(os.path.join(kit.HOME, "launch"))
    work, pool = kit.setup()
    ok, slug = work.project_create(name="Nightly Docs", repo="docs-repo")
    assert ok, slug
    work.map_project_repo(slug, "docs-repo", kit.git_repo(os.path.join(kit.HOME, "docs")))
    ok, other = work.project_create(name="Nightly Tests")
    assert ok, other

    print("workflow agent step")
    step = {"id": "write", "kind": "agent", "agent": "assistant",
            "prompt": "do it", "project": "Nightly Docs"}
    res = workflow_step_agent.run_agent_step(step, workflow_slug="wf", run_id="r1", pool=pool)
    rec = kit.wait_closed(pool, res.label)
    check("spawned", rec is not None)
    check("place_project is the slug", rec.place_project == slug, rec.place_project)
    check("no task line claimed", rec.task_line_id == "", rec.task_line_id)

    print("workflow skill step")
    step = {"id": "s", "kind": "skill", "skill": "tidy", "project": slug}
    res = workflow_step_agent.run_skill_step(step, workflow_slug="wf", run_id="r2", pool=pool)
    rec = kit.wait_closed(pool, res.label)
    check("skill step carries it too", rec.place_project == slug, rec.place_project)

    print("workflow step refusals")
    before = len(pool.store.all())
    for name, project in (("unknown", "No Such Thing"), ("ambiguous", "Nightly")):
        step = {"id": "x", "kind": "agent", "agent": "assistant", "prompt": "p",
                "project": project}
        try:
            workflow_step_agent.run_agent_step(step, workflow_slug="wf", run_id=name, pool=pool)
            check(f"{name} project raises", False, "spawned anyway")
        except RuntimeError as e:
            check(f"{name} project raises", "project" in str(e) or "which one" in str(e), str(e))
    check("nothing was spawned for them", len(pool.store.all()) == before)

    print("no project: nothing bound")
    step = {"id": "plain", "kind": "agent", "agent": "assistant", "prompt": "p"}
    try:
        workflow_step_agent.run_agent_step(step, workflow_slug="wf", run_id="r3", pool=pool)
        check("a code step with no project is asked where (T7)", False, "spawned")
    except RuntimeError as e:
        check("a code step with no project is asked where (T7)",
              "Which repo" in str(e), str(e))

    print("trigger action")
    out = trigger_action.run_task_action(
        {"kind": "task", "agent": "assistant", "brief": "b", "project": "nightly docs"},
        trigger_slug="t1", depth=0, pool=pool)
    check("filed", out.get("ok"), str(out))
    rec = pool.store.load(out["label"])
    check("queued with place_project", rec.status == tasks.QUEUED
          and rec.place_project == slug, f"{rec.status} {rec.place_project}")
    check("no task line claimed", rec.task_line_id == "")
    out = trigger_action.run_task_action(
        {"kind": "task", "agent": "assistant", "brief": "b", "project": slug,
         "act_now": True}, trigger_slug="t2", depth=0, pool=pool)
    check("act_now spawns", out.get("spawned"), str(out))
    rec = kit.wait_closed(pool, out["label"])
    check("...and run_queued keeps the binding", rec.place_project == slug, rec.place_project)
    before = len(pool.store.all())
    out = trigger_action.run_task_action(
        {"kind": "task", "agent": "assistant", "brief": "b", "project": "nope"},
        trigger_slug="t3", depth=0, pool=pool)
    check("unknown project refuses the filing",
          not out.get("ok") and "no project called" in out.get("error", ""), str(out))
    check("...and files nothing", len(pool.store.all()) == before)

    print("archived project refuses at run time")
    ok, gone = work.project_create(name="Retired Stuff", repo="docs-repo")
    # cloned here, or the trigger action is refused up front (it could not run)
    work.map_project_repo(gone, "docs-repo", kit.git_repo(os.path.join(kit.HOME, "retired")))
    out = trigger_action.run_task_action(
        {"kind": "task", "agent": "assistant", "brief": "b", "project": gone},
        trigger_slug="t4", depth=0, pool=pool)
    check("filed while active", out.get("ok"), str(out))
    work.project_status(slug=gone, status="archived")
    ran, why = pool.run_queued(out["label"])
    check("run_queued re-checks and refuses", not ran and "archived" in why, why)

    print("schemas")
    problems, _ = triggers._validate_action(
        {"kind": "task", "agent": "assistant", "brief": "b", "project": 3})
    check("trigger: non-string project is a problem",
          any("action.project" in p for p in problems), str(problems))
    problems, _ = triggers._validate_action(
        {"kind": "task", "agent": "assistant", "brief": "b", "project": "x"})
    check("trigger: string project is fine",
          not any("action.project" in p for p in problems), str(problems))
    report = workflow_validate.Report()
    workflow_validate._walk_scope(
        [{"id": "a", "kind": "agent", "agent": "assistant", "prompt": "p",
          "project": ["x"]}], "steps", report, [], taken=set())
    check("workflow: non-string project is a problem",
          any(".project" in p for p in report.problems), str(report.problems))

    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
