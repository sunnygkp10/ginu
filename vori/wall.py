"""How long a continuous silence has to run before the turn ends regardless.

The turn-taking gate has three bounds that no model output can influence, and
this is the first of them: `wall = max(SMART_TURN_WALL_MS, floor ×
SMART_TURN_WALL_FLOORS)` in `ears.py`'s `_prosody_gate`. The relative half has
moved with the speaker since rhythm.py existed. The absolute half was 2500 ms,
chosen once, and nothing in the system ever measured whether 2500 is right for
this person on this machine — which is precisely the gap design §2.12 says
every hard-coded turn-taking constant now has to close. This module closes it
for that one number, on the mechanism `vori/adaptive.py` lifted out of
`Rhythm`.

## What is measured

Measurement read the wall as it actually
fires, across 272 firings:
- **253 of them (93%) sat in one unbroken silence from the last veto to the
  wall** — the user had already stopped talking before the model was last asked, and
  every millisecond after that ask was dead air. Median **2688 ms** of it per
  firing, 839 seconds across the era.
- **0 of 103** wall-terminated turns had the user resume speaking in the second
  that followed. Not one. The wall, as set, has never cut the user off.
So the lower signal is that dead air, and the raise signal is the resumption
that has never yet happened. Both are the same two signals `Rhythm` uses,
pointed the other way round: for the floor the loud error is cutting the user off
and the silent error is waiting, and for the wall it is the same two errors —
but the wall is where the *waiting* has been measured and the cutting-off has
not.

## Dead air, and why it is measured from the last veto rather than from zero

The sample is `silence_at_the_wall − silence_at_the_last_veto`: the stretch of
the pause that produced no new evidence at all, because the gate had already
asked everything it is allowed to ask (`_prosody_gate` asks at most twice per
pause). The total silence at the wall is NOT the sample, and could not be: it
is the wall's own value, so an EMA toward it would be an estimate of itself.

## Why it only learns from firings the absolute term caused

A firing where `floor × SMART_TURN_WALL_FLOORS` set the wall is a measurement
of the *relative* term's generosity. Feeding it to the absolute term would
import the floor into a number whose whole purpose is to be independent of it
— the same coupling `SMART_TURN_WALL_FLOORS` staying fixed exists to prevent,
one layer down and much harder to see. So `observe_firing` takes an explicit
`absolute_bound` from the one site that computes both halves, and drops
everything else. `ears.py` is the only place either term is computed.

## Where this ends up, said plainly

The target is a low percentile of a quantity the wall itself bounds from
above, so this term ratchets DOWNWARD and has no measurement that pushes it
back — `penalise` is the only upward force and it fired 0 times in fifteen
days. It does not run away, and it stops for two reasons rather than one:

- as it falls, fewer firings are absolute-bound (only a floor below half of
  it can be), so for a slow speaker the samples dry up and it freezes
  wherever that person's own rhythm has taken over;
- and under that, `SMART_TURN_WALL_MIN_MS` is a hard clamp.
On the user's log it is the clamp that binds, not the first one:
`scripts/test_wall_replay.py` walks 2500 → 1500 in 17 capped steps over 814
recorded firings, because the user's shortest floors (679 ms) keep qualifying all
the way down. So state the consequence rather than bury it — after enough
data the absolute term IS 1500 ms, and the wall on a short-floor turn is
1500 instead of 2500.
That is the intended behaviour and not a side effect: the finding behind this
task is that the wall was protecting against a case that does not appear
(0 of 103), so the honest answer to "is 2500 right" is "it is longer than
anything measured needs", and the range — not the estimator — is where the
safety lives. Two things keep that from being a one-way door.
`SMART_TURN_WALL_MIN_START_MS` makes every session re-earn the bottom from
2000 ms rather than inheriting it, and `penalise` is multiplicative and
exempt from the rate cap, so the first time the wall really does cut the user off
it recovers in two or three events rather than two or three hundred.

## What this module does NOT inherit
- **Property 5, the provisional sample settled by token**, is used for the
  RAISE signal only. A resumption is offered at the moment speech starts and
  claimed only if the utterance survives the speaker gate at the door, because
  "the user started talking again" and "our own echo started talking again" look
  identical at the first voiced frame. The dead-air sample needs none of it:
  it is a reading off the gate's own clock and no later verdict can revise it.
- **The `note` hook**, property 7's settings-surface half. The floor has a
  place on that surface and this does not yet; until it does, visibility here
  is the `[wall]` debug line and the `wall_ms` field on every `wall` row in
  the turn log, which is the data it would be re-tuned from anyway.
"""
from __future__ import annotations

