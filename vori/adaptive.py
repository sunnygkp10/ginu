"""A number that is measured rather than picked, and the discipline around it.

`vori/rhythm.py` learned the end-of-turn floor from the speaker's own speech
and got it right, and then every other turn-taking constant stayed a hard-coded
guess. Design §2.12 says the mechanism generalises: *any* turn-taking constant
that is hard-coded becomes a range with the same adaptation the floor uses. This
module is that mechanism, lifted out of `rhythm.py` so the second constant to
use it inherits the whole thing rather than a re-typed half of it.

Read as a design rather than as one estimator, `rhythm.py` had seven properties
(design §2.12.1). Six of them are here — 1 to 5 and 7 — and the seventh is
deliberately not:

1. **A clamped range, not a value.** Every write goes through `clamp`. A
   range whose ends are enforced in one place cannot be half-enforced.
2. **A measured target and an EMA toward it.** `toward(target)` moves a
   fraction `alpha` of the way. The target is the caller's business — it is
   the one part that is genuinely per-constant — but the *move* is not.
3. **An asymmetric rate cap.** `toward()` is limited to `max_rise` going up
   and to `max_fall` going down. `max_fall` defaults to infinity, which is
   `rhythm.py`'s original shape: rising limited, falling free. The reason,
   from `rhythm.py`: a value that is too SHORT announces itself within a
   turn or two, because being cut off is loud. A value that is too LONG is
   paid as dead air on every single turn and nothing in the system ever
   complains about it. So the direction that can only be discovered by being
   annoying is allowed to move fast, and the direction that hides is made to
   earn it.

   `max_fall` exists because that argument has a precondition, and the
   precondition is not universal: the loud direction is only safe to leave
   uncapped while something is demonstrably listening for the shout. For the
   floor something is — cut-offs arrive regularly and `penalise` acts on
   them. For `SMART_TURN_WALL_MS` the equivalent shout was measured at 0 of
   103 (`wall.py`), so its descent has nothing *proven* to catch it and is
   rate-capped in that direction instead. The asymmetry that never changes
   is not up-versus-down, it is measurement versus evidence: `toward()` is
   capped, `penalise()` is not.
4. **An evidence-driven penalty, exempt from that cap.** `penalise()`
   multiplies rather than adds, so repeated evidence compounds, and it skips
   the rate limit entirely. Being told twice in a row that we got it wrong is
   much stronger evidence than being told once, and a cut-off is evidence, not
   drift. This is the one place a value may move faster than `max_rise`, and
   that is the whole point of it.
5. **Provisional samples, settled later by token.** `offer()` returns a token;
   `take()` / `drop()` settle it. Whether a sample was contaminated is usually
   only answerable downstream, after the thing that would tell you has
   happened, so the sample waits.
7. **Visible.** Every write fires `note`, which is how the live value reaches
   the settings surface, and `say()` puts a debug line on the screen. A gate
   that tunes itself is exactly the kind of thing that can be quietly, badly
   wrong for a whole session with nothing on screen to say so — which has
   already happened here twice, with the owner gate and with a drifted prior.
Property 6 — *contamination excluded by construction* — is **not** here, and
that is not an oversight. Which samples are poison is the one thing that cannot
be generic: for the floor it is cut-offs, barge-ins and speech that turned out
not to be the user's; for a wall it will be something else entirely. What this module
gives property 6 is the *plumbing* it needs (tokens, `drop`, a penalty that
inverts rather than discards) and nothing about the policy.

Every bound is late-bound on purpose. `lo`, `hi`, `alpha`, `max_rise` and
`penalty` all accept a callable as readily as a number, because the numbers
they usually read live on `CFG`, which is mutable at runtime — a settings
slider moves one, and the tests move several. An `Adaptive` that snapshotted
its bounds at construction would quietly ignore both.

What this module is NOT: it is not a place to put the measurement. `toward()`
takes a target that somebody else computed from somebody else's evidence. The
moment a percentile or a window appears in here, the second constant to adopt
it will have to fight the first one's statistics.
"""
from __future__ import annotations

