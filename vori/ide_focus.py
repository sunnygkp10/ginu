"""Where VS Code's focus was, at the moment speech began (design §4.2, T32).

The extension reports `ide_focus {focused, tab, ts}` whenever the window gains
or loses focus and whenever the tab in front changes. The router (T33) asks one
question of this log: *what was true at speech onset?* A glance at the editor
after the first word is not an instruction, so an event stamped after the onset
is never the answer.

Clocks. `ts` is epoch milliseconds, the extension's `Date.now()` — a timestamp,
so it lives on `clock.wall()` (see clock.py). The ears time onsets on the
monotonic clock; `onset_wall()` turns one into the other by the age of the
reading, so both sides of the comparison are wall seconds taken on this machine.
"""
from __future__ import annotations

import math
import threading
from dataclasses import dataclass

from . import clock

_KEEP = 64              # a few seconds of glancing, not a history
_TAB_MAX = 64           # same bound as the extension's TAB_ID_RE


@dataclass(frozen=True)
class FocusEvent:
    focused: bool
    tab: str | None
    ts: float           # wall seconds


class FocusLog:
    def __init__(self) -> None:
        self._events: list[FocusEvent] = []
        self._lock = threading.Lock()

    def record(self, focused, tab, ts_ms, *, received: float | None = None) -> tuple[bool, str]:
        """Take one report. Malformed ones refuse; they are never repaired."""
        if not isinstance(focused, bool):
            return False, "focused must be true or false"
        if tab is not None and not (isinstance(tab, str) and 0 < len(tab) <= _TAB_MAX):
            return False, "that tab id is not one Ginu minted"
        if isinstance(ts_ms, bool) or not isinstance(ts_ms, (int, float)) or not math.isfinite(ts_ms):
            return False, "ts must be epoch milliseconds"
        got = clock.wall() if received is None else received
        # A report cannot come from the future: a skewed extension clock is
        # clamped to the moment it arrived rather than trusted.
        ts = min(ts_ms / 1000.0, got)
        ev = FocusEvent(focused, tab, ts)
        with self._lock:
            self._events.append(ev)
            # Reports can arrive out of order across tab switches; the log is
            # kept in time order, ties in arrival order.
            self._events.sort(key=lambda e: e.ts)
            del self._events[:-_KEEP]
        return True, "noted"

    def at(self, onset_wall: float) -> FocusEvent | None:
        """The last report at or before `onset_wall`, or None if there was none
        (then nothing is known, which the router reads as not focused)."""
        with self._lock:
            before = [e for e in self._events if e.ts <= onset_wall]
        return before[-1] if before else None

    def focused_tab_at(self, onset_wall: float) -> str | None:
        """The tab in front if VS Code had focus at onset, else None."""
        ev = self.at(onset_wall)
        return ev.tab if ev is not None and ev.focused else None


def onset_wall(onset_mono: float) -> float:
    """An onset read off `clock.now()`, as wall seconds."""
    return clock.wall() - (clock.now() - onset_mono)
