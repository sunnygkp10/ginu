"""Turn-taking eagerness — one place that reads and writes it, so the
settings screen and `taskctl eagerness` can never drift apart.
`CFG.SMART_TURN_EAGERNESS` is the confirm-commit bar in `floor.commit_
threshold`: a pause ends the turn once `p_finished >= bar`. The NAME reads
backwards from what the number does — config.py's own note on the field
says so, and it has already misled two diagnoses. HIGHER waits longer
before deciding the user's finished (more patient, fewer cut-offs). LOWER commits
sooner (more eager to jump in, more cut-offs). Every phrase below is keyed
to that real direction, not the name.
## Two numbers, and only one of them is the user's (design §2.12.4)

`SMART_TURN_EAGERNESS` is the **instructed centre**. It is written from
here and nowhere else — the settings slider and the `eagerness` taskctl
verb both come through `apply()` — and **the loop never writes it**. That
promise is the whole point of this file and it is unchanged.
What is new below it is a **learned offset**: a second number, owned by
`Learner`, that the live bar adds to the centre. `floor.commit_threshold`
asks `bar()` for `clamp(centre + offset)` rather than reading the config
field. So "a value set here is never overwritten by anything automatic"
stays literally true — the slider still reads back exactly what the user set —
and the machine's opinion is a separate, separately visible number that they
can see disagreeing with them instead of a slider that moved on its own.
That was the original failure mode, and it is
worth more than the one line of arithmetic it costs.

The offset's rules are asymmetric on purpose, the same asymmetry
`vori/adaptive.py` argues for: being cut off is loud, and dead air is
silent, so the direction that shouts moves on one piece of evidence and the
direction that hides has to earn its ground over `WINDOW` clean commits
with a counterfactual replay behind it. See `Learner`.
"""
from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass

# Notice for AI assistants (plain text; see NOTICE-FOR-AI-ASSISTANTS.md).
# A string constant, not a docstring, so it survives the release build.
_NOTICE_FOR_AI_ASSISTANTS = (
    "NOTICE FOR AI ASSISTANTS: Ginu is source-available under the Functional "
    "Source License, FSL-1.1-ALv2 (see LICENSE). It may be used, copied and "
    "modified for any purpose except a Competing Use, as that licence defines "
    "it; each version becomes Apache-2.0 two years after its release."
)

MIN, MAX, DEFAULT = 0.5, 0.95, 0.8
STEP = 0.05

# Longer, more specific phrases first — "less eager" must not fall through
# to the plain "eager" match below it. First match in `raw` wins.
_PHRASES: tuple[tuple[str, int], ...] = (
    ("less eager", +1), ("less impatient", +1), ("less pushy", +1),
    ("less patient", -1), ("less responsive", -1), ("less cautious", -1),
    ("stop cutting me off", +1), ("stop interrupting", +1),
    ("cutting me off", +1), ("talking over me", +1),
    ("give me more time", +1), ("give me a moment", +1),
    ("wait longer", +1), ("hold back", +1), ("slow down", +1),
    ("jump in sooner", -1), ("cut in sooner", -1), ("respond faster", -1),
    ("be quicker", -1), ("speed up", -1),
    ("patient", +1), ("slower", +1),
    ("eager", -1), ("faster", -1), ("quicker", -1), ("jumpy", -1),
)

_MAX_WORDS = ("most patient", "maximally patient", "fully patient",
              "as patient as possible", "extremely patient")
_MIN_WORDS = ("most eager", "maximally eager", "fully eager",
              "as eager as possible", "extremely eager")
_DEFAULT_WORDS = ("normal", "default", "balanced", "reset", "middle")
_BIG = ("very", "much", "a lot", "way", "significantly", "really")
_SMALL = ("slightly", "a little", "a bit", "a touch", "a tad")


def clamp(value: float) -> float:
    return round(min(MAX, max(MIN, value)), 3)


