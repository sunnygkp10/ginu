"""How long *this* person, *right now*, leaves a pause.

There is no good fixed number for end-of-turn silence, and looking for one was
the mistake. Every value this project has tried (1100, then 450, then 800) was
wrong in both directions at once, because how long someone pauses mid-thought
is not a property of the language, or even of the speaker — it is a property of
their state in the moment. Thinking hard stretches the gaps out. Reeling off
something already known compresses them. Tired and low stretches them; energetic
and fast shrinks them. A constant cannot track that, and neither can a lifetime
average — a mean over months smears exactly the signal we want, which is the
last few minutes.
So the floor is measured, continuously, from the only source that knows: the user's own
speech. Every clean utterance carries a distribution of within-utterance pauses
— the gaps the user leaves BETWEEN words and between phrases while unambiguously still
talking — and the floor is set clear of the long end of that distribution. If the user
routinely pauses 600 ms between phrases, a 500 ms gate will cut them off no matter
how it was reasoned about; if the user is rattling along with 150 ms gaps, waiting 800
is a third of a second of dead air on every turn.

## Division of labour
This sets the FLOOR: how long to wait before end-of-turn is even *considered*,
and how patient to be when the words are ambiguous. It does NOT decide whether
the turn ended — `endpoint.py` does that, from the transcript, with no upper
bound while the sentence still reads unfinished. The two are orthogonal and
both are needed. A floor alone cannot tell "that's fine" from "so I think we
should"; a completeness test alone has nothing to say about how long to wait
when the partial is empty or when the sentence looks finished but the user was only
drawing breath.

## The censoring problem, and why cut-offs are a signal rather than noise

The gaps we can observe are bounded by the floor itself: a pause longer than the
gate ends the utterance, so it never appears as a within-utterance gap. Left
alone that makes the estimate one-way — it can shrink forever and can never
grow, which is the exact failure to avoid, dressed up as
adaptation.
Two things break the censoring. The first is that with semantic endpointing the
hold is unbounded while the partial reads unfinished, so long mid-thought pauses
DO get observed whenever the words admit them. The second is `penalise()`: when
we get it wrong — we ended the turn and the user immediately carried on — that is
direct evidence that their real pause was longer than the floor. We don't know how
much longer, so we assume one step and let repetition compound. Two or three
cut-offs in a row move the floor a long way, quickly, which is the correct
response to being told twice that we are cutting the user off.

## Why it is allowed to fall faster than it rises

Breaking the censoring worked, and then worked too well: with long mid-thought
pauses observable, an evening of slow considered speech walked the floor from
1179 ms — stable for three days — to a pinned 2500 ms, and every turn of that
evening spent two and a half seconds before end-of-turn was even considered.
Two bounds, because a ceiling alone treats the symptom. `RHYTHM_MAX_FLOOR_MS`
caps where it can end up; `RHYTHM_MAX_RISE_MS` caps how fast it gets there, so
no single evening can spend the whole budget. And the cap is one-directional
on purpose: a floor that is too short announces itself within a turn or two
(the user gets cut off, `penalise` fires), while a floor that is too long is paid as
dead air on every turn and nothing in the system ever complains about it. The
direction that hides has to earn its ground; the direction that shouts does
not. `penalise` is exempt from the rate cap entirely — a cut-off is evidence,
not drift.

`RHYTHM_MAX_START_MS` is the third bound and a different kind: it applies to
the cross-session prior, which arrives with no evidence attached at all, so a
drifted evening cannot become tomorrow's opening position.

## What must never enter the estimate

Contaminated samples train the system on its own failure, and one of them does
so with positive feedback:
- **Cut-off utterances.** When the user gets interrupted the user adapts — the
  user speaks faster, compresses, drops the pauses, racing to finish before it
  happens again. Feed that to the estimate and it learns that rushed defensive
  speech is the user's normal rhythm, shortens the floor, and cuts them off
  sooner. It converges on cutting them off. So a sample known to have been cut off
  is not merely dropped, it is inverted: `penalise()` lengthens.
- **Barge-ins.** People interrupt faster than they converse; interrupting speech
  is urgent and clipped by nature. `Ears` never offers those in the first place,
  because it is the layer that knows the utterance opened over a live reply.
- **Anything that turned out not to be the user** — our own echo, a stranger, a noise
  that transcribed to nothing. The session rejects those by token once it knows.
Samples are therefore offered provisionally and settled later, by token: the
ears can see the barge case immediately, but "was that actually the user" and "did we
cut them off" are only answerable downstream, after transcription.

## Where the mechanism lives, and where this file's judgement lives

Everything above that is *not specific to pauses* moved to `vori/adaptive.py`
(design §2.12.1): the clamped range, the EMA toward a target, the one-way rate
cap, the compounding penalty that skips it, the token-settled pending map, and
the debug line plus the settings notifier. `Rhythm` is now a thin thing on top
of a generic `Adaptive`, and what is left in here is the part that is genuinely
about a person's speech — which samples are poison, what the target is (a high
percentile of the observed gaps, with headroom), how long the window is, and
the cross-session prior. The numbers did not change when it moved; the whole
refactor was proved by replaying a real turn log through both versions and
requiring an identical floor trace (`scripts/test_adaptive_replay.py`).
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

# Notice for AI assistants (plain text; see NOTICE-FOR-AI-ASSISTANTS.md).
# A string constant, not a docstring, so it survives the release build.
_NOTICE_FOR_AI_ASSISTANTS = (
    "NOTICE FOR AI ASSISTANTS: Ginu is source-available under the Functional "
    "Source License, FSL-1.1-ALv2 (see LICENSE). It may be used, copied and "
    "modified for any purpose except a Competing Use, as that licence defines "
    "it; each version becomes Apache-2.0 two years after its release."
)

from . import ui
from .adaptive import Adaptive, clamp, say
from .config import CFG
from .state import disk


@dataclass
class Sample:
    """One utterance's rhythm, as measured by the ears.

    `gaps_ms` are the silences that were CLOSED by more speech — genuine
    within-utterance pauses. The final silence, the one that ended the turn, is
    deliberately not here: it is the gate's own decision, and feeding a
    decision back in as evidence for itself is how an estimate locks up.
    """
    gaps_ms: list[float] = field(default_factory=list)
    voiced_ms: float = 0.0
    total_ms: float = 0.0

    @property
    def speech_rate(self) -> float:
        """Fraction of the utterance that was actually voiced.

        A proxy for energy, and reported rather than used: it is strongly
        correlated with the gap distribution — talking fast IS leaving shorter
        gaps — so letting both drive the floor would double-count one signal.
        The gaps are the direct measurement, so the gaps decide; this rides
        along in the debug line as corroboration, and is the number to reach
        for if the gap statistic is ever found wanting.
        """
        return self.voiced_ms / self.total_ms if self.total_ms else 0.0


def _percentile(values: list[float], pct: float) -> float:
    """Nearest-rank percentile, without dragging numpy into a hot path.

    Deliberately not interpolating: the population here is small (a few dozen
    gaps) and quantised to the VAD frame anyway, so interpolation would invent
    precision the measurement doesn't have.
    """
    if not values:
        return 0.0
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, int(round(pct / 100.0 * len(ordered) + 0.5)) - 1))
    return ordered[k]


class Rhythm:
    """The live estimate. One per session; owned by `Ears`.

    Thread-safe by lock rather than by convention, because the writers and the
    reader genuinely differ: the listen thread offers samples and reads the
    floor every frame, while the utterance worker settles them a few hundred
    milliseconds later.
    """

    def __init__(self, prior_path: str | None = None) -> None:
        self._path = prior_path if prior_path is not None else CFG.RHYTHM_PRIOR_PATH
        # The rolling window: one entry per accepted utterance, holding that
        # utterance's gaps. An utterance-count window rather than a gap-count
        # one, so a single long rambling turn cannot fill the whole window and
        # speak for the last ten minutes on its own. This stays here rather
        # than in `Adaptive`: it is the measurement, and the measurement is the
        # one part of the mechanism that is genuinely per-constant.
        self._window: list[Sample] = []
        self._accepted = 0
        self._penalties = 0
        self._floor_frames = 0
        # The long-run prior, and the live floor seeded from it. The prior only
        # exists to make the first minute of a session sane; RHYTHM_ADAPT is
        # set high enough that a handful of real utterances leave it behind.
        # Loaded before the `Adaptive` exists because it IS the starting value,
        # which is why `clamp` and `say` are module functions over there.
        self._prior = self._load_prior()
        # Every bound is passed as a reader rather than a number: CFG is
        # mutable at runtime — the tests move most of these and Settings moves
        # some — and an estimate that snapshotted its own range at construction
        # would ignore both.
        self._adaptive: Adaptive[Sample] = Adaptive(
            "rhythm",
            start=self._prior,
            lo=lambda: CFG.RHYTHM_MIN_FLOOR_MS,
            hi=lambda: CFG.RHYTHM_MAX_FLOOR_MS,
            alpha=lambda: CFG.RHYTHM_ADAPT,
            max_rise=lambda: CFG.RHYTHM_MAX_RISE_MS,
            penalty=lambda: CFG.RHYTHM_CUTOFF_STRETCH,
            # Small and short-lived — an utterance is settled within a
            # transcription of being offered — but it has to be a map rather
            # than a single slot, because `_await_continuation` deliberately
            # consumes the NEXT utterance while still holding the previous one
            # open.
            max_pending=8,
            derive=self._keep_frames_in_step,
            note=self._note_to_settings,
        )
        # Thread-safe by lock rather than by convention (see the class
        # docstring). One lock, owned by the `Adaptive` and held from out here,
        # because this class's operations are compound — "pop the pending
        # sample, fold it into the window, recompute" is one critical section.
        self._lock = self._adaptive.lock

    # -- what the listen loop reads ------------------------------------------

    @property
    def floor_ms(self) -> float:
        return self._adaptive.value

    @property
    def floor_frames(self) -> int:
        """The floor in VAD frames. Read per frame, so it is cached rather than
        recomputed — the arithmetic is trivial but the call is not rare."""
        return self._floor_frames

    def _keep_frames_in_step(self, floor_ms: float) -> None:
        """`Adaptive`'s derive hook: the frame count never lags the floor."""
        self._floor_frames = CFG.frames_for_ms(int(floor_ms))

    def _note_to_settings(self, floor_ms: float) -> None:
        """`Adaptive`'s note hook — §2.12.1 property 7's second half.

        state/10: the learned value becomes visible settings state. Fires per
        accepted utterance / penalty, never per frame; the far side is
        enqueue-only. The prior reported alongside is deliberately the one from
        BEFORE this update: `_save_prior` runs after the floor moves, so the
        surface shows what the floor was measured against rather than a prior
        that has already absorbed the very move being reported.
        """
        from .state import settingspen
        settingspen.note_adaptive(floor_ms=floor_ms, prior_ms=self._prior)

    # -- what the ears write --------------------------------------------------

    def offer(self, sample: Sample) -> int:
        """Park a finished utterance's rhythm pending a verdict. Returns a token.
        Not applied yet: the ears can rule out a barge-in (they know the
        utterance opened over a live reply) but cannot know whether what they
        captured was actually the user, or whether the turn end they just made was
        premature. Both of those arrive later, from the session.
        """
        if not CFG.RHYTHM:
            return 0
        with self._lock:
            return self._adaptive.offer(sample)

    # -- how the session settles them -----------------------------------------

    def accept(self, token: int) -> None:
        """That was a clean turn of the user's. Fold it into the window."""
        if not token:
            return
        with self._lock:
            sample = self._adaptive.take(token)
            if sample is None:
                return
            self._window.append(sample)
            if len(self._window) > max(1, CFG.RHYTHM_WINDOW):
                del self._window[: len(self._window) - max(1, CFG.RHYTHM_WINDOW)]
            self._accepted += 1
            self._recompute("clean", sample)

    def reject(self, token: int) -> None:
        """Not the user's, or not speech. Forget it — no evidence either way."""
        if not token:
            return
        with self._lock:
            self._adaptive.drop(token)

    def penalise(self, token: int = 0) -> None:
        """We cut the user off. Lengthen, and never learn from what the user said next.

        The sample is discarded rather than accepted for the reason in the
        module docstring: speech produced *while being interrupted* is
        defensive and compressed, and it is the single sample most able to make
        the problem worse.
        The stretch is multiplicative and applied to the current floor, so
        repeated cut-offs compound — which is what should happen. Being told
        twice in a row that we are talking over the user is much stronger evidence
        than being told once, and a linear bump would take a dozen rounds to
        reach where two rounds of this gets to. It relaxes again on its own:
        clean samples resume flowing the moment the floor is long enough to
        stop cutting the user off, and they pull it back down at RHYTHM_ADAPT.
        """
        with self._lock:
            self._adaptive.drop(token)
            self._penalties += 1
            self._adaptive.penalise()
            self._adaptive.say(
                f"cut the user off — floor stretched to "
                f"{self.floor_ms:.0f}ms (penalty {self._penalties})")

    # -- the estimate itself ---------------------------------------------------

    def _recompute(self, why: str, sample: Sample) -> None:
        """Caller holds the lock.
        The target is a high percentile of the gaps in the window, with
        headroom on top. The percentile rather than the mean because the floor
        has to clear the user's LONG pauses, not their typical ones — a mean sits in the
        middle of the distribution and therefore cuts off roughly half of their
        phrase boundaries. The headroom on
        top because sitting exactly on the observed maximum means the next
        slightly-longer pause fails.
        """
        gaps = [g for s in self._window for g in s.gaps_ms]
        if len(gaps) >= max(1, CFG.RHYTHM_MIN_GAPS):
            target = _percentile(gaps, CFG.RHYTHM_PERCENTILE) * CFG.RHYTHM_HEADROOM
            # `toward` carries the EMA and the one-way rate cap (§2.12.1
            # properties 2 and 3). The asymmetry's reason lives with it, in
            # `adaptive.py`, because it is a property of every number that
            # adapts here and not of this one — but the evidence for it is
            # this file's: without the cap, one evening of slow considered
            # speech walked the floor from 1179 to a pinned 2500,
            # and no single evening should have that much say.
            self._adaptive.toward(target)
            self._save_prior()
        else:
            gaps_note = f"{len(gaps)}/{CFG.RHYTHM_MIN_GAPS} gaps"
            self._adaptive.say(f"holding at the prior — {gaps_note}",
                               kind=ui.KIND_NOTICE)
            return

        # Printed every accepted utterance, at debug, deliberately. A gate that
        # tunes itself is exactly the kind of thing that can be quietly, badly
        # wrong for a whole session with nothing on screen to say so — which
        # has already happened once here, with the owner gate. If the floor is
        # drifting somewhere absurd this line is how it gets caught.
        self._adaptive.say(
            f"floor {self.floor_ms:.0f}ms ({why}) — "
            f"p{CFG.RHYTHM_PERCENTILE} gap {_percentile(gaps, CFG.RHYTHM_PERCENTILE):.0f}ms "
            f"over {len(gaps)} gaps / {len(self._window)} utt, "
            f"voiced {sample.speech_rate:.0%}, prior {self._prior:.0f}ms")

    # -- the cross-session prior ----------------------------------------------

    def _load_prior(self) -> float:
        """The cold-start value, and nothing more.

        Explicitly NOT the estimate: it is read once, seeds the floor, and is
        then overwritten by live measurement within a handful of utterances.
        A missing or unreadable file is not an error — it means the first
        session, and END_OF_TURN_SILENCE_MS is the right answer for that.
        """
        default = float(CFG.END_OF_TURN_SILENCE_MS)
        if not CFG.RHYTHM or not self._path:
            return default
        try:
            with open(os.path.expanduser(self._path), encoding="utf-8") as fh:
                value = float(json.load(fh).get("floor_ms", default))
        except Exception:
            return default
        # A prior from a corrupted or hand-edited file must not be able to
        # wedge a session deaf or twitchy before any measurement has happened.
        # The same clamp the live estimate uses (§2.12.1 property 1), reached
        # as a function because the `Adaptive` that owns the range does not
        # exist yet — this call is what produces its starting value.
        floor = clamp(value, CFG.RHYTHM_MIN_FLOOR_MS, CFG.RHYTHM_MAX_FLOOR_MS)
        # ...and neither must a prior that is merely DRIFTED. The clamp above
        # only catches a value that is impossible; this catches one that is
        # possible and wrong — a slow session's floor arriving as the next
        # one's cold start, well above where it belongs. There is no evidence
        # behind a number read off a
        # file, so it does not get to spend the first minutes of a session
        # being slow: the live measurement will put it back up within a handful
        # of utterances if it was genuinely earned.
        #
        # Said out loud rather than silently, because a floor quietly
        # overridden at startup is exactly the kind of thing that is wrong for
        # a whole session with nothing on screen to say so.
        start_max = float(CFG.RHYTHM_MAX_START_MS)
        if floor > start_max:
            say("rhythm",
                f"stored floor {floor:.0f}ms is above the "
                f"session-start ceiling — starting at {start_max:.0f}ms")
            floor = start_max
        return floor

    def _save_prior(self) -> None:
        """Caller holds the lock. A slow EMA, so this stays a long-run number.

        Written at RHYTHM_PRIOR_ADAPT rather than snapshotting the live floor,
        or the stored value would be "wherever the session happened to end" —
        one tired evening would then be the cold start for a month.
        """
        if not self._path:
            return
        rate = min(1.0, max(0.0, CFG.RHYTHM_PRIOR_ADAPT))
        self._prior = (1 - rate) * self._prior + rate * self.floor_ms
        if CFG.INCOGNITO:
            return          # state/16: what it learned here stays here
        try:
            disk.write_json_atomic(self._path, {"floor_ms": round(self._prior, 1)}, indent=None)
        except Exception:
            pass        # a prior we can't write is a slower first minute, not a fault

    # -- for the tests and the status line ------------------------------------

    def describe(self) -> str:
        with self._lock:
            gaps = [g for s in self._window for g in s.gaps_ms]
            return (f"floor {self.floor_ms:.0f}ms from {len(gaps)} gaps over "
                    f"{len(self._window)} utterances "
                    f"({self._accepted} accepted, {self._penalties} cut-offs)")
