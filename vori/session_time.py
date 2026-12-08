"""How long the current session has been open, and how that adds up by day.

Two different questions, two different answers:

- **The live bar figure** ("up 2h 14m") is this process's own clock: wall
  time since construction (`session.py`'s `_session_started_at`), minus
  whatever `wakeup.py` measured the machine as having been asleep in
  between. It does not try to detect quiet-but-awake stretches — an ambient
  bar figure that jumps backward or resets while the terminal is sitting
  right there open would read as broken, not honest. Sleep is the one gap
  this process already has hard evidence for (the same divergence watcher
  that recovers the bridge), so it's the one gap subtracted out live.

- **The historical report** ("10h today, 12h yesterday") has no such live
  evidence to lean on — it is reconstructed after the fact from
  `~/.vori/turn-log.jsonl`, which already records a wall-clock timestamp for
  every turn-taking decision, all session long, with no extra logging added
  for this. A "session" there is defined the way analytics tools define one:
  a maximal run of activity with no gap wider than `SESSION_GAP_S` between
  consecutive events. That single rule covers both cases
  at once — an idle stretch and a sleeping laptop produce the exact
  same signature in the log (a gap), and both mean the same thing: vori
  wasn't being used. Nothing here needs to tell those two apart.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, tzinfo

SESSION_GAP_S = 30 * 60


def format_hm(seconds: float) -> str:
    """`8130.0` -> `"2h 15m"`; under an hour, minutes alone -> `"15m"`."""
    total_minutes = int(max(0.0, seconds) // 60)
    hours, minutes = divmod(total_minutes, 60)
    return f"{hours}h {minutes}m" if hours else f"{minutes}m"


def live_elapsed(started_at: float, sleep_accum: float, now: float) -> float:
    """Wall-clock seconds this session has been open, sleep time excluded."""
    return max(0.0, now - started_at - sleep_accum)


def cluster_sessions(
    timestamps: list[float], gap_s: float = SESSION_GAP_S
) -> list[tuple[float, float]]:
    """Group event timestamps into sessions: (start, end) tuples, start-sorted.

    A session is a maximal run of events with no gap wider than `gap_s`
    between consecutive ones.
    """
    ts = sorted(timestamps)
    if not ts:
        return []
    sessions = []
    start = prev = ts[0]
    for t in ts[1:]:
        if t - prev > gap_s:
            sessions.append((start, prev))
            start = t
        prev = t
    sessions.append((start, prev))
    return sessions


def day_totals(
    sessions: list[tuple[float, float]], tz: tzinfo | None = None
) -> dict[str, float]:
    """Seconds of session time per local calendar date (`" "` keys).

    A session that crosses midnight is split at the boundary so each half is
    credited to the day it actually happened in.
    """
    totals: dict[str, float] = {}
    for start, end in sessions:
        cur = start
        while cur < end:
            day_start = datetime.fromtimestamp(cur, tz=tz).replace(
                hour=0, minute=0, second=0, microsecond=0)
            next_midnight = (day_start + timedelta(days=1)).timestamp()
            slice_end = min(end, next_midnight)
            key = day_start.strftime("%Y-%m-%d")
            totals[key] = totals.get(key, 0.0) + (slice_end - cur)
            cur = slice_end
    return totals


def read_timestamps(path: str) -> list[float]:
    """The `ts` field of every well-formed JSONL row in `path`."""
    out: list[float] = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(float(json.loads(line)["ts"]))
                except (json.JSONDecodeError, KeyError, TypeError, ValueError):
                    continue
    except FileNotFoundError:
        pass
    return out


def report(
    path: str, gap_s: float = SESSION_GAP_S, tz: tzinfo | None = None
) -> dict[str, str]:
    """`{"2026-01-02": "3h 40m", "2026-01-01": "10h 5m", ...}`, newest first."""
    sessions = cluster_sessions(read_timestamps(path), gap_s)
    totals = day_totals(sessions, tz=tz)
    return {day: format_hm(secs)
            for day, secs in sorted(totals.items(), reverse=True)}