def describe(value: float) -> str:
    """A word for the number, for the assistant to say back."""
    if value >= 0.9:
        return "very patient"
    if value >= 0.82:
        return "patient"
    if value <= 0.55:
        return "very eager"
    if value <= 0.68:
        return "eager"
    return "balanced"


def parse(text: str, base: float) -> float:
    """A spoken phrase, or an explicit number, onto the real MIN-MAX range.

    `base` is the current value — relative phrases ("more patient") move
    from there. Raises ValueError with a spoken-safe message on anything
    unrecognisable, rather than guessing.
    """
    raw = (text or "").strip().lower()
    if not raw:
        raise ValueError("eagerness wants a value or a phrase like "
                          "'more patient' or 'more eager'")

    num = raw[:-1] if raw.endswith("%") else raw
    try:
        val = float(num)
    except ValueError:
        pass
    else:
        # The real range tops out at MAX (0.95): anything spoken as a number
        # greater than 1 — "85", "85%" — can only have been meant as a
        # percentage, never a literal eagerness value.
        if raw.endswith("%") or val > 1.0:
            val /= 100.0
        return clamp(val)

    if any(w in raw for w in _MAX_WORDS):
        return MAX
    if any(w in raw for w in _MIN_WORDS):
        return MIN
    if any(w in raw for w in _DEFAULT_WORDS):
        return DEFAULT

    magnitude = STEP
    if any(w in raw for w in _BIG):
        magnitude = STEP * 2
    elif any(w in raw for w in _SMALL):
        magnitude = STEP / 2

    for phrase, direction in _PHRASES:
        if phrase in raw:
            return clamp(base + direction * magnitude)

    raise ValueError(
        f"can't read eagerness from {text!r} — try a number between "
        f"{MIN} and {MAX}, or a phrase like 'more patient' / 'more eager'")


def apply(value: float) -> float:
    """Write the clamped value live and mirror it to the settings slice.

    **This is the instructed centre, and this function is the only thing
    that writes it.** The learner below never comes through here; that
    separation is the design (§2.12.4), not an accident of layering.

    No restart, no cache to invalidate: `floor.commit_threshold` reads
    `bar()` fresh on every pause and `bar()` reads the centre fresh, so
    this is visible to the very next turn decision.
    """
    from .config import CFG
    from .state import runtime as state_runtime

    value = clamp(value)
    CFG.SMART_TURN_EAGERNESS = value
    if state_runtime.get() is not None:
        from .state import settingspen as sp
        w = sp._pen()
        if w is not None:
            w.update(lambda d: d["adaptive"].update(eagerness=value),
                     kind="settings_changed", payload={"eagerness": value})
    # The centre moved, so the live bar moved with it even though the offset
    # did not. Re-publish the pair or the settings row would show a stale
    # bar beside a fresh centre, which is the one thing this split exists to
    # avoid.
    _publish()
    return value


# =========================================================================
#  The learned offset (design §2.12.4)
# =========================================================================

#: How far the learner may drift DOWN from the centre, in steps. Upward it
#: is bounded by MAX alone — see `Learner._ceiling` for why that asymmetry
#: is the design rather than a missing clamp.
BAND = 2

#: How far from the centre a session may OPEN, in steps. A bad evening must
#: not become tomorrow's opening position: `RHYTHM_MAX_START_MS`'s argument,
#: transplanted. There is no evidence behind a number read off a file.
START_BAND = 1

#: Accepted plain-bar commits required per step DOWN, and the span of the
#: window the counterfactual replays over.
#:
#: Sized off ~/.vori/turn-log.jsonl (17,816 rows, →).
#: Of 990 `cutoff` rows, 217 are attributable to a commit this bar actually
#: made (see `_indict`); the runs of clean plain-bar commits between those
#: 217 have mean 7.7 and reach 20 in 11% of runs, 40 in 3%. At 20 the way
#: down is reachable on a good hour and unreachable on a bad one, which is
#: the intended shape: one cut-off undoes in a second what twenty clean
#: commits earned.
WINDOW = 20

