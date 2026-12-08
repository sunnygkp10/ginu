#!/usr/bin/env python3
"""The no-first-token rung of `_silence_watchdog`, driven without a model.
Three consecutive turns ran
113s, 66s and 96s against a live CLI that answered every interrupt on its
control channel and streamed not one token. Every rung of the watchdog's
ladder above the bed is downstream of model output — a held line is text the
model wrote, narration needs a tool call to describe — so a turn producing
NOTHING degenerated to a bed tick, for four and a half minutes, and no log
anywhere in vori said what was happening. The absence of evidence is what made
that incident undiagnosable, so the two things this file exists to hold are:
  1. the machine-channel row gets written — always, whoever the turn is for,
     because the row is what the next post-mortem reads;
  2. the sentence is spoken — but only for a turn that is actually the user's.

The three suppressions in (2) are each a promise made elsewhere: a paused
session promises nothing will be said (pause-spec §3.3), a silent turn says
nothing by construction (machine-channel.md §6.3), and a system turn stalling
is the machine talking to an empty room. A rung that speaks through any of
them is worse than one that doesn't fire at all.

Not `scripts/test_watchdog.py`, which is `vori/watchdog.py` — the AUDIO
watchdog, counting mic frames. Different component, different failure.

    python scripts/test_stall_watchdog.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# `VoiceSession.__init__` reads real machine state under `paths.home()`
# (`~/.vori` unless overridden) — scratch it before any vori import can
# resolve a path off of it, same as every other script that builds one.
os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-stallwatch-"), "home")

from types import SimpleNamespace  # noqa: E402

from vori import clock, ui  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.session import VoiceSession  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []

# Not what this file is about, and it would judge (or mock) every utterance.
CFG.ADDRESSING = False
# Short enough that the whole file runs in a couple of seconds. The rung reads
# CFG live, so this is the real threshold as far as the code under test knows.
CFG.NO_TOKEN_STALL_S = 0.4
# The bed is off by default (interface.md §11); pin it so a local VORI_BED=1 —
# which is exactly what the user had set — can't make this file
# depend on pulse timing.
CFG.BED = False


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


class FakeMouth:
    """Records what was said and what happened to the bed, IN ORDER.

    Ordered because `_silence_watchdog` stops the bed unconditionally on its
    way out of the loop, so "stop_bed was called at some point" is true of
    every run including one where the rung never fired. The only claim worth
    holding is that the bed was cut BEFORE the sentence — otherwise the one
    line vori gets to say about a dead model is spoken over a pulse.
    """

    def __init__(self) -> None:
        self.said: list[str] = []
        self.trace: list[tuple[str, str]] = []
        self.is_speaking = False
        self.muted = False        # `VoiceSession.mode` reads this

    def delivery_fault(self) -> str:
        return ""            # the stub speaker always delivers

    def say(self, text: str) -> None:
        self.said.append(text)
        self.trace.append(("say", text))

    def stop(self, *a, **k) -> None:
        self.is_speaking = False

    def mark_turn_start(self) -> None:
        pass

    def stop_bed(self) -> None:
        self.trace.append(("stop_bed", ""))

    def start_bed(self) -> None:
        pass

    def drop_salvage(self) -> None:
        pass

    def has_salvage(self) -> bool:
        return False

    @property
    def bed_running(self) -> bool:
        return False


class FakeEars:
    """`capturing` False: nothing here is testing the open-utterance hold."""

    capturing = False


class Rig:
    """A session with a turn wedged open and no model behind it."""

    def __init__(self, *, from_user: bool = True, paused: bool = False,
                 silent: bool = False, first_text: bool = False) -> None:
        s = VoiceSession(no_ears=True)
        s.ui.set_mode(ui.VOICE, announce=False)
        s.mouth = FakeMouth()
        s.ears = FakeEars()
        self.logged: list[str] = []
        s._log = self.logged.append
        # Every `ui.event` the watchdog makes, kind and level intact — the
        # channel assertion below is made against the real routing table
        # rather than against a string we happen to recognise.
        self.events: list[tuple[str, str, int]] = []
        s.ui.event = lambda kind, text, level=ui.NORMAL, **k: (
            self.events.append((kind, text, level)))
        # A turn that started NO_TOKEN_STALL_S ago and has produced nothing.
        # This is the whole of the state the rung reads.
        s._turn_started = clock.now() - CFG.NO_TOKEN_STALL_S
        s._first_text_at = clock.now() if first_text else None
        s._stall_said = False
        s._turn_from_user = from_user
        s._turn_silent = silent
        s._paused = paused
        # Fresh, so the patience and bed rungs below stay out of the way.
        s._last_audio_at = clock.now()
        s._turn_render_mode = ui.VOICE
        s._interrupted.clear()
        self.s = s

    def run(self, seconds: float = 1.2) -> None:
        """Run the real `_silence_watchdog` against that state."""
        s = self.s
        s._turn_active.set()
        t = threading.Thread(target=s._silence_watchdog, daemon=True)
        t.start()
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline and not s._stall_said:
            time.sleep(0.02)
        # A beat past the trigger, so a rung that fires twice has the chance to.
        time.sleep(0.5)
        s._turn_active.clear()
        t.join(timeout=2.0)

    # -- what the rung is supposed to have left behind ----------------------

    @property
    def rows(self) -> list[tuple[str, str, int]]:
        return [e for e in self.events if "not one token" in e[1]]

    @property
    def spoken(self) -> list[str]:
        return [t for t in self.s.mouth.said if "coming back from the model" in t]

    @property
    def held(self) -> list:
        """`held` rows written, plus any queued for the end of a silent turn.

        What the rung's own guard buys over `_emit`'s. `_emit` already refuses
        to SPEAK while paused or silent — it calls `_hold` instead, and that
        is the wrong home for this sentence twice over: the model never wrote
        it, and inside a silent turn `_flush_held` stamps the LAST model-
        written line with the turn's escalation status, so a watchdog line
        appended there could become the turn's verdict and hold the driving
        queue (machine-channel.md §6.7). Suppressed means gone, not filed.
        """
        rows = [e for e in self.events if e[0] == ui.KIND_HELD]
        return rows + list(self.s._held_pending)


print("\n  \033[1mno first token — the rung that was missing\033[0m\n")

# ---- a turn: the user's, live, and generating nothing -------------

r = Rig()
r.run()
check("a stalled turn writes a machine-channel row", len(r.rows) == 1,
      f"rows {r.rows}")
if r.rows:
    kind, text, level = r.rows[0]
    check("...on the MACHINE channel, so a post-mortem can find it",
          ui.channel_of(kind) == ui.MACHINE, f"kind {kind!r}")
    check("...at QUIET, so no verbosity setting can discard it",
          level == ui.QUIET, f"level {level}")
    check("...naming how long it waited", "s," in text, f"text {text!r}")
else:
    check("...on the MACHINE channel, so a post-mortem can find it", False)
    check("...at QUIET, so no verbosity setting can discard it", False)
    check("...naming how long it waited", False)
check("...and says one sentence out loud", len(r.spoken) == 1,
      f"said {r.s.mouth.said}")
check("...cutting the bed BEFORE it speaks, not over the tick",
      r.s.mouth.trace[:2] == [("stop_bed", "")]
      + [e for e in r.s.mouth.trace if e[0] == "say"][:1],
      f"trace {r.s.mouth.trace}")
check("...and the transcript records it too",
      any("no first token" in line for line in r.logged), f"logged {r.logged}")

# Once per turn. The watchdog ticks at 0.2s: without the latch this would be
# a sentence every fifth of a second for as long as the turn hung.
check("one warning per turn, however long the stall runs",
      len(r.rows) == 1 and len(r.spoken) == 1,
      f"rows {len(r.rows)} spoken {len(r.spoken)}")

# ---- a turn that is answering is not a turn that is stalled ---------------

r = Rig(first_text=True)
r.run()
check("a turn that produced a token is left alone",
      r.rows == [] and r.spoken == [], f"rows {r.rows} spoken {r.spoken}")

# ---- the three suppressions ------------------------------------------------
# Each one keeps the row and loses the sentence. That asymmetry is the design:
# the row is for the next post-mortem, which always wants it; the sentence is
# for the user, and all three of these are states in which they aren't being spoken to.

print("\n  \033[1m...and the three states it must not speak into\033[0m\n")

r = Rig(paused=True)
r.run()
check("a paused session says nothing", r.spoken == [], f"said {r.s.mouth.said}")
check("...and files nothing either — `held` is for the model's words",
      r.held == [], f"held {r.held}")
check("...but the row is still written", len(r.rows) == 1, f"rows {r.rows}")

r = Rig(silent=True)
r.run()
check("a silent turn says nothing", r.spoken == [], f"said {r.s.mouth.said}")
check("...and queues nothing for `_flush_held` to stamp as the verdict",
      r.held == [], f"held {r.held}")
check("...but the row is still written", len(r.rows) == 1, f"rows {r.rows}")

r = Rig(from_user=False)
r.run()
check("a turn that is not for the user says nothing", r.spoken == [],
      f"said {r.s.mouth.said}")
check("...and files nothing either", r.held == [], f"held {r.held}")
check("...but the row is still written", len(r.rows) == 1, f"rows {r.rows}")

# ---- the flags the rung reads are actually written by `_send_turn` ---------
#
# The rung above is only as true as `_turn_from_user` and `_stall_said`, and
# the watchdog runs on its own thread with no view of the call that started
# the turn. A rung reading a flag the previous turn set would speak into
# exactly the states just asserted against.

print("\n  \033[1m`_send_turn` is what makes those flags true\033[0m\n")


class Stop(Exception):
    """Ends `_send_turn` at the send, before the model would be involved."""


def fake_bridge() -> SimpleNamespace:
    def _send(_payload):
        raise Stop()

    return SimpleNamespace(alive=True, send=_send, interrupt=lambda: None,
                           wait_for_turn=lambda *a, **k: None)


def send(s: VoiceSession, text: str, **kw) -> None:
    try:
        s._send_turn(text, **kw)
    except Stop:
        pass


r = Rig()
r.s.bridge = fake_bridge()
r.s._stall_said = True                      # as a stalled previous turn left it
send(r.s, "what's the state of the build?", from_user=True)
check("a user turn sets `_turn_from_user`", r.s._turn_from_user is True)
check("...and clears the previous turn's warning latch",
      r.s._stall_said is False)

r = Rig()
r.s.bridge = fake_bridge()
send(r.s, "[background task update]", from_user=False)
check("a system turn clears `_turn_from_user`", r.s._turn_from_user is False)


print()
bad = _results.count(False)
print(f"  {len(_results) - bad}/{len(_results)} passed\n")
sys.exit(1 if bad else 0)
