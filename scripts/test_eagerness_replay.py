#!/usr/bin/env python3
"""What the eagerness learner would have done to a real turn log.

Design §2.12.4 ends on a caveat worth quoting, because this file is how it
stops being an argument:

    "a one-step move of this bar changes few decisions, and the replay in
    the lowering rule will say so numerically. **That is a result, not a
    failure**: if the replay shows the bar has no separating power on this
    platform, the loop reports it in the turn log and the lever that
    matters is the wall."

So this drives `eagerness.Learner` over every row of a real
`~/.vori/turn-log.jsonl`, in order, through the same `observe()` the live
loop is hung off in `TurnModel.log` — not a re-implementation of it — and
prints what it did. Then it asserts the things that would make the printout
a lie.

    python scripts/test_eagerness_replay.py                  # the real log
    python scripts/test_eagerness_replay.py <path-to-log>     # a specific one

## What a replay over a log can and cannot say

It can say what the learner would have DECIDED given the recorded evidence:
which cut-offs it would have taken as its own, how often the counterfactual
found any separating power, where the offset would have ended up. That is
the question §2.12.4 asks.

It cannot say what the SESSION would then have done. The recorded `prob`
values were produced against the bar that was actually in force; had the bar
moved, later turns would have gone differently and the log would not be this
log. Nothing here pretends otherwise — the counterfactual is evaluated
against each row's own recorded bar, which is the honest comparison and the
same one the live rule makes.

## The harness proves it can go red

A replay that cannot disagree with itself is a printout, not a test. After
the numbers, the whole thing is re-run with `WINDOW` and then `BAND` nudged,
and the run FAILS if the summary comes back identical. Where the baseline
never exercised the path a nudge perturbs, that is reported and skipped
rather than quietly counted as a pass.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import eagerness as eag            # noqa: E402
from vori.config import CFG                  # noqa: E402

BOLD, RED, GREEN, DIM, OFF = ("\033[1m", "\033[31m", "\033[32m", "\033[2m",
                              "\033[0m")

#: Rows that end a turn, exactly as `eagerness._ENDERS` has them — repeated
#: here only so the attribution tally below can name which ender preceded an
#: unattributed cut-off, which the learner itself has no reason to keep.
ENDERS = ("commit", "wall", "cap", "skip", "hold-wall")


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


def synthetic_rows() -> list[dict]:
    """The fallback when there is no real log on this machine.

    Deterministic, and labelled everywhere it is used: it keeps this file
    from being a checker that never runs, but it is NOT the done-condition
    and must never be reported as if it were.
    """
    rows: list[dict] = []
    seed = 20260922
    for i in range(3000):
        seed = (seed * 1103515245 + 12345) % (1 << 31)
        r = (seed >> 7) % 1000 / 1000.0
        if r < 0.45:
            rows.append({"outcome": "commit", "prob": 0.80 + r * 0.42,
                         "eagerness": 0.8, "early": False,
                         "hysteresis": False})
        elif r < 0.75:
            rows.append({"outcome": "veto", "prob": r, "eagerness": 0.8,
                         "early": False, "hysteresis": False})
        elif r < 0.82:
            rows.append({"outcome": "wall", "floor_ms": 1180.0})
        elif r < 0.86:
            rows.append({"outcome": "cutoff", "path": "interruption"})
        else:
            rows.append({"outcome": "acoustic", "rms": r})
    return rows


class Report:
    """Collects what the learner reports, instead of a real turn log."""

    def __init__(self) -> None:
        self.rows: list[dict] = []

    def __call__(self, outcome: str, **fields) -> None:
        if outcome == eag.ROW:
            self.rows.append(fields)


def drive(rows: list[dict], tmp: str, tag: str) -> dict:
    """One full pass. Returns everything the assertions and the printout need."""
    path = os.path.join(tmp, f"{tag}.json")
    if os.path.exists(path):
        os.remove(path)
    learner = eag.Learner(path=path)
    report = Report()

    trace: list[float] = []
    moved_without_evidence: list[dict] = []
    unattributed: dict[str, int] = {}
    last_ender = None
    plain_commits = plain_vetoes = other = cutoffs = 0

    for row in rows:
        outcome = row.get("outcome")
        if outcome == "commit" or outcome == "veto":
            if row.get("early") or row.get("hysteresis") \
                    or row.get("prob") is None:
                other += 1
            elif outcome == "commit":
                plain_commits += 1
            else:
                plain_vetoes += 1
        if outcome == "cutoff":
            cutoffs += 1
            key = last_ender or "nothing this log recorded"
            unattributed[key] = unattributed.get(key, 0) + 1
        if outcome in ENDERS:
            # A commit at the EARLY bar is a different ender from a commit
            # at this one, and lumping them would hide the largest bucket
            # of unattributed cut-offs behind the name of the attributed
            # one.
            last_ender = outcome
            if outcome == "commit" and (row.get("early")
                                        or row.get("hysteresis")):
                last_ender = "commit at the EARLY bar"

        before = learner.offset
        seen = len(report.rows)
        learner.observe(outcome, row, log=report)
        after = learner.offset
        # The done-condition's sharpest edge: a verdict that says it learned
        # nothing must have moved nothing. Checked per row, not in aggregate,
        # so one silent move cannot hide behind twenty honest ones.
        for r in report.rows[seen:]:
            if r["verdict"] in ("no-separating-power", "commits-would-be-lost",
                                "at-the-band-floor", "not-attributable"):
                if abs(after - before) > 1e-9:
                    moved_without_evidence.append(
                        {**r, "before": before, "after": after})
        trace.append(after)

    verdicts: dict[str, int] = {}
    for r in report.rows:
        verdicts[r["verdict"]] = verdicts.get(r["verdict"], 0) + 1
    gained = [r["gained"] for r in report.rows if "gained" in r]
    ceiling = round(eag.MAX - CFG.SMART_TURN_EAGERNESS, 3)
    at_ceiling = sum(1 for v in trace if abs(v - ceiling) < 1e-9)
    return {
        "learner": learner, "reports": report.rows, "verdicts": verdicts,
        "trace": trace, "moved_without_evidence": moved_without_evidence,
        "unattributed": {k: v for k, v in unattributed.items()
                         if k != "commit"},
        "plain_commits": plain_commits, "plain_vetoes": plain_vetoes,
        "other_decisions": other, "cutoffs": cutoffs,
        "raises": learner.raises, "lowers": learner.lowers,
        "replays": learner.replays, "final": round(learner.offset, 3),
        "lowest": round(min(trace), 3) if trace else 0.0,
        "highest": round(max(trace), 3) if trace else 0.0,
        "at_ceiling": at_ceiling,
        # The verdict, not `gained == 0`: a window that would have lost a
        # commit also gains nothing, and calling that "no separating power"
        # would report the bar as inert when it was doing work.
        "replays_with_no_power": verdicts.get("no-separating-power", 0),
        "gained_total": sum(gained),
    }


def summary(d: dict) -> tuple:
    """What a nudge has to change for the red-proof to count."""
    return (d["raises"], d["lowers"], d["replays"], d["final"],
            d["lowest"], d["highest"],
            tuple(sorted(d["verdicts"].items())))


def main() -> int:
    fails: list[str] = []
    argv_path = sys.argv[1] if len(sys.argv) > 1 else None
    log_path = os.path.expanduser(
        argv_path or os.environ.get("VORI_TURN_LOG") or CFG.TURN_LOG_PATH)
    real = os.path.exists(log_path)

    print(f"\n{BOLD}the eagerness learner over a real turn log{OFF}")
    print(f"{DIM}design §2.12.4 — what the loop would have decided, and "
          f"whether the bar has any separating power here{OFF}")

    if real:
        rows = read_log(log_path)
        print(f"\nlog {log_path}\n    {len(rows)} rows")
    else:
        rows = synthetic_rows()
        print(f"\n  {BOLD}no turn log at {log_path}{OFF}")
        print("  This is the T2b.2 done-condition and it is NOT met by this")
        print("  run. Falling back to a deterministic synthetic sequence so")
        print("  the checks still run; to close the task properly, point it")
        print("  at a real log:")
        print("      python scripts/test_eagerness_replay.py ~/.vori/turn-log.jsonl")

    was = (CFG.SMART_TURN_EAGERNESS, CFG.EAGERNESS_ADAPT, CFG.INCOGNITO)
    CFG.SMART_TURN_EAGERNESS = eag.DEFAULT
    # Live, because the question is what the offset WOULD do; the rows this
    # writes are marked `live: true` and go to a capturing writer, never to
    # the real log.
    CFG.EAGERNESS_ADAPT = True
    CFG.INCOGNITO = False
    try:
        with tempfile.TemporaryDirectory(prefix="eagerness-replay-") as tmp:
            base = drive(rows, tmp, "base")

            print(f"\n{BOLD}what the log contains{OFF}")
            print(f"  plain-bar commits   {base['plain_commits']}")
            print(f"  plain-bar vetoes    {base['plain_vetoes']}")
            print(f"  early / hysteresis  {base['other_decisions']}   "
                  f"{DIM}judged against SMART_TURN_EAGERNESS_EARLY, not this "
                  f"bar{OFF}")
            print(f"  cut-offs            {base['cutoffs']}, of which "
                  f"{base['raises']} indict a commit this bar made")
            for ender, n in sorted(base["unattributed"].items(),
                                   key=lambda kv: -kv[1]):
                print(f"      {DIM}{n} followed a {ender} — not this "
                      f"number's mistake{OFF}")

            print(f"\n{BOLD}what the learner did{OFF}")
            print(f"  raises {base['raises']}   lowers {base['lowers']}   "
                  f"replays {base['replays']}")
            print(f"  offset  low {base['lowest']:+.2f}  high "
                  f"{base['highest']:+.2f}  final {base['final']:+.2f}  "
                  f"({base['at_ceiling']} rows spent at the ceiling)")
            for verdict, n in sorted(base["verdicts"].items(),
                                     key=lambda kv: -kv[1]):
                print(f"      {verdict:<24} {n}")
            if base["replays"]:
                print(f"  {BOLD}separating power{OFF}: "
                      f"{base['replays_with_no_power']} of {base['replays']} "
                      f"replays found NO decision that one step would have "
                      f"changed; {base['gained_total']} held pauses across "
                      f"all of them would have been released a step sooner")

            print(f"\n{BOLD}and the rules held{OFF}")
            if base["moved_without_evidence"]:
                fails.append(
                    f"{len(base['moved_without_evidence'])} verdicts moved "
                    f"the bar while reporting that they had not — first: "
                    f"{base['moved_without_evidence'][0]}")
                print(f"  {RED}✗{OFF} a verdict that learned nothing moved "
                      f"the bar anyway")
            else:
                print(f"  {GREEN}✓{OFF} every 'no separating power', "
                      f"'commits would be lost', 'at the band floor' and "
                      f"'not attributable' verdict left the bar exactly "
                      f"where it was")

            if len(base["reports"]) != (base["replays"] + base["cutoffs"]):
                # every replay reports once, and so does every cut-off —
                # attributed or not
                fails.append(
                    f"{base['replays']} replays and {base['cutoffs']} "
                    f"cut-offs produced {len(base['reports'])} rows; a "
                    f"decision the loop made with nothing in the log is a "
                    f"decision nobody can check")
                print(f"  {RED}✗{OFF} the loop acted without reporting")
            else:
                print(f"  {GREEN}✓{OFF} every replay and every cut-off left "
                      f"exactly one row in the turn log")

            lo = -eag.BAND * eag.STEP
            hi = round(eag.MAX - CFG.SMART_TURN_EAGERNESS, 3)
            out_of_range = []
            if base["lowest"] < lo - 1e-9:
                out_of_range.append(f"fell to {base['lowest']}, below the "
                                    f"±{eag.BAND}-step band floor {lo}")
            if base["highest"] > hi + 1e-9:
                out_of_range.append(f"rose to {base['highest']}, above MAX "
                                    f"at {hi}")
            if out_of_range:
                fails.extend(f"the offset {o}" for o in out_of_range)
                print(f"  {RED}✗{OFF} the offset left its range: "
                      f"{'; '.join(out_of_range)}")
            else:
                print(f"  {GREEN}✓{OFF} the offset stayed in "
                      f"[{lo:+.2f}, {hi:+.2f}] — the band downward, MAX "
                      f"upward")

            if CFG.SMART_TURN_EAGERNESS != eag.DEFAULT:
                fails.append("the loop wrote CFG.SMART_TURN_EAGERNESS — the "
                             "one thing §2.12.4 says it must never do")
                print(f"  {RED}✗{OFF} the instructed centre moved")
            else:
                print(f"  {GREEN}✓{OFF} the instructed centre is untouched "
                      f"after {len(rows)} rows")

            if real and not base["raises"]:
                fails.append("no cut-off in this log was attributable, so the "
                             "raise path — the whole loud half of the design "
                             "— was never replayed")
            if real and not base["replays"]:
                fails.append("no window ever completed, so the counterfactual "
                             "— the whole quiet half — was never replayed")
            if real and not base["replays_with_no_power"]:
                print(f"  {DIM}·{OFF} no replay in this log came back with "
                      f"zero separating power; that branch is covered by "
                      f"scripts/test_eagerness_learner.py, not here")

            # -- the harness proves it can go red --------------------------
            print(f"\n{BOLD}and the replay can see a difference{OFF}")
            nudges = (
                ("WINDOW", max(3, eag.WINDOW // 4),
                 "a quarter of the window — the way down gets cheaper", None),
                ("BAND", eag.BAND + 3,
                 "a wider band — the floor stops binding",
                 "at-the-band-floor"),
            )
            for name, value, why, needs in nudges:
                if needs is not None and not base["verdicts"].get(needs):
                    print(f"  {DIM}·{OFF} {why}: not exercised by this log "
                          f"({needs} never fired) — skipped rather than "
                          f"passed")
                    continue
                original = getattr(eag, name)
                setattr(eag, name, value)
                try:
                    nudged = drive(rows, tmp, f"red-{name}")
                finally:
                    setattr(eag, name, original)
                if summary(nudged) == summary(base):
                    fails.append(
                        f"nudging {name} changed nothing this replay could "
                        f"see ({why}) — so its green means nothing")
                    print(f"  {RED}✗{OFF} {why}: identical summary")
                else:
                    print(f"  {GREEN}✓{OFF} {why}: caught "
                          f"{DIM}(raises {nudged['raises']}, lowers "
                          f"{nudged['lowers']}, final "
                          f"{nudged['final']:+.2f}){OFF}")
    finally:
        CFG.SMART_TURN_EAGERNESS, CFG.EAGERNESS_ADAPT, CFG.INCOGNITO = was

    print()
    if fails:
        for f in fails:
            print(f"  {RED}✗{OFF} {f}")
        return 1
    if not real:
        print(f"  {BOLD}the learner behaved on a synthetic sequence.{OFF}")
        print("  The real-turn-log replay did not run — see the note above.")
        return 0
    print(f"  {BOLD}the learner ran the whole of a real turn log without "
          f"once writing the number the user set{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