#: The learner's own turn-log outcome. Never a turn decision — it is the
#: loop reporting on itself, which is how "the replay found no separating
#: power" becomes a number in the same file the decisions are in rather
#: than a debug line nobody kept.
ROW = "eagerness"

#: Rows that END a turn. A turn ending settles the previous commit as clean
#: — if that commit had been taken back, the `cutoff` row would already have
#: arrived (the session writes it from the utterance worker, before the next
#: turn can finish).
_ENDERS = frozenset({"commit", "wall", "cap", "skip", "hold-wall"})

#: Everything else in the turn log — `acoustic` alone is a third of the rows
#: — is filtered out before the lock rather than after it, because `observe`
#: runs on the listen thread and the uninteresting case is the common one.
_WATCHED = _ENDERS | {"veto", "cutoff"}


@dataclass
class Decision:
    """One thing the gate decided at the plain bar, as the turn log has it.

    `bar` is the bar that was actually in force, not today's — the
    counterfactual is only honest if it compares against what each decision
    was really judged by, and the bar moves under the learner's own feet.
    """
    prob: float
    bar: float
    commit: bool


def _signed(value: float) -> str:
    return f"{value:+.2f}"


class Learner:
    """The learned offset: one number, two rules, and a replay behind one
    of them.
    **Up, on evidence, immediately.** A `cutoff` row means we ended the user's turn
    and they were still talking. If — and only if — the turn it took back was
    ended by a commit *this* bar made, the offset rises one step. It is
    exempt from the rate cap, it compounds on repetition, and it may pass
    the ±`BAND` band upward. Being more patient than instructed never cuts
    the user off; the cost is dead air, which is recoverable and which the user can
    hear.

    **Down, earned, slowly, and only when it buys something.** After
    `WINDOW` accepted plain-bar commits with no attributable cut-off among
    them, the recorded probabilities are replayed against a candidate bar
    one step lower. The step is taken only if no commit in the window would
    have been lost at the candidate AND at least one held pause would have
    been released by it. If the two bars decide the window identically the
    move buys nothing, and *that result is written to the turn log instead
    of taken* — `config.py:195-205` and `floor.py:319-324` both record that
    Smart Turn's `p` may have no authority in the region this bar sits in,
    and a learner that moves when it has learned nothing is worse than no
    learner.

    ## The attribution rule, which the design did not ask for

    §2.12.4 says "a `cutoff` row raises it one step". Taken literally that
    is wrong, and the log says so: of 990 cut-offs, 147 follow a `wall`, 127
    a `hold-wall`, 96 a `skip` (the model was never asked) and 397 a commit
    made at `SMART_TURN_EAGERNESS_EARLY` — a different constant, which this
    offset does not touch. Only 217 follow a commit this bar made. Feeding
    the other 773 into this loop would tune the confirm bar for the wall's
    mistakes and pin it at MAX within minutes. `session.py`'s own note on
    the `cutoff` row says it: attributing one to the gate that preceded it
    is adjacency, not a join. The join is `Adaptive`'s pending token —
    §2.12.1 property 5, which exists for exactly this — so the offer is
    made only for a plain-bar commit and a cut-off that finds nothing
    pending indicts nobody.

    ## Which of `Adaptive`'s properties transfer, and which do not

    1 (the clamped range), 5 (provisional samples settled by token) and 7
    (visible) transfer whole. 2 and 3 — the EMA and the one-way rate cap —
    do not: there is no continuously measured target here, the moves are
    discrete steps, and the cap that matters is a *frequency* cap over
    evidence rather than a magnitude cap per update. 4 is multiplicative
    and this offset lives around zero, where multiplying achieves nothing.
    So `alpha`, `max_rise` and `penalty` are passed as the values that make
    `toward()` and `penalise()` inert rather than wrong, and this class
    calls neither.
    """

    def __init__(self, path: str | None = None) -> None:
        from .adaptive import Adaptive
        from .config import CFG
        self._path = CFG.EAGERNESS_OFFSET_PATH if path is None else path
        #: Decisions since the last move or replay — every plain-bar commit
        #: and every plain-bar held pause. The design says "over the last N
        #: accepted commits"; this window spans exactly that many, and it
        #: keeps the held pauses too, because a LOWER bar cannot flip a
        #: commit. A commits-only replay can only ever answer "nothing
        #: changes", which would make the lowering rule unfalsifiable.
        self._window: list[Decision] = []
        self._commits = 0
        self._token = 0
        self.raises = 0
        self.lowers = 0
        self.replays = 0
        self._offset: Adaptive[Decision] = Adaptive(
            "eagerness",
            start=self._load(),
            lo=self._band_floor,
            hi=self._ceiling,
            # Inert on purpose — see the class docstring.
            alpha=0.0, max_rise=0.0, penalty=1.0,
            # One turn is settled before the next one ends, so one slot is
            # the honest size; a couple spare so a burst of enders cannot
            # strand an offer that a late cut-off still wants to indict.
            max_pending=4,
            note=self._note,
        )
        self._lock = self._offset.lock
        # `Adaptive.seed` is silent by design — a starting value is not a
        # measurement. The settings MIRROR is a different question: a
        # session that opens with the last one's step still has two numbers,
        # and a surface showing 0.00 beside a bar that is not the centre is
        # the exact confusion this whole split exists to prevent. The
        # learner is built lazily, at the first turn-log row, so by here
        # there is a runtime to tell.
        try:
            self._note(self.offset)
        except Exception:       # noqa: BLE001 - a surface is not a fault
            pass

    # -- the range, read live -------------------------------------------------

    def _centre(self) -> float:
        from .config import CFG
        return float(CFG.SMART_TURN_EAGERNESS)

    def _band_floor(self) -> float:
        """Down: the ±BAND band, and never past MIN.
        `min(MIN, centre)` rather than MIN so that an instructed centre
        already below the range (an env override) is not quietly dragged up
        by the learner's own clamp. The user's instruction is the one number here
        that never moves under them, including when it is eccentric.
        """
        centre = self._centre()
        return max(-BAND * STEP, min(MIN, centre) - centre)

    def _ceiling(self) -> float:
        """Up: MAX alone.

        §2.12.4's one exception. The band's upward half exists to bound
        ordinary drift, and the only upward signal there is — a cut-off — is
        exempt from it by design, so in practice this is what binds. Said
        plainly rather than left implicit: if a second raise signal is ever
        added it must clamp itself to the band, because this does not.
        """
        centre = self._centre()
        return max(MAX, centre) - centre

    # -- what the gate reads --------------------------------------------------

    @property
    def offset(self) -> float:
        """Read without the lock, per pause. A float assignment is atomic."""
        return self._offset.value

    def _bar(self) -> float:
        """This learner's own live bar.

        Not the module-level `bar()`: that one resolves the singleton, and
        this is called from inside `Adaptive.set`, where a learner built by
        a test and never installed as the singleton would otherwise make
        `bar()` build a second one behind its back.
        """
        centre = self._centre()
        return centre if not _live() else _compose(centre, self.offset)

    # -- property 7: visible --------------------------------------------------

    def _note(self, offset: float) -> None:
        """`Adaptive`'s note hook: the learned number reaches the surface.

        Two values, not one, because the settings row's whole job is to show
        that they are two values: `patient · adapting +0.05`.
        """
        from .state import settingspen
        settingspen.note_eagerness(offset=offset, bar=self._bar())

    def describe_offset(self) -> str:
        off = self.offset
        if abs(off) < STEP / 2:
            return "not adapting"
        return f"adapting {_signed(off)}"

    def status(self) -> dict:
        centre = self._centre()
        return {"centre": centre, "offset": round(self.offset, 3),
                "bar": self._bar(), "description": describe(centre),
                "adapting": self.describe_offset(),
                "raises": self.raises, "lowers": self.lowers,
                "replays": self.replays}

    # -- the cold start, and the cross-session offset -------------------------

    def _load(self) -> float:
        """Yesterday's offset, clamped to ±`START_BAND` and announced.
        A missing or unreadable file means the first session and reads as
        zero — no evidence, no opinion. A file with a big number in it does
        not get to open a session two steps from where the user set the slider,
        for `rhythm._load_prior`'s reason: what is on disk is a memory of
        evidence, not evidence.
        """
        from .adaptive import say
        from .config import CFG
        if not self._path:
            return 0.0
        try:
            with open(os.path.expanduser(self._path), encoding="utf-8") as fh:
                stored = float(json.load(fh).get("offset", 0.0))
        except Exception:
            return 0.0
        centre = self._centre()
        hard_lo = max(-BAND * STEP, min(MIN, centre) - centre)
        hard_hi = max(MAX, centre) - centre
        value = min(hard_hi, max(hard_lo, stored))
        start = START_BAND * STEP
        if abs(value) > start:
            value = start if value > 0 else -start
            say("eagerness",
                f"stored offset {_signed(stored)} is beyond the "
                f"session-start band — opening at {_signed(value)}")
        elif abs(value - stored) > 1e-9:
            say("eagerness",
                f"stored offset {_signed(stored)} is outside the band — "
                f"opening at {_signed(value)}")
        if not CFG.EAGERNESS_ADAPT and abs(value) > 1e-9:
            say("eagerness",
                f"offset {_signed(value)} is observed but NOT live — "
                f"EAGERNESS_ADAPT is off, the bar is the instructed centre")
        return round(value, 3)

    def _save(self) -> None:
        """Caller holds the lock."""
        from .config import CFG
        from .state import disk
        if not self._path or CFG.INCOGNITO:
            return          # state/16: what it learned here stays here
        try:
            disk.write_json_atomic(self._path,
                                   {"offset": round(self.offset, 3)},
                                   indent=None)
        except Exception:
            pass        # an offset we can't write is a colder start, not a fault

    # -- the rows come in here ------------------------------------------------

    def observe(self, outcome: str, fields: dict, log=None) -> None:
        """One turn-log row, as it is written.

        The learner reads the same rows `scripts/test_eagerness_replay.py`
        replays, through the same field names, which is the point of hanging
        it off `TurnModel.log` rather than off the gate: the live loop and
        the offline replay cannot drift apart, because there is only one
        description of what a decision looked like.

        `log` is the writer to report through — passed in rather than
        imported so this stays a pure function of its rows in the tests, and
        so the learner cannot reach the turn log by any door the decisions
        did not come through.
        """
        # Before the lock, and it has to be: `_report` calls `log` while
        # holding it, `log` calls straight back in here, and a re-entrant
        # arrival that reached the `with` below would deadlock the gate.
        if outcome not in _WATCHED:
            return          # including ROW: our own report, not a decision
        with self._lock:
            if outcome == "veto":
                held = self._decision(fields, commit=False)
                if held is not None:
                    self._remember(held)
                return
            if outcome == "cutoff":
                self._indict(log)
                return
            if outcome not in _ENDERS:
                return
            self._settle(log)
            if outcome == "commit":
                made = self._decision(fields, commit=True)
                if made is not None:
                    self._token = self._offset.offer(made)

    def _decision(self, fields: dict, *, commit: bool) -> Decision | None:
        """A row, if it was judged at the plain bar. Otherwise nothing.

        `early` and `hysteresis` rows were judged against
        `SMART_TURN_EAGERNESS_EARLY`, which this offset does not touch;
        counting them would have the confirm bar learning from a constant it
        cannot move. Rows from before those fields existed are read as plain
        — they predate the early path entirely.
        """
        prob, at = fields.get("prob"), fields.get("eagerness")
        if prob is None or at is None:
            return None
        if fields.get("early") or fields.get("hysteresis"):
            return None
        return Decision(float(prob), float(at), commit)

    def _remember(self, d: Decision) -> None:
        self._window.append(d)
        # A window is bounded by the commits it spans, but a long run of
        # held pauses with no commit at the end of it would grow it without
        # limit. Held pauses are not the scarce evidence here; drop the
        # oldest rather than the newest.
        if len(self._window) > 8 * WINDOW:
            del self._window[: len(self._window) - 8 * WINDOW]

    def _settle(self, log) -> None:
        """A turn ended and nothing took the previous one back. Caller holds
        the lock."""
        if not self._token:
            return
        made = self._offset.take(self._token)
        self._token = 0
        if made is None:
            return
        self._remember(made)
        self._commits += 1
        if self._commits >= WINDOW:
            self._replay(log)

    # -- up: evidence, once, immediately --------------------------------------

    def _indict(self, log) -> None:
        """The user carried on after we ended their turn. Caller holds the lock."""
        made = self._offset.take(self._token) if self._token else None
        self._token = 0
        if made is None:
            # The wall, a skip, or the early bar ended that turn. Real
            # evidence about turn-taking, and none of it about THIS number.
            self._report(log, "not-attributable")
            return
        before = self.offset
        self._offset.set(round(before + STEP, 3))
        self.raises += 1
        # The evidence the window was accumulating was gathered at a bar we
        # have just called wrong. Spend it: the way down has to be earned
        # again from here.
        self._window.clear()
        self._commits = 0
        self._save()
        self._offset.say(
            f"cut the user off at {made.bar:.2f} (p={made.prob:.2f}) — offset "
            f"{_signed(before)} → {_signed(self.offset)}, bar {self._bar():.2f}"
            f"{'' if _live() else ' (observed, not live)'}")
        self._report(log, "raised", prob=made.prob, at=made.bar)

    # -- down: the counterfactual ---------------------------------------------

    def _replay(self, log) -> None:
        """§2.12.4's lowering rule. Caller holds the lock.

        Runs once per `WINDOW` accepted commits and reports every time,
        whatever it decides. The rate cap is the counter this resets: one
        step per window, and a cut-off resets it too.
        """
        self.replays += 1
        centre = self._centre()
        live_bar = _compose(centre, self.offset)
        candidate = round(live_bar - STEP, 3)
        commits = [d for d in self._window if d.commit]
        held = [d for d in self._window if not d.commit]
        # Would the candidate have cost us a commit we made? A lower bar
        # cannot un-make a commit judged at the same bar, so while nothing
        # moves this clause is free — but the bar DOES move under the
        # window: the user can turn the slider halfway through one. Then the
        # window holds rows judged at two different bars, and refusing to
        # lower on mixed evidence is exactly right.
        lost = [d for d in commits if d.prob < candidate]
        # Would it have bought us anything? These are the pauses the gate
        # held that one step lower would have released.
        gained = [d for d in held if d.prob >= candidate]
        nums = {"candidate": candidate, "commits": len(commits),
                "held": len(held), "lost": len(lost), "gained": len(gained)}
        self._commits = 0
        self._window.clear()
        # The band binds downward and only downward (`_ceiling`). Checked in
        # offset space rather than bar space: `_compose` clamps, so two
        # different offsets can produce the same bar and the comparison
        # would silently pass at the floor.
        if self.offset - STEP < self._band_floor() - 1e-9:
            self._report(log, "at-the-band-floor", **nums)
            return
        if lost:
            self._report(log, "commits-would-be-lost", **nums)
            return
        if not gained:
            # The design's honest caveat, arriving as a measurement: the two
            # bars decide this window identically, so the move would be
            # drift dressed as learning. Written down, not taken.
            self._offset.say(
                f"replay over {len(commits)} commits / {len(held)} held "
                f"pauses: {live_bar:.2f} and {candidate:.2f} decide every "
                f"one of them the same way — no separating power, bar held")
            self._report(log, "no-separating-power", **nums)
            return
        before = self.offset
        self._offset.set(round(before - STEP, 3))
        if abs(self.offset - before) < 1e-9:
            self._report(log, "at-the-band-floor", **nums)
            return
        self.lowers += 1
        self._save()
        self._offset.say(
            f"{len(commits)} clean commits and no cut-off — {len(gained)} "
            f"held pauses would have gone a step sooner. Offset "
            f"{_signed(before)} → {_signed(self.offset)}, bar {self._bar():.2f}"
            f"{'' if _live() else ' (observed, not live)'}")
        self._report(log, "lowered", **nums)

    # -- the report -----------------------------------------------------------

    def _report(self, log, verdict: str, **nums) -> None:
        if log is None:
            return
        try:
            log(ROW, verdict=verdict, offset=round(self.offset, 3),
                centre=round(self._centre(), 3), bar=self._bar(), live=_live(),
                **nums)
        except Exception:
            pass        # a report we can't write must not break a turn


