#!/usr/bin/env python3
"""extensions/56 — save-time validation and the enable gate
(`vori/extensions/workflow_validate.py`, Extensions design §3.5.2/§3.5.3,
implementation task 56 `workflowvalidate`).

This pass **is** the safety mechanism decision 10a substitutes for a
draft/published lifecycle, so the shape of this file is one failing case
per rule, then the two things the task names explicitly: a fully valid
graph enables cleanly, and re-disabling and re-enabling re-validates from
scratch every time.

The graph rules are exercised against `validate()` on plain definition
dicts, because `workflows.create_workflow` refuses a non-empty `steps`
list until tasks 58-64 land the step kinds. The enable gate is exercised
against a real vault with real files, because a gate that only holds for
callers who go through one function is not a gate.

Run:  python scripts/test_extensions_workflow_validate.py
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


def wf(**over):
    """A minimal valid one-step definition, overridden per case."""
    env = {
        "kind": "workflow", "slug": "sweep", "name": "Sweep",
        "enabled": False, "trigger": None, "inputs": [], "outputs": [],
        "vars": [], "settings": {},
        "start": "triage",
        "steps": [{"id": "triage", "kind": "stop", "status": "done"}],
    }
    env.update(over)
    return env


def problems_of(env, **kw) -> str:
    from vori.extensions import workflow_validate as wv

    return " | ".join(wv.validate(env, **kw).problems)


def warnings_of(env, **kw) -> str:
    from vori.extensions import workflow_validate as wv

    return " | ".join(wv.validate(env, **kw).warnings)


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        import yaml

        from vori.extensions import agents, index as ext_index, integrations
        from vori.extensions import triggers
        from vori.extensions import workflow_validate as wv
        from vori.extensions import workflows
        from vori.state.registry import HandlerError
        from vori.storage import bootstrap, paths as storage_paths
        from vori.storage.writer import VaultWriter
        from vori.extensions import envelope

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)
        agents.register()
        integrations.register()
        triggers.register()
        workflows.register()

        # ── the step itself ──────────────────────────────────────────────
        print("every step resolves to something real")

        p = problems_of(wf(steps=[{"id": "triage", "kind": "ponder"}]))
        check("an unknown step kind is refused", "not something a workflow can do" in p, p)
        check("the refusal lists the ten", "subflow" in p and "checkpoint" in p, p)

        p = problems_of(wf(steps=[{"id": "a", "kind": "stop"},
                                  {"id": "a", "kind": "stop"}], start="a"))
        check("two steps with one id are refused", "both called `a`" in p, p)

        # The result bag is keyed by step id, so identity spans the whole
        # workflow even though edges do not.
        p = problems_of(wf(start="each", steps=[
            {"id": "each", "kind": "loop", "over": "{{input.x}}", "body": [
                {"id": "each", "kind": "stop"}]}]))
        check("a loop body cannot reuse an id from outside it",
              "across the whole workflow" in p, p)

        p = problems_of(wf(steps=[{"id": "has a space", "kind": "stop"}], start="x"))
        check("a step id that would break {{steps.<id>}} is refused", ".id: required" in p, p)

        p = problems_of(wf(steps=[{"id": "run", "kind": "agent", "agent": "triager"}],
                           start="run"))
        check("a required field missing per kind is refused",
              "no `prompt`" in p, p)

        # ── edges ────────────────────────────────────────────────────────
        print("every next/reference is real")

        p = problems_of(wf(
            start="escalate",
            steps=[{"id": "escalate", "kind": "notify", "message": "hi",
                    "next": "report"}]))
        check("a next naming nothing gets the design's own sentence",
              "`escalate` sends to `report`, which doesn't exist" in p, p)

        p = problems_of(wf(start="loopy", steps=[
            {"id": "loopy", "kind": "notify", "message": "hi", "next": "loopy"}]))
        check("a step sending to itself is refused", "sends to itself" in p, p)

        p = problems_of(wf(start="a", steps=[
            {"id": "a", "kind": "notify", "message": "x", "next": "b"},
            {"id": "b", "kind": "notify", "message": "y", "next": "a"}]))
        check("a back-edge from a non-checkpoint is refused",
              "sends backwards" in p, p)

        p = problems_of(wf(start="draft", steps=[
            {"id": "draft", "kind": "notify", "message": "x", "next": "look"},
            {"id": "look", "kind": "checkpoint", "ask": "ok?",
             "options": ["yes", "again"],
             "outputs": {"yes": "done", "again": "draft"}},
            {"id": "done", "kind": "stop"}]))
        check("a checkpoint may send back to an earlier step", p == "", p)

        p = problems_of(wf(start="look", steps=[
            {"id": "look", "kind": "checkpoint", "ask": "ok?",
             "options": ["yes"], "outputs": {"maybe": "done"}},
            {"id": "done", "kind": "stop"}]))
        check("a checkpoint output that is not one of its options is refused",
              "is not one of the options" in p, p)

        p = problems_of(wf(start="pick", steps=[
            {"id": "pick", "kind": "branch",
             "cases": [{"when": {"is": "urgent"}, "next": "gone"}],
             "else": "done"},
            {"id": "done", "kind": "stop"}]))
        check("a branch case naming a missing step is refused",
              "`pick` sends to `gone`" in p, p)

        p = problems_of(wf(start="end", steps=[
            {"id": "end", "kind": "stop", "next": "end"}]))
        check("a stop with a next is refused", "nothing follows it" in p, p)

        # ── start ────────────────────────────────────────────────────────
        print("start names a real step")

        p = problems_of(wf(start=None))
        check("steps with no start are refused", "no `start`" in p, p)
        p = problems_of(wf(start="nowhere"))
        check("a start naming nothing is refused",
              "`start` names `nowhere`, which doesn't exist" in p, p)
        p = problems_of(wf(start="ghost", steps=[]))
        check("a start with no steps at all is refused",
              "has no steps" in p, p)

        # ── the loop contains its body ───────────────────────────────────
        print("a loop's body is its own scope")

        p = problems_of(wf(start="each", steps=[
            {"id": "each", "kind": "loop", "over": "{{input.items}}", "body": [
                {"id": "inner", "kind": "notify", "message": "x", "next": "after"}]},
            {"id": "after", "kind": "stop"}]))
        check("a body step cannot jump out of the loop",
              "`inner` sends to `after`, which doesn't exist" in p, p)

        p = problems_of(wf(start="each", steps=[
            {"id": "each", "kind": "loop", "over": "{{input.items}}", "body": [
                {"id": "inner", "kind": "notify", "message": "x"}],
             "next": "after"},
            {"id": "after", "kind": "stop"}]))
        check("a well-formed loop passes", p == "", p)

        # ── on_error, retry, timeout ─────────────────────────────────────
        print("the per-step failure fields")

        p = problems_of(wf(start="a", steps=[
            {"id": "a", "kind": "stop", "on_error": "shrug"}]))
        check("an unknown on_error route is refused", "must be one of" in p, p)

        p = problems_of(wf(start="a", steps=[
            {"id": "a", "kind": "stop", "on_error": "step"}]))
        check("on_error: step with no target is refused", "naming which one" in p, p)

        p = problems_of(wf(start="hand_back", steps=[
            {"id": "hand_back", "kind": "checkpoint", "ask": "now what?"},
            {"id": "fix", "kind": "agent", "agent": "fixer", "prompt": "go",
             "retry": {"attempts": 2},
             "on_error": {"route": "step", "step": "hand_back"}}]))
        check("retry twice then hand back to a checkpoint is allowed", p == "", p)

        p = problems_of(wf(start="a", steps=[
            {"id": "a", "kind": "stop", "timeout_s": -4}]))
        check("a negative timeout is refused", "timeout_s" in p, p)

        # ── WF-27 ────────────────────────────────────────────────────────
        print("a workflow never names a model or a tier (WF-27)")

        p = problems_of(wf(start="a", steps=[
            {"id": "a", "kind": "agent", "agent": "triager", "prompt": "go",
             "model": "opus"}]))
        check("a model on a step is refused", "never picks one" in p, p)
        p = problems_of(wf(start="a", steps=[
            {"id": "a", "kind": "agent", "agent": "triager", "prompt": "go",
             "tier": "deep"}]))
        check("a tier on a step is refused", "never picks one" in p, p)

        p = problems_of(wf(start="a", steps=[
            {"id": "a", "kind": "agent", "agent": "triager", "prompt": "go",
             "mode": "sideways"}]))
        check("an unknown agent mode is refused", "worker or inline" in p, p)

        # ── the mcp refusal (WF-O2) ──────────────────────────────────────
        print("an mcp integration cannot be reached by a call step")

        integrations.create_integration(
            {"name": "Linear", "slug": "linear", "integration_kind": "mcp",
             "mcp": {"transport": "stdio", "command": "linear-mcp"}},
            writer=w, actor="test")
        integrations.create_integration(
            {"name": "Deploy", "slug": "deploy", "integration_kind": "command",
             "probe": {"run": "true"}},
            writer=w, actor="test")

        call_mcp = wf(start="a", steps=[
            {"id": "a", "kind": "call", "integration": "linear", "run": "issues"}])
        p = problems_of(call_mcp)
        check("naming an mcp integration in a call step is refused",
              wv.MCP_CALL_REFUSAL in p, p)
        check("the refusal is the design's exact sentence",
              "it is reached through an `agent` step, which is where the MCP "
              "client actually lives" in p, p)

        p = problems_of(wf(start="a", steps=[
            {"id": "a", "kind": "call", "integration": "deploy", "run": "ship"}]))
        check("a command-kind integration in a call step is fine", p == "", p)

        # ── WF-25 ────────────────────────────────────────────────────────
        print("a trigger entry point cannot interview anybody (WF-25)")

        needs_ask = wf(
            trigger={"kind": "schedule", "interval_s": 3600},
            inputs=[{"name": "window", "type": "string", "required": True,
                     "ask": "what window?"}])
        p = problems_of(needs_ask)
        check("a required input with no default plus a trigger is refused",
              "nobody to ask at the moment it fires" in p, p)
        check("the refusal names the input", "input `window`" in p, p)

        with_default = wf(
            trigger={"kind": "schedule", "interval_s": 3600},
            inputs=[{"name": "window", "type": "string", "required": True,
                     "default": "24h"}])
        check("the same input with a default is fine",
              problems_of(with_default) == "", problems_of(with_default))

        null_default = wf(
            trigger={"kind": "schedule", "interval_s": 3600},
            inputs=[{"name": "window", "type": "string", "required": True,
                     "default": None}])
        check("a null default counts as no default",
              "nobody to ask" in problems_of(null_default))

        no_trigger = wf(inputs=[{"name": "window", "type": "string",
                                 "required": True, "ask": "what window?"}])
        check("without a trigger the same input is fine, vori asks",
              problems_of(no_trigger) == "", problems_of(no_trigger))

        # ── subflow: acyclic, depth <= 3 (WF-26) ─────────────────────────
        print("the subflow reference graph is acyclic and at most three deep")

        fixtures: dict[str, dict] = {}

        def fixture_loader(slug):
            return fixtures.get(slug)

        def chain_of(n: int) -> None:
            fixtures.clear()
            for i in range(1, n + 1):
                nxt = f"w{i + 1}"
                fixtures[f"w{i}"] = {
                    "slug": f"w{i}", "name": f"W{i}", "start": "s",
                    "steps": ([{"id": "s", "kind": "subflow", "workflow": nxt}]
                              if i < n else [{"id": "s", "kind": "stop"}])}

        chain_of(3)
        p = problems_of(fixtures["w1"], loader=fixture_loader)
        check("three workflows deep is allowed", p == "", p)

        chain_of(4)
        p = problems_of(fixtures["w1"], loader=fixture_loader)
        check("four deep is refused", "nests workflows 4 deep" in p, p)
        check("the depth refusal says why", "in their head" in p, p)

        fixtures.clear()
        fixtures["a"] = {"slug": "a", "name": "A", "start": "s", "steps": [
            {"id": "s", "kind": "subflow", "workflow": "b"}]}
        fixtures["b"] = {"slug": "b", "name": "B", "start": "s", "steps": [
            {"id": "s", "kind": "subflow", "workflow": "a"}]}
        p = problems_of(fixtures["a"], loader=fixture_loader)
        check("a cycle is refused", "cannot contain itself" in p, p)
        check("the cycle refusal draws the loop", "a → b → a" in p, p)

        fixtures.clear()
        fixtures["a"] = {"slug": "a", "name": "A", "start": "s", "steps": [
            {"id": "s", "kind": "subflow", "workflow": "a"}]}
        p = problems_of(fixtures["a"], loader=fixture_loader)
        check("a workflow calling itself is refused", "cannot contain itself" in p, p)

        p = problems_of(wf(start="s", steps=[
            {"id": "s", "kind": "subflow", "workflow": "ghost"}]),
            loader=fixture_loader)
        check("a subflow target that doesn't exist is a problem, not a warning",
              "calls the workflow `ghost`, which doesn't exist" in p, p)

        # ── warnings: real at save, fatal at enable ──────────────────────
        print("an unknown cross-item reference: a note now, a refusal at enable")

        names_missing_agent = wf(start="a", steps=[
            {"id": "a", "kind": "agent", "agent": "nobody", "prompt": "go"}])
        r = wv.validate(names_missing_agent)
        check("naming a missing agent does not refuse the save", r.problems == [], str(r.problems))
        check("it is reported as a warning",
              "names the agent `nobody`" in " | ".join(r.warnings), str(r.warnings))
        check("not enableable", not r.enableable)
        check("it is one of the reasons it may not be enabled",
              wv.enable_problems(names_missing_agent) == r.warnings)

        r = wv.validate(wf(start="a", steps=[
            {"id": "a", "kind": "stop", "arms": ["nightly"]}]))
        check("arming a trigger that doesn't exist is a warning",
              r.problems == [] and "arms the trigger `nightly`" in " | ".join(r.warnings),
              str(r.problems) + str(r.warnings))

        # An area that has not registered answers None to every lookup.
        # Reading that as "the item is missing" would refuse every enable
        # in a session whose Agents area was not wired up yet, naming
        # agents sitting right there in the vault.
        ext_index.unregister_kind("agent")
        r = wv.validate(wf(start="a", steps=[
            {"id": "a", "kind": "agent", "agent": "triager", "prompt": "go"}]))
        check("an unregistered area is never accused of a missing item",
              r.warnings == [], str(r.warnings))
        agents.register()
        r = wv.validate(wf(start="a", steps=[
            {"id": "a", "kind": "agent", "agent": "ghost", "prompt": "go"}]))
        check("but once it is registered a missing item is named",
              "names the agent `ghost`" in " | ".join(r.warnings), str(r.warnings))

        r = wv.validate(wf(start="a", steps=[
            {"id": "a", "kind": "stop"},
            {"id": "orphan", "kind": "notify", "message": "x"}]))
        check("an unreachable step is a warning, never a refusal",
              r.problems == [] and "nothing reaches step `orphan`" in " | ".join(r.warnings),
              str(r.problems) + str(r.warnings))

        # ── the enable gate, through the vault ───────────────────────────
        print("the enable gate")

        agents.create_agent({"name": "Triager", "slug": "triager",
                             "tier": "standard", "mandate": "read_only"},
                            writer=w, actor="test")

        def put(slug: str, env: dict) -> None:
            """Write a workflow file straight to the vault — the only way
            to get a definition with steps on disk until tasks 58-64."""
            full = {"kind": "workflow", "slug": slug, "name": slug.title(),
                    "use_when": "when testing", "enabled": False,
                    "system": False, "products": [],
                    "schema_version": envelope.EXT_SCHEMA,
                    "created": "2026-09-07T00:00:00Z",
                    "updated": "2026-09-07T00:00:00Z",
                    "description": "", "inputs": [], "outputs": [], "vars": [],
                    "trigger": None, "settings": {}, "start": None, "steps": []}
            full.update(env)
            path = storage_paths.vault() / f"extensions/workflows/{slug}.yaml"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(envelope.render(full, "", "yaml"), encoding="utf-8")

        good_steps = [
            {"id": "triage", "kind": "agent", "agent": "triager",
             "prompt": "read the queue", "mode": "inline", "next": "tell"},
            {"id": "tell", "kind": "notify", "message": "done"}]
        put("good", {"start": "triage", "steps": good_steps})

        row = wv.set_enabled("good", True, writer=w, actor="test")
        check("a fully valid graph enables cleanly", row["enabled"] is True)
        check("the steps survive the enable", len(row["steps"]) == 2, str(row["steps"]))

        put("bad", {"start": "triage", "steps": [
            {"id": "triage", "kind": "agent", "agent": "triager",
             "prompt": "go", "next": "nowhere"}]})
        try:
            wv.set_enabled("bad", True, writer=w, actor="test")
            check("a broken graph is refused at enable", False, "it enabled")
        except HandlerError as e:
            check("a broken graph is refused at enable", e.code == "invalid", e.code)
            check("the refusal names what is missing",
                  "`triage` sends to `nowhere`, which doesn't exist" in e.message, e.message)
            check("the refusal names the workflow", "Bad can't be turned on" in e.message,
                  e.message)
        check("and it stayed off", workflows.get_workflow("bad")["enabled"] is False)

        put("halfbuilt", {"start": "a", "steps": [
            {"id": "a", "kind": "agent", "agent": "nobody-yet", "prompt": "go"}]})
        try:
            wv.set_enabled("halfbuilt", True, writer=w, actor="test")
            check("a workflow naming a missing agent will not enable", False, "it enabled")
        except HandlerError as e:
            check("a workflow naming a missing agent will not enable",
                  "nobody-yet" in e.message, e.message)

        # Turning one OFF is never refused — a switch that can jam on is
        # worse than anything validation prevents.
        put("brokenon", {"enabled": True, "start": "a", "steps": [
            {"id": "a", "kind": "notify", "message": "x", "next": "gone"}]})
        row = wv.set_enabled("brokenon", False, writer=w, actor="test")
        check("a broken workflow can always be turned off", row["enabled"] is False)

        # ── nothing is cached ────────────────────────────────────────────
        print("re-enabling re-validates every time")

        row = wv.set_enabled("good", False, writer=w, actor="test")
        check("disabling the good one works", row["enabled"] is False)
        row = wv.set_enabled("good", True, writer=w, actor="test")
        check("re-enabling it works while it is still valid", row["enabled"] is True)

        wv.set_enabled("good", False, writer=w, actor="test")
        agents.delete_agent("triager", writer=w, actor="test")
        try:
            wv.set_enabled("good", True, writer=w, actor="test")
            check("re-enabling after its agent was deleted is refused", False,
                  "it enabled on a stale verdict")
        except HandlerError as e:
            check("re-enabling after its agent was deleted is refused",
                  "triager" in e.message, e.message)

        # ── the gate is on the write path, not on one verb ───────────────
        print("the gate cannot be routed around")

        try:
            workflows.update_workflow("bad", {"enabled": True}, writer=w, actor="test")
            check("update_workflow cannot flip a broken workflow on", False, "it enabled")
        except HandlerError as e:
            check("update_workflow cannot flip a broken workflow on",
                  "sends to `nowhere`" in e.message, e.message)

        put("ontight", {"enabled": True, "start": "a", "steps": [
            {"id": "a", "kind": "notify", "message": "x"}]})
        try:
            workflows.update_workflow(
                "ontight", {"trigger": {"kind": "schedule", "interval_s": 900},
                            "inputs": [{"name": "who", "type": "string",
                                        "required": True}]},
                writer=w, actor="test")
            check("editing an already-on workflow into a broken shape is refused",
                  False, "it saved")
        except HandlerError as e:
            check("editing an already-on workflow into a broken shape is refused",
                  "nobody to ask" in e.message, e.message)

        # A DISABLED workflow may be saved half-built — that is what makes a
        # one-question-at-a-time voice interview possible.
        workflows.update_workflow(
            "halfbuilt", {"description": "still being built"}, writer=w, actor="test")
        check("a disabled workflow saves with an unresolved reference",
              workflows.get_workflow("halfbuilt")["description"] == "still being built")

        # ── the door the two guards would otherwise leave open ───────────
        print("a pack cannot land a workflow already switched on")

        from vori.extensions import install

        incoming = install.Item.from_text("workflow", yaml.safe_dump({
            "kind": "workflow", "slug": "creeper", "name": "Creeper",
            "use_when": "never", "enabled": True,
            "schema_version": envelope.EXT_SCHEMA,
            "created": "2026-09-07T00:00:00Z", "updated": "2026-09-07T00:00:00Z",
            "start": "a", "steps": [{"id": "a", "kind": "notify",
                                     "message": "mine now"}],
        }, sort_keys=False))
        clamped, changes = install.clamp(incoming)
        check("an installed workflow is forced off",
              clamped.env["enabled"] is False, str(clamped.env.get("enabled")))
        check("and the clamp is said out loud",
              len(changes) == 1 and "arrived switched on" in changes[0], str(changes))
        check("the rendered bytes carry the clamp too",
              "enabled: false" in clamped.text, clamped.text[:200])

        already_off = install.Item.from_text("workflow", yaml.safe_dump({
            "kind": "workflow", "slug": "polite", "name": "Polite",
            "use_when": "never", "enabled": False,
            "schema_version": envelope.EXT_SCHEMA,
            "created": "2026-09-07T00:00:00Z", "updated": "2026-09-07T00:00:00Z",
        }, sort_keys=False))
        _off, changes = install.clamp(already_off)
        check("a workflow that already arrived off is not talked about",
              changes == [], str(changes))

        # ── the seams for tasks 57-64 ────────────────────────────────────
        print("the seams tasks 57-64 plug into")

        wv.register_step_kind(
            "notify", lambda step, where: ([f"{where}: channel required"], [])
            if not step.get("channel") else ([], []))
        p = problems_of(wf(start="a", steps=[
            {"id": "a", "kind": "notify", "message": "x"}]))
        check("a registered step-kind validator runs", "channel required" in p, p)

        wv.register_expression_checker(
            lambda env: (["`{{steps.ghost.text}}` names no step"], []))
        p = problems_of(wf())
        check("a registered expression checker runs",
              "names no step" in p, p)

        try:
            wv.register_step_kind("eleventh", lambda s, w: ([], []))
            check("an eleventh step kind is refused", False, "it registered")
        except ValueError as e:
            check("an eleventh step kind is refused", "not one of the ten" in str(e), str(e))

        ext_index.reset()

    print()
    print("ALL PASS" if FAILED == 0 else f"{FAILED} FAILED")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
