#!/usr/bin/env python3
"""extensions/62 — step kinds `notify` and `wait`
(`vori/extensions/workflow_step_io.py`, Extensions design §3.5.2,
implementation task 62 `workflowio`).

Guards, the task's own list:
  - a `notify` step's output is indistinguishable in the outbound queue
    from an ordinary REPORT — same gap test, one-at-a-time rule, expiry
    and mute-backoff behaviour, proven with the EXISTING harness for that
    queue (`vori.outbound`/`vori.policy`), not a new one
  - a `wait` step correctly blocks until its trigger/duration/until
    condition is met
  - a `wait` in first position (the workflow's `start`) is refused

On the "prove, don't assume" instruction: mute gating for a REPORT is
enforced by `vori.outbound.Pacing` (two unanswered nudges back off) and by
`VoiceSession._outbound_loop` checking `Pacing.muted` before it ever calls
`OutboundQueue.take()` — NOT by `CFG.MUTE`, which governs delivery medium
(spoken vs text) rather than whether a REPORT is owed at all
(`session.py`'s own comment: "Mute is deaf, not asleep ... owing it
doesn't stop because you can't answer by voice"). The section below tests
against the real `Pacing` object and reads `_outbound_loop`'s actual
source to confirm the ordering, rather than asserting a `CFG.MUTE` gate
that does not exist for this path.

Run:  python scripts/test_extensions_workflow_step_io.py
"""
from __future__ import annotations

