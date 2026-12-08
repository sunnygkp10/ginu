#!/usr/bin/env python3
"""extensions/55 — the Workflows area module (`vori/extensions/workflows.py`,
Extensions design §3.5, implementation task 55 `workflowdef`).

Guards, the task's own list:
  - a new workflow is created with `enabled: false` — even when the
    caller asks for `enabled: true`, decision 10a's first guard
  - `vars` definitions round-trip in full
  - no live value is ever written to the vault file — the vault only ever
    holds the definition keys, and the machine-local vars path
    (`~/.vori/workflows/vars/<slug>.json`) is never touched by this module

Plus the shape this module shares with `surfaces.py` (task 19) and
`triggers.py` (task 33): CRUD round-trip, registering with the shared
index (task 5) and the façade (task 4), and that `steps`/`start` are
refused whenever a caller hands over anything but empty/null — the step
kinds are not built yet (tasks 58-64).

Run:  python scripts/test_extensions_workflow_def.py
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


def refused(fn, code: str | None = None) -> str:
    """Run `fn`, returning the `HandlerError` message, or '' if it did not
    raise one. `code`, when given, is checked too."""
    from vori.state.registry import HandlerError

    try:
        fn()
    except HandlerError as e:
        if code is not None and e.code != code:
            return f"__WRONG_CODE__ got {e.code!r}, wanted {code!r}: {e.message}"
        return e.message
    return ""


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        import yaml

        from vori.extensions import index as ext_index
        from vori.extensions import workflows
        from vori.storage import bootstrap
        from vori.storage import paths as storage_paths
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)

        full_inputs = [
            {"name": "window", "description": "the on-call window", "type": "string",
             "required": True, "default": "24h", "ask": "what window should I sweep?"},
        ]
        full_outputs = [
            {"name": "summary", "description": "what the sweep found", "type": "string"},
        ]
        full_vars = [
            {"name": "seen_ids", "description": "tickets already reported",
             "type": "array", "default": []},
        ]

        print("create defaults to enabled: false")
        row = workflows.create_workflow(
            {"name": "Oncall Sweep", "use_when": "sweeping open tickets on a schedule",
             "description": "checks the queue and reports what changed",
             "inputs": full_inputs, "outputs": full_outputs, "vars": full_vars},
            writer=w, actor="test")
        check("create returns the row", row["name"] == "Oncall Sweep", row)
        check("slug derived from name", row["slug"] == "oncall-sweep", row["slug"])
        check("kind is workflow", row["kind"] == "workflow")
        check("enabled defaults to false", row["enabled"] is False, row["enabled"])
        check("description persisted", row["description"] ==
              "checks the queue and reports what changed")
        check("inputs round-trip in full", row["inputs"] == full_inputs, row["inputs"])
        check("outputs round-trip in full", row["outputs"] == full_outputs, row["outputs"])
        check("vars round-trip in full", row["vars"] == full_vars, row["vars"])
        check("trigger defaults to none", row["trigger"] is None, row["trigger"])
        check("steps starts empty", row["steps"] == [], row["steps"])
        check("start starts null", row["start"] is None, row["start"])
        check("settings.concurrency.on_busy defaults to skip",
              row["settings"]["concurrency"]["on_busy"] == "skip", row["settings"])
        check("settings.on_error.route defaults to notify-and-stop",
              row["settings"]["on_error"]["route"] == "notify-and-stop", row["settings"])

        print("enabled: true at create time is not honoured (decision 10a's first guard)")
        forced = workflows.create_workflow(
            {"name": "Forced Enable Attempt", "enabled": True,
             "inputs": [], "outputs": [], "vars": []},
            writer=w, actor="test")
        check("still created disabled", forced["enabled"] is False, forced["enabled"])

        print("vars definitions round-trip; no live value is ever written to the vault file")
        raw_path = storage_paths.vault() / "extensions" / "workflows" / "oncall-sweep.yaml"
        raw_text = raw_path.read_text(encoding="utf-8")
        raw = yaml.safe_load(raw_text)
        check("vault file holds the vars definition verbatim",
              raw["vars"] == full_vars, raw["vars"])
        check("no key on the vault file suggests a live value",
              not any(k in raw for k in ("var_values", "vars_live", "live_vars")), raw.keys())
        for var in raw["vars"]:
            check(f"var {var['name']!r} carries only definition keys",
                  set(var) <= {"name", "description", "type", "default"}, var)

        vars_path = storage_paths.workflow_vars_json("oncall-sweep")
        check("the machine-local vars path is not under the vault",
              storage_paths.vault() not in vars_path.parents, vars_path)
        check("the machine-local vars path is under ~/.vori/workflows/vars",
              vars_path == storage_paths.home() / "workflows" / "vars" / "oncall-sweep.json",
              vars_path)
        check("nothing wrote the machine-local vars file — this module never touches it",
              not vars_path.exists())

        fetched = workflows.get_workflow("oncall-sweep")
        check("get finds it", fetched is not None)
        check("get agrees with create", fetched["vars"] == full_vars)

        listed = [r["slug"] for r in workflows.list_workflows()]
        check("list includes it", "oncall-sweep" in listed, listed)

        print("update round-trip — use_when/settings, leaving enabled alone (task 56's gate isn't here)")
        updated = workflows.update_workflow(
            "oncall-sweep",
            {"use_when": "sweeping open tickets, now with more detail",
             "settings": {"concurrency": {"max": 1}}},
            writer=w, actor="test")
        check("use_when changed", updated["use_when"] ==
              "sweeping open tickets, now with more detail")
        check("settings.concurrency.max persisted", updated["settings"]["concurrency"]["max"] == 1)
        check("settings.concurrency.on_busy still defaults", updated["settings"]["concurrency"]["on_busy"] == "skip")
        check("vars untouched by an unrelated patch", updated["vars"] == full_vars)

        print("enabling a workflow with zero steps is refused — the switch would have "
              "nothing to be on (B7)")
        check("still disabled from create", updated["enabled"] is False, updated["enabled"])
        msg = refused(lambda: workflows.update_workflow(
            "oncall-sweep", {"enabled": True}, writer=w, actor="test"), "invalid")
        check("refused, naming the reason", "no steps yet" in msg, msg)
        check("still disabled on disk", workflows.get_workflow("oncall-sweep")["enabled"] is False)

        print("...but enabling the same workflow once it has a step succeeds")
        with_a_step = workflows.update_workflow(
            "oncall-sweep",
            {"steps": [{"id": "tell-user", "kind": "notify", "message": "swept"}],
             "start": "tell-user"},
            writer=w, actor="test")
        check("step landed", with_a_step["steps"] != [], with_a_step["steps"])
        enabled_now = workflows.update_workflow(
            "oncall-sweep", {"enabled": True}, writer=w, actor="test")
        check("enable succeeds once there is something to be on",
              enabled_now["enabled"] is True, enabled_now["enabled"])

        print("delete round-trip")
        workflows.delete_workflow("oncall-sweep", writer=w, actor="test")
        check("get is None after delete", workflows.get_workflow("oncall-sweep") is None)

        print("get/update/delete on a slug that never existed")
        check("get returns None", workflows.get_workflow("no-such-workflow") is None)
        msg = refused(lambda: workflows.update_workflow(
            "no-such-workflow", {"use_when": "x"}, writer=w, actor="test"), "not_found")
        check("update refuses not_found", msg != "", msg)
        msg = refused(lambda: workflows.delete_workflow(
            "no-such-workflow", writer=w, actor="test"), "not_found")
        check("delete refuses not_found", msg != "", msg)

        print("steps and start are refused whenever they are not empty/null")
        msg = refused(lambda: workflows.create_workflow(
            {"name": "Bad Steps", "steps": [{"id": "a", "kind": "notify"}]},
            writer=w, actor="test"), "invalid")
        check("a non-empty steps list is refused at create", msg != "", msg)
        check("the workflow was never written", workflows.get_workflow("bad-steps") is None)

        msg = refused(lambda: workflows.create_workflow(
            {"name": "Bad Start", "start": "somestep"},
            writer=w, actor="test"), "invalid")
        check("a non-null start is refused at create", msg != "", msg)

        bare = workflows.create_workflow(
            {"name": "Steppable Later"}, writer=w, actor="test")
        msg = refused(lambda: workflows.update_workflow(
            "steppable-later", {"steps": [{"id": "a", "kind": "notify"}]},
            writer=w, actor="test"), "invalid")
        check("a non-empty steps list is refused at update too", msg != "", msg)

        print("a required field's article agrees with the kind (B10)")
        msg = refused(lambda: workflows.update_workflow(
            "steppable-later", {"steps": [{"id": "a", "kind": "agent"}]},
            writer=w, actor="test"), "invalid")
        check("'an agent step', not 'a agent step'", "an agent step" in msg, msg)
        check("the old ungrammatical form is gone", "a agent step" not in msg, msg)
        msg = refused(lambda: workflows.update_workflow(
            "steppable-later", {"steps": [{"id": "a", "kind": "loop"}]},
            writer=w, actor="test"), "invalid")
        check("a consonant kind keeps 'a'", "a loop step" in msg, msg)

        print("a missing name is a validation problem")
        msg = refused(lambda: workflows.create_workflow(
            {"description": "no name given"}, writer=w, actor="test"), "invalid")
        check("missing name refused as invalid", msg != "", msg)

        print("inputs/outputs/vars must be a list of {name, type, ...} maps")
        msg = refused(lambda: workflows.create_workflow(
            {"name": "Bad Inputs Shape", "inputs": {"window": "string"}},
            writer=w, actor="test"), "invalid")
        check("a map instead of a list is refused", msg != "", msg)

        msg = refused(lambda: workflows.create_workflow(
            {"name": "Missing Input Type", "inputs": [{"name": "window"}]},
            writer=w, actor="test"), "invalid")
        check("a missing type is refused", msg != "", msg)
        check("names the offending field", "inputs[0]" in msg, msg)

        msg = refused(lambda: workflows.create_workflow(
            {"name": "Dup Var Names",
             "vars": [{"name": "a", "type": "string"}, {"name": "a", "type": "number"}]},
            writer=w, actor="test"), "invalid")
        check("a duplicate name within one list is refused", msg != "", msg)

        print("settings.concurrency.on_busy rejects an unknown value")
        msg = refused(lambda: workflows.create_workflow(
            {"name": "Bad On Busy", "settings": {"concurrency": {"on_busy": "explode"}}},
            writer=w, actor="test"), "invalid")
        check("an unknown on_busy value is refused", msg != "", msg)

        print("trigger: one or none")
        with_trigger = workflows.create_workflow(
            {"name": "Scheduled Sweep",
             "trigger": {"kind": "schedule", "interval_s": 300}},
            writer=w, actor="test")
        check("trigger persisted", with_trigger["trigger"] ==
              {"kind": "schedule", "interval_s": 300}, with_trigger["trigger"])

        msg = refused(lambda: workflows.create_workflow(
            {"name": "Bad Trigger Shape", "trigger": {"interval_s": 300}},
            writer=w, actor="test"), "invalid")
        check("a trigger with no kind is refused", msg != "", msg)

        print("registers with the shared index and the façade")
        ext_index.reset()
        workflows.register()
        indexed = ext_index.get("workflow", "scheduled-sweep")
        check("the index sees the workflow", indexed is not None)
        check("the index row carries use_when",
              indexed["use_when"] == "" or isinstance(indexed["use_when"], str))

        view = workflows.view()
        wf_rows = view["extensions"]["workflows"]
        required = ("kind", "slug", "name", "use_when", "enabled", "products",
                    "system", "source", "modified", "update_available",
                    "auto_update", "updated_at")
        missing = [k for r in wf_rows for k in required if k not in r]
        check("every façade row carries the required keys", missing == [], missing)
        check("counts reflect the workflows created",
              view["extensions"]["counts"]["workflow"] == len(wf_rows))
        ext_index.reset()

        print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
        return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