import threading
from typing import Callable, Generic, TypeVar

from . import ui

T = TypeVar("T")

#: Anywhere a bound is accepted, a zero-argument callable returning one is too.
Bound = float | int | Callable[[], float]


def _num(bound: Bound) -> float:
    """Resolve a bound that may be a live reader rather than a number."""
    return float(bound() if callable(bound) else bound)


def clamp(value: float, lo: Bound, hi: Bound) -> float:
    """Property 1, as a function, because two callers need it before there is
    an `Adaptive` to ask.

    `max` before `min` so that a nonsensical range (`lo > hi`) resolves to
    `hi` rather than to `lo` — an inverted range is a bug either way, but
    ending up at the ceiling of a turn-taking number is patient and ending up
    at its floor is twitchy, and of the two wrong answers patient is the one
    that can be noticed and corrected by the person it happens to.
    """
    return min(_num(hi), max(_num(lo), float(value)))


def say(name: str, detail: str, kind: str = "system") -> None:
    """Property 7's debug line, tagged with whose number moved.

    A module function as well as a method because the interesting moments
    include construction — a prior clamped down at startup has to announce
    itself, and at that point the `Adaptive` it belongs to does not exist yet.
    """
    ui.event(kind, f"[{name}] {detail}", ui.DEBUG)


