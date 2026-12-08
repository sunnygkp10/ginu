"""How long a `/remote` session runs, in the words someone actually says.

remote-build-plan.md remote/9, ruling 4: there is **no default duration** —
"a whole day out of habit" is exactly the failure mode a default invites for
a credential that opens the mic to a phone — and a bare `/remote` gets
usage, never a guess. This module is the parser for the one thing `/remote`
and the `remote open` verb both require you to say explicitly.

Pure and clock-free, like `vori/remote/lifecycle.py`: no `CFG` import, no
I/O. The caller (the controller, or a test) passes the bounds in, so the
same parser that rejects "45 seconds" today keeps working unchanged if
`CFG.REMOTE_MIN_DURATION_S`/`MAX_DURATION_S` are ever widened by an admin
who edited config rather than someone who just typed a bigger number.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_WORD_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
}
_MINUTE_WORDS = {"m", "min", "mins", "minute", "minutes"}
_HOUR_WORDS = {"h", "hr", "hrs", "hour", "hours"}

_COMPACT_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*([a-z]+)$")

USAGE = 'say how long — e.g. "45m", "2h", "90 minutes", "two hours"'


@dataclass(frozen=True)
class DurationError:
    """A duration that didn't parse, or parsed outside the accepted range —
    a value, not an exception, same posture as `RemoteClientError`: nothing
    a spoken or typed duration can trigger should ever raise past this
    module."""

    message: str


def parse_duration(
    text: str, min_seconds: int, max_seconds: int
) -> tuple[int, None] | tuple[None, DurationError]:
    """`"45m"` / `"2h"` / `"90 minutes"` / `"two hours"` (word-numbers one
    through twelve, in either order relative to the unit) -> whole seconds,
    or a `DurationError` naming why not. Bounds are inclusive.
    """
    raw = (text or "").strip().lower()
    if not raw:
        return None, DurationError(USAGE)

    m = _COMPACT_RE.match(raw)
    if m:
        number, unit = m.group(1), m.group(2)
    else:
        parts = raw.split()
        if len(parts) != 2:
            return None, DurationError(
                f"couldn't parse a duration from {text!r} — {USAGE}")
        number, unit = parts
        if number in _WORD_NUMBERS:
            number = str(_WORD_NUMBERS[number])
        elif unit in _WORD_NUMBERS:
            # the other order — "hours two" rather than "two hours"
            number, unit = str(_WORD_NUMBERS[unit]), number

    try:
        value = float(number)
    except ValueError:
        return None, DurationError(
            f"couldn't parse a duration from {text!r} — {USAGE}")

    if unit in _MINUTE_WORDS:
        seconds = value * 60
    elif unit in _HOUR_WORDS:
        seconds = value * 3600
    else:
        return None, DurationError(
            f"unknown duration unit {unit!r} — use minutes or hours")

    seconds = int(round(seconds))
    if seconds < min_seconds or seconds > max_seconds:
        return None, DurationError(
            f"remote sessions run {format_duration(min_seconds)} to "
            f"{format_duration(max_seconds)} — that needs a settings "
            f"override, not a duration you can type here")
    return seconds, None


def format_duration(seconds: int) -> str:
    """The reverse direction, for confirmations and the range in an error —
    `"20 minutes"`, `"2 hours"`, `"2 hours 30 minutes"`."""
    total_minutes = round(seconds / 60)
    hours, minutes = divmod(total_minutes, 60)
    parts = []
    if hours:
        parts.append(f"{hours} hour" + ("" if hours == 1 else "s"))
    if minutes or not parts:
        parts.append(f"{minutes} minute" + ("" if minutes == 1 else "s"))
    return " ".join(parts)
