#!/usr/bin/env python3
"""Replay the recorded wall firings. Does the measured term actually move?

T2b.3's done-condition has three parts. `scripts/test_wall.py` holds two of
them — the `max()` takes the adaptive absolute term, and
`SMART_TURN_WALL_FLOORS` is not read from anything adaptive. This file is the
third: **a replay of the recorded firings moves it downward.**
A directional assertion over a synthetic sequence would not close that. The
claim behind the whole task is about the user's silences on THIS machine — 272
firings sitting in 839 seconds of dead air — so the sequence has to come
out of `~/.vori/turn-log.jsonl` or it is not evidence of anything.

    python scripts/test_wall_replay.py                 # the real log
    python scripts/test_wall_replay.py <path-to-log>   # a specific one

## Reconstructing a firing from the log

A `wall` row carries the silence it fired at and the floor at the time. What
it does not carry is where the last veto landed, which is where the dead air
starts being counted — so each `wall` row is paired with the `veto` row
before it, by the note's own method: compare wall-clock elapsed against
silence gained, and call the pause unbroken when the two agree. Slack near
zero means the silence ran from the veto to the wall with no speech in it.
On the 17 816-row log that stands at 783 of 814 firings, independently
reproducing the note's 253 of 272 (93%) on three times the rows rather than
assuming it. The counts are printed, so a drifted log shows up as a changed
number instead of a silent pass.

## It is a counterfactual, not a re-run

The log spans both the `SMART_TURN_WALL_FLOORS = 3.0` era and the 2.0 one,
with a fixed 2500 ms throughout. The replay does NOT re-use the silence the
log recorded — it would be measuring the old config if it did. It asks,
for each firing's floor and veto point, where the wall would be TODAY — both
halves recomputed from the live config and the live estimate — and feeds the
dead air that wall would have cost. So the trace is what these turns would do
to the estimate now, which is the only question worth asking of it.

## Two controls, because a number that only goes down is easy to fake

- every firing forced onto the relative half: the estimate must not move at
  all, which is the attributability rule as behaviour;
- the target percentile moved from p25 to p75, and two other knobs nudged:
  each trace must differ, or this file is a green light wired to nothing.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.config import CFG                           # noqa: E402
from vori.wall import Wall                            # noqa: E402

BOLD, RED, GREEN, DIM = "\033[1m", "\033[31m", "\033[32m", "\033[2m"
OFF = "\033[0m"
FAILS: list[str] = []

TURN_ENDERS = frozenset({"commit", "wall", "cap", "skip", "hold-wall"})
#: How far wall-clock elapsed may disagree with silence gained and the pause
#: still count as one unbroken run. The note's method; 500 ms is generous
#: against a 32 ms frame and a log line written after the decision.
SLACK_MS = 500.0
FRAME_MS = CFG.VAD_FRAME * 1000 / CFG.SAMPLE_RATE


def check(ok: bool, what: str) -> None:
    print(f"  {GREEN}✓{OFF} {what}" if ok else f"  {RED}✗{OFF} {what}")
    if not ok:
        FAILS.append(what)


def read_log(path: str) -> list[dict]:
    rows = []
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except Exception:
                continue        # a half-written last line is not a failure
    return rows


def firings(rows: list[dict]) -> tuple[list[tuple[float, float]], dict]:
    """Every `wall` row, as `(floor_ms, veto_silence_ms)`, plus the counts.

    `veto_silence_ms` is 0.0 for a firing with no usable veto behind it —
    either none at all, or one the slack test says was closed by speech. Both
    are kept rather than dropped, because "the gate refuses to learn from
    this one" is a property worth exercising on real rows.
    """
    out: list[tuple[float, float]] = []
    stats = {"wall rows": 0, "unbroken": 0, "the user spoke in between": 0,
             "no preceding veto": 0}
    veto: dict | None = None
    for row in rows:
        outcome = row.get("outcome")
        if outcome == "veto":
            veto = row
            continue
        if outcome not in TURN_ENDERS:
            continue
        if outcome == "wall":
            stats["wall rows"] += 1
            floor_ms = float(row.get("floor_ms") or 0.0)
            silence = float(row.get("silence_ms") or 0.0)
            held = 0.0
            if veto is None:
                stats["no preceding veto"] += 1
            else:
                gained = silence - float(veto.get("silence_ms") or 0.0)
                elapsed = (float(row.get("ts") or 0.0)
                           - float(veto.get("ts") or 0.0)) * 1000
                if gained > 0 and abs(elapsed - gained) <= SLACK_MS:
                    stats["unbroken"] += 1
                    held = float(veto.get("silence_ms") or 0.0)
                else:
                    stats["the user spoke in between"] += 1
            if floor_ms > 0:
                out.append((floor_ms, held))
        veto = None
    return out, stats


def replay(pairs: list[tuple[float, float]], *,
           force_relative: bool = False) -> list[float]:
    """Drive a cold `Wall` through the firings. Returns the value after each.

    Both halves of the `max()` are recomputed here exactly as `ears.py`
    computes them — that duplication is the point, not an oversight: this is
    a counterfactual, so it must be able to ask where the wall WOULD have
    been rather than read where it was.
    """
    w = Wall(prior_path="")
    trace = [w.ms]
    for floor_ms, veto_ms in pairs:
        floor_frames = CFG.frames_for_ms(int(floor_ms))
        wall_abs = w.frames
        wall_rel = int(floor_frames * CFG.SMART_TURN_WALL_FLOORS)
        wall = max(wall_abs, wall_rel)
        silence_ms = wall * FRAME_MS
        # A veto the new wall would have overtaken never happened: the turn
        # would have ended before the model was asked that second time, so
        # there is nothing to measure the dead air from.
        held = veto_ms if 0 < veto_ms < silence_ms else 0.0
        w.observe_firing(
            silence_ms=silence_ms, veto_silence_ms=held,
            absolute_bound=False if force_relative else wall_abs >= wall_rel)
        trace.append(w.ms)
    return trace


def main() -> int:
    CFG.SMART_TURN_WALL_ADAPTIVE = True
    CFG.INCOGNITO = True            # nothing this run learns reaches disk

    argv_path = sys.argv[1] if len(sys.argv) > 1 else None
    log_path = os.path.expanduser(
        argv_path or os.environ.get("VORI_TURN_LOG") or CFG.TURN_LOG_PATH)

    print(f"\n{BOLD}replaying the recorded wall firings{OFF}")
    print(f"{DIM}design §2.12.5 — the measured absolute term must move "
          f"DOWNWARD on this data{OFF}")

    if not os.path.exists(log_path):
        print(f"\n  {BOLD}no turn log at {log_path}{OFF}")
        print("  This IS the T2b.3 done-condition and it is NOT met by this")
        print("  run. There is nothing honest to substitute — a synthetic")
        print("  descent would only prove that a low percentile is low. Run")
        print("  this on a machine with a real ~/.vori/turn-log.jsonl, or")
        print("  point it at one:")
        print("      python scripts/test_wall_replay.py /path/to/log.jsonl")
        return 1

    rows = read_log(log_path)
    pairs, stats = firings(rows)
    print(f"\nlog {log_path}\n    {len(rows)} rows")
    print("    " + "  ".join(f"{k} {v}" for k, v in stats.items()))

    if not pairs:
        check(False, "the log holds no wall firings with a floor recorded — "
                     "nothing to replay")
        return 1
    share = stats["unbroken"] / max(1, stats["wall rows"])
    check(share > 0.75,
          f"{stats['unbroken']} of {stats['wall rows']} firings ({share:.0%}) "
          f"ran unbroken from the last veto to the wall — independently "
          f"reproducing the note's 253 of 272 (93%) on a longer log, which is "
          f"what makes the dead air below a real measurement")
    # The RAISE signal is not replayable from here, and saying so is better
    # than a proxy that looks like one. It was measured off
    # `_await_continuation`'s `held` in the transcript; the turn log has no
    # field for "the user started talking again", and the nearest thing to one —
    # the next gate row's timestamp — fires on 72% of walls because the next
    # row belongs to the next turn's first pause, not to a resumption. So
    # the raise path is asserted as a unit property in scripts/test_wall.py
    # §4 and is deliberately absent here.
    print(f"  {DIM}·{OFF} the raise signal has no field in this log and is "
          f"not replayed — see scripts/test_wall.py §4")

    # -- the trace ------------------------------------------------------------
    trace = replay(pairs)
    start, end = trace[0], trace[-1]
    steps = [b - a for a, b in zip(trace, trace[1:]) if b != a]
    lo, hi = CFG.SMART_TURN_WALL_MIN_MS, CFG.SMART_TURN_WALL_MAX_MS
    print(f"\n{BOLD}{len(pairs)} firings{OFF}  start {start:.0f}ms  "
          f"end {end:.0f}ms  moves {len(steps)}  "
          f"lowest {min(trace):.0f}ms  highest {max(trace):.0f}ms")

    check(end < start,
          f"the measured term moved DOWNWARD over the recorded firings: "
          f"{start:.0f}ms → {end:.0f}ms ({start - end:.0f}ms off the wall "
          f"every time the absolute half is the binding one)")
    check(len(steps) >= 5,
          f"and it moved {len(steps)} times, not once — a single step would "
          f"be an artefact of where the range starts")
    check(all(lo - 1e-9 <= v <= hi + 1e-9 for v in trace),
          f"every value in the trace stayed inside [{lo}, {hi}]")
    check(all(abs(s) <= CFG.SMART_TURN_WALL_MAX_DRIFT_MS + 1e-9 for s in steps),
          f"no single firing moved it more than "
          f"{CFG.SMART_TURN_WALL_MAX_DRIFT_MS}ms — the drift cap held in both "
          f"directions across the whole log")

    # -- control 1: the attributability rule, on real rows --------------------
    print(f"\n{BOLD}and it refuses to learn from the half it does not "
          f"own{OFF}")
    relative = replay(pairs, force_relative=True)
    check(len(set(relative)) == 1 and relative[-1] == start,
          f"the same {len(pairs)} firings, every one of them set by "
          f"floor × SMART_TURN_WALL_FLOORS, moved the absolute term 0ms — a "
          f"wall the FLOOR chose measures the floor's generosity, and "
          f"folding it in here is the coupling this task exists to prevent")

    # -- control 2: the harness can go red ------------------------------------
    print(f"\n{BOLD}and the comparison can see a difference{OFF}")
    for name, value, why in (
        ("SMART_TURN_WALL_PERCENTILE", 75.0,
         "the target percentile from p25 to p75"),
        ("SMART_TURN_WALL_MAX_DRIFT_MS", CFG.SMART_TURN_WALL_MAX_DRIFT_MS + 1,
         "the drift cap by 1ms"),
        ("SMART_TURN_WALL_MIN_FIRINGS", CFG.SMART_TURN_WALL_MIN_FIRINGS + 1,
         "how many firings it waits for"),
    ):
        original = getattr(CFG, name)
        setattr(CFG, name, value)
        try:
            nudged = replay(pairs)
        finally:
            setattr(CFG, name, original)
        if nudged == trace:
            check(False, f"nudging {why} changed nothing the trace could see "
                         f"— this file cannot go red, so its green means "
                         f"nothing")
        else:
            check(True, f"{why}: caught")

    print()
    if FAILS:
        print(f"  {BOLD}{len(FAILS)} failed{OFF}")
        return 1
    print(f"  {BOLD}on the user's own turn log the wall's absolute term comes down "
          f"{start - end:.0f}ms, and only ever on firings it caused{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