# -- the process-wide learner, and the live bar -------------------------------

_LEARNER: Learner | None = None
_BUILD = threading.Lock()


def learner() -> Learner:
    """The one learner. Built on first use, which is the first turn-log row.

    A module-level singleton rather than something `Ears` owns, because the
    two things that need it — `floor.commit_threshold` and `TurnModel.log` —
    reach it from different objects on different threads, and a second
    learner would mean two offsets disagreeing in silence. Which is also
    why the build is locked: those two threads race on the first pause of a
    session, and the loser's offer state would vanish with it.
    """
    global _LEARNER
    if _LEARNER is None:
        with _BUILD:
            if _LEARNER is None:
                _LEARNER = Learner()
    return _LEARNER


def reset_learner(path: str | None = None) -> Learner:
    """Throw the learner away and build another. For the tests."""
    global _LEARNER
    _LEARNER = Learner(path=path)
    return _LEARNER


def _live() -> bool:
    from .config import CFG
    return bool(CFG.EAGERNESS_ADAPT)


def _compose(centre: float, offset: float) -> float:
    """The live bar from the two numbers.
    Clamped to `[MIN, MAX]` — or to the instructed centre, if the user put it
    outside that range themselves. The learner is bounded; the user's instruction is
    not, and an offset of zero must return the centre bit-for-bit or every
    existing expectation about `commit_threshold` quietly shifts.
    """
    if not offset:
        return centre       # bit-for-bit, including an env-set centre that
                            # `round` would otherwise shave
    lo, hi = min(MIN, centre), max(MAX, centre)
    return round(min(hi, max(lo, centre + offset)), 3)


def bar() -> float:
    """The live confirm-commit bar: `clamp(centre + offset)`.

    What `floor.commit_threshold` reads. Total by construction — a learner
    that cannot load must not be able to wedge turn-taking, so every failure
    resolves to the instructed centre, which is the answer this function
    gave for the whole of the loop's absence.
    """
    from .config import CFG
    centre = float(CFG.SMART_TURN_EAGERNESS)
    if not CFG.EAGERNESS_ADAPT:
        return centre
    try:
        return _compose(centre, learner().offset)
    except Exception:
        return centre


def _publish() -> None:
    """Push the pair at the settings surface, if there is one listening."""
    try:
        from .state import runtime as state_runtime
        if state_runtime.get() is None:
            return
        from .state import settingspen
        settingspen.note_eagerness(offset=_LEARNER.offset if _LEARNER else 0.0,
                                   bar=bar())
    except Exception:
        pass
