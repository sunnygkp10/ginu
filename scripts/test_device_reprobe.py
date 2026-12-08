#!/usr/bin/env python3
"""The device-change fix, driven on fake clocks and fake device keys — no
audio, no threads, no sounddevice.
Exists because of device-change-diagnosis.md: three independent
bugs compounded into "plug in earphones, lose audio; unplug them, have to
restart vori entirely". Two of the three collapse to pure decision logic that
can be tested without touching PortAudio or CoreAudio:
  1. `coupling.refresh_outcome` — should a device change force a fresh room
     measurement rather than trust the cache? The diagnosis proved, by
     elimination against a cache file's mtime, that the
     coupling cache was looked up against a device pair whose name PortAudio
     had not actually updated after the AirPods left. This is the fixture
     that replays that disagreement directly, instead of the ten mocks it
     would take to fake sounddevice into producing it.

  2. `AudioWatchdog.pause`/`resume` under a device-change-shaped gap — long
     enough to trip GAVE_UP if unpaused, healed by the same call the wake
     path already trusted, ended early once the rebuild that needed it is
     actually done.

Run:  .venv/bin/python scripts/test_device_reprobe.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import coupling
from vori.watchdog import AudioWatchdog, OK, STALLED, RESTARTED, GAVE_UP

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


print("\n  coupling.refresh_outcome — CoreAudio-says-X, PortAudio-says-Y\n")

AIRPODS = "MacBook Speakers → Robin's AirPods Pro"
BUILTIN = "MacBook Speakers → MacBook Microphone"

# The incident, replayed directly: CoreAudio reported a
# device change (that's the only reason `_reprobe_posture` runs at all), the
# streams reported clean, but PortAudio's device list — and therefore the
# coupling key — never moved off the pair that just left.
should_force, warning = coupling.refresh_outcome(AIRPODS, AIRPODS, True)
check("unmoved key after a real device change forces a remeasure",
      should_force, True)
check("...and names the stale pair", AIRPODS in (warning or ""), True)

# The healthy case: the refresh took, the key reflects the new pair. Trust
# the cache — that's the whole point of caching per device pair.
should_force, warning = coupling.refresh_outcome(AIRPODS, BUILTIN, True)
check("a key that moved is trusted", should_force, False)
check("...no warning to go with it", warning, None)

# A stream that didn't close in time is suspect regardless of what the key
# says afterward — terminating PortAudio under it corrupts the next stream
# silently (see mouth.close_output / ears.close_input docstrings).
should_force, warning = coupling.refresh_outcome(AIRPODS, BUILTIN, False)
check("an unclosed stream forces a remeasure even if the key moved",
      should_force, True)
check("...and warns", bool(warning), True)

# No device change at all (same pair, nothing plugged/unplugged) still
# forces on paper — this function only sees two strings and a bool, and
# doesn't know a change fired. That's the caller's job (`_on_device_change`
# only calls the reprobe path on an actual CoreAudio change); the pure
# function's contract is just "the key didn't move", which is what it says.
should_force, warning = coupling.refresh_outcome(BUILTIN, BUILTIN, True)
check("an identical key before/after also reads as unmoved",
      should_force, True)


print("\n  watchdog pause/resume across a device-change-shaped rebuild\n")


class Rig:
    """A watchdog wired to knobs instead of a microphone — see test_watchdog.py."""

    def __init__(self, restart_works: bool = True):
        self.frames_at = 0.0
        self.signal_at = 0.0
        self.restarts = 0
        self.restart_works = restart_works
        self.reports: list[tuple[str, str]] = []
        self.dog = AudioWatchdog(
            frames_at=lambda: self.frames_at,
            signal_at=lambda: self.signal_at,
            restart=self._restart,
            report=lambda kind, text: self.reports.append((kind, text)),
        )

    def _restart(self) -> bool:
        self.restarts += 1
        if self.restart_works:
            self.frames_at = self.signal_at = self.now
            return True
        return False

    def tick(self, now: float) -> str:
        self.now = now
        return self.dog.tick(now)


# Without the fix: a device-change-shaped gap races the watchdog's own
# `reopen_input()` against the mid-rebuild teardown (diagnosis §4a) — the
# reopen lands on a PortAudio instance being replaced and, per the note,
# "keeps delivering frames, and the frames are zeros", which is a failed
# restart from the watchdog's point of view. Modelled here as a restart that
# doesn't bring real frames back — two of those latch it dead permanently.
r = Rig(restart_works=False)
r.frames_at = r.signal_at = 0.0
check("unpaused: a slow rebuild reads as a stall", r.tick(20.0), STALLED)
check("unpaused: second stall is still just a stall", r.tick(40.0), STALLED)
check("unpaused: third stall gives up", r.tick(60.0), GAVE_UP)
check("unpaused: latched dead", r.dog._dead, True)

# With the fix: pausing before the rebuild starts (mirroring the wake path,
# now also done by `_reprobe_posture`) means the same gap is invisible to
# the watchdog no matter how long the rebuild actually takes, up to the
# pause budget.
r = Rig(restart_works=False)
r.dog.pause(0.0, 120.0)
check("paused: a 40s gap is not judged", r.tick(40.0), OK)
check("paused: no restarts fired", r.restarts, 0)

# `resume()` ends the pause the instant the rebuild is actually done —
# rather than leaving the watchdog blind for the rest of the worst-case
# budget — and a *new*, unrelated failure right after is still caught.
r.dog.resume(41.0)
r.frames_at = r.signal_at = 41.0            # the rebuild's own mark_alive()
check("resumed: healthy audio right after is fine", r.tick(42.0), OK)
check("resumed: a fresh stall is still caught", r.tick(47.0), STALLED)

# A watchdog that had already given up before a device change gets its
# strikes back — `pause()` (called from `_reprobe_posture` now, not just the
# wake path) clears `_dead` exactly the way it always cleared it on wake.
r = Rig(restart_works=False)
r.frames_at = r.signal_at = 0.0
r.tick(20.0)
r.tick(40.0)
r.tick(60.0)
check("gave up once", r.dog._dead, True)
r.dog.pause(60.0, 120.0)
check("a device change's pause revives it", r.dog._dead, False)

# resume() only ever pulls the cooldown earlier, never pushes it later — it
# must never be able to arm a pause on its own, only end one someone else
# started. Calling it with no pause active leaves the watchdog exactly as
# unpaused as it was.
r = Rig()
check("resume() with nothing paused stays unpaused",
      r.dog._cooldown_until, 0.0)
r.dog.resume(1000.0)
check("...even called with a far-future `now`", r.dog._cooldown_until, 0.0)

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
