#!/usr/bin/env python3
"""extensions/71 — extend `ext audit` to Workflows
(`vori/extensions/audit.py`, Extensions design §2.12, §3.5.3,
implementation task 71 `auditall`).

Task 39 (`triggerverbs`) built the audit and its own test
(`scripts/test_extensions_trigger_verbs.py`) when only agents, skills,
surfaces, integrations and triggers existed. This is a SEPARATE file
rather than an extension of that one: that file's own docstring scopes
itself to trigger verbs plus the audit as it stood then, and its fixture
is already a full read of "agents, integrations and triggers" — folding
Workflows and Skills/Surfaces into the same fixture would make its
opening comment stop describing what it tests. This file's job is
narrower and different: prove the audit is genuinely a SIX-KIND pass, not
five kinds plus a workflow bolted on the side.

Guards, the task's own list first:
  - **a fixture spanning all six kinds** (agent, skill, surface,
    integration, trigger, workflow) producing **at least one genuinely
    cross-area finding** — the workflow flagship below names an agent
    nothing else references THROUGH an integration that has never probed
    ok, exactly the design's own trigger example, generalised
  - **a regression check, not just a new check**: the ORIGINAL trigger
    flagship example (task 39's own fixture) must not turn into a FALSE
    "nothing else references it" the moment a workflow starts referencing
    the same agent — this is the "confirm the cross-area findings still
    fire correctly now that all six kinds exist together" half of the
    task, proven by asserting the claim flips off, not just that
    something still lists
  - a workflow step naming a deleted target (orphaned) and a disabled one
    (stale) — both via the step reference table, not a per-kind bolt-on
  - the three-consecutive-failure flag: read when present
    (`flagged_for_audit`), silent when absent — task 66 does not exist on
    this branch, so this only proves this module tolerates the field's
    absence and honours its presence
  - overlapping use-when across a workflow and an agent — confirms
    `_OVERLAP_KINDS` (already listing "workflow") still fires
  - THE POINT, same as task 39's own test: the audit changes nothing —
    the vault tree, byte for byte, is identical before and after

Run:  python scripts/test_extensions_audit_full.py
"""
from __future__ import annotations