class Adaptive(Generic[T]):
    """One measured number: its range, its movement, and its visibility.

    Not thread-safe by itself. It owns a `lock` and expects its owner to hold
    it, rather than locking each method, because the owner's operations are
    compound — "pop this pending sample, fold it into the window, recompute" is
    one critical section and three calls in here. Per-method locking would
    either be a lie or force a re-entrant lock to paper over it. The one
    exception is `value`, which is read without the lock by design: it is read
    per audio frame on the listen thread, and a float assignment is atomic
    under the GIL.
    """

    def __init__(
        self,
        name: str,
        *,
        start: float,
        lo: Bound,
        hi: Bound,
        alpha: Bound,
        max_rise: Bound,
        max_fall: Bound = float("inf"),
        penalty: Bound = 1.0,
        max_pending: int = 8,
        derive: Callable[[float], None] | None = None,
        note: Callable[[float], None] | None = None,
    ) -> None:
        #: What the debug lines are tagged with, e.g. "rhythm".
        self.name = name
        #: Held by the owner across its own compound operations.
        self.lock = threading.Lock()
        self._lo = lo
        self._hi = hi
        self._alpha = alpha
        self._max_rise = max_rise
        # Infinity rather than None so `toward` has one shape for both
        # directions and no owner has to be asked which of two code paths it
        # is on. `value - inf` is `-inf`, which no float is below.
        self._max_fall = max_fall
        self._penalty = penalty
        self._max_pending = max_pending
        # `derive` keeps a dependent cache in step (the floor's frame count is
        # the live example: trivial arithmetic, but recomputed per frame it is
        # not free). `note` is property 7's other half — the settings-surface
        # notifier. Two hooks rather than one because they are not the same
        # thing: a cold start updates the cache and must NOT announce itself as
        # a learned change, and `seed()` is the difference between them.
        self._derive = derive
        self._note = note
        self._pending: dict[int, T] = {}
        self._next_token = 1
        self._value = 0.0
        self.seed(start)

    # -- what the hot path reads ----------------------------------------------

    @property
    def value(self) -> float:
        return self._value

    # -- property 1: the range -------------------------------------------------

    def clamp(self, value: float) -> float:
        """This number's own range, read live."""
        return clamp(value, self._lo, self._hi)

    def set(self, value: float) -> float:
        """Clamp, store, keep the caches in step, and tell the surface.

        The single write path. Everything below goes through here, so property
        1 and property 7 hold for every movement by construction rather than
        by four callers each remembering.
        """
        self._value = self.clamp(value)
        if self._derive is not None:
            self._derive(self._value)
        if self._note is not None:
            self._note(self._value)
        return self._value

    def seed(self, value: float) -> float:
        """The cold start: set the value without announcing it, and without
        clamping it.

        Unclamped because the caller's cold start has its own rules and has
        already applied them — the stored floor, for instance, is clamped to
        the range AND to a tighter session-start ceiling before it gets here,
        and re-clamping would be a no-op at best.

        Silent because there is no evidence behind a starting value, and a
        settings surface that reports one as a fresh measurement is reporting
        a guess as a finding.
        """
        self._value = float(value)
        if self._derive is not None:
            self._derive(self._value)
        return self._value

    # -- properties 2 and 3: the measured move, rate-capped one way ------------

    def toward(self, target: float) -> float:
        """Move a fraction of the way to a target somebody else measured.

        Rising is capped at `max_rise` per call and falling at `max_fall`,
        which defaults to infinity. See property 3 in the module docstring
        for why the default is one-sided and what has to be true before a
        constant may leave the other side uncapped.
        """
        alpha = min(1.0, max(0.0, _num(self._alpha)))
        moved = (1 - alpha) * self._value + alpha * float(target)
        rise = max(0.0, _num(self._max_rise))
        if moved > self._value + rise:
            moved = self._value + rise
        fall = max(0.0, _num(self._max_fall))
        if moved < self._value - fall:
            moved = self._value - fall
        return self.set(moved)

    # -- property 4: evidence, and it does not queue ---------------------------

    def penalise(self, factor: Bound | None = None) -> float:
        """We got it wrong in the direction that hurts. Move, now.

        Multiplicative and applied to the *current* value, so a run of them
        compounds; exempt from `max_rise`, because the rate cap exists to stop
        a value drifting on weak evidence and this is the strong kind. It
        relaxes again on its own the moment clean measurements resume — see
        `toward`, which has no floor under how fast it may fall.

        `max(1.0, ...)` so a mis-set factor below 1 cannot turn the penalty
        into a reward. A penalty that moved the wrong way would be the exact
        positive-feedback loop this whole mechanism exists to prevent.
        """
        f = self._penalty if factor is None else factor
        return self.set(self._value * max(1.0, _num(f)))

    # -- property 5: provisional samples, settled by token ---------------------

    def offer(self, sample: T) -> int:
        """Park a sample pending a verdict. Returns a token to settle it with."""
        token = self._next_token
        self._next_token += 1
        self._pending[token] = sample
        # A pending map that grows is a bug somewhere upstream, not a reason to
        # leak: keep the newest few and drop the rest silently.
        if len(self._pending) > self._max_pending:
            for stale in sorted(self._pending)[: -self._max_pending]:
                del self._pending[stale]
        return token

    def take(self, token: int) -> T | None:
        """Claim a pending sample — the verdict came back usable."""
        return self._pending.pop(token, None)

    def drop(self, token: int) -> None:
        """Forget a pending sample — no evidence either way, or poison."""
        self._pending.pop(token, None)

    @property
    def pending(self) -> dict[int, T]:
        """The unsettled samples. For the tests and for a status line."""
        return self._pending

    # -- property 7: visible ----------------------------------------------------

    def say(self, detail: str, kind: str = "system") -> None:
        """A debug line, tagged with this number's name."""
        say(self.name, detail, kind)

    def describe(self) -> str:
        return (f"{self.name} {self._value:.0f} in "
                f"[{_num(self._lo):.0f}, {_num(self._hi):.0f}]")

    @property
    def range(self) -> tuple[float, float]:
        """This number's live range. For a status line and for the tests."""
        return _num(self._lo), _num(self._hi)

    def __repr__(self) -> str:      # pragma: no cover - diagnostics only
        return f"<Adaptive {self.describe()}>"


__all__ = ["Adaptive", "Bound", "clamp", "say"]
