#!/usr/bin/env python3
"""extensions/59 — step kinds `branch` and `loop`
(`vori/extensions/workflow_steps_control.py`, Extensions design §3.5.2,
implementation task 59 `workflowcontrol`).

Guards, the task's own list:
  - `branch` picks the first matching case and falls through to `else`
  - a `loop` iterates its contained body per item and respects
    `max`/`parallel_max`
  - each `on_item_error` policy (`stop`/`skip`/`collect`) is honoured

Plus the kind-specific validation both step kinds get before a runner ever
sees them.

Run:  python scripts/test_extensions_workflow_step_control.py
"""
from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    from vori.extensions import workflow_steps_control as wfc

    # ── branch: validation ──────────────────────────────────────────────

    print("branch: a valid step has no problems")
    valid_branch = {
        "id": "route", "kind": "branch",
        "cases": [
            {"when": {"left": "{{steps.triage.text}}", "op": "is", "right": "urgent"},
             "next": "escalate"},
        ],
        "else": "file",
    }
    check("valid branch step has no problems",
          wfc.validate_branch_step(valid_branch) == [], wfc.validate_branch_step(valid_branch))

    print("branch: wrong kind is refused")
    problems = wfc.validate_branch_step({**valid_branch, "kind": "loop"})
    check("wrong kind refused", any("kind" in p for p in problems), problems)

    print("branch: cases must be a list")
    problems = wfc.validate_branch_step({**valid_branch, "cases": "nope"})
    check("non-list cases refused", any("cases" in p for p in problems), problems)

    print("branch: case.next is required")
    bad = {**valid_branch, "cases": [{"when": valid_branch["cases"][0]["when"]}]}
    problems = wfc.validate_branch_step(bad)
    check("missing case.next refused", any("next" in p for p in problems), problems)

    print("branch: when.op must be a real comparator")
    bad = {**valid_branch,
           "cases": [{"when": {"left": "x", "op": "resembles", "right": "y"}, "next": "a"}]}
    problems = wfc.validate_branch_step(bad)
    check("unknown comparator refused", any("op" in p for p in problems), problems)

    print("branch: when.right is required for a binary op")
    bad = {**valid_branch,
           "cases": [{"when": {"left": "x", "op": "is"}, "next": "a"}]}
    problems = wfc.validate_branch_step(bad)
    check("missing right refused for binary op", any("right" in p for p in problems), problems)

    print("branch: a unary op (is empty) needs no right")
    unary = {**valid_branch,
             "cases": [{"when": {"left": "x", "op": "is empty"}, "next": "a"}]}
    check("unary op with no right is fine", wfc.validate_branch_step(unary) == [],
          wfc.validate_branch_step(unary))

    print("branch: else is required")
    bad = dict(valid_branch)
    del bad["else"]
    problems = wfc.validate_branch_step(bad)
    check("missing else refused", any(p.startswith("else") for p in problems), problems)

    # ── branch: resolution ──────────────────────────────────────────────

    print("branch: first matching case wins")
    multi = {
        "id": "route", "kind": "branch",
        "cases": [
            {"when": {"left": 5, "op": ">", "right": 10}, "next": "big"},
            {"when": {"left": 5, "op": ">", "right": 1}, "next": "medium"},
            {"when": {"left": 5, "op": ">", "right": 0}, "next": "also_medium"},
        ],
        "else": "small",
    }
    check("first true case wins, not a later also-true one",
          wfc.resolve_branch(multi) == "medium", wfc.resolve_branch(multi))

    print("branch: falls through to else when nothing matches")
    none_match = {
        "id": "route", "kind": "branch",
        "cases": [{"when": {"left": 1, "op": ">", "right": 10}, "next": "big"}],
        "else": "small",
    }
    check("falls through to else", wfc.resolve_branch(none_match) == "small",
          wfc.resolve_branch(none_match))

    print("branch: an empty cases list always falls through")
    empty_cases = {"id": "route", "kind": "branch", "cases": [], "else": "small"}
    check("empty cases falls through to else",
          wfc.resolve_branch(empty_cases) == "small")

    print("branch: resolve callable is used for left/right")
    ref_step = {
        "id": "route", "kind": "branch",
        "cases": [{"when": {"left": "{{steps.x.text}}", "op": "is", "right": "yes"},
                   "next": "a"}],
        "else": "b",
    }
    resolved = wfc.resolve_branch(ref_step, resolve=lambda v:
                                   "yes" if v == "{{steps.x.text}}" else v)
    check("custom resolver used to evaluate the reference", resolved == "a", resolved)

    # ── loop: validation ─────────────────────────────────────────────────

    print("loop: a valid step has no problems")
    valid_loop = {
        "id": "sweep", "kind": "loop",
        "over": "{{steps.fetch.json.tickets}}",
        "body": [{"id": "handle", "kind": "agent"}],
        "mode": "sequential", "max": 10, "parallel_max": 1,
        "on_item_error": "stop",
    }
    check("valid loop step has no problems",
          wfc.validate_loop_step(valid_loop) == [], wfc.validate_loop_step(valid_loop))

    print("loop: minimal step (only over/body) is valid via defaults")
    minimal_loop = {"id": "sweep", "kind": "loop",
                     "over": [1, 2, 3], "body": [{"id": "handle", "kind": "agent"}]}
    check("minimal loop step has no problems",
          wfc.validate_loop_step(minimal_loop) == [], wfc.validate_loop_step(minimal_loop))

    print("loop: wrong kind is refused")
    problems = wfc.validate_loop_step({**valid_loop, "kind": "branch"})
    check("wrong kind refused", any("kind" in p for p in problems), problems)

    print("loop: over must be a non-empty reference string or a list")
    problems = wfc.validate_loop_step({**valid_loop, "over": ""})
    check("empty over string refused", any("over" in p for p in problems), problems)
    problems = wfc.validate_loop_step({**valid_loop, "over": 5})
    check("non-string, non-list over refused", any("over" in p for p in problems), problems)

    print("loop: body must be a non-empty list")
    problems = wfc.validate_loop_step({**valid_loop, "body": []})
    check("empty body refused", any("body" in p for p in problems), problems)
    problems = wfc.validate_loop_step({**valid_loop, "body": "nope"})
    check("non-list body refused", any("body" in p for p in problems), problems)

    print("loop: body step ids must be present and unique")
    problems = wfc.validate_loop_step(
        {**valid_loop, "body": [{"id": "a", "kind": "agent"}, {"id": "a", "kind": "skill"}]})
    check("duplicate body step id refused", any("duplicate" in p for p in problems), problems)
    problems = wfc.validate_loop_step({**valid_loop, "body": [{"kind": "agent"}]})
    check("missing body step id refused", any("id" in p for p in problems), problems)

    print("loop: mode must be one of the closed set")
    problems = wfc.validate_loop_step({**valid_loop, "mode": "sideways"})
    check("unknown mode refused", any("mode" in p for p in problems), problems)

    print("loop: max and parallel_max must be positive whole numbers")
    problems = wfc.validate_loop_step({**valid_loop, "max": 0})
    check("zero max refused", any(p.startswith("max") for p in problems), problems)
    problems = wfc.validate_loop_step({**valid_loop, "parallel_max": -1})
    check("negative parallel_max refused", any("parallel_max" in p for p in problems), problems)

    print("loop: on_item_error must be one of the closed set")
    problems = wfc.validate_loop_step({**valid_loop, "on_item_error": "retry_forever"})
    check("unknown on_item_error refused", any("on_item_error" in p for p in problems), problems)

    # ── loop: sequential iteration, max ─────────────────────────────────

    print("loop: sequential mode iterates in order")
    seen: list[int] = []

    def record(item, index):
        seen.append(item)
        return item * 10

    step = {"id": "s", "kind": "loop", "over": [1, 2, 3],
            "body": [{"id": "h", "kind": "agent"}], "mode": "sequential"}
    result = wfc.run_loop(step, [1, 2, 3], record)
    check("visited every item in order", seen == [1, 2, 3], seen)
    check("attempted count matches", result.attempted == 3, result.attempted)
    check("no truncation", result.truncated_by_max == 0)
    check("not failed", result.failed is False)
    check("results carried through", [o.result for o in result.outcomes] == [10, 20, 30],
          [o.result for o in result.outcomes])

    print("loop: max caps how many items are attempted")
    seen.clear()
    step_max = {**step, "max": 2}
    result = wfc.run_loop(step_max, [1, 2, 3, 4, 5], record)
    check("only max items attempted", seen == [1, 2], seen)
    check("attempted reflects the cap", result.attempted == 2, result.attempted)
    check("truncated_by_max reports the rest", result.truncated_by_max == 3,
          result.truncated_by_max)

    # ── loop: on_item_error policies ────────────────────────────────────

    def flaky(item, index):
        if item == "bad":
            raise ValueError("boom")
        return f"ok:{item}"

    print("loop: on_item_error=stop halts at the first failure")
    seen.clear()
    step_stop = {"id": "s", "kind": "loop", "over": [], "body": [{"id": "h", "kind": "agent"}],
                 "mode": "sequential", "on_item_error": "stop"}
    order = ["a", "bad", "c"]
    def flaky_recording(item, index):
        seen.append(item)
        return flaky(item, index)
    result = wfc.run_loop(step_stop, order, flaky_recording)
    check("stopped before the item after the failure", seen == ["a", "bad"], seen)
    check("stopped_early is True", result.stopped_early is True)
    check("failed is True", result.failed is True)
    check("outcomes include the failing item", len(result.outcomes) == 2, result.outcomes)
    check("the failing outcome carries the error",
          result.outcomes[-1].ok is False and "boom" in (result.outcomes[-1].error or ""),
          result.outcomes[-1])

    print("loop: on_item_error=skip drops failed items, keeps going")
    seen.clear()
    step_skip = {**step_stop, "on_item_error": "skip"}
    result = wfc.run_loop(step_skip, order, flaky_recording)
    check("every item was attempted", seen == ["a", "bad", "c"], seen)
    check("not marked failed", result.failed is False)
    check("not stopped early", result.stopped_early is False)
    check("failed item is dropped from outcomes",
          [o.item for o in result.outcomes] == ["a", "c"], [o.item for o in result.outcomes])
    check("no error outcomes remain visible", result.errors == [], result.errors)

    print("loop: on_item_error=collect keeps every outcome, including failures")
    seen.clear()
    step_collect = {**step_stop, "on_item_error": "collect"}
    result = wfc.run_loop(step_collect, order, flaky_recording)
    check("every item was attempted", seen == ["a", "bad", "c"], seen)
    check("not marked failed", result.failed is False)
    check("all three outcomes present", [o.item for o in result.outcomes] == ["a", "bad", "c"],
          [o.item for o in result.outcomes])
    check("the failure is visible in .errors", [o.item for o in result.errors] == ["bad"],
          result.errors)

    # ── loop: parallel mode ──────────────────────────────────────────────

    print("loop: parallel mode respects parallel_max as a concurrency cap")
    active = 0
    max_active = 0
    lock_events: list[int] = []

    def slow(item, index):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        time.sleep(0.05)
        active -= 1
        return item

    step_par = {"id": "s", "kind": "loop", "over": [], "body": [{"id": "h", "kind": "agent"}],
                "mode": "parallel", "parallel_max": 2}
    result = wfc.run_loop(step_par, [1, 2, 3, 4, 5, 6], slow)
    check("all items attempted", result.attempted == 6, result.attempted)
    check("never exceeded parallel_max concurrent items", max_active <= 2, max_active)
    check("results returned in index order",
          [o.item for o in result.outcomes] == [1, 2, 3, 4, 5, 6],
          [o.item for o in result.outcomes])

    print("loop: parallel mode + stop refuses to start new items after a failure")
    step_par_stop = {"id": "s", "kind": "loop", "over": [], "body": [{"id": "h", "kind": "agent"}],
                     "mode": "parallel", "parallel_max": 1, "on_item_error": "stop"}
    result = wfc.run_loop(step_par_stop, ["a", "bad", "c", "d"], flaky)
    check("stopped_early is True", result.stopped_early is True)
    check("failed is True", result.failed is True)
    check("did not attempt every item", result.attempted < 4, result.attempted)

    print(f"\n{'PASS' if FAILED == 0 else f'{FAILED} FAILED'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
