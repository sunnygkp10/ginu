#!/usr/bin/env python3
"""extensions/37 — condition execution and the cost warning
(`vori/extensions/trigger_condition.py`, Extensions design §3.4.1,
implementation task 37 `triggercondition`).

Guards, the spec's own list first:
  - a `script` condition passes/fails on the command's exit code, never
    warns regardless of interval
  - an `integration` condition reads task 26's already-computed verdict
    (never re-probes), never warns regardless of interval
  - an `agent` condition below `CFG.TRIGGER_AGENT_WARN_S` triggers the cost
    warning exactly once, until "dismiss once" (shows again) or "never
    again" (muted for good) is recorded in `~/.vori/triggers.json`
  - an `agent` condition refuses to spawn an agent whose mandate isn't
    `read_only`
  - `script_offer()` composes fields for `agent_verbs.create` and never
    writes anything itself

Run:  python scripts/test_extensions_trigger_condition.py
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

        from vori.config import CFG
        from vori.extensions import agents
        from vori.extensions import integration_probe
        from vori.extensions import integrations
        from vori.extensions import trigger_condition as tc
        from vori.extensions import trigger_state
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)

        # ── script: passes/fails on exit code, never warns ───────────────
        print("a script condition")
        ok = tc.run_condition({"kind": "script", "run": "exit 0"})
        check("exit 0 passes", ok.outcome == tc.PASSED, ok)
        check("passed property agrees", ok.passed is True)

        bad = tc.run_condition({"kind": "script", "run": "exit 1"})
        check("exit 1 fails", bad.outcome == tc.FAILED, bad)
        check("failure detail mentions the exit code", "1" in bad.detail, bad.detail)

        timeout = tc.run_condition({"kind": "script", "run": "sleep 5", "timeout_s": 1})
        check("a hung script times out to FAILED", timeout.outcome == tc.FAILED, timeout)

        check("a script never warns regardless of interval",
              tc.should_warn_cost("script", 1) is False)

        # ── integration: reads the cached verdict, never re-probes ───────
        print("\nan integration condition")
        row = integrations.create_integration(
            {"name": "Some API", "integration_kind": integrations.COMMAND,
             "probe": {"run": "true"}},
            writer=w, actor="test")
        slug = row["slug"]

        pending = tc.run_condition({"kind": "integration", "integration": slug})
        check("pending (never probed) fails", pending.outcome == tc.FAILED, pending)

        integration_probe.probe(slug, reason=integration_probe.CREATE)
        ok_int = tc.run_condition({"kind": "integration", "integration": slug})
        check("an ok probe passes the condition", ok_int.outcome == tc.PASSED, ok_int)

        check("an integration never warns regardless of interval",
              tc.should_warn_cost("integration", 1) is False)

        # ── agent: mandate is enforced ────────────────────────────────────
        print("\nan agent condition enforces read_only")
        code_agent = agents.create_agent(
            {"name": "Coder", "use_when": "writes code", "mandate": "code"},
            writer=w, actor="test")
        wrong_mandate = tc.run_condition({"kind": "agent", "agent": code_agent["slug"]})
        check("a code-mandate agent is refused", wrong_mandate.outcome == tc.FAILED,
              wrong_mandate)
        check("the refusal names read_only", "read_only" in wrong_mandate.detail,
              wrong_mandate.detail)

        checker_agent = agents.create_agent(
            {"name": "On-call checker", "use_when": "checks on-call status",
             "tier": "light", "mandate": "read_only"},
            writer=w, actor="test")
        cslug = checker_agent["slug"]

        no_hook = tc.run_condition({"kind": "agent", "agent": cslug})
        check("with no spawn hook wired, a read_only agent still fails cleanly",
              no_hook.outcome == tc.FAILED, no_hook)

        spawned = tc.run_condition(
            {"kind": "agent", "agent": cslug},
            spawn_agent=lambda row, prompt: (True, "the-spawned-label"))
        check("a read_only agent spawns", spawned.outcome == tc.SPAWNED, spawned)
        check("the label comes back", spawned.label == "the-spawned-label", spawned)

        refusal = tc.run_condition(
            {"kind": "agent", "agent": "no-such-agent"})
        check("an unknown agent fails rather than raising", refusal.outcome == tc.FAILED,
              refusal)

        # ── the mechanical cost warning ───────────────────────────────────
        print("\nthe cost warning: mechanical, exactly once, dismiss/mute")
        fast = CFG.TRIGGER_AGENT_WARN_S - 1
        slow = CFG.TRIGGER_AGENT_WARN_S + 1
        check("warn_cost is true below the threshold, agent kind",
              tc.should_warn_cost("agent", fast) is True)
        check("warn_cost is false above the threshold",
              tc.should_warn_cost("agent", slow) is False)
        check("warn_cost is false for script even below the threshold",
              tc.should_warn_cost("script", fast) is False)
        check("warn_cost is false for integration even below the threshold",
              tc.should_warn_cost("integration", fast) is False)

        condition = {"kind": "agent", "agent": cslug}
        first = tc.cost_warning("on-call-check", condition, fast, trigger_name="On-call check")
        check("first check below threshold warns", first is not None, first)
        check("the warning carries exactly two options",
              first is not None and first["options"] == ["dismiss_once", "never_again"],
              first)
        check("the warning carries the fixed-copy script offer",
              first is not None
              and first["offer"]["text"]
              == "I can write a script that does this check for free",
              first)

        second = tc.cost_warning("on-call-check", condition, fast, trigger_name="On-call check")
        check("a second check before dismissal does not re-warn", second is None, second)

        state = trigger_state.get("on-call-check")
        check("cost_warning_shown persisted", state.get("cost_warning_shown") is True, state)

        tc.dismiss_cost_warning("on-call-check", forever=False)
        state = trigger_state.get("on-call-check")
        check("dismiss once clears the shown flag", state.get("cost_warning_shown") is False,
              state)

        third = tc.cost_warning("on-call-check", condition, fast, trigger_name="On-call check")
        check("after dismiss once, it warns again", third is not None, third)

        tc.dismiss_cost_warning("on-call-check", forever=True)
        state = trigger_state.get("on-call-check")
        check("never again mutes it", state.get("cost_warning_muted") is True, state)

        fourth = tc.cost_warning("on-call-check", condition, fast, trigger_name="On-call check")
        check("after never again, it never warns again", fourth is None, fourth)

        above = tc.cost_warning("above-threshold", condition, slow)
        check("above the threshold, no warning is even considered", above is None, above)
        check("...and nothing was written for it",
              trigger_state.get("above-threshold") == {}, trigger_state.get("above-threshold"))

        # a script/integration condition, whatever the interval, never warns
        never = tc.cost_warning("never-warns", {"kind": "script", "run": "exit 0"}, fast)
        check("a script condition never triggers a warning at all", never is None, never)

        # the warning fields are refused from the vault definition, same as
        # the runtime fields (triggers.py's existing enforcement, extended)
        print("\nthe warning fields cannot land in a trigger's vault file")
        from vori.extensions import triggers
        from vori.state.registry import HandlerError

        try:
            triggers.create_trigger(
                {"name": "Bad", "trigger_source": {"kind": "startup"},
                 "action": {"kind": "call", "verb": "ext skill check"},
                 "cost_warning_muted": True},
                writer=w, actor="test")
            msg = ""
        except HandlerError as e:
            msg = e.message
        check("cost_warning_muted is refused on create",
              "cost_warning_muted" in msg, msg)

        print(f"\n{'ALL PASSED' if FAILED == 0 else f'{FAILED} FAILED'}")
        return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
