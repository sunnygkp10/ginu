#!/usr/bin/env python3
"""extensions/40 — the Triggers frontend's backend seams (`triggerui`):
`vori/triggers.py`'s `ext_activity.triggers` contribution (the row shape
`TriggersList.tsx`/`format.ts` read for when-next and the error chip) and
the audit pass it wires a button onto.

Guards:
  - a fresh trigger with no runtime state yet reads `status: watching`,
    `consecutive_errors: 0`, `next_due_at: 0` — never a fabricated countdown
  - a trigger with `enabled: False` reads `status: paused` regardless of
    any error streak recorded against it
  - a trigger with `consecutive_errors > 0` (written through
    `trigger_state.update`, the same door the engine itself writes through)
    reads `status: error` and carries the current interval
  - `view()` returns the row list under `ext_activity.triggers`, not
    `extensions.triggers` — the definitions area's own field
  - `register()` puts it on the façade without conflicting with the
    definitions area's own `register()` (different slice, same field name)
  - `audit.run()` — already task 39's own module — is reachable and returns
    a pushable `component` even with nothing to report, since that's what
    the audit button now pushes to the scratchpad

Run:  python scripts/test_extensions_triggerui.py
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


SCHEDULE_FIELDS = {
    "name": "Nightly digest",
    "use_when": "runs once a night to summarise what happened",
    "trigger_source": {"kind": "schedule", "interval_s": 300, "catch_up": True},
    "action": {"kind": "task", "agent": "janitor", "brief": "write the nightly digest"},
}


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori import extensions
        from vori import triggers as trigger_engine
        from vori.extensions import trigger_state
        from vori.extensions import triggers as trigger_defs
        from vori.extensions.trigger_verbs import TriggerVerbs
        from vori.state import runtime
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        extensions.reset_for_tests()
        runtime.reset()

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)

        # through task 39's verb door, the same one a real session's
        # `ext trigger create` reaches — not `trigger_defs.create_trigger`
        # directly, so this exercises the actual layer the UI's manual
        # test is meant to create fixtures through
        verbs = TriggerVerbs(writer=w)
        row = verbs.create(dict(SCHEDULE_FIELDS), actor="test")
        slug = row["slug"]

        print("a trigger with no runtime state yet")
        rows = trigger_engine.activity_rows()
        found = next((r for r in rows if r["slug"] == slug), None)
        check("appears in activity_rows", found is not None, rows)
        check("status is watching", found["status"] == "watching", found)
        check("consecutive_errors is 0", found["consecutive_errors"] == 0, found)
        check("next_due_at is 0, not fabricated", found["next_due_at"] == 0, found)

        print("\na paused trigger — status wins over any error streak")
        verbs.disable(slug, actor="test")
        trigger_state.update(slug, consecutive_errors=2, current_interval_s=600)
        found = next(r for r in trigger_engine.activity_rows() if r["slug"] == slug)
        check("status is paused, not error", found["status"] == "paused", found)

        print("\nan enabled trigger with a live error streak")
        verbs.enable(slug, actor="test")
        found = next(r for r in trigger_engine.activity_rows() if r["slug"] == slug)
        check("status is error", found["status"] == "error", found)
        check("consecutive_errors carried through", found["consecutive_errors"] == 2, found)
        check("current_interval_s carried through", found["current_interval_s"] == 600, found)

        print("\nview()/register() land on the right slice")
        view = trigger_engine.view()
        check("view() is keyed under ext_activity", list(view) == ["ext_activity"], view)
        check("view()'s row list is triggers", "triggers" in view["ext_activity"], view)

        trigger_defs.register()
        trigger_engine.register()
        composed = extensions.refresh("extensions", "ext_activity")
        check("both areas composed without a conflict", composed is not None)
        defs_slug = {r["slug"] for r in extensions.snapshot("extensions")["triggers"]}
        activity_slug = {r["slug"] for r in extensions.snapshot("ext_activity")["triggers"]}
        check("definitions slice carries the trigger", slug in defs_slug, defs_slug)
        check("activity slice carries the same trigger", slug in activity_slug, activity_slug)

        print("\nthe audit pass the button now pushes")
        from vori.extensions import audit as ext_audit
        result = ext_audit.run()
        check("returns a pushable component", result["component"]["type"] == "markdown", result["component"])
        check("returns a label", isinstance(result["label"], str) and result["label"], result["label"])

    if FAILED:
        print(f"\n{FAILED} check(s) failed")
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