import inspect
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("VORI_VERIFY", "0")

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    from vori import outbound, policy
    from vori.config import CFG
    from vori.extensions import workflow_step_io as step_io

    # ── notify: validation ────────────────────────────────────────────────
    print("notify: validation")

    valid_notify = {"id": "n1", "kind": "notify", "message": "the sweep finished"}
    check("a valid notify step has no problems",
          step_io.validate_notify_step(valid_notify) == [],
          step_io.validate_notify_step(valid_notify))

    problems = step_io.validate_notify_step({**valid_notify, "kind": "wait"})
    check("wrong kind refused", any("kind" in p for p in problems), problems)

    problems = step_io.validate_notify_step({**valid_notify, "message": ""})
    check("empty message refused", any("message" in p for p in problems), problems)
    problems = step_io.validate_notify_step({"id": "n1", "kind": "notify"})
    check("missing message refused", any("message" in p for p in problems), problems)

    problems = step_io.validate_notify_step({**valid_notify, "channel": "loudspeaker"})
    check("unknown channel refused", any("channel" in p for p in problems), problems)
    check("'direct' and 'model' are both accepted channels",
          step_io.validate_notify_step({**valid_notify, "channel": "direct"}) == []
          and step_io.validate_notify_step({**valid_notify, "channel": "model"}) == [])

    problems = step_io.validate_notify_step({**valid_notify, "surface": 5})
    check("non-string surface refused", any("surface" in p for p in problems), problems)

    problems = step_io.validate_notify_step({**valid_notify, "data": {"a": 1}})
    check("data with no surface to fill is refused",
          any("data" in p for p in problems), problems)
    problems = step_io.validate_notify_step({**valid_notify, "data": "nope",
                                             "surface": "dash"})
    check("non-map data refused", any("data" in p for p in problems), problems)
    check("surface + map data together is fine", step_io.validate_notify_step(
        {**valid_notify, "surface": "dash", "data": {"a": 1}}) == [])

    # ── notify: rides the EXISTING outbound queue as a REPORT ──────────────
    print("\nnotify: rides the existing outbound queue as a REPORT")

    q = outbound.OutboundQueue()
    q.push("a hand-pushed fact", source=outbound.REPORT, tag="hand")
    hand_item = q.snapshot()[0]

    result = step_io.run_notify_step(
        {"kind": "notify", "message": "the drill finished cleanly"},
        outbound_queue=q, workflow_slug="oncall-drill", step_id="n1")
    check("run_notify_step reports the message was pushed", result.pushed, True)

    notify_item = next(i for i in q.snapshot() if "drill finished" in i.text)
    check("the pushed item's source is REPORT, same as any other report",
          notify_item.source == outbound.REPORT, notify_item.source)
    check("...and it carries REPORT's priority, not a bespoke one",
          notify_item.priority == hand_item.priority == policy.ROUTINE,
          (notify_item.priority, hand_item.priority))
    check("...and REPORT's own TTL — no bespoke expiry window",
          abs((notify_item.expires_at - notify_item.queued_at)
              - (hand_item.expires_at - hand_item.queued_at)) < 0.5)
    check("default channel is said/shown verbatim (via_model False), "
          "matching triggers.py's own _say posture",
          notify_item.via_model is False)

    notify_model = step_io.run_notify_step(
        {"kind": "notify", "message": "channel model routes through the model",
         "channel": "model"},
        outbound_queue=q, workflow_slug="oncall-drill", step_id="n2")
    check("channel: model sets via_model True",
          next(i for i in q.snapshot() if "routes through the model" in i.text).via_model,
          True)

    # -- guarantee 1: the gap test (policy.when_to_speak) --------------------
    print("\n  guarantee 1/4 — the gap test")
    busy_room = policy.RoomState(turn_active=True, speaking=False,
                                 user_mid_utterance=False, quiet_for=0.0, gap=0.0)
    quiet_room = policy.RoomState(turn_active=False, speaking=False,
                                  user_mid_utterance=False, quiet_for=10.0, gap=0.0)
    check("a notify item's priority (ROUTINE) waits mid-turn, exactly like any REPORT",
          policy.when_to_speak(notify_item.priority, busy_room) == policy.WAIT)
    check("...and clears once the room is genuinely idle",
          policy.when_to_speak(notify_item.priority, quiet_room) == policy.SPEAK)

    # -- guarantee 2: one at a time -------------------------------------------
    print("  guarantee 2/4 — one at a time")
    q2 = outbound.OutboundQueue()
    step_io.run_notify_step({"kind": "notify", "message": "first announcement"},
                            outbound_queue=q2, workflow_slug="wf-oat", step_id="a")
    step_io.run_notify_step({"kind": "notify", "message": "second announcement"},
                            outbound_queue=q2, workflow_slug="wf-oat", step_id="b")
    first = q2.take()
    check("the first take() returns exactly one notify line, not both joined",
          first is not None and "Also:" not in first.text
          and ("first announcement" in first.text) != ("second announcement" in first.text),
          first)
    second = q2.take()
    check("a second take() is required for the other line",
          second is not None and "Also:" not in second.text, second)
    check("a third take() finds nothing left", q2.take() is None)

    # -- guarantee 3: expiry ---------------------------------------------------
    print("  guarantee 3/4 — expiry")
    old_ttl = CFG.OUTBOUND_REPORT_TTL_MS
    try:
        CFG.OUTBOUND_REPORT_TTL_MS = 1
        q3 = outbound.OutboundQueue()
        step_io.run_notify_step({"kind": "notify", "message": "short-lived line"},
                                outbound_queue=q3, workflow_slug="wf-ttl", step_id="a")
        time.sleep(0.05)
        check("an expired notify item dies silently at take(), same as any REPORT",
              q3.take() is None)
    finally:
        CFG.OUTBOUND_REPORT_TTL_MS = old_ttl

    # -- guarantee 4: mute / backing-off gating --------------------------------
    print("  guarantee 4/4 — mute gating")
    q4 = outbound.OutboundQueue()
    pacing = outbound.Pacing()
    step_io.run_notify_step({"kind": "notify", "message": "should wait for quiet"},
                            outbound_queue=q4, workflow_slug="wf-mute", step_id="a")
    check("Pacing starts unmuted", pacing.muted is False)
    pacing.spent()
    pacing.spent()
    check("two unanswered nudges mute Pacing — the same backoff any REPORT rides",
          pacing.muted is True)
    check("...muting is a session-level decision to not LOOK, not a queue filter — "
          "the notify item is still sitting there, untouched",
          len(q4) == 1, len(q4))
    pacing.user_spoke()
    check("speaking resets it, exactly as it would for a hand-pushed REPORT",
          pacing.muted is False)

    from vori.session import VoiceSession
    # the supervisor `_outbound_loop` only restarts the body after an
    # exception; the pacing/take ordering lives in `_outbound_loop_body`
    loop_src = inspect.getsource(VoiceSession._outbound_loop_body)
    mute_idx = loop_src.index("self._pacing.muted")
    take_idx = loop_src.index("self._outbound.take()")
    check("_outbound_loop checks Pacing.muted BEFORE ever calling "
          "OutboundQueue.take() — so muting suppresses delivery of "
          "whatever is queued, without ever inspecting where an item "
          "came from",
          mute_idx < take_idx, (mute_idx, take_idx))

    # -- the surface half: best-effort, never blocks the message -------------
    print("\nnotify: surface push is best-effort, message half is never blocked")
    q5 = outbound.OutboundQueue()
    pushed_components: list[dict] = []
    result = step_io.run_notify_step(
        {"kind": "notify", "message": "with a component", "surface": "dash",
         "data": {"x": 1}},
        outbound_queue=q5, workflow_slug="wf-surf", step_id="a",
        push_component=lambda obj: pushed_components.append(obj) or True)
    check("the component was pushed via the caller's own door",
          pushed_components == [{"type": "surface", "surface": "dash", "data": {"x": 1}}],
          pushed_components)
    check("...and reported as pushed", result.component_pushed, True)
    check("the message half still went out", result.pushed, True)

    def _raising_push(obj):
        raise RuntimeError("no renderer this session")

    result = step_io.run_notify_step(
        {"kind": "notify", "message": "still says this", "surface": "dash"},
        outbound_queue=q5, workflow_slug="wf-surf", step_id="b",
        push_component=_raising_push)
    check("a failing component push degrades — it does not block the message",
          result.pushed is True and result.component_pushed is False
          and result.warning is not None, result)
    check("...and the message is still sitting in the real queue",
          any("still says this" in i.text for i in q5.snapshot()))

    check("with no push_component at all, the surface half is silently skipped, "
          "never blocking the message",
          step_io.run_notify_step(
              {"kind": "notify", "message": "no component door here",
               "surface": "dash"},
              outbound_queue=q5, workflow_slug="wf-surf", step_id="c").pushed is True)

    # ── wait: validation ─────────────────────────────────────────────────
    print("\nwait: validation")

    valid_duration = {"id": "w1", "kind": "wait", "for": "duration", "seconds": 30}
    valid_until = {"id": "w1", "kind": "wait", "for": "until", "at": "2026-09-08T00:00:00Z"}
    valid_trigger = {"id": "w1", "kind": "wait", "for": "trigger", "trigger": "daily-digest"}

    check("valid duration wait has no problems",
          step_io.validate_wait_step(valid_duration) == [], step_io.validate_wait_step(valid_duration))
    check("valid until wait has no problems",
          step_io.validate_wait_step(valid_until) == [], step_io.validate_wait_step(valid_until))
    check("valid trigger wait has no problems",
          step_io.validate_wait_step(valid_trigger) == [], step_io.validate_wait_step(valid_trigger))

    problems = step_io.validate_wait_step({**valid_duration, "kind": "notify"})
    check("wrong kind refused", any("kind" in p for p in problems), problems)

    problems = step_io.validate_wait_step({"id": "w1", "kind": "wait", "for": "eventually"})
    check("unknown 'for' refused", any(p.startswith("for") for p in problems), problems)

    problems = step_io.validate_wait_step({**valid_duration, "seconds": 0})
    check("zero seconds refused", any("seconds" in p for p in problems), problems)
    problems = step_io.validate_wait_step({**valid_duration, "seconds": -5})
    check("negative seconds refused", any("seconds" in p for p in problems), problems)
    problems = step_io.validate_wait_step({**valid_duration, "seconds": "soon"})
    check("a non-reference text seconds refused",
          any("seconds" in p for p in problems), problems)
    check("a {{...}} reference seconds is accepted (checked at resolve time instead)",
          step_io.validate_wait_step(
              {**valid_duration, "seconds": "{{steps.count.json.n}}"}) == [])

    problems = step_io.validate_wait_step({"id": "w1", "kind": "wait", "for": "until"})
    check("missing at refused", any(p.startswith("at") for p in problems), problems)
    problems = step_io.validate_wait_step({**valid_until, "at": "not a timestamp"})
    check("unparseable literal at refused", any("at" in p for p in problems), problems)
    check("a {{...}} reference at is accepted",
          step_io.validate_wait_step(
              {**valid_until, "at": "{{steps.plan.json.deadline}}"}) == [])

    problems = step_io.validate_wait_step({"id": "w1", "kind": "wait", "for": "trigger"})
    check("missing trigger slug refused", any("trigger" in p for p in problems), problems)

    # ── wait: mid-flow only — refused at the workflow's start ──────────────
    print("\nwait: mid-flow only")

    env_wait_first = {
        "start": "w1",
        "steps": [valid_duration, {"id": "n1", "kind": "notify", "message": "after"}],
    }
    problems = step_io.check_wait_position(env_wait_first)
    check("a wait step named by 'start' is refused",
          any("wait" in p for p in problems), problems)

    env_wait_midflow = {
        "start": "n1",
        "steps": [{"id": "n1", "kind": "notify", "message": "first"}, valid_duration],
    }
    check("a wait step NOT at start is fine",
          step_io.check_wait_position(env_wait_midflow) == [])

    env_wait_nested = {
        "start": "loop1",
        "steps": [{"id": "loop1", "kind": "loop", "over": [1], "body": [valid_duration]}],
    }
    check("a wait nested inside a loop body is never itself 'start' — fine",
          step_io.check_wait_position(env_wait_nested) == [])

    check("no start declared: nothing to check", step_io.check_wait_position({}) == [])

    # ── wait: the pure predicate a runner ticks against ─────────────────────
    print("\nwait: is_satisfied")

    now = 1_000_000.0
    duration_step = {"kind": "wait", "for": "duration", "seconds": 60}
    check("a duration wait is not satisfied before its deadline",
          step_io.is_satisfied(duration_step, now_wall=now + 30, started_at_wall=now) is False)
    check("...and is satisfied once enough time has passed",
          step_io.is_satisfied(duration_step, now_wall=now + 60, started_at_wall=now) is True)
    check("...comfortably past the deadline too",
          step_io.is_satisfied(duration_step, now_wall=now + 120, started_at_wall=now) is True)

    ref_duration_step = {"kind": "wait", "for": "duration", "seconds": "{{steps.x.json.n}}"}
    resolve_10 = lambda text: "10" if "steps.x.json.n" in text else text  # noqa: E731
    check("a resolved {{...}} duration is used for the deadline",
          step_io.duration_deadline(ref_duration_step, started_at=now, resolve=resolve_10)
          == now + 10)

    until_step = {"kind": "wait", "for": "until", "at": "2026-09-08T00:00:00Z"}
    before = step_io._parse_wall("2026-09-07T23:59:00Z")
    at_deadline = step_io._parse_wall("2026-09-08T00:00:00Z")
    after = step_io._parse_wall("2026-09-08T00:01:00Z")
    check("an until wait is not satisfied before the timestamp",
          step_io.is_satisfied(until_step, now_wall=before) is False)
    check("...is satisfied exactly at it",
          step_io.is_satisfied(until_step, now_wall=at_deadline) is True)
    check("...and after it",
          step_io.is_satisfied(until_step, now_wall=after) is True)

    bad_until_step = {"kind": "wait", "for": "until", "at": "{{unresolved.thing}}"}
    check("an until wait whose 'at' never resolves fails OPEN rather than hanging forever",
          step_io.is_satisfied(bad_until_step, now_wall=now) is True)

    trigger_step = {"kind": "wait", "for": "trigger", "trigger": "daily-digest"}
    check("a trigger wait is not satisfied until told the trigger fired",
          step_io.is_satisfied(trigger_step, now_wall=now, trigger_fired=False) is False)
    check("...and is, once it has",
          step_io.is_satisfied(trigger_step, now_wall=now, trigger_fired=True) is True)
    check("wait_trigger_slug names the trigger a runner should watch/arm",
          step_io.wait_trigger_slug(trigger_step) == "daily-digest")

    try:
        step_io.is_satisfied({"kind": "wait", "for": "whenever"}, now_wall=now)
        check("an unknown 'for' raises rather than silently never resolving", False)
    except ValueError:
        check("an unknown 'for' raises rather than silently never resolving", True)

    # ── the references scanner: wait.trigger is registered too ─────────────
    print("\nwait: trigger field is registered with the references scanner")
    from vori.extensions import envelope, references, workflows, workflow_step_agent
    from vori.storage import bootstrap
    import tempfile

    os.environ["VORI_HOME"] = tempfile.mkdtemp()
    report = bootstrap.start(skip_lock=True)

    def _write_workflow(slug: str, steps: list, start: str) -> None:
        env = {
            "kind": "workflow", "slug": slug, "name": slug, "use_when": "fixture",
            "enabled": False, "system": False, "products": [], "source": None,
            "auto_update": "inherit", "description": "", "inputs": [], "outputs": [],
            "vars": [], "trigger": None, "settings": {}, "start": start, "steps": steps,
        }
        path = report.vault.path / "extensions" / "workflows" / f"{slug}.yaml"
        envelope.write(path, env)

    _write_workflow("wf-wait-ref", [
        {"id": "s0", "kind": "notify", "message": "starting", "next": "s1"},
        {"id": "s1", "kind": "wait", "for": "trigger", "trigger": "daily-digest",
         "next": None},
    ], "s0")

    check("the fixture workflow round-trips with its wait step intact",
          any(r.get("slug") == "wf-wait-ref" for r in workflows.list_workflows()))

    workflow_step_agent.register()
    check("trigger target: a wait step's trigger field is found",
          references.what_references("trigger", "daily-digest") == ["workflow:wf-wait-ref"])
    check("a trigger slug nothing names comes back empty",
          references.what_references("trigger", "nobody-home") == [])

    print(f"\n{'PASSED' if FAILED == 0 else f'FAILED ({FAILED})'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
