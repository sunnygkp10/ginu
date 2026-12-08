#!/usr/bin/env python3
"""The audio watchdog, driven on a fake clock — no audio, no threads.

The AEC helper can deliver pure zeros while everything above it says
"listening". The
watchdog is the piece that makes that impossible to repeat silently, so it is
the piece that most needs to be provably correct — and it was built as pure
logic precisely so this file could exist.

Run:  .venv/bin/python scripts/test_watchdog.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

from vori.watchdog import AudioWatchdog, OK, STALLED, SILENT, RESTARTED, GAVE_UP

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


class Rig:
    """A watchdog wired to knobs instead of a microphone."""

    def __init__(self, restart_works: bool = True, remote_active=None,
                 declines: bool = False):
        self.frames_at = 0.0
        self.signal_at = 0.0
        self.restarts = 0
        self.restart_works = restart_works
        self.declines = declines
        self.reports: list[tuple[str, str]] = []
        self.dog = AudioWatchdog(
            frames_at=lambda: self.frames_at,
            signal_at=lambda: self.signal_at,
            restart=self._restart,
            report=lambda kind, text: self.reports.append((kind, text)),
            remote_active=remote_active,
        )

    def _restart(self) -> bool | None:
        if self.declines:
            # Models `session.py`'s `restart()` closure under an adopted
            # remote transport: nothing is attempted at all.
            return None
        self.restarts += 1
        if self.restart_works:
            # A real restart brings frames back; model that.
            self.frames_at = self.signal_at = self.now
            return True
        return False

    def tick(self, now: float) -> str:
        self.now = now
        return self.dog.tick(now)

    def healthy(self, now: float) -> None:
        self.frames_at = self.signal_at = now


print("\n  audio watchdog\n")

# Healthy stream: silence from the watchdog is the correct behaviour.
r = Rig()
r.healthy(10.0)
check("healthy audio is left alone", r.tick(11.0), OK)
check("...and nothing is printed", r.reports, [])

# Frames stop → one restart, loudly.
r = Rig()
r.healthy(10.0)
check("a short gap is not a stall", r.tick(13.0), OK)
out = r.tick(15.0)
check("a real stall restarts", out, RESTARTED)
check("exactly one restart", r.restarts, 1)
check("...and it was reported", any("no audio" in t for _, t in r.reports), True)

# Cooldown: no judgement while the graph is coming back.
check("cooldown holds after a restart", r.tick(16.0), OK)

# Recovery clears the strike counter.
r.healthy(30.0)
r.tick(31.0)
r.frames_at = 31.0  # frames flowing again
check("recovery resets the strikes", r.dog._restarts, 0)

# Restarts that never bring audio back give up — loudly, once.
r = Rig(restart_works=False)
r.healthy(10.0)
check("first failed restart", r.tick(20.0), STALLED)
check("second failed restart", r.tick(40.0), STALLED)
check("then it gives up", r.tick(60.0), GAVE_UP)
check("...saying voice is down", any("voice is down" in t for _, t in r.reports), True)
check("...and stays quiet after", r.tick(80.0), OK)
check("no restart storm", r.restarts, 2)

# the remote-revert wedge item 6: `restart()` correctly
# refuses under an adopted remote transport (the reconnect engine owns a
# dead phone connection, not this watchdog), but the give-up message used
# to blame a revoked mic permission regardless of why restarting kept
# failing — exactly wrong when a remote transport, not a permission, is
# holding capture.
r = Rig(restart_works=False, remote_active=lambda: True)
r.healthy(10.0)
r.tick(20.0)
r.tick(40.0)
check("gives up while a remote transport is active", r.tick(60.0), GAVE_UP)
check("...naming the remote transport, not a permission",
      any("remote" in t and "phone" in t for _, t in r.reports), True)
check("...and not blaming Privacy & Security",
      any("Privacy" in t for _, t in r.reports), False)

# `restart()` returning
# `False` for BOTH "declined on purpose" and "attempted and failed" meant
# a watchdog that stood down under a remote transport burned its two
# strikes in twenty seconds and latched `_dead` anyway — the exact
# opposite of standing down. A decline (`None`) must never become a
# strike, however many times it keeps happening.
r = Rig(declines=True, remote_active=lambda: True)
r.healthy(10.0)
check("a declined restart is not a stall-that-fails", r.tick(20.0), STALLED)
check("...nor is a second, tenth, however-many-th one",
      all(r.tick(20.0 + 10.0 * i) == STALLED for i in range(1, 10)), True)
check("...no strikes were ever recorded", r.dog._restarts, 0)
check("...and the watchdog never latches dead", r.dog.dead, False)
check("...restart() itself was never actually called", r.restarts, 0)

# Frames flowing but carrying nothing: warn once, never restart. Restarting a
# graph that is delivering frames would cause the outage it claims to prevent.
r = Rig()
r.healthy(10.0)
r.frames_at = 150.0          # frames arriving...
r.signal_at = 10.0           # ...but silent for 140s
check("a silent stream warns", r.tick(150.0), SILENT)
check("...without restarting", r.restarts, 0)
n = len(r.reports)
r.frames_at = 151.0
check("the warning is not repeated", r.tick(151.0), SILENT)
check("...still one report", len(r.reports), n)
check("...and never mentions permissions",
      any("permission" in t.lower() or "privacy" in t.lower()
          for _, t in r.reports),
      False)
r.signal_at = 152.0          # signal returns
r.frames_at = 152.0
check("signal returning clears the SILENT result", r.tick(152.5), OK)

# But NOT the warning itself (0029): a second quiet stretch in the same
# session must not earn a second identical alarm.
r.frames_at = 300.0
r.signal_at = 152.0          # silent again, a new 148s stretch
check("a second silent stretch still reads SILENT", r.tick(300.0), SILENT)
check("...but does not warn again", len(r.reports), n)

# A restart clears the latch — the rebuilt stream is not the one warned about.
r = Rig()
r.healthy(10.0)
r.frames_at = 150.0
r.signal_at = 10.0
r.tick(150.0)
check("warned once", r.dog._silence_warned, True)
r.frames_at = 5.0             # frames stop outright (a stall, not silence)
check("frames stopping is a stall", r.tick(155.0), RESTARTED)
check("...and the restart cleared the silence latch",
      r.dog._silence_warned, False)

# pause() clears the latch too (already covered structurally by the field
# reset below, exercised directly to guard against a future regression).
r = Rig()
r.healthy(10.0)
r.frames_at = 150.0
r.signal_at = 10.0
r.tick(150.0)
check("warned once (pause case)", r.dog._silence_warned, True)
r.dog.pause(150.0, 5.0)
check("pause() clears the silence latch", r.dog._silence_warned, False)

# The ears feed the timestamps the watchdog reads.
from vori.ears import Ears  # noqa: E402

e = Ears(on_utterance=lambda *a, **k: None)
check("no audio yet means no health claim", e.last_frame_at, 0.0)
e._feed(np.zeros(512, dtype=np.float32))
check("a zero frame counts as a frame", e.last_frame_at > 0, True)
check("...but not as signal", e.last_signal_at, 0.0)
e._feed((np.ones(512) * 0.01).astype(np.float32))
check("a real frame counts as signal", e.last_signal_at > 0, True)

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
