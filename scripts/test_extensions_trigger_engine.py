#!/usr/bin/env python3
"""extensions/34 — the trigger engine (`vori/triggers.py`, Extensions
design §3.4.3–§3.4.4, implementation task 34 `triggerengine`).

Everything here runs on an injected clock and an injected sleeper, so a
day of back-off passes in milliseconds and no test ever waits on a real
timer. Two of them run the real thread anyway — the loop and the shutdown
join are the parts a pure-function test would quietly not cover.

Guards, the spec's own list first:
  - a fake clock advancing through several ticks fires a due schedule
    exactly once
  - a missed window with `catch_up: true` fires once at startup; the same
    window with `catch_up: false` is skipped and rescheduled
  - repeated errors double the interval up to the one-hour cap and
    auto-pause after ~20
  - shutdown joins cleanly with nothing left running

and the rest of §3.4.3–§3.4.4, which the spec's list does not spell out
but the design spends its most words on:
  - `startup` fires exactly once, and not before the resume line
  - the back-off line is said once per failing streak, plus one last line
    at auto-pause — never once per doubling
  - a success resets the interval, the streak and the mark
  - a condition that says no is not an error; a condition that raises is
  - an unwired action runner suppresses rather than failing the trigger
  - `task_finished` fires from `on_source_event` and never from the tick
  - `file_change` polls at `poll_s` and fires only on a real change
  - a disabled or paused trigger is never fired

and then, once the stand-ins are put away, the seams as `boot.wire()`
actually fills them — the part where a trigger stops being inert:
  - all four seams filled by `wire()`, and each of them really invoked
  - a fired `task` action reaches the session's own pool, queued unless
    `act_now`, tagged and depth-stamped
  - **the chain guard, watched refusing**: a trigger whose action files a
    task whose finish fires the same trigger, driven with the record each
    hop really queued, stopping at `CFG.TRIGGER_CHAIN_MAX` with a reason
  - a condition vori will not run degrades to a reasoned `suppressed` —
    no spawn, no back-off, no red mark, nothing said
  - a session with no worker pool suppresses and says which
  - one unreadable definition costs its own trigger and not the pass
  - `Session._on_worker_event`'s one call does the whole of it end to end

Nothing here spawns a worker, opens a tmux session, or touches the real
vault: `VORI_HOME` is a temp dir, the pool is a recorder, and the only
subprocess is a two-word shell condition.

Run:  python scripts/test_extensions_trigger_engine.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


# ── the injected halves ──────────────────────────────────────────────────

class FakeClock:
    """`clock.wall`'s stand-in: a timestamp that only moves when told."""

    def __init__(self, t: float = 1_700_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class FakeSleeper:
    """`threading.Event`'s shape — `.wait(timeout) -> bool` and `.set()` —
    with the waiting replaced by advancing the fake clock. Returns True
    (i.e. "stopped") once the budgeted number of ticks is spent, so the
    engine's own loop ends on its own and the join is real."""

    def __init__(self, clock: FakeClock, ticks: int) -> None:
        self._clock = clock
        self._left = ticks
        self._stopped = False
        self.waits = 0
        self.done = threading.Event()

    def wait(self, timeout: float) -> bool:
        if self._stopped:
            return True
        if self._left <= 0:
            self._stopped = True
            self.done.set()
            return True
        self._left -= 1
        self.waits += 1
        self._clock.advance(timeout)
        return False

    def set(self) -> None:
        self._stopped = True
        self.done.set()


class FakeOutbound:
    def __init__(self) -> None:
        self.pushed: list[tuple[str, str]] = []

    def push(self, text, source="banked", tag="", **kw):
        self.pushed.append((text, tag))


def schedule(slug: str, interval_s: int = 300, **extra):
    src = {"kind": "schedule", "interval_s": interval_s}
    src.update(extra)
    return {"slug": slug, "name": slug.replace("-", " "), "enabled": True,
            "trigger_source": src,
            "action": {"kind": "task", "agent": "janitor", "brief": "go"}}


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori import triggers as engine_mod
        from vori.config import CFG
        from vori.extensions import trigger_state

        TriggerEngine = engine_mod.TriggerEngine

        def reset_seams(action=None, condition=None, poller=None, recorder=None):
            engine_mod.set_action_runner(action)
            engine_mod.set_condition_runner(condition)
            engine_mod.set_source_poller(poller)
            engine_mod.set_run_recorder(recorder)

        def counting_action(calls: list):
            def run(trig, *, reason, payload):
                calls.append((trig["slug"], reason))
                return {"outcome": "filed", "ref": f"task:{len(calls)}"}
            return run

        # ── the loop: several ticks, exactly one fire ────────────────────
        print("a due schedule, over twenty ticks of the real thread")
        reset_seams()
        calls: list = []
        reset_seams(action=counting_action(calls))
        clk = FakeClock()
        sleeper = FakeSleeper(clk, ticks=20)          # 20 × 20s = 400s
        eng = TriggerEngine(now=clk, sleeper=sleeper, tick_s=20,
                            list_triggers=lambda: [schedule("nightly", 300)])
        eng.start()
        check("the loop ran to its tick budget", sleeper.done.wait(5))
        eng.stop()
        check("nothing left running after stop", not eng.alive())
        check("fired exactly once across 400s of a 300s schedule",
              len(calls) == 1, calls)
        check("the fire carried its reason", calls == [("nightly", "schedule")], calls)
        st = trigger_state.get("nightly")
        check("next due one whole interval past the fire",
              st["next_due_at"] == clk.t - 100 + 300, st)
        check("last_fired_at recorded", st.get("last_fired_at") == clk.t - 100, st)

        # A brand-new schedule waits out a full interval rather than
        # firing the moment it is saved.
        print("a schedule that has never run")
        calls.clear()
        trigger_state.clear("fresh")
        clk = FakeClock()
        eng = TriggerEngine(now=clk, tick_s=20,
                            list_triggers=lambda: [schedule("fresh", 300)])
        eng.startup_pass()
        check("startup does not fire a never-run schedule", not calls, calls)
        check("it seeds next_due_at one interval out",
              trigger_state.get("fresh")["next_due_at"] == clk.t + 300)

        # ── catch_up ────────────────────────────────────────────────────
        print("a window missed while vori was off")
        for slug, catch in (("catcher", True), ("skipper", False)):
            trigger_state.clear(slug)
        calls.clear()
        clk = FakeClock()
        trigger_state.update("catcher", next_due_at=clk.t - 90)
        trigger_state.update("skipper", next_due_at=clk.t - 90)
        rows = [schedule("catcher", 300, catch_up=True),
                schedule("skipper", 300, catch_up=False)]
        eng = TriggerEngine(now=clk, tick_s=20, list_triggers=lambda: rows)
        eng.startup_pass()
        check("catch_up fires once at startup",
              calls == [("catcher", "catch_up")], calls)
        check("without catch_up the missed window is dropped",
              trigger_state.get("skipper")["next_due_at"] == clk.t + 300)
        eng.startup_pass()
        check("the startup pass is once per process, not once per call",
              len(calls) == 1, calls)
        # And a catch-up fire is a fire like any other: it reschedules.
        check("catch_up rescheduled from the fire",
              trigger_state.get("catcher")["next_due_at"] == clk.t + 300)

        # ── startup, after the resume line ──────────────────────────────
        print("a startup trigger and the resume line")
        calls.clear()
        clk = FakeClock()
        rows = [{"slug": "hello", "name": "Hello", "enabled": True,
                 "trigger_source": {"kind": "startup"},
                 "action": {"kind": "call", "verb": "ext skill check"}}]
        eng = TriggerEngine(now=clk, tick_s=20, list_triggers=lambda: rows)
        eng.startup_pass()
        eng.tick()
        eng.tick()
        check("held while the resume line is still owed", not calls, calls)
        eng.resume_line_spoken()
        eng.tick()
        eng.tick()
        eng.tick()
        check("fires exactly once after the resume line",
              calls == [("hello", "startup")], calls)

        print("a startup trigger in a run that never speaks")
        calls.clear()
        clk = FakeClock()
        eng = TriggerEngine(now=clk, tick_s=20, list_triggers=lambda: rows)
        eng.tick()
        check("still held inside the grace window", not calls, calls)
        clk.advance(CFG.TRIGGER_STARTUP_GRACE_S + 1)
        eng.tick()
        check("fires once the grace window passes", len(calls) == 1, calls)

        # ── error back-off ──────────────────────────────────────────────
        print("a check that keeps failing")
        trigger_state.clear("flaky")
        said = FakeOutbound()

        def always_fails(trig, *, reason, payload):
            raise RuntimeError("the script exited 1")

        reset_seams(action=always_fails)
        clk = FakeClock()
        rows = [schedule("flaky", 300)]
        eng = TriggerEngine(now=clk, sleeper=None, tick_s=20, outbound=said,
                            list_triggers=lambda: rows)
        eng.startup_pass()
        backoffs: list[float] = []
        for _ in range(30):
            st = trigger_state.get("flaky")
            if st.get("paused_reason"):
                break
            clk.t = float(st["next_due_at"])
            for fire in eng.tick():
                if fire.outcome == "error":
                    backoffs.append(fire.backoff_s)
        check("the interval doubles from the definition's own",
              backoffs[:4] == [600, 1200, 2400, 3600], backoffs[:4])
        check("capped at one hour, never past it",
              all(b <= CFG.TRIGGER_BACKOFF_MAX_S for b in backoffs), backoffs)
        check("still at the cap many errors later",
              backoffs[10] == 3600, backoffs[10] if len(backoffs) > 10 else backoffs)
        st = trigger_state.get("flaky")
        check("auto-paused at the configured streak",
              int(st["consecutive_errors"]) == CFG.TRIGGER_ERROR_PAUSE, st)
        check("the pause carries a reason", "in a row" in str(st["paused_reason"]),
              st.get("paused_reason"))
        before = len(backoffs)
        clk.advance(86400)
        eng.tick()
        check("a paused trigger is not tried again", len(backoffs) == before)

        check("said once when the streak opened, once when it paused",
              len(said.pushed) == 2, said.pushed)
        check("both lines tagged with the trigger",
              all(tag == "trigger:flaky" for _t, tag in said.pushed), said.pushed)
        check("the first line names what broke",
              "stopped working" in said.pushed[0][0], said.pushed[0][0])
        check("the last line says it stopped trying",
              "paused" in said.pushed[1][0], said.pushed[1][0])

        print("a restart part-way through a failing streak")
        trigger_state.clear("restarted")
        reset_seams(action=always_fails)
        clk = FakeClock()
        trigger_state.update("restarted", consecutive_errors=6,
                             current_interval_s=1200, next_due_at=clk.t - 1)
        said2 = FakeOutbound()
        rows = [schedule("restarted", 300)]
        # A fresh engine is a fresh process: the streak is on disk, the
        # "said it" marker is not.
        eng2 = TriggerEngine(now=clk, sleeper=None, tick_s=20, outbound=said2,
                             list_triggers=lambda: rows)
        # No startup_pass: this one is already past due mid-streak and a
        # startup pass would (correctly) drop the missed window instead.
        eng2.tick()
        check("the streak carries over disk, not the silence",
              len(said2.pushed) == 1, said2.pushed)
        check("and it counts on from where it was",
              int(trigger_state.get("restarted")["consecutive_errors"]) == 7,
              trigger_state.get("restarted"))
        clk.t = float(trigger_state.get("restarted")["next_due_at"])
        eng2.tick()
        check("but only the one line, same as any other streak",
              len(said2.pushed) == 1, said2.pushed)

        print("unpausing by hand")
        eng.unpause("flaky")
        st = trigger_state.get("flaky")
        check("the streak and the widened interval are gone",
              not st["consecutive_errors"] and not st["current_interval_s"], st)
        check("the pause is lifted", not st["paused_reason"], st)

        # ── a success clears everything ─────────────────────────────────
        print("a check that recovers")
        trigger_state.clear("recovers")
        said = FakeOutbound()
        outcome = {"fail": True}

        def flip_flops(trig, *, reason, payload):
            if outcome["fail"]:
                raise RuntimeError("nope")
            return {"outcome": "filed", "ref": "task:9"}

        reset_seams(action=flip_flops)
        clk = FakeClock()
        rows = [schedule("recovers", 300)]
        eng = TriggerEngine(now=clk, sleeper=None, tick_s=20, outbound=said,
                            list_triggers=lambda: rows)
        eng.startup_pass()
        for _ in range(3):
            clk.t = float(trigger_state.get("recovers")["next_due_at"])
            eng.tick()
        st = trigger_state.get("recovers")
        check("three errors, three counted", int(st["consecutive_errors"]) == 3, st)
        check("one line said, not three", len(said.pushed) == 1, said.pushed)
        outcome["fail"] = False
        clk.t = float(trigger_state.get("recovers")["next_due_at"])
        eng.tick()
        st = trigger_state.get("recovers")
        check("the streak resets on success", int(st["consecutive_errors"] or 0) == 0, st)
        check("the widened interval is dropped", not st["current_interval_s"], st)
        check("back on the definition's own interval",
              st["next_due_at"] == clk.t + 300, st)
        check("recovery is silent", len(said.pushed) == 1, said.pushed)
        outcome["fail"] = True
        clk.t = float(trigger_state.get("recovers")["next_due_at"])
        eng.tick()
        check("a fresh streak is worth a fresh line", len(said.pushed) == 2, said.pushed)

        # ── conditions ──────────────────────────────────────────────────
        print("the condition, and what counts as an error")
        trigger_state.clear("gated")
        calls.clear()
        gate = {"answer": False}
        reset_seams(action=counting_action(calls),
                    condition=lambda trig: gate["answer"])
        clk = FakeClock()
        rows = [dict(schedule("gated", 300),
                     condition={"kind": "script", "run": "check.sh"})]
        eng = TriggerEngine(now=clk, sleeper=None, tick_s=20, list_triggers=lambda: rows)
        eng.startup_pass()
        clk.t = float(trigger_state.get("gated")["next_due_at"])
        fires = eng.tick()
        check("a condition that says no does not run the action", not calls, calls)
        check("and is reported as skipped, not error",
              [f.outcome for f in fires] == ["skipped"], fires)
        check("a no is not a failure — no streak",
              not trigger_state.get("gated").get("consecutive_errors"),
              trigger_state.get("gated"))
        check("and the schedule moves on normally",
              trigger_state.get("gated")["next_due_at"] == clk.t + 300)
        gate["answer"] = True
        clk.t = float(trigger_state.get("gated")["next_due_at"])
        eng.tick()
        check("a condition that says yes runs the action", len(calls) == 1, calls)

        def condition_explodes(trig):
            raise RuntimeError("integration unreachable")

        reset_seams(action=counting_action(calls), condition=condition_explodes)
        clk.t = float(trigger_state.get("gated")["next_due_at"])
        fires = eng.tick()
        check("a condition that raises is an error",
              [f.outcome for f in fires] == ["error"], fires)
        check("and backs off", fires[0].backoff_s == 600, fires)

        print("a condition with no runner registered yet")
        trigger_state.clear("gated")
        calls.clear()
        reset_seams(action=counting_action(calls), condition=None)
        clk = FakeClock()
        eng = TriggerEngine(now=clk, sleeper=None, tick_s=20, list_triggers=lambda: rows)
        eng.startup_pass()
        clk.t = float(trigger_state.get("gated")["next_due_at"])
        fires = eng.tick()
        check("an unevaluated condition is never read as a pass", not calls, calls)
        check("suppressed, not fired and not failed",
              [f.outcome for f in fires] == ["suppressed"], fires)
        check("and it does not accrue a failure streak",
              not trigger_state.get("gated").get("consecutive_errors"))

        # ── an unwired action ───────────────────────────────────────────
        print("an action with no runner registered yet")
        trigger_state.clear("unwired")
        reset_seams()
        clk = FakeClock()
        rows = [schedule("unwired", 300)]
        eng = TriggerEngine(now=clk, sleeper=None, tick_s=20, list_triggers=lambda: rows)
        eng.startup_pass()
        for _ in range(3):
            clk.t = float(trigger_state.get("unwired")["next_due_at"])
            fires = eng.tick()
        check("suppressed rather than failed",
              [f.outcome for f in fires] == ["suppressed"], fires)
        check("a build lane that has not merged is not the user's broken trigger",
              not trigger_state.get("unwired").get("consecutive_errors"),
              trigger_state.get("unwired"))

        # ── task_finished: off the clock ────────────────────────────────
        print("task_finished, driven from outside")
        calls.clear()
        reset_seams(action=counting_action(calls))
        clk = FakeClock()
        rows = [{"slug": "on-finish", "name": "On finish", "enabled": True,
                 "trigger_source": {"kind": "task_finished"},
                 "action": {"kind": "task", "agent": "janitor", "brief": "go"}},
                schedule("unrelated", 300)]
        eng = TriggerEngine(now=clk, sleeper=None, tick_s=20, list_triggers=lambda: rows)
        eng.startup_pass()
        eng.tick()
        eng.tick()
        check("never fired by the tick", not calls, calls)
        fires = eng.on_source_event("task_finished", {"label": "auth"})
        check("fires when the session says a worker finished",
              calls == [("on-finish", "task_finished")], calls)
        check("and only the matching source kind", len(fires) == 1, fires)

        # The session's worker funnel must never wait on somebody's slow
        # probe, so the hot-path entry point hands off and returns.
        calls.clear()
        slow = threading.Event()
        landed = threading.Event()

        def blocks_until_told(trig, *, reason, payload):
            slow.wait(5)
            calls.append((trig["slug"], reason))
            landed.set()
            return {"outcome": "filed"}

        reset_seams(action=blocks_until_told)
        eng.on_source_event_async("task_finished", {"label": "auth"})
        check("the async entry point returns before the action does",
              not calls, calls)
        slow.set()
        check("and the action still lands", landed.wait(5) and len(calls) == 1, calls)

        calls.clear()
        eng.on_source_event_async("file_change")
        check("nothing watching costs nothing — no thread at all",
              not [t for t in threading.enumerate()
                   if t.name == "trigger-file_change"],
              [t.name for t in threading.enumerate()])

        def async_explodes(trig, *, reason, payload):
            raise RuntimeError("boom")

        reset_seams(action=async_explodes)
        eng.on_source_event_async("task_finished")
        for _ in range(100):
            if trigger_state.get("on-finish").get("consecutive_errors"):
                break
            slow.wait(0.02)
        check("a raise on the async path is caught and counted, not lost",
              trigger_state.get("on-finish").get("consecutive_errors") == 1,
              trigger_state.get("on-finish"))
        trigger_state.clear("on-finish")

        # ── file_change: polled, fires on a real change ─────────────────
        print("file_change, polled at poll_s")
        trigger_state.clear("repo")
        calls.clear()
        moved = {"now": False}
        polls: list = []

        def poller(trig, state):
            polls.append(state.get("last_seen_commit"))
            return moved["now"], {"last_seen_commit": "abc123"}

        reset_seams(action=counting_action(calls), poller=poller)
        clk = FakeClock()
        rows = [{"slug": "repo", "name": "Repo", "enabled": True,
                 "trigger_source": {"kind": "file_change", "target": "/tmp/r",
                                    "poll_s": 60},
                 "action": {"kind": "task", "agent": "janitor", "brief": "go"}}]
        eng = TriggerEngine(now=clk, sleeper=None, tick_s=20, list_triggers=lambda: rows)
        eng.startup_pass()
        eng.tick()
        check("an unchanged target does not fire", not calls, calls)
        check("but it is polled at once, not one poll_s out — a commit "
              "that landed while vori was off is still a change",
              polls and trigger_state.get("repo")["next_due_at"] == clk.t + 60,
              (polls, trigger_state.get("repo")))
        polls.clear()
        clk.advance(30)
        eng.tick()
        check("and not polled again before poll_s is up", not polls, polls)
        clk.advance(30)
        eng.tick()
        check("still not firing while it sits still", not calls, calls)
        check("and is polled again one poll_s later",
              trigger_state.get("repo")["next_due_at"] == clk.t + 60)
        check("the poller's state is recorded",
              trigger_state.get("repo")["last_seen_commit"] == "abc123")
        moved["now"] = True
        clk.advance(60)
        eng.tick()
        check("a moved target fires", calls == [("repo", "file_change")], calls)

        def poller_explodes(trig, state):
            raise RuntimeError("not a git repo")

        reset_seams(action=counting_action(calls), poller=poller_explodes)
        clk.t = float(trigger_state.get("repo")["next_due_at"])
        fires = eng.tick()
        check("a poll that raises backs off like any other error",
              fires and fires[0].outcome == "error" and fires[0].backoff_s == 120, fires)

        # ── who is skipped ──────────────────────────────────────────────
        print("disabled and paused triggers")
        trigger_state.clear("off")
        trigger_state.clear("held")
        calls.clear()
        reset_seams(action=counting_action(calls))
        clk = FakeClock()
        rows = [dict(schedule("off", 300), enabled=False), schedule("held", 300)]
        eng = TriggerEngine(now=clk, sleeper=None, tick_s=20, list_triggers=lambda: rows)
        eng.startup_pass()
        eng.pause("held")
        clk.advance(400)
        eng.tick()
        check("neither a disabled nor a paused trigger fires", not calls, calls)
        check("a disabled trigger is not even seeded",
              not trigger_state.get("off"), trigger_state.get("off"))

        # ── run records ─────────────────────────────────────────────────
        print("the run record's three events")
        trigger_state.clear("logged")
        rows_seen: list = []
        reset_seams(action=counting_action([]),
                    condition=lambda t: True,
                    recorder=lambda ev, slug, payload: rows_seen.append((ev, slug, payload)))
        clk = FakeClock()
        rows = [dict(schedule("logged", 300),
                     condition={"kind": "script", "run": "check.sh"})]
        eng = TriggerEngine(now=clk, sleeper=None, tick_s=20, list_triggers=lambda: rows)
        eng.startup_pass()
        clk.t = float(trigger_state.get("logged")["next_due_at"])
        eng.tick()
        check("run_started, one condition step, run_finished",
              [e for e, _s, _p in rows_seen] == ["run_started", "step_ok", "run_finished"],
              rows_seen)
        check("run_started carries `by`", rows_seen[0][2].get("by") == "schedule", rows_seen[0])
        check("run_finished carries the outcome and ref",
              rows_seen[-1][2].get("outcome") == "filed" and rows_seen[-1][2].get("ref"),
              rows_seen[-1])

        def recorder_explodes(ev, slug, payload):
            raise RuntimeError("disk full")

        calls.clear()
        reset_seams(action=counting_action(calls), recorder=recorder_explodes)
        trigger_state.clear("logged")
        rows = [schedule("logged", 300)]
        eng = TriggerEngine(now=clk, sleeper=None, tick_s=20, list_triggers=lambda: rows)
        eng.startup_pass()
        clk.t = float(trigger_state.get("logged")["next_due_at"])
        eng.tick()
        check("a trigger does not fail because its own bookkeeping did",
              len(calls) == 1, calls)

        # ── against real definitions ────────────────────────────────────
        print("the default lister, against real vault definitions")
        reset_seams(action=counting_action(calls))
        calls.clear()
        from vori.extensions import triggers as trigger_defs
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)
        trigger_defs.create_trigger({
            "name": "Nightly digest",
            "use_when": "runs once a night",
            "trigger_source": {"kind": "schedule", "interval_s": 300},
            "action": {"kind": "task", "agent": "janitor", "brief": "digest"},
        }, writer=w, actor="test")
        clk = FakeClock()
        eng = TriggerEngine(now=clk, sleeper=None, tick_s=20)
        eng.startup_pass()
        check("a real definition gets seeded",
              trigger_state.get("nightly-digest")["next_due_at"] == clk.t + 300)
        clk.advance(301)
        eng.tick()
        check("and fires off its own file",
              calls == [("nightly-digest", "schedule")], calls)

        # ── the four seams, as boot.wire() actually fills them ──────────
        #
        # Everything above drives the engine with hand-written stand-ins.
        # This part is the opposite: `boot.wire()` fills all four seams
        # with the real adapters, and what is faked is only the two things
        # a test must never touch for real — the worker pool (no worker is
        # ever spawned) and the clock.
        print("the four seams, wired through boot.wire()")
        from vori.extensions import boot as ext_boot
        from vori.extensions import runs as runs_mod
        from vori.extensions import trigger_sources

        class FakeRec:
            """A `TaskRecord`'s three fields the trigger path reads."""

            def __init__(self, label="auth", chain_depth=0, role="",
                         project=""):
                self.label = label
                self.chain_depth = chain_depth
                self.role = role
                self.project = project

        class FakePool:
            """`queue_task` / `run_queued`, and nothing else — the whole of
            what `trigger_action` asks a pool for. Records instead of
            spawning: no process, no worktree, no branch."""

            def __init__(self, spawn_ok=True):
                self.queued: list[dict] = []
                self.ran: list[str] = []
                self.spawn_ok = spawn_ok

            def queue_task(self, label, prompt, *, title="", executor="",
                           role="", source="", chain_depth=0, **kw):
                label = f"{label}-{len(self.queued) + 1}"
                self.queued.append({"label": label, "prompt": prompt,
                                    "source": source, "role": role,
                                    "chain_depth": chain_depth})
                return True, label

            def run_queued(self, label, model=""):
                if not self.spawn_ok:
                    return False, "the worker cap is full"
                self.ran.append(label)
                return True, "spawned"

        pool = FakePool()
        b = ext_boot.wire(vault=report.vault, writer=w,
                          pool=lambda: pool, publish=False)
        check("boot.wire() raised nothing", not b.failed, str(b.failed))
        check("all four seams are filled after wire(), and by boot — not "
              "by a test and not by a module import",
              all(getattr(engine_mod, n) is not None for n in
                  ("_action_runner", "_condition_runner", "_source_poller",
                   "_run_recorder")),
              [n for n in ("_action_runner", "_condition_runner",
                           "_source_poller", "_run_recorder")
               if getattr(engine_mod, n) is None])

        # -- the action seam files onto the pool it was handed -----------
        trigger_state.clear("wired-task")
        clk = FakeClock()
        rows = [schedule("wired-task", 300)]
        eng = TriggerEngine(now=clk, sleeper=None, tick_s=20,
                            list_triggers=lambda: rows)
        eng.startup_pass()
        clk.advance(301)
        fires = eng.tick()
        check("a fired task action reaches the session's own pool",
              len(pool.queued) == 1, pool.queued)
        check("…queued, not spawned — `act_now` is what spawns",
              not pool.ran and fires[0].outcome == "filed", (fires, pool.ran))
        check("…tagged with the trigger that filed it",
              pool.queued[0]["source"] == "trigger:wired-task", pool.queued[0])
        check("…at depth 0: a schedule has no causing record, so it is the "
              "head of a chain", pool.queued[0]["chain_depth"] == 0,
              pool.queued[0])
        check("…and the fire names what it produced",
              fires[0].ref == f"task:{pool.queued[0]['label']}", fires)

        # -- act_now goes through run_queued, the same door a ▶ opens ----
        trigger_state.clear("wired-now")
        pool.queued.clear()
        clk = FakeClock()
        rows = [dict(schedule("wired-now", 300),
                     action={"kind": "task", "agent": "janitor", "brief": "go",
                             "act_now": True})]
        eng = TriggerEngine(now=clk, sleeper=None, tick_s=20,
                            list_triggers=lambda: rows)
        eng.startup_pass()
        clk.advance(301)
        fires = eng.tick()
        check("act_now spawns through run_queued and reports `spawned`",
              pool.ran == [pool.queued[0]["label"]]
              and fires[0].outcome == "spawned", (fires, pool.ran))

        # -- the condition seam runs a real script -----------------------
        trigger_state.clear("wired-cond")
        pool.queued.clear()
        pool.ran.clear()
        clk = FakeClock()
        rows = [dict(schedule("wired-cond", 300),
                     condition={"kind": "script", "run": "echo 3 behind"})]
        eng = TriggerEngine(now=clk, sleeper=None, tick_s=20,
                            list_triggers=lambda: rows)
        eng.startup_pass()
        clk.advance(301)
        fires = eng.tick()
        check("a script condition that exits 0 lets the action through",
              fires[0].outcome == "filed" and len(pool.queued) == 1, fires)

        trigger_state.clear("wired-no")
        pool.queued.clear()
        clk = FakeClock()
        rows = [dict(schedule("wired-no", 300),
                     condition={"kind": "script", "run": "exit 3"})]
        eng = TriggerEngine(now=clk, sleeper=None, tick_s=20,
                            list_triggers=lambda: rows)
        eng.startup_pass()
        clk.advance(301)
        fires = eng.tick()
        check("a script condition that exits non-zero is a no, not an error",
              fires[0].outcome == "skipped" and not pool.queued, fires)
        check("…so nothing backs off and nothing is marked",
              not trigger_state.get("wired-no").get("consecutive_errors"),
              trigger_state.get("wired-no"))

        # -- a condition with no runner in production degrades honestly --
        trigger_state.clear("wired-agent")
        pool.queued.clear()
        said3 = FakeOutbound()
        clk = FakeClock()
        rows = [dict(schedule("wired-agent", 300),
                     condition={"kind": "agent", "agent": "janitor"})]
        eng = TriggerEngine(now=clk, sleeper=None, tick_s=20, outbound=said3,
                            list_triggers=lambda: rows)
        eng.startup_pass()
        clk.advance(301)
        fires = eng.tick()
        check("an agent condition suppresses rather than raising",
              fires[0].outcome == "suppressed", fires)
        check("…with a reason, not a bare word",
              "agent condition" in fires[0].detail, fires[0].detail)
        check("…and nothing was spawned to find out",
              not pool.queued and not pool.ran, (pool.queued, pool.ran))
        check("…and it is not treated as the user's broken trigger: no "
              "back-off, no red mark, nothing said",
              not trigger_state.get("wired-agent").get("consecutive_errors")
              and not said3.pushed,
              (trigger_state.get("wired-agent"), said3.pushed))

        # -- the run recorder writes a real run file ---------------------
        runs_for = runs_mod.list_runs("trigger", "wired-cond")
        check("the recorder seam wrote one run for the fire",
              len(runs_for) == 1, runs_for)
        check("…with the source that started it and the outcome it reached",
              runs_for and runs_for[0]["by"] == "schedule"
              and runs_for[0]["outcome"] == "filed", runs_for)
        check("…and the condition's own words, not the bare bool the seam "
              "hands back",
              runs_for and runs_for[0]["condition_ok"] is True
              and "3 behind" in str(
                  runs_mod.get_run("trigger", "wired-cond",
                                   runs_for[0]["run_id"])["events"]),
              runs_for)
        agent_runs = runs_mod.list_runs("trigger", "wired-agent")
        check("a suppressed fire records its reason where the run history "
              "can show it",
              agent_runs and agent_runs[0]["outcome"] == "suppressed"
              and "agent condition" in str(agent_runs[0]["ref"]), agent_runs)

        # -- the source poller seam, over a real file --------------------
        trigger_state.clear("wired-file")
        pool.queued.clear()
        watched = os.path.join(tmp, "watched.txt")
        with open(watched, "w") as f:
            f.write("one")
        clk = FakeClock()
        rows = [{"slug": "wired-file", "name": "Watched", "enabled": True,
                 "trigger_source": {"kind": "file_change", "target": watched,
                                    "poll_s": 60},
                 "action": {"kind": "task", "agent": "janitor", "brief": "go"}}]
        eng = TriggerEngine(now=clk, sleeper=None, tick_s=20,
                            list_triggers=lambda: rows)
        eng.tick()
        check("the first poll records a baseline and does not fire",
              not pool.queued
              and trigger_state.get("wired-file").get("last_seen_commit"),
              trigger_state.get("wired-file"))
        with open(watched, "w") as f:
            f.write("one and a bit more")
        clk.advance(61)
        fires = eng.tick()
        check("a target that really moved fires through the real poller",
              fires and fires[0].outcome == "filed" and len(pool.queued) == 1,
              (fires, pool.queued))

        # -- THE GUARD: a chain that tries to feed itself ----------------
        # `feedback` fires on a task finishing and files a task; that task
        # finishing matches `feedback` again. Left alone this is a loop
        # that spawns real work on the user's machine forever. Each hop is driven
        # with the record the previous hop actually queued, so the depth
        # is the one the engine really carried and not one the test
        # counted for it.
        print("a trigger whose action feeds itself")
        trigger_state.clear("feedback")
        pool.queued.clear()
        pool.ran.clear()
        clk = FakeClock()
        rows = [{"slug": "feedback", "name": "Feedback", "enabled": True,
                 "trigger_source": {"kind": "task_finished"},
                 "action": {"kind": "task", "agent": "janitor", "brief": "go"}}]
        eng = TriggerEngine(now=clk, sleeper=None, tick_s=20,
                            list_triggers=lambda: rows)
        hops: list = []
        rec = FakeRec("seed", chain_depth=0)
        for _ in range(6):
            fired = eng.on_source_event("task_finished", {"rec": rec},
                                        slugs=["feedback"])
            hops.append(fired[0])
            if fired[0].outcome != "filed":
                break
            queued = pool.queued[-1]
            rec = FakeRec(queued["label"], chain_depth=queued["chain_depth"])
        check("the chain climbs one hop per task, then stops",
              [f.outcome for f in hops] == ["filed", "filed", "suppressed"],
              [f.outcome for f in hops])
        check("…having filed exactly TRIGGER_CHAIN_MAX - 1 tasks",
              len(pool.queued) == CFG.TRIGGER_CHAIN_MAX - 1, pool.queued)
        check("…each one hop deeper than the last",
              [q["chain_depth"] for q in pool.queued]
              == list(range(1, CFG.TRIGGER_CHAIN_MAX)),
              [q["chain_depth"] for q in pool.queued])
        check("…and the refusal says which ceiling it hit",
              "chain depth" in hops[-1].detail
              and str(CFG.TRIGGER_CHAIN_MAX) in hops[-1].detail,
              hops[-1].detail)
        check("…without marking the trigger broken — a guard refusing is "
              "not a failure", not trigger_state.get("feedback").get(
                  "consecutive_errors"), trigger_state.get("feedback"))
        # Scanned across every run rather than off the newest one: three
        # hops through a fake pool can land inside the same millisecond,
        # and a `run_id` is `<slug>@<ms>`.
        feedback_events = [
            e for r in runs_mod.list_runs("trigger", "feedback")
            for e in runs_mod.get_run("trigger", "feedback",
                                      r["run_id"])["events"]]
        check("…and the refusal is on the record, with its reason",
              any(e.get("outcome") == "suppressed"
                  and "chain depth" in str(e.get("ref"))
                  for e in feedback_events), feedback_events)

        # -- a fire with no record is depth 0, always --------------------
        trigger_state.clear("feedback")
        pool.queued.clear()
        eng.on_source_event("task_finished", {}, slugs=["feedback"])
        check("a source event carrying no record is the head of a chain, "
              "not a continuation of one",
              pool.queued and pool.queued[0]["chain_depth"] == 0,
              pool.queued)

        # -- no pool this session -----------------------------------------
        print("a session with no worker pool")
        trigger_state.clear("poolless")
        ext_boot.wire(vault=report.vault, writer=w, pool=lambda: None,
                      publish=False)
        clk = FakeClock()
        rows = [schedule("poolless", 300)]
        eng = TriggerEngine(now=clk, sleeper=None, tick_s=20,
                            list_triggers=lambda: rows)
        eng.startup_pass()
        clk.advance(301)
        fires = eng.tick()
        check("a task action with nowhere to file suppresses and says so",
              fires[0].outcome == "suppressed"
              and "pool" in fires[0].detail, fires)
        check("…and does not back off — the trigger is fine, the session "
              "is not carrying workers",
              not trigger_state.get("poolless").get("consecutive_errors"),
              trigger_state.get("poolless"))
        ext_boot.wire(vault=report.vault, writer=w, pool=lambda: pool,
                      publish=False)

        # -- one bad trigger does not stop the beat for the others -------
        print("one broken definition among several")
        trigger_state.clear("broken")
        trigger_state.clear("fine")
        pool.queued.clear()
        clk = FakeClock()
        rows = [dict(schedule("broken", 300),
                     trigger_source={"kind": "schedule", "interval_s": "soon"}),
                schedule("fine", 300)]
        eng = TriggerEngine(now=clk, sleeper=None, tick_s=20,
                            list_triggers=lambda: rows)
        trigger_state.update("broken", next_due_at=clk.t - 1)
        trigger_state.update("fine", next_due_at=clk.t - 1)
        fires = eng.tick()
        check("the pass survives a definition it cannot even read",
              len(fires) == 2, fires)
        check("…and the trigger after the broken one still fired",
              len(pool.queued) == 1
              and pool.queued[0]["source"] == "trigger:fine", pool.queued)

        # -- an action that genuinely fails is still the error path ------
        trigger_state.clear("badverb")
        clk = FakeClock()
        rows = [dict(schedule("badverb", 300),
                     action={"kind": "call", "verb": "ext no-such-verb"})]
        eng = TriggerEngine(now=clk, sleeper=None, tick_s=20,
                            list_triggers=lambda: rows)
        eng.startup_pass()
        clk.advance(301)
        fires = eng.tick()
        check("a call action the dispatcher refuses backs off like TR-12 "
              "says, rather than being quietly swallowed",
              fires[0].outcome == "error" and fires[0].backoff_s == 600, fires)

        # -- the production path: the worker funnel drives all of it -----
        #
        # `Session._on_worker_event` calls `check_task_finished` and
        # nothing else; everything from there — matching, the engine, the
        # adapter, the pool — has to happen on its own.
        print("the worker funnel, end to end")
        CFG.TRIGGERS = True
        engine_mod.stop()
        pool.queued.clear()
        trigger_defs.create_trigger({
            "name": "After auth",
            "use_when": "reacts to the auth task finishing",
            "trigger_source": {"kind": "task_finished", "label": "auth*"},
            "action": {"kind": "task", "agent": "janitor", "brief": "follow up"},
        }, writer=w, actor="test")
        trigger_state.clear("after-auth")
        live = engine_mod.start(tick_s=3600)
        try:
            matched = trigger_sources.check_task_finished(
                "finished", FakeRec("auth-1", chain_depth=0), "done")
            check("the funnel's own matcher found it", matched == ["after-auth"],
                  matched)
            for _ in range(200):
                if pool.queued:
                    break
                threading.Event().wait(0.02)
            check("…and one worker finishing filed the follow-up, through "
                  "the engine, with nobody wiring anything by hand",
                  len(pool.queued) == 1, pool.queued)
            check("…carrying the depth read off the record that caused it",
                  pool.queued and pool.queued[0]["chain_depth"] == 1,
                  pool.queued)
            pool.queued.clear()
            trigger_sources.check_task_finished(
                "finished", FakeRec("something-else"), "done")
            threading.Event().wait(0.2)
            check("…and a task the definition does not match files nothing",
                  not pool.queued, pool.queued)
        finally:
            engine_mod.stop()
            CFG.TRIGGERS = False

        # ── shutdown, on the real Event ─────────────────────────────────
        print("shutdown on the real threading.Event")
        reset_seams()
        eng = TriggerEngine(tick_s=0.01, list_triggers=lambda: [])
        eng.start()
        check("the thread is running", eng.alive())
        eng.stop()
        check("stop joins it", not eng.alive())
        eng.stop()
        check("stop is idempotent", not eng.alive())
        check("no trigger thread left behind",
              not [t for t in threading.enumerate() if t.name == "triggers"],
              [t.name for t in threading.enumerate()])

        print("the process's one engine")
        # Forced on rather than inherited: the offline runner sets
        # VORI_TRIGGERS=0 across the suite (a session boots the beat now),
        # and this section is the one that is ABOUT the switch.
        CFG.TRIGGERS = True
        check("no engine before one is started", engine_mod.engine() is None)
        started = engine_mod.start(tick_s=0.01, list_triggers=lambda: [])
        check("start returns it, and engine() agrees",
              started is not None and engine_mod.engine() is started)
        check("a second start does not make a second thread",
              engine_mod.start(tick_s=0.01) is started)
        engine_mod.stop()
        check("stop joins and forgets", engine_mod.engine() is None
              and not started.alive())
        engine_mod.stop()
        check("stopping nothing is fine", engine_mod.engine() is None)
        CFG.TRIGGERS = False
        try:
            check("with triggers off, start builds nothing",
                  engine_mod.start(tick_s=0.01) is None
                  and engine_mod.engine() is None)
        finally:
            CFG.TRIGGERS = True

        reset_seams()

    print()
    print("FAILED" if FAILED else "all good")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
