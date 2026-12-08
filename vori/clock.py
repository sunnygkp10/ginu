"""Two clocks, told apart.

Nearly everything in this codebase that asked "how long has it been?" asked
`time.time()`, and on macOS the wall clock keeps counting while the machine
is asleep. Close the lid for three hours and every elapsed-time calculation
in the process sees three hours land in one instant on wake: the silence
watchdog decides the room has been dead air since lunch, the outbound loop
fires a nudge immediately, every resume deadline has already expired, and
the keep-warm anchor is ancient. Nothing crashes. It just behaves as if a
very long, very quiet conversation had happened, which is worse than
crashing because nobody notices.

So: two clocks, and the choice is made per call site, not per file.

- `now()` — monotonic. **Durations.** How long since the last frame, how
  long the turn has been running, when a deadline expires. Never written to
  disk, never shown as a time of day, never compared against a file mtime.
- `wall()` — the epoch clock. **Timestamps.** Log rows, the rhythm prior
  persisted to disk, task records that outlive the process, anything the
  user reads as a time of day, anything compared with `os.path.getmtime`.

The rule for deciding: if the number would still mean the same thing after
the process restarted, it is a timestamp and belongs on `wall()`. If it only
means anything relative to another reading taken in the same process, it is
a duration and belongs on `now()`.

## What this does NOT fix on its own

`time.monotonic()` on Darwin is `mach_absolute_time()`, which is documented
to stop while the machine is asleep — which is exactly the behaviour that
makes it the right clock here. But that is a platform detail we do not get
to rely on: `CLOCK_MONOTONIC` on other systems keeps counting through
suspend, and then a monotonic anchor is as stale as a wall-clock one.

That is why `wakeup.py` exists alongside this, and why the wake handler
re-anchors the session's clocks explicitly rather than trusting either
behaviour. The two mechanisms cover different halves: monotonic time makes
short sleeps and clock adjustments a non-event without anyone noticing,
and the wake handler makes long ones recoverable. Neither is redundant.
"""
from __future__ import annotations

import time

__all__ = ["now", "wall", "monotonic_survives_sleep"]


def now() -> float:
    """The duration clock. Unaffected by NTP steps and, on macOS, by sleep."""
    return time.monotonic()


def wall() -> float:
    """The timestamp clock. Seconds since the epoch, as everyone means it."""
    return time.time()


def monotonic_survives_sleep() -> bool:
    """Whether `now()` is expected to keep counting across a system sleep.

    Not consulted by the recovery path — the wake handler re-anchors either
    way — but it is the fact that decides whether re-anchoring is belt or
    braces, and a reader of `wakeup.py` will want it written down somewhere.
    """
    import sys

    # Darwin: mach_absolute_time() is suspended with the machine.
    # Linux: CLOCK_MONOTONIC excludes suspend too (CLOCK_BOOTTIME does not).
    # Windows: QueryPerformanceCounter keeps counting through modern standby.
    return sys.platform.startswith("win")
