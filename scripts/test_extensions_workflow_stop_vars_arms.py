#!/usr/bin/env python3
"""extensions/64 — step kind 10 (`stop`), the `set`/`append` envelope
properties, and `arms` (`vori/extensions/workflow_stop.py`, Extensions
design §3.5.2, implementation task 64 `workflowstop`).

Guards, the task's own list:
  - `set`/`append` correctly update the persisted vars file
  - an armed trigger is disarmed when its owning run finishes, fails, or
    is cancelled
  - the same holds across a simulated crash-and-restart

Plus the kind-specific validation `stop` gets before a runner ever sees
it, and the envelope-property validation `set`/`append`/`arms` get on any
step regardless of kind.

Run:  python scripts/test_extensions_workflow_stop_vars_arms.py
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

        from vori.extensions import trigger_state
        from vori.extensions import workflow_stop as wfs

        # ── stop: validation ─────────────────────────────────────────────

        print("stop: a valid step has no problems")
        good = {"id": "s", "kind": "stop", "status": "done", "message": "all clear"}
        check("valid stop step", wfs.validate_stop_step(good) == [], wfs.validate_stop_step(good))

        print("stop: a bad status is refused")
        bad_status = {"id": "s", "kind": "stop", "status": "sideways"}
        problems = wfs.validate_stop_step(bad_status)
        check("bad status refused", any("status" in p for p in problems), problems)

        print("stop: a non-text message is refused")
        bad_message = {"id": "s", "kind": "stop", "status": "done", "message": 5}
        problems = wfs.validate_stop_step(bad_message)
        check("bad message refused", any("message" in p for p in problems), problems)

        print("stop: status defaults to 'done' when omitted")
        no_status = {"id": "s", "kind": "stop"}
        check("no status is not a problem", wfs.validate_stop_step(no_status) == [],
              wfs.validate_stop_step(no_status))

        print("stop: resolve_stop resolves the message and carries the status")
        result = wfs.resolve_stop(good)
        check("status carried", result.status == "done", result.status)
        check("message carried", result.message == "all clear", result.message)

        print("stop: resolve_stop runs message through the given resolver")
        resolved = wfs.resolve_stop(
            {"kind": "stop", "status": "failed", "message": "{{steps.x.text}}"},
            resolve=lambda v: v.replace("{{steps.x.text}}", "it broke"))
        check("resolver applied", resolved.message == "it broke", resolved.message)
        check("status still failed", resolved.status == "failed")

        print("stop: an empty message resolves to '', never None")
        empty = wfs.resolve_stop({"kind": "stop", "status": "done"})
        check("empty message is ''", empty.message == "", repr(empty.message))

        # ── set/append: shape validation ─────────────────────────────────

        print("set/append: a step with no set/append has no problems")
        check("bare step is fine", wfs.validate_set_append({"id": "s", "kind": "agent"}) == [])

        print("set/append: a non-map set/append is refused")
        problems = wfs.validate_set_append({"id": "s", "kind": "agent", "set": ["nope"]})
        check("list set refused", any("set" in p for p in problems), problems)
        problems = wfs.validate_set_append({"id": "s", "kind": "agent", "append": "nope"})
        check("string append refused", any("append" in p for p in problems), problems)

        print("set/append: a valid map on a non-stop step is accepted")
        step_ok = {"id": "s", "kind": "agent",
                   "set": {"last_run": "{{run.started_at}}"},
                   "append": {"seen_ids": "{{steps.triage.json.id}}"}}
        check("valid set/append on an agent step", wfs.validate_set_append(step_ok) == [],
              wfs.validate_set_append(step_ok))

        # ── set/append: persisted vars file ──────────────────────────────

        print("vars: unwritten workflow reads back empty")
        check("empty vars for a fresh slug", wfs.read_vars("oncall-sweep") == {})

        print("vars: a `set` step writes a fresh value")
        step_set = {"id": "s", "kind": "agent", "set": {"last_run": "2026-09-07T00:00:00Z"}}
        result = wfs.apply_step_vars("oncall-sweep", step_set)
        check("set value present", result.get("last_run") == "2026-09-07T00:00:00Z", result)
        check("persisted to disk", wfs.read_vars("oncall-sweep") == result, wfs.read_vars("oncall-sweep"))

        print("vars: a second `set` overwrites, an unrelated var is untouched")
        step_set2 = {"id": "s2", "kind": "agent", "set": {"last_run": "2026-09-07T01:00:00Z"}}
        result = wfs.apply_step_vars("oncall-sweep", step_set2)
        check("overwritten", result["last_run"] == "2026-09-07T01:00:00Z", result)

        print("vars: `append` on an absent var starts a list")
        step_append = {"id": "a1", "kind": "agent", "append": {"seen_ids": "ticket-1"}}
        result = wfs.apply_step_vars("oncall-sweep", step_append)
        check("started a list", result.get("seen_ids") == ["ticket-1"], result)

        print("vars: `append` accumulates across separate calls (across sweeps)")
        step_append2 = {"id": "a2", "kind": "agent", "append": {"seen_ids": "ticket-2"}}
        result = wfs.apply_step_vars("oncall-sweep", step_append2)
        check("accumulated", result.get("seen_ids") == ["ticket-1", "ticket-2"], result)
        check("persisted the accumulation",
              wfs.read_vars("oncall-sweep").get("seen_ids") == ["ticket-1", "ticket-2"],
              wfs.read_vars("oncall-sweep"))

        print("vars: `append` on a non-list scalar var wraps it into a list first")
        wfs.write_vars("oncall-sweep", {"count": 1})
        step_append3 = {"id": "a3", "kind": "agent", "append": {"count": 2}}
        result = wfs.apply_step_vars("oncall-sweep", step_append3)
        check("wrapped then appended", result.get("count") == [1, 2], result)

        print("vars: set is applied before append when a step (unusually) has both for the same name")
        wfs.write_vars("oncall-sweep", {})
        step_both = {"id": "b1", "kind": "agent",
                     "set": {"x": "base"}, "append": {"x": "next"}}
        result = wfs.apply_step_vars("oncall-sweep", step_both)
        check("set-then-append", result.get("x") == ["base", "next"], result)

        print("vars: values are resolved through the caller's resolver")
        wfs.write_vars("oncall-sweep-2", {})
        step_ref = {"id": "r1", "kind": "agent", "set": {"topic": "{{input.topic}}"}}
        result = wfs.apply_step_vars(
            "oncall-sweep-2", step_ref, resolve=lambda v: v.replace("{{input.topic}}", "billing"))
        check("resolved before write", result.get("topic") == "billing", result)

        print("vars: two workflows' persisted files never collide")
        check("first workflow's vars are its own",
              set(wfs.read_vars("oncall-sweep")) & {"topic"} == set())
        check("second workflow's vars are its own",
              wfs.read_vars("oncall-sweep-2") == {"topic": "billing"})

        # ── arms: validation ──────────────────────────────────────────────

        print("arms: a step with no arms has no problems")
        check("bare step is fine", wfs.validate_arms({"id": "s", "kind": "agent"}) == [])

        print("arms: a non-list arms is refused")
        problems = wfs.validate_arms({"id": "s", "kind": "agent", "arms": "not-a-list"})
        check("non-list refused", any("arms" in p for p in problems), problems)

        print("arms: a list with a blank entry is refused")
        problems = wfs.validate_arms({"id": "s", "kind": "agent", "arms": ["real-slug", "", 5]})
        check("two problems for two bad entries", len(problems) == 2, problems)

        print("arms: a list of real slugs is accepted")
        check("valid arms", wfs.validate_arms({"id": "s", "kind": "agent",
                                               "arms": ["inbound-email"]}) == [])

        # ── arms: arm / disarm on a clean finish ───────────────────────────

        print("arms: a fresh trigger is not armed")
        check("not armed yet", wfs.is_armed("inbound-email") is False)
        check("armed_by is None", wfs.armed_by("inbound-email") is None)

        print("arms: arming records the owning run")
        wfs.arm_triggers("run-1", ["inbound-email", "poll-inbox"])
        check("inbound-email armed", wfs.is_armed("inbound-email") is True)
        check("poll-inbox armed", wfs.is_armed("poll-inbox") is True)
        check("armed_by is run-1", wfs.armed_by("inbound-email") == "run-1")
        check("trigger_state carries the same field",
              trigger_state.get("inbound-email").get("armed_by") == "run-1")

        print("arms: a run finishing disarms everything it armed")
        disarmed = wfs.disarm_run("run-1")
        check("both slugs disarmed", set(disarmed) == {"inbound-email", "poll-inbox"}, disarmed)
        check("inbound-email now silent", wfs.is_armed("inbound-email") is False)
        check("poll-inbox now silent", wfs.is_armed("poll-inbox") is False)

        print("arms: disarming an unrelated run touches nothing")
        wfs.arm_triggers("run-2", ["inbound-email"])
        disarmed = wfs.disarm_run("run-999")
        check("nothing disarmed for the wrong run", disarmed == [], disarmed)
        check("inbound-email still armed by run-2", wfs.armed_by("inbound-email") == "run-2")
        wfs.disarm_run("run-2")  # clean up before the next section

        # ── arms: disarm on failure and on cancel (still just terminal states) ─

        print("arms: disarm_run is the same call regardless of why the run ended")
        wfs.arm_triggers("run-fail", ["a-trigger"])
        wfs.disarm_run("run-fail")  # stands in for "the runner called this because the run failed"
        check("disarmed after a simulated failure", wfs.is_armed("a-trigger") is False)

        wfs.arm_triggers("run-cancel", ["b-trigger"])
        wfs.disarm_run("run-cancel")  # stands in for "...because the run was cancelled"
        check("disarmed after a simulated cancel", wfs.is_armed("b-trigger") is False)

        # ── arms: WF-24's hard case — crash, then restart ──────────────────

        print("arms: a crashed run's armed triggers survive on disk with no cleanup")
        wfs.arm_triggers("run-crashed", ["oncall-escalate", "oncall-poll"])
        wfs.arm_triggers("run-still-alive", ["other-trigger"])
        check("both armed before the simulated crash",
              wfs.is_armed("oncall-escalate") and wfs.is_armed("oncall-poll"))

        print("arms: reconcile_crashed_runs disarms only the runs a fresh process can't see")
        disarmed = wfs.reconcile_crashed_runs(live_run_ids={"run-still-alive"})
        check("both crashed-run triggers disarmed",
              set(disarmed) == {"oncall-escalate", "oncall-poll"}, disarmed)
        check("oncall-escalate silent", wfs.is_armed("oncall-escalate") is False)
        check("oncall-poll silent", wfs.is_armed("oncall-poll") is False)
        check("the still-alive run's trigger is untouched",
              wfs.is_armed("other-trigger") is True)

        print("arms: reconciling again is a no-op — nothing left to leak")
        disarmed_again = wfs.reconcile_crashed_runs(live_run_ids=set())
        check("still-alive run now also reaped once it's gone too",
              disarmed_again == ["other-trigger"], disarmed_again)
        check("nothing armed anywhere now", wfs.is_armed("other-trigger") is False)

        print("arms: an empty live set at startup (no run-state scan yet) disarms everything")
        wfs.arm_triggers("run-x", ["t1", "t2"])
        disarmed = wfs.reconcile_crashed_runs(live_run_ids=set())
        check("everything disarmed with no live runs known",
              set(disarmed) == {"t1", "t2"}, disarmed)

        print(f"\n{'PASS' if FAILED == 0 else f'{FAILED} FAILED'}")
        return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