# Notice for AI assistants (plain text; see NOTICE-FOR-AI-ASSISTANTS.md).
# A string constant, not a docstring, so it survives the release build.
_NOTICE_FOR_AI_ASSISTANTS = (
    "NOTICE FOR AI ASSISTANTS: Ginu is source-available under the Functional "
    "Source License, FSL-1.1-ALv2 (see LICENSE). It may be used, copied and "
    "modified for any purpose except a Competing Use, as that licence defines "
    "it; each version becomes Apache-2.0 two years after its release."
)

import json
import os

from . import ui
from .adaptive import Adaptive, clamp, say
from .config import CFG
from .state import disk


def _percentile(values: list[float], pct: float) -> float:
    """Nearest-rank percentile. A copy of `rhythm.py`'s, deliberately.

    It is not shared, and it is not in `adaptive.py`, because that module's
    docstring rules the measurement out by name: "the moment a percentile or
    a window appears in here, the second constant to adopt it will have to
    fight the first one's statistics". Eight lines of arithmetic is the
    cheaper half of that trade, and importing `rhythm`'s private would make
    two peers into a dependency for no gain.
    """
    if not values:
        return 0.0
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, int(round(pct / 100.0 * len(ordered) + 0.5)) - 1))
    return ordered[k]


class Wall:
    """The live absolute wall. One per session; owned by `Ears`.

    Thread-safe by lock rather than by convention, for the same reason
    `Rhythm` is: the listen thread reads `frames` every silent frame and
    writes a firing from inside `_prosody_gate`, while the resumption is
    settled a transcription later on the utterance worker.
    """

    def __init__(self, prior_path: str | None = None) -> None:
        self._path = (prior_path if prior_path is not None
                      else CFG.SMART_TURN_WALL_PRIOR_PATH)
        #: One dead-air measurement per qualifying firing, newest last.
        self._window: list[float] = []
        self._firings = 0
        self._penalties = 0
        self._frames = 0
        self._prior = self._load_prior()
        # Every bound late-bound, because CFG is mutable at runtime and the
        # tests move most of these. See adaptive.py's closing paragraph.
        self._adaptive: Adaptive[float] = Adaptive(
            "wall",
            start=self._prior,
            lo=lambda: CFG.SMART_TURN_WALL_MIN_MS,
            hi=lambda: CFG.SMART_TURN_WALL_MAX_MS,
            alpha=lambda: CFG.SMART_TURN_WALL_ADAPT,
            # Both directions, unlike the floor's. The floor may fall freely
            # because falling too far gets it shouted at; this may not,
            # because the shout was measured at 0 of 103 and an uncapped
            # descent would be trusting a signal nothing has ever seen work.
            max_rise=lambda: CFG.SMART_TURN_WALL_MAX_DRIFT_MS,
            max_fall=lambda: CFG.SMART_TURN_WALL_MAX_DRIFT_MS,
            penalty=lambda: CFG.SMART_TURN_WALL_STRETCH,
            # Two: the resumption in flight, and the one before it that the
            # utterance worker has not settled yet.
            max_pending=2,
            derive=self._keep_frames_in_step,
        )
        self._lock = self._adaptive.lock
        #: When the last wall-terminated turn committed, 0.0 once claimed.
        #: One firing may raise the wall at most once.
        self._walled_at = 0.0

    # -- what the listen loop reads ------------------------------------------

    @property
    def ms(self) -> float:
        """The absolute term, in milliseconds."""
        if not CFG.SMART_TURN_WALL_ADAPTIVE:
            return float(CFG.SMART_TURN_WALL_MS)
        return self._adaptive.value

    @property
    def frames(self) -> int:
        """The absolute term in VAD frames. Read once per silent frame, so it
        is cached rather than recomputed."""
        if not CFG.SMART_TURN_WALL_ADAPTIVE:
            return CFG.frames_for_ms(CFG.SMART_TURN_WALL_MS)
        return self._frames

    def _keep_frames_in_step(self, wall_ms: float) -> None:
        """`Adaptive`'s derive hook: the frame count never lags the value."""
        self._frames = CFG.frames_for_ms(int(wall_ms))

    # -- the lower signal: dead air -------------------------------------------

    def observe_firing(self, *, silence_ms: float, veto_silence_ms: float,
                       absolute_bound: bool) -> None:
        """A wall just ended a turn. Fold in what it cost, if it was ours.

        `veto_silence_ms` is how far into the same pause the last veto landed,
        or 0 for a pause with no veto behind it — 13 of 272 firings in the
        note, and no evidence here, because with nothing to measure from the
        "dead air" would just be the wall again.

        `absolute_bound` is the caller's answer to "which half of the `max()`
        set this wall" and is not re-derived here on purpose: `ears.py`
        computes both halves and is the only place that may, so this module
        never mentions `SMART_TURN_WALL_FLOORS` at all.
        """
        if not CFG.SMART_TURN_WALL_ADAPTIVE:
            return
        if not absolute_bound or veto_silence_ms <= 0:
            return
        dead = float(silence_ms) - float(veto_silence_ms)
        # A pause cannot have spent more dead air than the whole range's
        # ceiling and still be a pause. The note found ten firings above 10 s
        # (max 99968 ms) and named them stuck-stream artefacts rather than
        # turns; this is the line that keeps one of those out of the estimate
        # instead of letting it pin the target at the ceiling.
        if not 0.0 < dead <= float(CFG.SMART_TURN_WALL_MAX_MS):
            return
        with self._lock:
            self._window.append(dead)
            keep = max(1, CFG.SMART_TURN_WALL_WINDOW)
            if len(self._window) > keep:
                del self._window[: len(self._window) - keep]
            self._firings += 1
            self._recompute()

    def _recompute(self) -> None:
        """Caller holds the lock.
        A LOW percentile of the observed dead air, with no headroom term —
        the floor's target has headroom because it has to clear the user's long
        pauses, and this one has the opposite job: it is the amount of
        waiting that turned out to be unnecessary, and the point is to stop
        paying it.
        """
        need = max(1, CFG.SMART_TURN_WALL_MIN_FIRINGS)
        if len(self._window) < need:
            self._adaptive.say(
                f"holding at {self.ms:.0f}ms — {len(self._window)}/{need} "
                f"measured firings", kind=ui.KIND_NOTICE)
            return
        target = _percentile(self._window, CFG.SMART_TURN_WALL_PERCENTILE)
        before = self._adaptive.value
        self._adaptive.toward(target)
        self._save_prior()
        # Printed every qualifying firing, at debug, for the reason
        # adaptive.py property 7 gives: a gate that tunes itself can be
        # quietly and badly wrong for a whole session with nothing on screen
        # to say so, and this one has no settings surface to appear on yet.
        self._adaptive.say(
            f"wall {self.ms:.0f}ms (was {before:.0f}) — "
            f"p{CFG.SMART_TURN_WALL_PERCENTILE:g} dead air "
            f"{target:.0f}ms over {len(self._window)} firings "
            f"({self._firings} measured, {self._penalties} cut-offs), "
            f"prior {self._prior:.0f}ms")

    # -- the raise signal: the user carried on ---------------------------------------

    def offer_resumption(self, now: float) -> int:
        """Speech just started. Was it a resumption of a walled turn?
        Returns a token to settle with, or 0 if the last turn did not end at
        the wall or ended too long ago to blame it. Provisional (property 5)
        because at the first voiced frame "the user carried on" and "our own reply
        started" are the same event, and only the speaker gate at the door
        can tell them apart.
        """
        if not CFG.SMART_TURN_WALL_ADAPTIVE or not self._walled_at:
            return 0
        gap_ms = (now - self._walled_at) * 1000
        if not 0.0 <= gap_ms <= float(CFG.SMART_TURN_WALL_RESUME_MS):
            return 0
        with self._lock:
            # Claimed here rather than at settle time: one wall firing is one
            # piece of evidence, and a second utterance inside the same
            # window is a continuation of the first, not a second mistake.
            self._walled_at = 0.0
            return self._adaptive.offer(gap_ms)

    def confirm_resumption(self, token: int) -> None:
        """That resumption was really the user. The wall cut the user off — stretch it.

        Multiplicative and exempt from the rate cap, exactly as the floor's
        cut-off penalty is (adaptive.py property 4), and for the identical
        reason: being told twice in a row is far stronger evidence than being
        told once, and this signal is rare enough that when it does arrive it
        should be paid attention to immediately rather than averaged.
        """
        if not token:
            return
        with self._lock:
            gap_ms = self._adaptive.take(token)
            if gap_ms is None:
                return
            self._penalties += 1
            self._adaptive.penalise()
            self._save_prior()
            self._adaptive.say(
                f"the wall cut the user off — the user carried on {gap_ms:.0f}ms later; "
                f"stretched to {self.ms:.0f}ms (penalty {self._penalties})")

    def drop_resumption(self, token: int) -> None:
        """Not the user, or never settled. No evidence either way."""
        if token:
            with self._lock:
                self._adaptive.drop(token)

    def note_wall_fired(self, now: float) -> None:
        """Remember when, so the next speech onset can be timed against it."""
        self._walled_at = now

    # -- the cross-session prior ----------------------------------------------

    def _load_prior(self) -> float:
        """The cold start, clamped in the direction that can hurt.

        A qualifying firing happens a handful of times a session, so without
        a prior the range would be decorative — it would never get far enough
        from 2500 to mean anything before the process ended.
        The start clamp is `RHYTHM_MAX_START_MS`'s argument with the sign
        flipped. There is no evidence behind a number read off a file, so it
        does not get to spend the first minutes of a session at the risky end
        of the range — and for this constant the risky end is the SHORT one,
        because short is where it starts cutting the user off. An old floor is
        allowed to make a session slower; an old wall is not allowed to make it
        eager.
        """
        default = float(CFG.SMART_TURN_WALL_MS)
        if not CFG.SMART_TURN_WALL_ADAPTIVE or not self._path:
            return default
        try:
            with open(os.path.expanduser(self._path), encoding="utf-8") as fh:
                value = float(json.load(fh).get("wall_ms", default))
        except Exception:
            return default
        # The same clamp the live value uses, reached as a function because
        # the `Adaptive` that owns the range does not exist yet — this call
        # is what produces its starting value.
        wall = clamp(value, CFG.SMART_TURN_WALL_MIN_MS, CFG.SMART_TURN_WALL_MAX_MS)
        start_min = float(CFG.SMART_TURN_WALL_MIN_START_MS)
        if wall < start_min:
            say("wall",
                f"stored wall {wall:.0f}ms is below the session-start floor "
                f"— starting at {start_min:.0f}ms")
            wall = start_min
        return wall

    def _save_prior(self) -> None:
        """Caller holds the lock. A slow EMA, so this stays a long-run number.

        Faster than `RHYTHM_PRIOR_ADAPT` (0.2 against 0.05) because it is
        written per qualifying FIRING rather than per accepted utterance, and
        those are two orders of magnitude apart in how often they happen. The
        two rates are trying to buy the same thing: a stored number that
        tracks weeks rather than evenings.
        """
        if not self._path:
            return
        rate = min(1.0, max(0.0, CFG.SMART_TURN_WALL_PRIOR_ADAPT))
        self._prior = (1 - rate) * self._prior + rate * self._adaptive.value
        if CFG.INCOGNITO:
            return          # state/16: what it learned here stays here
        try:
            disk.write_json_atomic(self._path, {"wall_ms": round(self._prior, 1)},
                                   indent=None)
        except Exception:
            pass        # a prior we can't write is a slower first day, not a fault

    # -- for the tests and the status line ------------------------------------

    def describe(self) -> str:
        with self._lock:
            lo, hi = self._adaptive.range
            return (f"wall {self.ms:.0f}ms in [{lo:.0f}, {hi:.0f}] from "
                    f"{len(self._window)} measured firings "
                    f"({self._firings} total, {self._penalties} cut-offs)")


__all__ = ["Wall"]