import hashlib
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def _vault_snapshot(vault: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(vault.rglob("*")):
        if p.is_file():
            out[str(p.relative_to(vault))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori.extensions import agents
        from vori.extensions import audit
        from vori.extensions import envelope
        from vori.extensions import index as ext_index
        from vori.extensions import integration_probe
        from vori.extensions import integrations
        from vori.extensions import references
        from vori.extensions import surfaces
        from vori.extensions import triggers
        # These fixtures file task-action triggers to test something else and
        # have no project vault; placement is covered by
        # test_trigger_placement_blocked.py.
        from vori.extensions import trigger_action as _ta
        _ta.placement_problem = lambda action: ("", "")
        from vori.extensions import workflow_step_agent
        from vori.extensions import workflows
        from vori.extensions.skills import Skills
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)
        vault = report.vault.path

        # ── wire every one of the six areas, plus the references scanner
        # task 58 registers — the mechanism `_workflow_agent_never_ok_
        # findings` and `_workflow_step_reference_findings` build on ──────
        agents.register()
        integrations.register()
        triggers.register()
        surfaces.register()
        workflows.register()
        skills = Skills(vault=report.vault, writer=w)
        skills.register()
        workflow_step_agent.register()

        SCHEDULE = {"kind": "schedule", "interval_s": 3600}

        def _write_workflow(slug: str, steps: list, *, start: str,
                            flagged_for_audit: bool = False) -> dict:
            """`workflows.create_workflow` still refuses most step kinds
            on this branch (only `call`'s validator is registered via
            `workflows.register_step_kind` — the other step-kind tasks
            land on parallel branches). Writing the envelope directly is
            how a workflow with real steps gets onto disk before then —
            task 58's own test (`test_extensions_workflow_step_agent_
            skill.py`) uses exactly this pattern for exactly this reason,
            the same way a pack import or a hand-edited file would."""
            env: dict = {
                "kind": "workflow", "slug": slug, "name": slug,
                "use_when": f"fixture: {slug}", "enabled": False,
                "system": False, "products": [], "source": None,
                "auto_update": "inherit", "description": "", "inputs": [],
                "outputs": [], "vars": [], "trigger": None, "settings": {},
                "start": start, "steps": steps,
            }
            if flagged_for_audit:
                env["flagged_for_audit"] = True
            path = vault / "extensions" / "workflows" / f"{slug}.yaml"
            envelope.write(path, env)
            return workflows.get_workflow(slug)

        # ── build the six-kind fixture ────────────────────────────────────
        print("building a fixture spanning agents, skills, surfaces, "
              "integrations, triggers and workflows")

        reviewer = agents.create_agent({"name": "Reviewer Agent"}, writer=w, actor="test")
        shared_agent = agents.create_agent({"name": "Shared Agent"}, writer=w, actor="test")
        retired = agents.create_agent({"name": "Retired Agent", "enabled": False},
                                      writer=w, actor="test")
        overlap_agent = agents.create_agent(
            {"name": "Overlap Agent", "use_when": "when things need doing"},
            writer=w, actor="test")

        ok, slug_or_msg = skills.create(name="Proofreader", use_when="proofread text")
        check("the skill fixture was created", ok, slug_or_msg)
        proofreader_slug = slug_or_msg

        dash = surfaces.create_surface({"name": "Dashboard"}, writer=w, actor="test")

        flaky_for_trigger = integrations.create_integration(
            {"name": "Flaky Trigger API", "integration_kind": "command",
             "probe": {"run": "true"}, "repair": {"run": "true", "unattended": True}},
            writer=w, actor="test")
        flaky_for_workflow = integrations.create_integration(
            {"name": "Flaky Workflow API", "integration_kind": "command",
             "probe": {"run": "true"}, "repair": {"run": "true", "unattended": True}},
            writer=w, actor="test")

        # The ORIGINAL trigger flagship (task 39): fires `shared_agent`,
        # which — for now, before the workflow fixture below exists —
        # nothing else references, through `flaky_for_trigger`, which has
        # never probed ok.
        trig_flagship = triggers.create_trigger({
            "name": "Trigger Flagship",
            "trigger_source": SCHEDULE,
            "condition": {"kind": "integration", "integration": flaky_for_trigger["slug"]},
            "action": {"kind": "task", "agent": shared_agent["slug"], "brief": "go"},
        }, writer=w, actor="test")

        # The WORKFLOW flagship (task 71): runs `reviewer`, which nothing
        # else references, through `flaky_for_workflow`, which has never
        # probed ok — plus a disabled-agent reference and an orphaned
        # (deleted) skill reference on the same workflow, so one fixture
        # exercises every new check at once.
        wf_flagship = _write_workflow("wf-flagship", [
            {"id": "s1", "kind": "agent", "agent": reviewer["slug"],
             "mode": "worker", "surface": dash["slug"], "prompt": "review it",
             "next": "s2"},
            {"id": "s2", "kind": "call", "integration": flaky_for_workflow["slug"],
             "run": "check", "next": "s3"},
            {"id": "s3", "kind": "agent", "agent": retired["slug"],
             "prompt": "will never actually run", "next": "s4"},
            {"id": "s4", "kind": "skill", "skill": "ghost-skill", "next": None},
        ], start="s1")

        # A SECOND workflow, referencing `shared_agent` — the one the
        # ORIGINAL trigger flagship above fires. Nothing changes about the
        # trigger; this workflow existing is the whole regression case.
        _write_workflow("wf-also-uses-shared", [
            {"id": "s1", "kind": "agent", "agent": shared_agent["slug"],
             "prompt": "also uses it", "next": None},
        ], start="s1")

        # The failure-flag fixture (task 66's field, read but not built
        # here) — one flagged, one not, so absence is proven silent too.
        _write_workflow("wf-failing", [
            {"id": "s1", "kind": "notify", "message": "hi", "next": None},
        ], start="s1", flagged_for_audit=True)
        _write_workflow("wf-healthy", [
            {"id": "s1", "kind": "notify", "message": "hi", "next": None},
        ], start="s1", flagged_for_audit=False)

        # The overlapping-use-when fixture: a workflow sharing its
        # use-when with `overlap_agent` above.
        _write_workflow("wf-overlap", [
            {"id": "s1", "kind": "notify", "message": "hi", "next": None},
        ], start="s1")
        # `_overlapping_findings` skips anything `enabled: false` (and
        # every hand-authored workflow above defaults to that per decision
        # 10a) — flip this one on directly, bypassing `update_workflow`'s
        # validation gate the same way `_write_workflow` already bypasses
        # `create_workflow`'s.
        overlap_path = vault / "extensions" / "workflows" / "wf-overlap.yaml"
        env, _body = envelope.read(overlap_path)
        env["use_when"] = "when things need doing"
        env["enabled"] = True
        envelope.write(overlap_path, env)

        check("flaky_for_trigger has never probed ok",
              integration_probe.status_of(flaky_for_trigger["slug"])["ever_ok"] is False)
        check("flaky_for_workflow has never probed ok",
              integration_probe.status_of(flaky_for_workflow["slug"])["ever_ok"] is False)
        check("references sees the workflow's reference to shared_agent",
              "workflow:wf-also-uses-shared" in
              references.what_references("agent", shared_agent["slug"]))

        # ── snapshot the vault before the audit ever runs ────────────────
        before = _vault_snapshot(vault)

        # ── the one pass, over all six kinds ──────────────────────────────
        print("\next audit over all six kinds")
        result = audit.run()
        check("workflow joined the default areas",
              "workflow" in result["areas"], result["areas"])
        findings = result["findings"]
        by_slug: dict[str, list[dict]] = {}
        for f in findings:
            by_slug.setdefault(f["slug"], []).append(f)

        # ── THE REGRESSION CHECK: the original trigger flagship must NOT
        # falsely claim "nothing else references" now that a workflow
        # does ────────────────────────────────────────────────────────────
        print("\nregression: a workflow reference must silence the "
              "trigger's own 'unreferenced' claim")
        trig_findings = by_slug.get(trig_flagship["slug"], [])
        check("the trigger still names the never-probed-ok integration",
              any("never probed ok" in f["message"] for f in trig_findings),
              trig_findings)
        check("it no longer falsely claims nothing else references the agent",
              not any("nothing else references" in f["message"]
                      for f in trig_findings),
              trig_findings)

        # ── THE CROSS-AREA FINDING: the workflow flagship ─────────────────
        print("\nthe workflow flagship: one finding, three kinds")
        wf_findings = by_slug.get(wf_flagship["slug"], [])
        flagship = [f for f in wf_findings if "never probed ok" in f["message"]]
        check("the workflow flagship produced a finding", bool(flagship), wf_findings)
        check("it names the unreferenced agent",
              any("Reviewer Agent" in f["message"] and "nothing else references" in f["message"]
                  for f in flagship), flagship)
        check("it names the never-probed-ok integration",
              any("Flaky Workflow API" in f["message"] for f in flagship), flagship)
        check("it is a single finding, not one per kind",
              len(flagship) == 1, flagship)

        # ── orphaned and disabled step references on the same workflow ──
        print("\norphaned and disabled workflow-step references")
        check("the disabled-agent step reference is a stale finding",
              any(f["category"] == "stale" and "Retired Agent" in f["message"]
                  and "disabled" in f["message"] for f in wf_findings), wf_findings)
        check("the deleted-skill step reference is a stale, orphaned finding",
              any(f["category"] == "stale" and "ghost-skill" in f["message"]
                  and "no longer exists" in f["message"] for f in wf_findings), wf_findings)
        check("the real surface reference produced no false finding",
              not any("Dashboard" in f["message"] for f in wf_findings), wf_findings)

        # ── the three-consecutive-failure flag ────────────────────────────
        print("\nthe failure flag: read when present, silent when absent")
        failing = by_slug.get("wf-failing", [])
        check("a flagged workflow produces a 'failing' finding",
              any(f["category"] == "failing" for f in failing), failing)
        healthy = by_slug.get("wf-healthy", [])
        check("an unflagged workflow produces no 'failing' finding",
              not any(f["category"] == "failing" for f in healthy), healthy)

        # ── overlapping use-when, across kinds ────────────────────────────
        print("\noverlapping use-when between a workflow and an agent")
        overlap_findings = by_slug.get("wf-overlap", []) + by_slug.get(overlap_agent["slug"], [])
        check("both sides of the collision are flagged overlapping",
              sum(1 for f in overlap_findings if f["category"] == "overlapping") >= 2,
              overlap_findings)

        # ── --area still narrows the pass with workflows in the mix ──────
        print("\n--area narrows the pass")
        no_workflow = audit.run(["agent", "integration", "trigger"])
        check("excluding workflow means no workflow-owned findings",
              not any(f["area"] == "workflow" for f in no_workflow["findings"]),
              no_workflow["findings"])

        # ── THE POINT: not one byte of the vault moved ───────────────────
        print("\nTHE POINT: the audit wrote nothing to the vault")
        after = _vault_snapshot(vault)
        check("same set of files", set(before) == set(after),
              (set(before) ^ set(after)))
        check("same bytes in every file", before == after,
              [k for k in before if before.get(k) != after.get(k)])

        ext_index.reset()
        print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
        return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
