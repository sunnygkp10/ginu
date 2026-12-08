#!/usr/bin/env python3
"""The eagerness learner: two numbers, and only one of them is the user's.

Design §2.12.4, task T2b.2. The done-condition names two directions and says
which one matters:

  1. the learned offset **moves** on a recorded cut-off row, and
  2. it **does not move** on an instructed set — and nothing in the loop ever
     writes `CFG.SMART_TURN_EAGERNESS`.

(2) is the one that catches the real bug. A learner that quietly overwrote the
slider would pass every behavioural test in this file and still be the exact
failure the false-interrupts study was written about, so the centre
is snapshotted around every drive below and compared at the end, not just
after the one test named for it.

The third thing asserted here is the refusal side of the lowering rule: a
replay that finds the current bar and the candidate one step below it deciding
the window identically has learned nothing, and must **write that to the turn
log instead of moving the bar**. A learner that moves when it has learned
nothing is worse than no learner, and it is invisible unless something asks.

    python scripts/test_eagerness_learner.py

Every `check` below has a refusal side somewhere in the file: the raise is
paired with three cut-offs that must NOT raise, the lowering with a window
that must NOT lower, the band with an offset that must stop at it.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import eagerness as eag            # noqa: E402
from vori import floor                       # noqa: E402
from vori.config import CFG                  # noqa: E402

GREEN, RED, BOLD, DIM, OFF = ("\033[32m", "\033[31m", "\033[1m", "\033[2m",
                              "\033[0m")
FAILS: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    if ok:
        print(f"  {GREEN}✓{OFF} {what}")
        return
    print(f"  {RED}✗{OFF} {what}" + (f"  {DIM}{detail}{OFF}" if detail else ""))
    FAILS.append(f"{what} — {detail}" if detail else what)


# -- driving rows at it, in the shape TurnModel.log writes them --------------

class Log:
    """Stands in for `TurnModel.log`, and records what the learner reports."""

    def __init__(self) -> None:
        self.rows: list[tuple[str, dict]] = []

    def __call__(self, outcome: str, **fields) -> None:
        self.rows.append((outcome, fields))

    def verdicts(self) -> list[str]:
        return [f.get("verdict") for o, f in self.rows if o == eag.ROW]

    def last(self, verdict: str) -> dict | None:
        for o, f in reversed(self.rows):
            if o == eag.ROW and f.get("verdict") == verdict:
                return f
        return None


def commit(L, log, p=0.98, at=None, early=False, hysteresis=False):
    L.observe("commit", {"prob": p, "silence_ms": 1200.0,
                         "eagerness": CFG.SMART_TURN_EAGERNESS if at is None
                         else at,
                         "early": early, "hysteresis": hysteresis}, log=log)


def veto(L, log, p=0.30, at=None, early=False, hysteresis=False):
    L.observe("veto", {"prob": p, "silence_ms": 700.0,
                       "eagerness": CFG.SMART_TURN_EAGERNESS if at is None
                       else at,
                       "early": early, "hysteresis": hysteresis}, log=log)


def cutoff(L, log):
    L.observe("cutoff", {"path": "interruption",
                         "since_last_turn_ms": 900.0}, log=log)


def ender(L, log, outcome="wall"):
    L.observe(outcome, {"floor_ms": 1180.0}, log=log)


def clean_window(L, log, n=None, p=0.98, vetoes=()):
    """`n` accepted plain-bar commits, with `vetoes` held pauses among them.

    A commit settles the PREVIOUS commit, so the run is closed with a wall:
    that is what retires the last one and makes it the nth accepted.
    """
    n = eag.WINDOW if n is None else n
    for i in range(n):
        commit(L, log, p=p)
        if i < len(vetoes):
            veto(L, log, p=vetoes[i])
    ender(L, log, "wall")


def fresh(tmp: str, name: str, stored: float | None = None):
    path = os.path.join(tmp, f"{name}.json")
    if stored is None:
        if os.path.exists(path):
            os.remove(path)
    else:
        with open(path, "w") as fh:
            json.dump({"offset": stored}, fh)
    return eag.Learner(path=path), path


# -- the tests ----------------------------------------------------------------

def moves_on_a_cutoff(tmp: str) -> None:
    print(f"\n{BOLD}it moves on a recorded cut-off row{OFF}")
    L, _ = fresh(tmp, "raise")
    log = Log()
    check(L.offset == 0.0, "a first session opens at no opinion at all")

    commit(L, log, p=0.83)
    cutoff(L, log)
    check(abs(L.offset - eag.STEP) < 1e-9,
          "one cut-off, one step more patient", f"offset={L.offset}")
    check(L.raises == 1, "and it is counted as a raise", f"{L.raises}")
    row = log.last("raised")
    check(row is not None and abs(row["prob"] - 0.83) < 1e-9,
          "the turn log says which commit it indicted", str(row))

    # Compounding, exempt from any cap, and past the band on purpose.
    for _ in range(3):
        commit(L, log, p=0.99)
        cutoff(L, log)
    check(L.offset > eag.BAND * eag.STEP + 1e-9,
          "repeated cut-offs compound PAST the ±2-step band — §2.12.4's one "
          "exception, because being patient never cuts the user off",
          f"offset={L.offset} band={eag.BAND * eag.STEP}")
    ceiling = round(eag.MAX - CFG.SMART_TURN_EAGERNESS, 3)
    check(abs(L.offset - ceiling) < 1e-9,
          "...and stops dead at MAX, which is the one bound it may not pass",
          f"offset={L.offset} ceiling={ceiling}")


def does_not_move_on_an_instructed_set(tmp: str) -> None:
    print(f"\n{BOLD}it does NOT move on an instructed set{OFF}  "
          f"{DIM}the half that matters{OFF}")
    # The singleton, because this is the one test that goes through the
    # module-level `bar()` the gate calls — a second Learner would let the
    # test pass while the real read path looked at a different number.
    L = eag.reset_learner(path=os.path.join(tmp, "instructed.json"))
    log = Log()
    commit(L, log, p=0.83)
    cutoff(L, log)
    learned = L.offset
    check(learned > 0, "precondition: the learner has an opinion", str(learned))

    was = CFG.SMART_TURN_EAGERNESS
    try:
        after = eag.apply(0.9)
        check(CFG.SMART_TURN_EAGERNESS == 0.9 and after == 0.9,
              "the slider writes the centre, exactly as before",
              str(CFG.SMART_TURN_EAGERNESS))
        check(L.offset == learned,
              "the instructed set does not touch the learned offset — they "
              "are two numbers and they stay two numbers", str(L.offset))
        CFG.EAGERNESS_ADAPT = True
        check(abs(eag.bar() - round(0.9 + learned, 3)) < 1e-9,
              "the live bar is centre + offset, so the user's set IS felt",
              f"bar={eag.bar()}")
        # ...and the reverse: the user can wind the centre back down and the
        # learner's opinion goes with it rather than pinning the bar.
        eag.apply(0.7)
        check(abs(eag.bar() - round(0.7 + learned, 3)) < 1e-9,
              "winding the centre down moves the bar down with it",
              f"bar={eag.bar()}")
    finally:
        CFG.EAGERNESS_ADAPT = False
        CFG.SMART_TURN_EAGERNESS = was


def the_loop_never_writes_the_centre(tmp: str) -> None:
    print(f"\n{BOLD}nothing in the loop ever writes the centre{OFF}")
    L, _ = fresh(tmp, "centre")
    log = Log()
    before = CFG.SMART_TURN_EAGERNESS
    for _ in range(3):
        commit(L, log, p=0.83)
        cutoff(L, log)
    # Held pauses high enough to clear the candidate from up here (the three
    # cut-offs put the bar at 0.95), so this drive really does exercise both
    # directions rather than only the loud one.
    clean_window(L, log, vetoes=[0.92] * 6)
    clean_window(L, log, vetoes=[0.92] * 6)
    check(L.raises == 3 and L.lowers == 2,
          "the drive really did move it both ways",
          f"raises={L.raises} lowers={L.lowers}")
    check(CFG.SMART_TURN_EAGERNESS == before,
          "after raises, replays and lowerings, CFG.SMART_TURN_EAGERNESS is "
          "the number it started as",
          f"{before} → {CFG.SMART_TURN_EAGERNESS}")
    check(L.offset != 0.0,
          "...and the learner did move something, so that was not vacuous",
          f"offset={L.offset}")


def attribution(tmp: str) -> None:
    print(f"\n{BOLD}a cut-off only indicts a commit THIS bar made{OFF}")
    for label, setup in (
        ("the wall ended that turn",
         lambda L, log: (commit(L, log), ender(L, log, "wall"))),
        ("a skip ended it — the model was never asked",
         lambda L, log: (commit(L, log), ender(L, log, "skip"))),
        ("the commit was made at the EARLY bar, a constant this does not own",
         lambda L, log: commit(L, log, p=0.94, at=0.92, early=True)),
        ("the commit was hysteresis-raised, likewise",
         lambda L, log: commit(L, log, p=0.94, at=0.92, hysteresis=True)),
        ("nothing at all preceded it",
         lambda L, log: None),
    ):
        L, _ = fresh(tmp, "attr")
        log = Log()
        setup(L, log)
        cutoff(L, log)
        check(L.offset == 0.0 and L.raises == 0,
              f"no raise when {label}", f"offset={L.offset}")
        check("not-attributable" in log.verdicts(),
              f"...and the turn log records that it declined ({label})",
              str(log.verdicts()))

    # The control: the same cut-off, after a plain-bar commit, DOES raise.
    L, _ = fresh(tmp, "attr-control")
    log = Log()
    commit(L, log, p=0.83)
    cutoff(L, log)
    check(L.raises == 1,
          "control: the identical row after a plain-bar commit does raise",
          f"raises={L.raises}")


def the_replay_refuses_when_it_has_learned_nothing(tmp: str) -> None:
    print(f"\n{BOLD}a replay with no separating power reports instead of "
          f"moving{OFF}")
    L, _ = fresh(tmp, "nopower")
    log = Log()
    # Twenty clean commits, every one of them far above the bar, and not a
    # single held pause anywhere near it. One step lower decides all twenty
    # exactly the same way, so the step buys nothing.
    clean_window(L, log, p=0.99)
    check(L.replays == 1, "the replay ran", f"replays={L.replays}")
    check(L.offset == 0.0 and L.lowers == 0,
          "the bar did NOT move", f"offset={L.offset}")
    check("no-separating-power" in log.verdicts(),
          "and the result is in the turn log, which is the whole point — the "
          "finding is that the bar has no authority here, not that nothing "
          "happened", str(log.verdicts()))
    row = log.last("no-separating-power")
    check(row is not None and row["commits"] == eag.WINDOW
          and row["gained"] == 0 and row["lost"] == 0,
          "the row carries the numbers behind the verdict, per platform",
          str(row))
    check(row is not None and row["live"] is False,
          "and says whether the offset was even live when it decided",
          str(row))


def the_replay_lowers_when_it_has(tmp: str) -> None:
    print(f"\n{BOLD}...and lowers, one step per window, when it has{OFF}")
    L, _ = fresh(tmp, "lower")
    log = Log()
    # Held pauses at 0.78: above the candidate bar (0.75), below the live one
    # (0.80). These are exactly the pauses a step down would have released.
    clean_window(L, log, vetoes=[0.78] * 5)
    check(abs(L.offset + eag.STEP) < 1e-9 and L.lowers == 1,
          "one step down, earned over a full window",
          f"offset={L.offset}")
    row = log.last("lowered")
    check(row is not None and row["gained"] == 5 and row["lost"] == 0,
          "the row says what the step bought: five pauses released sooner",
          str(row))

    # The rate cap: most of another window is not another step.
    before = L.offset
    clean_window(L, log, n=eag.WINDOW - 2, vetoes=[0.72] * 5)
    check(L.offset == before and L.lowers == 1,
          "a partial window buys nothing — one step per N, not one per "
          "clean commit", f"offset={L.offset}")

    # Down to the band floor and no further.
    L2, _ = fresh(tmp, "floor")
    log2 = Log()
    for _ in range(4):
        clean_window(L2, log2, vetoes=[0.78] * 5)
    check(abs(L2.offset + eag.BAND * eag.STEP) < 1e-9,
          "four qualifying windows stop at the ±2-step band floor — downward "
          "the band binds, unlike upward", f"offset={L2.offset}")
    check("at-the-band-floor" in log2.verdicts(),
          "...and says so rather than silently no-opping",
          str(log2.verdicts()))


def the_replay_refuses_on_mixed_evidence(tmp: str) -> None:
    print(f"\n{BOLD}...and refuses when the candidate would have cost a "
          f"commit{OFF}")
    L, _ = fresh(tmp, "lost")
    log = Log()
    for i in range(eag.WINDOW):
        # One commit in the window was made at a lower bar than the candidate
        # — the user moved the slider mid-window. Lowering to 0.75 would have lost
        # it, so the window is not evidence for lowering.
        commit(L, log, p=0.72 if i == 3 else 0.99, at=0.70 if i == 3 else None)
        veto(L, log, p=0.78)
    ender(L, log, "wall")
    check(L.offset == 0.0 and L.lowers == 0,
          "no step, even though five held pauses would have been released",
          f"offset={L.offset}")
    check("commits-would-be-lost" in log.verdicts(),
          "and the reason is named in the log", str(log.verdicts()))


def a_cutoff_spends_the_evidence(tmp: str) -> None:
    print(f"\n{BOLD}a cut-off resets the way down{OFF}")
    L, _ = fresh(tmp, "reset")
    log = Log()
    for _ in range(eag.WINDOW - 1):
        commit(L, log, p=0.99)
        veto(L, log, p=0.78)
    cutoff(L, log)          # indicts the last commit, still pending
    check(L.raises == 1, "the cut-off landed", f"raises={L.raises}")
    check(L.replays == 0, "no replay had run yet", f"replays={L.replays}")
    for _ in range(eag.WINDOW - 1):
        commit(L, log, p=0.99)
        veto(L, log, p=0.78)
    ender(L, log, "wall")
    check(L.replays == 0,
          "and the near-complete window before it is gone: the way down is "
          "earned again from scratch", f"replays={L.replays}")


def across_sessions(tmp: str) -> None:
    print(f"\n{BOLD}across sessions, with a ±1-step start clamp{OFF}")
    L, path = fresh(tmp, "persist")
    log = Log()
    commit(L, log, p=0.83)
    cutoff(L, log)
    check(os.path.exists(path), "the offset reached disk")
    with open(path) as fh:
        check(abs(json.load(fh)["offset"] - eag.STEP) < 1e-9,
              "...as the number it learned")

    again = eag.Learner(path=path)
    check(abs(again.offset - eag.STEP) < 1e-9,
          "one step comes back next session", f"offset={again.offset}")

    L3, _ = fresh(tmp, "drifted", stored=0.15)
    check(abs(L3.offset - eag.START_BAND * eag.STEP) < 1e-9,
          "three steps do NOT — a bad evening is clamped back to one step at "
          "the start of the next session", f"offset={L3.offset}")

    L4, _ = fresh(tmp, "garbage")
    with open(os.path.join(tmp, "garbage.json"), "w") as fh:
        fh.write("not json at all")
    L4 = eag.Learner(path=os.path.join(tmp, "garbage.json"))
    check(L4.offset == 0.0, "an unreadable file is a first session, not a "
          "crash", f"offset={L4.offset}")

    was = CFG.INCOGNITO
    CFG.INCOGNITO = True
    try:
        L5, p5 = fresh(tmp, "incognito")
        log5 = Log()
        commit(L5, log5, p=0.83)
        cutoff(L5, log5)
        check(abs(L5.offset - eag.STEP) < 1e-9,
              "incognito still learns within the session", f"{L5.offset}")
        check(not os.path.exists(p5),
              "...and leaves nothing behind — state/16", p5)
    finally:
        CFG.INCOGNITO = was


def the_gate_reads_the_pair(tmp: str) -> None:
    print(f"\n{BOLD}what floor.commit_threshold actually reads{OFF}")
    was_centre, was_adapt = CFG.SMART_TURN_EAGERNESS, CFG.EAGERNESS_ADAPT
    try:
        CFG.SMART_TURN_EAGERNESS = 0.8
        L = eag.reset_learner(path=os.path.join(tmp, "gate.json"))
        log = Log()
        commit(L, log, p=0.83)
        cutoff(L, log)

        CFG.EAGERNESS_ADAPT = False
        check(eag.bar() == 0.8,
              "with the learner not live, the bar is the centre bit-for-bit "
              "— every existing expectation about this number is unchanged",
              str(eag.bar()))
        check(floor.commit_threshold(floor_met=True, recent_veto=False) == 0.8,
              "and so is the gate's", str(floor.commit_threshold(
                  floor_met=True, recent_veto=False)))
        check(L.offset > 0,
              "...while the learner goes on observing and reporting, which is "
              "what makes the shadow rows worth reading", f"{L.offset}")

        CFG.EAGERNESS_ADAPT = True
        check(abs(eag.bar() - 0.85) < 1e-9,
              "switched on, the bar is centre + offset", str(eag.bar()))
        check(abs(floor.commit_threshold(floor_met=True, recent_veto=False)
                  - 0.85) < 1e-9,
              "and the gate reads that, not CFG",
              str(floor.commit_threshold(floor_met=True, recent_veto=False)))
        check(floor.commit_threshold(floor_met=False, recent_veto=False)
              == CFG.SMART_TURN_EAGERNESS_EARLY,
              "the EARLY bar is untouched by this offset — a different "
              "constant, not this one's business")

        # An instructed centre outside the learner's own range is the user's, and
        # the learner's clamp does not get to drag it back.
        CFG.SMART_TURN_EAGERNESS = 0.99
        eag.reset_learner(path=os.path.join(tmp, "gate2.json"))
        check(eag.bar() == 0.99,
              "a centre the user set above MAX is still the bar — the learner is "
              "bounded, the user's instruction is not", str(eag.bar()))
    finally:
        CFG.SMART_TURN_EAGERNESS, CFG.EAGERNESS_ADAPT = was_centre, was_adapt
        eag.reset_learner(path=os.path.join(tmp, "gate-final.json"))


def every_replay_reports(tmp: str) -> None:
    print(f"\n{BOLD}no replay is silent{OFF}")
    L, _ = fresh(tmp, "reports")
    log = Log()
    for _ in range(5):
        clean_window(L, log, vetoes=[0.78, 0.60, 0.99])
    verdicts = [v for v in log.verdicts()
                if v in ("lowered", "no-separating-power",
                         "commits-would-be-lost", "at-the-band-floor")]
    check(L.replays == len(verdicts) and L.replays == 5,
          "five windows, five replays, five rows — a replay that decided "
          "nothing still says so",
          f"replays={L.replays} rows={len(verdicts)}")


def main() -> int:
    print(f"\n{BOLD}the eagerness learner — design §2.12.4, T2b.2{OFF}")
    was = (CFG.SMART_TURN_EAGERNESS, CFG.EAGERNESS_ADAPT, CFG.INCOGNITO)
    CFG.SMART_TURN_EAGERNESS = eag.DEFAULT
    CFG.EAGERNESS_ADAPT = False
    CFG.INCOGNITO = False
    try:
        with tempfile.TemporaryDirectory(prefix="eagerness-") as tmp:
            moves_on_a_cutoff(tmp)
            does_not_move_on_an_instructed_set(tmp)
            the_loop_never_writes_the_centre(tmp)
            attribution(tmp)
            the_replay_refuses_when_it_has_learned_nothing(tmp)
            the_replay_lowers_when_it_has(tmp)
            the_replay_refuses_on_mixed_evidence(tmp)
            a_cutoff_spends_the_evidence(tmp)
            across_sessions(tmp)
            the_gate_reads_the_pair(tmp)
            every_replay_reports(tmp)
    finally:
        (CFG.SMART_TURN_EAGERNESS, CFG.EAGERNESS_ADAPT,
         CFG.INCOGNITO) = was

    print()
    if FAILS:
        for f in FAILS:
            print(f"  {RED}✗{OFF} {f}")
        return 1
    print(f"  {BOLD}the offset moves on a cut-off, holds on an instructed "
          f"set, and reports when it has learned nothing{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
