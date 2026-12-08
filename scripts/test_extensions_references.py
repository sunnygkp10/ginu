#!/usr/bin/env python3
"""extensions/14 (`agentswrite`) — the cross-area "what references this"
seam, `vori/extensions/references.py`.
Two real defects lived in one registration (`triggers.py`'s), found by
the finding B1:

  - it filed its scanner under its OWN kind (`"trigger"`) instead of the
    kinds it can point AT (`agent`/`integration`/`workflow`), so
    `what_references("agent", slug)` never ran it and the Agents delete
    screen said "nothing references this agent" about an agent a trigger
    was actively firing
  - `scan_references` takes `(target_kind, target_slug)`, but the
    registry called `scanner_fn(slug)` — one argument — so any correctly
    keyed caller of `what_references("trigger", ...)` would have raised
    `TypeError`

Both are fixed at the source (`triggers.py`, `references.py`). This file
pins: the registry mechanics in isolation (a synthetic kind, so this
doesn't collide with whatever the real app registers under `"agent"` in
the same process), the real trigger-fires-agent case the delete flow
depends on, that `what_references("trigger", ...)` no longer raises, and
that every scanner actually registered in this process is callable at
the registry's own signature — so a future mis-registration fails this
test rather than shipping.

Run:  python scripts/test_extensions_references.py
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
    from vori.extensions import references

    # a fresh dict per kind under test, so this doesn't collide with
    # whatever the real app registers under "agent" in the same process
    kind = "agent-test-kind"

    print("no scanner registered: the honest empty answer, not a guess")
    check("what_references is []", references.what_references(kind, "anything") == [])

    print("one scanner registered — the registry's own call signature is (kind, slug)")
    references.register_referrer(
        kind, lambda k, slug: [f"trigger:uses-{slug}"] if k == kind and slug == "reviewer" else [])
    check("a match comes back", references.what_references(kind, "reviewer") == ["trigger:uses-reviewer"])
    check("a non-match stays empty", references.what_references(kind, "planner") == [])

    print("a second scanner registered against the same kind — both run")
    references.register_referrer(kind, lambda k, slug: [f"workflow:step-{slug}"])
    result = references.what_references(kind, "reviewer")
    check("both scanners' results are present",
          "trigger:uses-reviewer" in result and "workflow:step-reviewer" in result, str(result))

    # ── B1: the real trigger-fires-agent case the delete flow depends on ──
    print("\na trigger whose action fires an agent — what the Agents delete screen relies on")

    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori.extensions import triggers, workflow_step_agent
        # These fixtures file task-action triggers to test something else and
        # have no project vault; placement is covered by
        # test_trigger_placement_blocked.py.
        from vori.extensions import trigger_action as _ta
        _ta.placement_problem = lambda action: ("", "")
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)

        triggers.register()
        workflow_step_agent.register()

        row = triggers.create_trigger(
            {"name": "Nightly review", "trigger_source": {"kind": "schedule", "interval_s": 3600},
             "action": {"kind": "task", "agent": "reviewer", "brief": "review the day"}},
            writer=w, actor="test")

        check("what_references('agent', ...) finds the trigger that fires it",
              references.what_references("agent", "reviewer") == [f"trigger:{row['slug']}"],
              references.what_references("agent", "reviewer"))
        check("an agent no trigger fires comes back empty",
              references.what_references("agent", "some-other-agent") == [])

        # ── B1's second defect: arity ──────────────────────────────────────
        print("\nwhat_references('trigger', ...) no longer raises TypeError")
        try:
            trigger_refs = references.what_references("trigger", "nightly-review")
            check("no exception, a real list comes back", isinstance(trigger_refs, list), trigger_refs)
        except TypeError as e:
            check("no exception, a real list comes back", False, str(e))

        # ── every scanner actually registered answers the registry's own
        # call signature, so a future mis-registration fails HERE ─────────
        print("\nevery registered scanner is callable at the registry's (kind, slug) signature")
        # pylint: disable=protected-access
        registry = references._REFERRERS
        total = sum(len(fns) for fns in registry.values())
        check("at least the scanners this test just registered are present", total > 0, total)
        all_ok = True
        for registered_kind, scanners in registry.items():
            for scanner_fn in scanners:
                try:
                    out = scanner_fn(registered_kind, "no-such-slug-xyz")
                    if not isinstance(out, list):
                        all_ok = False
                        print(f"    FAIL  {registered_kind!r} scanner {scanner_fn!r} "
                              f"returned {out!r}, not a list")
                except TypeError as e:
                    all_ok = False
                    print(f"    FAIL  {registered_kind!r} scanner {scanner_fn!r} raised {e}")
        check("no scanner raised or returned a non-list", all_ok)

    print()
    if FAILED:
        print(f"{FAILED} check(s) failed")
        return 1
    print("all good")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
