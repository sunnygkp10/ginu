#!/usr/bin/env python3
"""How long a session lasted, and how that adds up by day.

Pure logic only — clustering, arithmetic, formatting. No mocking any of
`session_time.py` itself: every check calls the real functions with real
timestamps and checks the real return value.

Run:  .venv/bin/python scripts/test_session_time.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import session_time

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def truthy(name: str, got) -> None:
    check(name, bool(got), True)


UTC = timezone.utc


def stamp(y, mo, d, h, mi=0, s=0) -> float:
    return datetime(y, mo, d, h, mi, s, tzinfo=UTC).timestamp()


# ---------------------------------------------------------------------------
print("\n  formatting\n")

check("under an hour is minutes alone", session_time.format_hm(15 * 60), "15m")
check("over an hour carries both", session_time.format_hm(2 * 3600 + 15 * 60),
      "2h 15m")
check("exactly on the hour has 0 minutes", session_time.format_hm(3600), "1h 0m")
check("zero is zero minutes", session_time.format_hm(0), "0m")
check("negative clamps to zero rather than going negative",
      session_time.format_hm(-500), "0m")
check("seconds round down, not up", session_time.format_hm(119), "1m")


# ---------------------------------------------------------------------------
print("\n  the live figure\n")

check("elapsed with no sleep is just wall time",
      session_time.live_elapsed(started_at=1000.0, sleep_accum=0.0, now=1900.0),
      900.0)
check("sleep time is subtracted out",
      session_time.live_elapsed(started_at=1000.0, sleep_accum=600.0, now=1900.0),
      300.0)
check("a session that has slept more than it has been open clamps to zero",
      session_time.live_elapsed(started_at=1000.0, sleep_accum=5000.0, now=1900.0),
      0.0)


# ---------------------------------------------------------------------------
print("\n  clustering events into sessions\n")

check("no events, no sessions", session_time.cluster_sessions([]), [])

check("one event is a zero-length session of itself",
      session_time.cluster_sessions([100.0]), [(100.0, 100.0)])

# Events close together (well inside the gap) are one session.
close = [100.0, 200.0, 400.0, 900.0]
check("tightly packed events are a single session",
      session_time.cluster_sessions(close, gap_s=1800), [(100.0, 900.0)])

# A gap wider than the threshold splits into two sessions.
gapped = [100.0, 200.0, 2200.0, 2300.0]     # 2000s gap between 200 and 2200
check("a gap past the threshold starts a new session",
      session_time.cluster_sessions(gapped, gap_s=1800),
      [(100.0, 200.0), (2200.0, 2300.0)])

# A gap exactly AT the threshold does not split — only strictly past it does.
at_threshold = [100.0, 100.0 + 1800.0]
check("a gap exactly at the threshold stays one session",
      session_time.cluster_sessions(at_threshold, gap_s=1800),
      [(100.0, 1900.0)])
past_threshold = [100.0, 100.0 + 1800.001]
check("one instant past the threshold splits",
      session_time.cluster_sessions(past_threshold, gap_s=1800),
      [(100.0, 100.0), (1900.001, 1900.001)])

# Order in the input must not matter — the log is append-only but nothing
# here should assume it arrives sorted.
check("unsorted input clusters the same as sorted",
      session_time.cluster_sessions([900.0, 100.0, 400.0, 200.0], gap_s=1800),
      [(100.0, 900.0)])

# An idle stretch and a sleeping laptop must look identical to this function
# — both are just "a gap wider than the threshold" with no other signal.
idle_like_sleep = [1000.0, 1000.0 + 3 * 3600]
check("a long silent gap (idle or asleep, indistinguishable) splits either way",
      session_time.cluster_sessions(idle_like_sleep, gap_s=1800),
      [(1000.0, 1000.0), (1000.0 + 3 * 3600, 1000.0 + 3 * 3600)])


# ---------------------------------------------------------------------------
print("\n  totalling by calendar day\n")

# A session entirely within one day.
one_day = [(stamp(2026, 8, 20, 9), stamp(2026, 8, 20, 12))]
check("a same-day session totals to its own length",
      session_time.day_totals(one_day, tz=UTC), {"2026-08-20": 3 * 3600.0})

# Two separate sessions on two different days sum independently.
two_days = [
    (stamp(2026, 8, 19, 9), stamp(2026, 8, 19, 11)),
    (stamp(2026, 8, 20, 14), stamp(2026, 8, 20, 15)),
]
check("separate days are separate totals",
      session_time.day_totals(two_days, tz=UTC),
      {"2026-08-19": 2 * 3600.0, "2026-08-20": 1 * 3600.0})

# A session spanning midnight must be split, each half credited to its own
# day — not dropped, not double counted, not all attributed to one end.
crosses_midnight = [(stamp(2026, 8, 19, 23), stamp(2026, 8, 20, 1))]
totals = session_time.day_totals(crosses_midnight, tz=UTC)
check("the pre-midnight hour goes to the earlier day",
      totals.get("2026-08-19"), 3600.0)
check("the post-midnight hour goes to the later day",
      totals.get("2026-08-20"), 3600.0)
check("nothing else was invented", sorted(totals), ["2026-08-19", "2026-08-20"])

# Two sessions on the same day accumulate rather than overwrite.
same_day_twice = [
    (stamp(2026, 8, 20, 9), stamp(2026, 8, 20, 10)),
    (stamp(2026, 8, 20, 15), stamp(2026, 8, 20, 15, 30)),
]
check("multiple sessions the same day add up",
      session_time.day_totals(same_day_twice, tz=UTC),
      {"2026-08-20": 3600.0 + 1800.0})


# ---------------------------------------------------------------------------
print("\n  reading the log off disk\n")

with tempfile.TemporaryDirectory() as tmp:
    path = os.path.join(tmp, "turn-log.jsonl")

    check("a log that doesn't exist yet reads as empty",
          session_time.read_timestamps(path), [])

    with open(path, "w") as f:
        f.write('{"ts": 100.5, "outcome": "commit"}\n')
        f.write('{"ts": 200.25, "outcome": "cutoff"}\n')
        f.write("\n")                              # a blank line
        f.write("not even json\n")                  # malformed
        f.write('{"outcome": "no timestamp at all"}\n')   # missing ts
        f.write('{"ts": 300.0, "outcome": "veto"}\n')

    check("well-formed rows are read, malformed ones skipped",
          session_time.read_timestamps(path), [100.5, 200.25, 300.0])

    # End-to-end: real file on disk -> sessions -> a day total, exercising
    # the same `report()` the CLI command calls. gap_s=1800 throughout.
    with open(path, "w") as f:
        # Morning burst: five points 30 minutes apart — each gap sits
        # exactly AT the threshold, so this is one 2-hour session.
        for h, mi in [(9, 0), (9, 30), (10, 0), (10, 30), (11, 0)]:
            f.write(f'{{"ts": {stamp(2026, 8, 20, h, mi)}, '
                    f'"outcome": "commit"}}\n')
        # Afternoon burst: three hours after the morning one ends — well
        # past the threshold, so it's a second, separate 1-hour session
        # the same day.
        for h, mi in [(14, 0), (14, 30), (15, 0)]:
            f.write(f'{{"ts": {stamp(2026, 8, 20, h, mi)}, '
                    f'"outcome": "commit"}}\n')
        # Yesterday: two points 30 minutes apart — one half-hour session.
        f.write(f'{{"ts": {stamp(2026, 8, 19, 10, 0)}, "outcome": "commit"}}\n')
        f.write(f'{{"ts": {stamp(2026, 8, 19, 10, 30)}, "outcome": "commit"}}\n')

    result = session_time.report(path, gap_s=1800, tz=UTC)
    check("today's two separate sessions sum into one day total",
          result.get("2026-08-20"), "3h 0m")
    check("yesterday totals separately",
          result.get("2026-08-19"), "30m")
    check("newest day first", list(result)[0], "2026-08-20")


print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
