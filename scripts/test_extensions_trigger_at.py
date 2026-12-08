#!/usr/bin/env python3
"""The one-shot `at` trigger source (`vori/extensions/triggers.py` for the
definition, `vori/triggers.py` for the engine).

A trigger that fires ONCE at a wall-clock time, and the engine — not the
action — spends it. Guards:

  - save refuses a garbage time, a time with no UTC offset, and a time
    already in the past, each with a reason that names the fix
  - an edit that does not change the time (disable, rename) is not
    refused for it being in the past; an edit to a new past time is
  - a fake clock walked past the time fires it exactly once across many
    ticks, and the trigger reads `done`
  - a fresh engine (a restart) over the same state never fires it again
  - a claim left `firing` by a crash is never re-run — it reads
    `interrupted`
  - missed while off, inside the grace: fires once at startup
  - missed while off, outside the grace: spent as `missed`, reason
    recorded, said once, never fired; `catch_up: true` fires it anyway
  - an action that raises lifts the claim and retries under back-off,
    and gives up as `missed` once the grace runs out
  - editing the time re-arms a spent trigger

Nothing here touches the real `~/.vori`: `VORI_HOME` is a temp dir.

Run:  python scripts/test_extensions_trigger_at.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class FakeClock:
    def __init__(self, t: float) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class FakeOutbound:
    def __init__(self) -> None:
        self.pushed: list[tuple[str, str]] = []

    def push(self, text, source="banked", tag="", **kw):
        self.pushed.append((text, tag))


#: 2026-10-13 15:00 at +01:00 — a one-off.
AT = "2026-10-13T15:00:00+01:00"
AT_TS = datetime(2026, 10, 13, 14, 0, tzinfo=timezone.utc).timestamp()


def at_trig(slug: str, at: str = AT, **extra):
    src = {"kind": "at", "at": at}
    src.update(extra)
    return {"slug": slug, "name": slug.replace("-", " "), "enabled": True,
            "trigger_source": src,
            "action": {"kind": "task", "agent": "janitor", "brief": "post it"}}


def refused(fn, code: str | None = "invalid") -> str:
    from vori.state.registry import HandlerError

    try:
        fn()
    except HandlerError as e:
        if code is not None and e.code != code:
            return f"__WRONG_CODE__ {e.code!r}: {e.message}"
        return e.message
    return ""


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori import clock as vclock
        from vori import triggers as engine_mod
        from vori.extensions import trigger_state
        from vori.extensions import triggers
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)

        # ── save-time validation ─────────────────────────────────────────
        print("save refuses a time it cannot honour")
        real_wall = vclock.wall
        vclock.wall = lambda: AT_TS - 3600          # an hour before 15:00
        try:
            base = {"name": "Post at three", "use_when": "one-off post",
                    "action": {"kind": "task", "agent": "janitor", "brief": "post"}}
            for bad, needle in [("not a time", "not a time"),
                                ("2026-10-13T15:00:00", "UTC offset"),
                                ("", "not a time"),
                                ("2026-10-13T13:59:00+01:00", "in the past")]:
                msg = refused(lambda bad=bad: triggers.create_trigger(
                    {**base, "trigger_source": {"kind": "at", "at": bad}},
                    writer=w, actor="test"))
                check(f"create refuses at={bad!r} ({needle})", needle in msg, msg)
            msg = refused(lambda: triggers.create_trigger(
                {**base, "trigger_source": {"kind": "at", "at": AT, "grace_s": 5}},
                writer=w, actor="test"))
            check("create refuses a grace under a minute", "grace_s" in msg, msg)
            msg = refused(lambda: triggers.create_trigger(
                {**base, "trigger_source": {"kind": "at", "at": AT,
                                            "catch_up": True, "grace_s": 600}},
                writer=w, actor="test"))
            check("create refuses catch_up beside grace_s", "catch_up" in msg, msg)
            check("nothing was written for any refusal",
                  triggers.get_trigger("post-at-three") is None)

            row = triggers.create_trigger(
                {**base, "trigger_source": {"kind": "at", "at": AT}},
                writer=w, actor="test")
            check("a future time with an offset saves", row["slug"] == "post-at-three")
            check("it is listed as a watch",
                  row["trigger_source"] == {"kind": "at", "at": AT} and row["mode"] == "watching")

            vclock.wall = lambda: AT_TS + 3600      # now it is 16:00
            ok = triggers.update_trigger("post-at-three", {"enabled": False},
                                         writer=w, actor="test")
            check("disabling a now-past one-shot is not refused", ok["enabled"] is False)
            ok = triggers.update_trigger("post-at-three", {"name": "Post at 3pm"},
                                         writer=w, actor="test")
            check("renaming it is not refused either", ok["name"] == "Post at 3pm")
            msg = refused(lambda: triggers.update_trigger(
                "post-at-three", {"trigger_source": {"kind": "at",
                                                      "at": "2026-10-13T15:30:00+01:00"}},
                writer=w, actor="test"))
            check("an edit that SETS a past time is refused", "in the past" in msg, msg)
            msg = refused(lambda: triggers.create_trigger(
                {**base, "name": "spent smuggle", "spent": {"for": AT}},
                writer=w, actor="test"))
            check("the runtime `spent` field is refused from a definition",
                  "spent" in msg, msg)
        finally:
            vclock.wall = real_wall

        # ── the engine ───────────────────────────────────────────────────
        TriggerEngine = engine_mod.TriggerEngine
        fired: list[str] = []

        def action(trig, *, reason, payload):
            fired.append(f"{trig['slug']}:{reason}")
            return {"outcome": "filed", "ref": "task-1"}

        engine_mod.set_action_runner(action)
        engine_mod.set_condition_runner(None)
        engine_mod.set_run_recorder(None)

        defs: list[dict] = []

        def make(clk, out=None):
            return TriggerEngine(now=clk, list_triggers=lambda: list(defs),
                                 outbound=out, tick_s=20)

        print("\nfires exactly once when the clock passes it")
        defs[:] = [at_trig("once")]
        clk = FakeClock(AT_TS - 120)
        eng = make(clk)
        check("startup pass before the time fires nothing", eng.startup_pass() == [])
        for _ in range(5):                       # 14:58:00 → 14:59:40
            eng.tick(); clk.advance(20)
        check("not before its time", fired == [], fired)
        for _ in range(30):                      # well past 15:00
            eng.tick(); clk.advance(20)
        check("fired exactly once across thirty ticks past due",
              fired == ["once:at"], fired)
        spent = trigger_state.get("once").get("spent") or {}
        check("the engine spent it, outcome recorded",
              spent.get("for") == AT and spent.get("outcome") == "filed", spent)
        act = engine_mod._activity_row("trigger", defs[0])
        check("activity reads done, no countdown",
              act["status"] == "done" and act["next_due_at"] == 0.0
              and act["spent_outcome"] == "filed", act)

        print("\na restart never refires it")
        eng2 = make(clk)
        check("startup pass of a fresh engine fires nothing", eng2.startup_pass() == [])
        for _ in range(10):
            eng2.tick(); clk.advance(20)
        check("still exactly one fire", fired == ["once:at"], fired)

        print("\na claim left `firing` by a crash is never re-run")
        defs[:] = [at_trig("crashed")]
        trigger_state.update("crashed", spent={"for": AT, "at": AT_TS,
                                               "outcome": "firing", "detail": ""})
        fired.clear()
        eng3 = make(FakeClock(AT_TS + 60))
        eng3.startup_pass(); eng3.tick()
        check("not fired", fired == [], fired)
        check("reads interrupted",
              trigger_state.get("crashed")["spent"]["outcome"] == "interrupted")

        print("\ncatch-up at startup, inside the default 15-minute grace")
        defs[:] = [at_trig("late-ok")]
        fired.clear()
        eng4 = make(FakeClock(AT_TS + 10 * 60))     # vori back at 15:10
        fires = eng4.startup_pass()
        check("fired once, at startup, as catch_up",
              fired == ["late-ok:catch_up"] and [f.outcome for f in fires] == ["filed"],
              f"{fired} {fires}")
        eng4.tick()
        check("and not again on the first tick", fired == ["late-ok:catch_up"], fired)

        print("\noutside the grace: missed, recorded, said once, never fired")
        defs[:] = [at_trig("late-miss")]
        fired.clear()
        out = FakeOutbound()
        clk5 = FakeClock(AT_TS + 40 * 60)                # back at 15:40
        eng5 = make(clk5, out)
        fires = eng5.startup_pass()
        check("not fired", fired == [], fired)
        check("the pass says missed", [f.outcome for f in fires] == ["missed"], fires)
        spent = trigger_state.get("late-miss").get("spent") or {}
        check("spent as missed, with why",
              spent.get("outcome") == "missed" and "grace" in spent.get("detail", ""),
              spent)
        for _ in range(5):
            eng5.tick(); clk5.advance(20)
        check("never fired on later ticks", fired == [], fired)
        check("said exactly once", len(out.pushed) == 1
              and out.pushed[0][1] == "trigger:late-miss", out.pushed)
        act = engine_mod._activity_row("trigger", defs[0])
        check("activity reads missed with the reason",
              act["status"] == "missed" and "grace" in act["spent_detail"], act)

        print("\na custom grace widens it; catch_up fires however late")
        defs[:] = [at_trig("wide", grace_s=3600), at_trig("always", catch_up=True)]
        fired.clear()
        eng6 = make(FakeClock(AT_TS + 40 * 60))
        eng6.startup_pass()
        check("grace_s 3600 fires at 40 minutes late", "wide:catch_up" in fired, fired)
        defs[:] = [at_trig("always-days", catch_up=True)]
        fired.clear()
        eng7 = make(FakeClock(AT_TS + 3 * 86400))
        eng7.startup_pass()
        check("catch_up fires three days late", fired == ["always-days:catch_up"], fired)

        print("\nan action that raises retries under back-off, then gives up")
        attempts: list[float] = []
        clk8 = FakeClock(AT_TS)

        def broken(trig, *, reason, payload):
            attempts.append(clk8.t)
            raise RuntimeError("reddit is down")

        engine_mod.set_action_runner(broken)
        defs[:] = [at_trig("flaky")]
        out8 = FakeOutbound()
        eng8 = make(clk8, out8)
        eng8.startup_pass()
        for _ in range(60):                      # 20 minutes of ticks
            eng8.tick(); clk8.advance(20)
        check("it retried more than once", len(attempts) >= 3, attempts)
        gaps = [b - a for a, b in zip(attempts, attempts[1:])]
        check("each retry waited longer than the last (back-off)",
              all(b > a for a, b in zip(gaps, gaps[1:])), gaps)
        check("every attempt was inside the 15-minute grace",
              all(t - AT_TS <= 900 for t in attempts), attempts)
        spent = trigger_state.get("flaky").get("spent") or {}
        check("it gave up as missed and said how many failed",
              spent.get("outcome") == "missed" and "failed attempts" in spent.get("detail", ""),
              spent)

        print("\nediting the time re-arms a spent trigger")
        engine_mod.set_action_runner(action)
        fired.clear()
        new_at = "2026-10-14T09:00:00+01:00"
        defs[:] = [at_trig("once", at=new_at)]
        clk9 = FakeClock(datetime.fromisoformat(new_at).timestamp() + 5)
        eng9 = make(clk9)
        eng9.startup_pass(); eng9.tick()
        check("fires again for its new time", fired == ["once:catch_up"], fired)

        engine_mod.set_action_runner(None)

    print("\nall passed" if not FAILED else f"\n{FAILED} FAILED")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
