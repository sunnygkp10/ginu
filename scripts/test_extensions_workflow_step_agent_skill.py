#!/usr/bin/env python3
"""extensions/58 — step kinds 1 and 2: `agent`, `skill`
(`vori/extensions/workflow_step_agent.py`, Extensions design §3.5.2,
implementation task 58 `workflowagent`).

Guards, the task's own list:
  - a `worker`-mode step spawns a real task tagged with the right `source`
  - an `inline`-mode step never touches tools or a worktree — it never
    even sees a `WorkerPool`
  - a declared `output` produces both text and JSON forms (WF-21)
  - a `skill` step's brief names the skill without pasting its body

Plus: an unknown `mode` and a `worker` mode with no pool both raise
rather than doing nothing; the references scanner answers `what
references this` for agent/skill/integration/surface targets named from
any step kind, including one nested inside a `loop` body.

Run:  python scripts/test_extensions_workflow_step_agent_skill.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lane_repo  # noqa: E402

os.environ.setdefault("VORI_VERIFY", "0")

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class FakeTurn:
    def __init__(self, text: str = "done"):
        self.full_text = text
        self.is_error = False
        self.was_interrupted = False
        self.tool_uses: list = []


class FakeBridge:
    """`ClaudeBridge`'s surface, no process. `kw` is everything the pool
    handed the bridge to start with — the prompt included."""

    def __init__(self, **kw):
        self.kw = kw
        self.sent: list[str] = []
        self.session_id = "fake-session"
        self.alive = True

    def start(self):
        pass

    def send(self, text):
        self.sent.append(text)

    def wait_for_turn(self, timeout=0, turn=None):
        time.sleep(0.02)
        return FakeTurn()

    def interrupt(self):
        pass

    def stop(self):
        self.alive = False


def main() -> int:
    home = tempfile.mkdtemp()
    os.environ["VORI_HOME"] = home

    from vori import tasks, workers
    from vori.config import CFG
    from vori.extensions import workflow_step_agent as step_agent

    # ── derive_output: WF-21's whole engineering surface ─────────────────
    print("derive_output")
    step_no_output = {"output": False}
    step_output = {"output": True}

    text, data = step_agent.derive_output(step_no_output, "some prose\n{\"a\": 1}")
    check("output not declared: text passes through unchanged",
          text == "some prose\n{\"a\": 1}", text)
    check("output not declared: json is None", data is None)

    text, data = step_agent.derive_output(step_output, "the analysis\n{\"status\": \"ok\"}")
    check("output declared: text is everything before the last line",
          text == "the analysis", text)
    check("output declared: json is the parsed last line",
          data == {"status": "ok"}, data)

    text, data = step_agent.derive_output(step_output, "just plain prose, no json")
    check("output declared but no parseable last line: text is unchanged",
          text == "just plain prose, no json", text)
    check("...and json is None, not a raised exception", data is None)

    text, data = step_agent.derive_output(step_output, "")
    check("output declared, empty text: no crash, json None", data is None and text == "")

    # ── inline mode: no pool, no tools, no worktree ──────────────────────
    print("inline mode")
    calls: list[str] = []

    def fake_oneshot_run(prompt: str, **kw) -> str:
        calls.append(prompt)
        return "the verdict\n{\"result\": \"pass\"}"

    step_agent.oneshot.run = fake_oneshot_run  # type: ignore[assignment]

    result = step_agent.run_agent_step(
        {"agent": "unused", "prompt": "judge this text", "mode": "inline",
         "output": True},
        workflow_slug="wf1", run_id="r1")
    check("inline mode never asked for a pool", result.mode == "inline")
    check("inline mode called oneshot.run, not a worker",
          len(calls) == 1 and "judge this text" in calls[0], calls)
    check("inline mode's prompt was asked for a structured tail line",
          "JSON object" in calls[0])
    check("a declared output splits inline text into .text and .json",
          result.text == "the verdict" and result.json == {"result": "pass"},
          (result.text, result.json))

    calls.clear()
    result = step_agent.run_agent_step(
        {"agent": "unused", "prompt": "just look at it", "mode": "inline"},
        workflow_slug="wf1", run_id="r1")
    check("no output declared: .json stays None", result.json is None)
    check("...and the prompt was not asked for a tail line",
          "JSON object" not in calls[0])

    try:
        step_agent.run_agent_step({"prompt": "x", "mode": "sideways"},
                                  workflow_slug="wf1", run_id="r1")
        check("an unknown mode raises", False)
    except ValueError:
        check("an unknown mode raises", True)

    try:
        step_agent.run_agent_step({"prompt": "x", "mode": "worker"},
                                  workflow_slug="wf1", run_id="r1", pool=None)
        check("worker mode with no pool raises rather than silently doing nothing", False)
    except ValueError:
        check("worker mode with no pool raises rather than silently doing nothing", True)

    # ── worker mode: a real pool, a fake CLI ─────────────────────────────
    print("worker mode")
    CFG.WORKER_WORKTREES = False
    CFG.WORKER_PERMISSIONS = True
    workers.bridge_for = lambda **kw: FakeBridge(**kw)
    pool = workers.WorkerPool(on_event=lambda *a: None,
                              store=tasks.TaskStore(root=tempfile.mkdtemp()))
    lane_repo.bind(pool)

    result = step_agent.run_agent_step(
        {"id": "triage", "agent": "reviewer", "prompt": "look at the ticket",
         "mode": "worker"},
        workflow_slug="oncall-sweep", run_id="run-1", pool=pool)
    check("worker mode spawns and returns a label", result.mode == "worker" and result.label)
    time.sleep(0.1)
    rec = pool.store.load(result.label)
    check("the spawned task exists", rec is not None)
    check("...tagged with source: workflow:<slug> (decision 10b)",
          rec is not None and rec.source == "workflow:oncall-sweep",
          rec and rec.source)
    check("...spawned under the named agent's role",
          rec is not None and rec.role == "reviewer", rec and rec.role)
    worker = pool.get(result.label)
    check("...and the prompt actually reached the worker",
          worker is not None and worker.bridge.sent
          and "look at the ticket" in worker.bridge.sent[0])

    # ── skill step: never inlined, the brief never carries the body ──────
    print("skill step")
    result = step_agent.run_skill_step(
        {"id": "polish", "skill": "proofreader",
         "prompt": "tighten the summary"},
        workflow_slug="oncall-sweep", run_id="run-1", pool=pool)
    check("a skill step always spawns a worker", result.mode == "worker" and result.label)
    time.sleep(0.1)
    rec = pool.store.load(result.label)
    check("...tagged with source: workflow:<slug> too",
          rec is not None and rec.source == "workflow:oncall-sweep")
    worker = pool.get(result.label)
    brief = worker.bridge.sent[0] if worker and worker.bridge.sent else ""
    check("the brief names the skill by slug",
          "proofreader" in brief, brief)
    check("...and carries the step's own instruction",
          "tighten the summary" in brief, brief)
    check("the brief is built from the step's own fields alone — nothing "
          "else could have leaked into it, because there is no file read "
          "anywhere in run_skill_step or _step_label",
          brief == "Use the `proofreader` skill. tighten the summary"
          + "\n\n" + step_agent.WORKER_ENVIRONMENT_NOTE, brief)

    try:
        step_agent.run_skill_step({"skill": "x"}, workflow_slug="wf1",
                                  run_id="r1", pool=None)
        check("a skill step with no pool raises", False)
    except ValueError:
        check("a skill step with no pool raises", True)

    # ── the references scanner (task 14's mechanism) ─────────────────────
    print("references scanner")
    from vori.extensions import envelope, references, workflows
    from vori.storage import bootstrap

    report = bootstrap.start(skip_lock=True, seed=False)

    def _write_workflow(slug: str, steps: list, start: str) -> None:
        env = {
            "kind": "workflow", "slug": slug, "name": slug, "use_when": "fixture",
            "enabled": False, "system": False, "products": [], "source": None,
            "auto_update": "inherit", "description": "", "inputs": [], "outputs": [],
            "vars": [], "trigger": None, "settings": {}, "start": start, "steps": steps,
        }
        path = report.vault.path / "extensions" / "workflows" / f"{slug}.yaml"
        envelope.write(path, env)

    # A hand-authored fixture: the general CRUD path (`workflows.create_
    # workflow`) still refuses any non-empty `steps` (task 55's guard,
    # lifted only once every step kind exists) — writing the envelope
    # directly is how a workflow with real steps gets onto disk before
    # then, the same way a pack import or a hand-edited file would.
    _write_workflow("wf-agent-ref", [
        {"id": "s1", "kind": "agent", "agent": "reviewer", "surface": "dash",
         "prompt": "x", "next": None},
    ], "s1")
    _write_workflow("wf-skill-ref", [
        {"id": "s1", "kind": "skill", "skill": "proofreader", "next": "s2"},
        {"id": "s2", "kind": "call", "integration": "jira", "run": "x", "next": None},
    ], "s1")
    _write_workflow("wf-nested-ref", [
        {"id": "s1", "kind": "loop", "over": "{{input.items}}", "next": None,
         "body": [
             {"id": "s1.1", "kind": "agent", "agent": "nested-agent", "next": None},
         ]},
    ], "s1")
    _write_workflow("wf-no-ref", [
        {"id": "s1", "kind": "notify", "message": "hi", "next": None},
    ], "s1")

    check("workflows are readable back with steps intact",
          len(workflows.list_workflows()) == 4)

    step_agent.register()

    check("agent target: the top-level step is found",
          references.what_references("agent", "reviewer") == ["workflow:wf-agent-ref"])
    check("surface target: the same step's surface field is found",
          references.what_references("surface", "dash") == ["workflow:wf-agent-ref"])
    check("skill target: found",
          references.what_references("skill", "proofreader") == ["workflow:wf-skill-ref"])
    check("integration target: a call step's field is found",
          references.what_references("integration", "jira") == ["workflow:wf-skill-ref"])
    check("agent target nested inside a loop body is found",
          references.what_references("agent", "nested-agent") == ["workflow:wf-nested-ref"])
    check("a slug nothing names comes back empty",
          references.what_references("agent", "nobody-home") == [])

    print(f"\n{'PASSED' if FAILED == 0 else f'FAILED ({FAILED})'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
