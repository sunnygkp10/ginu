#!/usr/bin/env python3
"""Does the generic adapter keep the six properties it was extracted for?

`vori/adaptive.py` exists so that the next turn-taking constant to become a
range — `SMART_TURN_EAGERNESS` (T2b.2), `SMART_TURN_WALL_MS` (T2b.3) — inherits
the whole of design §2.12.1 rather than a re-typed half of it. The half that
gets re-typed wrong is always the same half: the rate cap gets applied to the
penalty, or the clamp gets applied at three call sites and forgotten at the
fourth, or the value moves without anything on screen saying so.

So this file asserts the properties directly, on an `Adaptive` that is about
nothing — no gaps, no percentiles, no speaker. That `Rhythm` still produces the
identical floor is a different and larger question, answered by
`scripts/test_adaptive_replay.py` against a real turn log.

    python scripts/test_adaptive.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import ui                                   # noqa: E402
from vori.adaptive import Adaptive, clamp             # noqa: E402

BOLD, RED, GREEN = "\033[1m", "\033[31m", "\033[32m"
OFF = "\033[0m"
FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    if ok:
        print(f"  {GREEN}✓{OFF} {what}")
    else:
        FAILS.append(what)
        print(f"  {RED}✗{OFF} {what}")


def make(**over) -> Adaptive:
    kw = dict(start=100.0, lo=50.0, hi=200.0, alpha=0.5, max_rise=10.0,
              penalty=1.5)
    kw.update(over)
    return Adaptive("test", **kw)          # type: ignore[arg-type]


def main() -> int:
    # -- 1. a clamped range, not a value --------------------------------------
    print(f"\n{BOLD}1. a clamped range, not a value{OFF}")
    a = make()
    a.set(10_000)
    check(a.value == 200.0, "a write above the range lands on the ceiling")
    a.set(-10_000)
    check(a.value == 50.0, "a write below it lands on the floor")
    check(clamp(5, 10, 1) == 1.0,
          "an inverted range resolves to the ceiling, not the floor — of two "
          "wrong answers, the patient one is the one a person can notice")

    # -- 2. a measured target and an EMA toward it ----------------------------
    print(f"\n{BOLD}2. a measured target, and an EMA toward it{OFF}")
    a = make(start=100.0, alpha=0.5, max_rise=1000.0)
    a.toward(200.0)
    check(abs(a.value - 150.0) < 1e-9,
          "alpha 0.5 moves half the way to the target (100 → 150)")
    a = make(start=100.0, alpha=0.0, max_rise=1000.0)
    a.toward(200.0)
    check(a.value == 100.0, "alpha 0 does not move at all")
    a = make(start=100.0, alpha=5.0, max_rise=1000.0)
    a.toward(120.0)
    check(abs(a.value - 120.0) < 1e-9,
          "an alpha above 1 is clamped to 1 rather than overshooting")

    # -- 3. an asymmetric rate cap --------------------------------------------
    print(f"\n{BOLD}3. rising is rate-capped; falling is not{OFF}")
    a = make(start=100.0, alpha=1.0, max_rise=10.0)
    a.toward(190.0)
    check(a.value == 110.0, "a 90-point rise is capped to 10")
    a.toward(60.0)
    check(a.value == 60.0,
          "a 50-point fall is not capped — the direction that hides has to "
          "earn its ground, the one that shouts does not")
    a = make(start=100.0, alpha=1.0, max_rise=-5.0)
    a.toward(190.0)
    check(a.value == 100.0, "a negative rise cap is read as zero, not as a fall")

    # -- 4. the penalty is evidence, and it does not queue --------------------
    print(f"\n{BOLD}4. the penalty compounds and skips the rate cap{OFF}")
    a = make(start=100.0, max_rise=1.0, hi=10_000.0)
    a.penalise()
    check(a.value == 150.0,
          "a x1.5 penalty moves 50 against a 1-point rise cap — a cut-off is "
          "evidence, not drift")
    a.penalise()
    check(a.value == 225.0, "...and a second one compounds off the first")
    a = make(start=100.0, penalty=0.5)
    a.penalise()
    check(a.value == 100.0,
          "a penalty factor below 1 cannot turn the penalty into a reward")
    a = make(start=100.0, hi=120.0)
    a.penalise()
    check(a.value == 120.0, "...but it still stops at the ceiling")

    # -- 5. provisional samples, settled by token -----------------------------
    print(f"\n{BOLD}5. samples are provisional until a token settles them{OFF}")
    a = make()
    t1, t2 = a.offer("first"), a.offer("second")
    check(t1 != t2 and t1 and t2, "each offer gets its own non-zero token")
    check(a.take(t2) == "second", "take returns the sample it was given")
    check(a.take(t2) is None, "...and only once")
    a.drop(t1)
    check(a.take(t1) is None and a.pending == {},
          "drop forgets a sample without applying it")
    check(a.take(999) is None, "an unknown token settles nothing, silently")

    a = make(max_pending=3)
    tokens = [a.offer(i) for i in range(6)]
    check(sorted(a.pending) == tokens[-3:],
          "a pending map that grows is a bug upstream, not a reason to leak — "
          "the newest three survive and the rest are dropped")

    # -- 7. visible -----------------------------------------------------------
    print(f"\n{BOLD}7. nothing moves silently{OFF}")
    seen: list[float] = []
    derived: list[float] = []
    a = make(start=100.0, note=seen.append, derive=derived.append)
    check(seen == [],
          "the cold start does not announce itself — there is no evidence "
          "behind a starting value and a surface must not report one as a "
          "measurement")
    check(derived == [100.0],
          "...but a dependent cache is still brought into step at the start")
    a.set(120.0)
    a.toward(130.0)
    a.penalise()
    check(len(seen) == 3 and len(derived) == 4,
          f"every write reaches the settings notifier (got {len(seen)} of 3) "
          f"and the cache (got {len(derived)} of 4)")
    check(seen[-1] == a.value,
          "the notifier is handed the value AFTER clamping, not before")
    capped: list[float] = []
    b = make(start=100.0, hi=110.0, note=capped.append)
    b.set(9_999)
    check(capped == [110.0],
          "...so a write that was clamped reports the clamped value, not the "
          "one that was asked for")

    lines: list[tuple] = []
    real_event, ui.event = ui.event, lambda *args: lines.append(args)
    try:
        a.say("floor moved")
        a.say("holding", kind=ui.KIND_NOTICE)
    finally:
        ui.event = real_event
    check(lines[0] == ("system", "[test] floor moved", ui.DEBUG),
          "the debug line is tagged with whose number moved, at debug level")
    check(lines[1][0] == ui.KIND_NOTICE,
          "...and the caller still chooses the kind")

    # -- bounds are late-bound ------------------------------------------------
    print(f"\n{BOLD}and every bound is read live, not snapshotted{OFF}")
    ceiling = [200.0]
    a = make(start=100.0, hi=lambda: ceiling[0])
    a.set(10_000)
    check(a.value == 200.0, "clamped to the ceiling as it stands")
    ceiling[0] = 400.0
    a.set(10_000)
    check(a.value == 400.0,
          "the ceiling moved and the value followed — CFG is mutable at "
          "runtime and an Adaptive that snapshotted its range would ignore "
          "both the tests and the settings slider")

    print()
    if FAILS:
        print(f"  {BOLD}{len(FAILS)} of the six extracted properties do not "
              f"hold{OFF}")
        return 1
    print(f"  {BOLD}the mechanism the next two constants will inherit is "
          f"intact{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
