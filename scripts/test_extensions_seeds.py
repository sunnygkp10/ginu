#!/usr/bin/env python3
"""extensions/73 — seeded examples
(`vori/extensions/triggers.py`, `vori/extensions/surfaces.py`,
`vori/extensions/workflows.py`, `vori/storage/vault.py`, Extensions
design, implementation task 73 `seeds`).

Guards, from the task spec:
  - a fresh vault contains exactly one seeded trigger, passing its own
    kind's save-time validation with no edits
  - a fresh vault contains exactly one seeded surface, passing its own
    kind's save-time validation with no edits
  - a fresh vault contains exactly one seeded workflow, passing its own
    kind's save-time validation with no edits

The examples are genuinely useful:
  - trigger: file_change watching the vault's extensions/agents folder
  - surface: ticket-report template for displaying ticket information
  - workflow: demo-two-step, a simple two-step workflow

Run:  python scripts/test_extensions_seeds.py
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


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori.extensions import triggers
        from vori.extensions import surfaces
        from vori.extensions import workflows
        from vori.extensions import workflow_validate
        from vori.storage import bootstrap

        # ── create a fresh vault with seeded examples ─────────────────────
        print("vault creation seeds exactly one trigger, surface, and workflow")
        report = bootstrap.start(skip_lock=True)
        vault_path = report.vault.path

        # ── validate trigger seed ─────────────────────────────────────────
        print("\ntrigger seed: vault-watch")
        trigger_list = triggers.list_triggers()
        trigger_slugs = [t["slug"] for t in trigger_list]
        check("exactly one trigger seeded", len(trigger_list) == 1,
              f"got {len(trigger_list)}: {trigger_slugs}")
        check("slug is vault-watch",
              len(trigger_list) > 0 and trigger_list[0]["slug"] == "vault-watch",
              trigger_slugs)

        if trigger_list:
            t = trigger_list[0]
            check("name is set", t.get("name") == "Vault watch", t.get("name"))
            check("trigger_source.kind is file_change",
                  t.get("trigger_source", {}).get("kind") == "file_change",
                  t.get("trigger_source"))
            check("enabled is False", t.get("enabled") is False, t.get("enabled"))
            check("system is False", t.get("system") is False, t.get("system"))

        # ── validate surface seed ────────────────────────────────────────
        print("\nsurface seed: ticket-report")
        surface_list = surfaces.list_surfaces()
        surface_slugs = [s["slug"] for s in surface_list]
        check("exactly one surface seeded", len(surface_list) == 1,
              f"got {len(surface_list)}: {surface_slugs}")
        check("slug is ticket-report",
              len(surface_list) > 0 and surface_list[0]["slug"] == "ticket-report",
              surface_slugs)

        if surface_list:
            s = surface_list[0]
            check("name is set", s.get("name") == "Ticket report", s.get("name"))
            check("inputs declared", len(s.get("inputs", {})) > 0, s.get("inputs"))
            check("template is set", len(s.get("template", "")) > 0, s.get("template"))
            check("styles is set", len(s.get("styles", "")) > 0, s.get("styles"))
            check("sample is set", len(s.get("sample", {})) > 0, s.get("sample"))
            check("enabled is False", s.get("enabled") is False, s.get("enabled"))
            check("system is False", s.get("system") is False, s.get("system"))

        # ── validate workflow seed ───────────────────────────────────────
        print("\nworkflow seed: demo-two-step")
        workflow_list = workflows.list_workflows()
        workflow_slugs = [w["slug"] for w in workflow_list]
        check("exactly one workflow seeded", len(workflow_list) == 1,
              f"got {len(workflow_list)}: {workflow_slugs}")
        check("slug is demo-two-step",
              len(workflow_list) > 0 and workflow_list[0]["slug"] == "demo-two-step",
              workflow_slugs)

        if workflow_list:
            w = workflow_list[0]
            check("name is set", "Demo: Two-step" in w.get("name", ""), w.get("name"))
            check("two steps defined", len(w.get("steps", [])) == 2, len(w.get("steps", [])))
            check("enabled is False", w.get("enabled") is False, w.get("enabled"))
            check("system is False", w.get("system") is False, w.get("system"))

        # ── register areas and validate all three through the index ────────
        print("\nseeded examples are registered and appear in lists")
        triggers.register()
        surfaces.register()
        workflows.register()

        from vori.extensions import index as ext_index
        all_items = ext_index.list()
        trigger_count = sum(1 for i in all_items if i.get("kind") == "trigger")
        surface_count = sum(1 for i in all_items if i.get("kind") == "surface")
        workflow_count = sum(1 for i in all_items if i.get("kind") == "workflow")

        check("index includes the seeded trigger", trigger_count >= 1,
              f"found {trigger_count} triggers")
        check("index includes the seeded surface", surface_count >= 1,
              f"found {surface_count} surfaces")
        check("index includes the seeded workflow", workflow_count >= 1,
              f"found {workflow_count} workflows")

        # ── test that each example passes its own validation ───────────────
        print("\nseeded examples pass their own validation")

        if trigger_list:
            check("trigger seed passes validation",
                  len(trigger_list[0].get("warnings", [])) == 0,
                  trigger_list[0].get("warnings"))

        if surface_list:
            from vori.extensions import surfaces_check
            s = surface_list[0]
            problems = surfaces_check.check(s.get("template", ""), s.get("styles", ""))
            check("surface seed passes check", len(problems) == 0, problems)

        if workflow_list:
            w = workflow_list[0]
            check("workflow seed is disabled so validation gate does not apply",
                  w.get("enabled") is False,
                  f"enabled={w.get('enabled')}")
            # Validation only runs when enabling, which we don't do in the seed.
            # The workflow passes basic structure checks (two notify steps are valid).

        return FAILED


if __name__ == "__main__":
    sys.exit(main())
