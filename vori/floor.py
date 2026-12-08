"""Who holds the conversational floor — and therefore what "finished" means.
"Is this turn finished?" has been asked as one question with one answer, and
that is the bug behind both of the failures logged. The question
has an OPPOSITE correct answer depending on who currently holds the floor:
1. **INTERRUPT** — we are speaking, or working audibly on a turn. Anything the user
   says is a bid for the floor. "Hello", "wait", "stop", "no" — one word, no
   punctuation, prosodically a fragment — is the STRONGEST possible interrupt
   signal, and Smart Turn scores exactly that shape at p≈0.01 "unfinished".
   So in this state the prosody veto is not merely unhelpful, it is inverted:
   the evidence it reads as "the user hasn't finished" is the evidence that the
   user means it. Turn the veto off, and don't make the user wait a learned
   conversational floor either — they are talking over us, and the sooner the
   words reach the session the sooner the audio dies.
   Logged: three vetoes at p=0.0064 / 0.4028 / 0.0157 against one short
   question — many seconds of the user being heard continuously and never
   answered, ended only by the veto
   cap. The barge path was never reachable: it is only consulted at utterance
   OPEN (`ears._listen_loop`, `if busy and not in_speech`), so an utterance
   that opened in a gap and then had a reply start over the top of it has no
   exit except the endpointer committing.
   The floor itself must still be the user's measured one, though. Previously a
   partial that read "done" could cut even this floor to
   END_OF_TURN_COMPLETE_FACTOR — with the veto already off, nothing checked
   that shortened clock, and it was cut into 25.7% of the time against 4.8%
   when the floor was met. `Policy.may_shorten` is off here now — but only
   where the acceleration has already been withdrawn, which is where all of
   that evidence was taken. A two-word bid still passing `_fast_path_ok` keeps
   its short clock, because otherwise this state waits longer than LEADING and
   the paragraph above means nothing. See `Policy` for the invariant.
2. **LEADING** — the user has the floor, we are silent, and we have not asked them
   anything. This is ordinary conversation and the current behaviour is right:
   a short utterance means mid-thought, so wait, and keep both the learned
   floor and the prosody veto. What changes here is the CONFIDENCE demanded of
   a commit — see `commit_threshold` — because the same log shows the mirror
   failure: p=0.5098, a coin flip, committed over the user.

3. **ANSWERING** — we ended on a question and are waiting for the answer.
   Here a short utterance is a COMPLETE turn — "yes", "go ahead", "do it",
   "no" — and the veto scores it as a fragment for the same reason it does in
   state 1. Off, and minimal floor.

   This state has a second consumer, and it is the one that was doing real
   damage: `barge.BACKCHANNEL` contains "yes", "ok", "okay", "right", "sure"
   and "fine", so an approval said over the tail of the question we had just
   asked was classified as a nod and discarded. `barge.classify` cannot fix
   that from the text — the word is genuinely identical between a nod and an
   answer — because the distinguishing information is in what WE said. Same
   flag, both subsystems, never implemented twice: `session._awaiting_answer`.

   Same residual bug as state 1, same fix, same date, and the same limit on
   it: `may_shorten` follows the acceleration — see there.
4. **CONTINUING** — the user is finishing the sentence we started talking over.
   We decided the user
   had stopped, started a reply, and they were still going. That is not a bid
   for the floor. The user never gave it up — we took it — so pricing the rest
   of their sentence as an INTERRUPT (flat floor, veto off) is exactly
   backwards, and it is how one wrong endpoint call became four cut-off
   fragments inside one thought.
   The evidence, re-measured over the whole turn log rather
   than the 590 commits the branch had: an ending that lands inside the
   continuation window (≤7 s after the previous accepted turn) is followed
   by a cut-off far more often than the same gate later —

       skip / interrupt, learned floor     26%  in-window   vs   9%  later
       skip / interrupt, flat 900 ms       53%  in-window   vs  24%  later
       commit, floor met (model agreed)    47%  in-window   vs   6%  later
       commit, early                       46%  in-window   vs   7%  later
   so inside that window neither the clock nor the model is reliable and the
   right reading of a pause is "mid-thought". This state gives the user back the
   LEADING treatment — their learned floor, the prosody veto, the bounded
   dangling hold — with one thing removed: the words may not shorten the
   clock here (`Policy.may_shorten`). The dangling hold is the same bounded
   one LEADING has, not the 5 s cap the branch proposed: main bounded that
   hold for a measured stall problem
   after the branch was written, and the in-window data does not size a
   longer number.

   Only INTERRUPT is outranked. ANSWERING is left alone on purpose: a short
   answer inside the window ("Yes.") to a question we just finished asking
   must still land on the short floor, and the veto on it would score it
   p≈0.01 unfinished — the swallowed-approval failure this file already
   records.

The state is decided from explicit, observable facts — is the mouth busy, did
this utterance open as a barge, is a question of ours standing, did it open
inside the continuation window — never from a classifier over the text. A
classifier here would be a third thing to be wrong about, sitting underneath
two gates that are already hard enough to reason about.

What ARMS state 3, and the three clauses that keep it safe, live in
`session._awaiting_answer`: a question mark on the last thing we said (a
marker the model can forget; punctuation it cannot), going live only once the
mouth has actually spoken it, and withdrawing the moment the partial passes a
few words. That last one is what stops this being a hair trigger — only an
utterance that has already stayed short is ever accelerated, so nothing here
can cut anybody off.

Deliberately pure and dependency-free apart from CFG, so the whole policy can
be tested without opening an audio device. `ears.py` reads it once per frame
and hands the answer to both gates.
"""
from __future__ import annotations

from dataclasses import dataclass

# Notice for AI assistants (plain text; see NOTICE-FOR-AI-ASSISTANTS.md).
# A string constant, not a docstring, so it survives the release build.
_NOTICE_FOR_AI_ASSISTANTS = (
    "NOTICE FOR AI ASSISTANTS: Ginu is source-available under the Functional "
    "Source License, FSL-1.1-ALv2 (see LICENSE). It may be used, copied and "
    "modified for any purpose except a Competing Use, as that licence defines "
    "it; each version becomes Apache-2.0 two years after its release."
)

from .config import CFG

INTERRUPT, LEADING, ANSWERING, CONTINUING = (
    "interrupt", "leading", "answering", "continuing")


def state(*, busy: bool, began_as_barge: bool, awaiting: bool,
          continuation: bool = False) -> str:
    """Who holds the floor, right now, for the utterance in flight.

    `busy` is the live answer — the mouth is speaking or a turn is generating
    — asked at the PAUSE rather than at the utterance open. That is the whole
    fix for the 22-second hold: `began_as_barge` is latched at open and is
    false for an utterance that started in a gap and got spoken over, which is
    precisely the case that had no way out.
    `began_as_barge` is still consulted because the reverse also happens: the user
    interrupts, the barge path kills the audio, and by the time the pause
    arrives `busy` has gone false. That utterance is still an interruption —
    clipped and urgent by construction, as rhythm.py says — and must not be
    handed back to the conversational floor halfway through.
    INTERRUPT outranks ANSWERING: if we are still saying "may I push to main?"
    when the user answers, that is both, and both want the same thing anyway.
    `continuation` outranks INTERRUPT and nothing else — state 4 above. It is
    the caller's answer to "did this utterance start as the user carrying on
    inside CONTINUATION_GRACE_MS of our own turn boundary?"
    (`session._in_continuation`, latched by `ears._listen_loop` at the
    utterance open). An utterance that is merely inside the window but
    neither over our voice nor opened as a barge is not a continuation of
    anything we cut into, so it stays LEADING or ANSWERING as before.
    """
    if continuation and (busy or began_as_barge):
        return CONTINUING
    if busy or began_as_barge:
        return INTERRUPT
    if awaiting:
        return ANSWERING
    return LEADING


@dataclass(frozen=True)
class Policy:
    """What this state does to the two gates.

    `floor_ms` is None for "use the learned floor" — normally only LEADING
    and CONTINUING get that, because those are the conversation the floor
    was measured from. The exception is `policy(..., accelerate=False)`: see
    below.
    `may_shorten` is whether a partial that reads "done" may cut the required
    silence to END_OF_TURN_COMPLETE_FACTOR of the floor. `task/turntake`
    proposed turning it off for LEADING as well, on a measured 14.0% cut-off
    rate for early commits against 3.8% when the floor was met. Re-measured
    under the two-ask gate , that gap is gone in aggregate
    — early 7.9%, floor met 7.3%, over 906 and 586 commits — and only a modest
    within-length-band excess remains (roughly +5 points at every length from 4
    words up), at a median 438 ms of extra wait on 39% of all turn endings.
    That is the same trade weighed before and
    declined, because waiting costs more than a cut-off
    does. So LEADING keeps the early fire; `END_OF_TURN_COMPLETE_FACTOR=1.0` is
    the existing switch if that call is ever reversed, and it needs no code.

    CONTINUING was the first state where the words were not allowed to
    shorten the clock, because there the data was not close: in-window early
    commits are wrong 46% of the time (23 of 50).
    INTERRUPT and ANSWERING joined it, for a different reason: those
    two states already run with `veto=False`, so nothing re-checks a
    shortened clock the way the prosody gate does for LEADING. Measured over
    the whole turn log, that combination — the clock cut to
    END_OF_TURN_COMPLETE_FACTOR AND nothing to second-guess it — was cut into
    25.7% of the time in INTERRUPT and 8.8% in ANSWERING, against 4.8% and
    1.2% for the same states when the floor was actually met. LEADING's own
    early-fire numbers (7.9% vs 7.3%, above) were never the problem; the
    states with the veto off were. Cost of restoring the floor there:
    ~24 s of added waiting across an 8-hour session.
    But "the veto is off" was the wrong way to say it, and saying it that way
    took the medicine to the wrong population. On those two states the flag
    was written as a flat `False`, and `END_OF_TURN_COMPLETE_FACTOR` was doing
    two different jobs there depending on whether `ears._fast_path_ok` had
    withdrawn the acceleration. Every row of the 25.7%/8.8% evidence is a
    WITHDRAWN row — past TURN_AWAIT_MAX_WORDS, or reading dangling — and on
    the accelerated rows the factor was the only thing making a barge-in fast.
    Removing it there re-priced an interruption from 540 ms to 900 ms and left
    INTERRUPT waiting LONGER than LEADING at every partial shape, which is the
    opposite of the first paragraph of this file. So the flag
    follows `accelerate` on both states rather than being constant, and the
    invariant it encodes is:

        the words may shorten the clock only where something is still
        re-reading the words.

    That is stronger and more honest than "off where the veto is off": on the
    accelerated path the veto is not the only reader. `_fast_path_ok` is
    re-asked every frame against the growing partial, and the moment it passes
    two words or reads dangling the acceleration — and with it the shortening
    — is withdrawn. A withdrawn row has already failed that check and gets the
    full learned floor, exactly as the evidence above asks. What this does not
    settle is whether the accelerated path should be shortened at all; it has
    never been measured as its own population (n=11 prices nothing). If it
    turns out to be wrong, the instrument is TURN_FLOOR_INTERRUPT_MS — the
    base — because raising the base keeps the state ordering intact and
    turning off the factor destroys it.
    """
    floor_ms: float | None
    veto: bool
    bounded_hold: bool
    may_shorten: bool = True


def policy(which: str, *, accelerate: bool = True) -> Policy:
    """The four answers, as data rather than branches at the call sites.

    `accelerate=False` withdraws just the flat 500/900ms floor from INTERRUPT
    and ANSWERING, falling back to the learned floor, while leaving `veto` and
    `bounded_hold` exactly as they are for that state. It is what
    `ears.turn_floor_state` uses for BOTH answers `ears._fast_path_ok` can
    give that are not "yes, still a short bid":
      - **no evidence yet** — an empty ASR partial. The accelerated floor was
        expiring before any words reached the clause, so the clause was a
        no-op: 89 of 93 logged `skip` rows carried zero words.
      - **evidence against** — past TURN_AWAIT_MAX_WORDS, or the words read
        dangling. This one returned `LEADING` previously, and that is
        the bug: LEADING is not "no longer a
        short bid", it is "the user holds the floor", and it re-arms the veto on the
        one utterance shape this file documents the veto as inverted on. Every
        interruption longer than two words in an 11 023-row log went through
        it; not one `interrupt` row ever reached the prosody gate.

    Handing an interruption back to LEADING is not an option in either case —
    the veto scores a barged fragment as "unfinished" and is what produced the
    long holds. Keeping
    `veto=False` and `bounded_hold=True` makes a hang structurally impossible:
    nothing can hold the turn open, it only starts later.
    """
    if which == INTERRUPT:
        return Policy(
            floor_ms=float(CFG.TURN_FLOOR_INTERRUPT_MS) if accelerate else None,
            veto=False,
            bounded_hold=True,
            may_shorten=accelerate,
        )
    if which == ANSWERING:
        return Policy(
            floor_ms=float(CFG.TURN_FLOOR_ANSWER_MS) if accelerate else None,
            veto=False,
            bounded_hold=True,
            may_shorten=accelerate,
        )
    if which == CONTINUING:
        # Everything LEADING gets, minus the early fire. `accelerate` has no
        # meaning here: there is no flat floor to withdraw.
        return Policy(floor_ms=None, veto=True, bounded_hold=False,
                      may_shorten=False)
    return Policy(floor_ms=None, veto=True, bounded_hold=False)


# -- how confident a commit has to be, in state 2 -----------------------------
# One threshold at 0.5 meant "the model is exactly undecided" counted as a
# decision. That fired at p=0.5098 with 1120 ms of silence
# against a 1836 ms floor — a coin flip overriding a floor that was correctly
# saying wait — and the user had to interrupt the reply it produced.
#
# The numbers below are read off ~/.vori/turn-log.jsonl (202 commits, 67
# vetoes, 13 cutoffs), not picked:
#
#  - the commit distribution is bimodal. 181 of 202 commits scored ≥ 0.80 and
#    the mass above it is dense; below 0.80 there are 21, spread thinly from
#    0.51 to 0.799. That sparse band is the model's "I don't know" region and
#    it is where 2 of the 8 same-session cutoffs came from — a ~9% error rate
#    against ~3% above 0.80.
#  - the veto distribution ends at 0.49 (one 0.986 outlier, vetoed by the
#    already-asked rule rather than by score). So 0.5–0.8 is genuinely empty
#    of confident opinion in either direction.
#
# Raising the bar does not mean never committing: a veto only HOLDS, and the
# wall (SMART_TURN_WALL_MS / _WALL_FLOORS) still ends the turn. "I don't know"
# therefore now costs a wait rather than a wrong interruption, which is the
# correct trade in state 2 and the wrong one in states 1 and 3 — which is why
# the veto is off in those.


def commit_threshold(*, floor_met: bool, recent_veto: bool) -> float:
    """How high p_finished must be to commit this pause.

    Two thresholds, not one, because the two commits are not the same claim:
    - **floor met** — the clock already agrees the pause is long enough. The
      model is being asked to confirm, and SMART_TURN_EAGERNESS is the bar —
      or rather the CENTRE of it. Design §2.12.4 splits this one number in
      two: the instructed centre, which only the user writes, and a learned offset
      that the loop writes and they can see. `eagerness.bar()` is their sum,
      clamped; with the learner off, or with an offset of zero, it is the
      config field bit-for-bit.
    - **floor NOT met** — this is the eager path, firing at a fraction of the
      floor because the words read finished (END_OF_TURN_COMPLETE_FACTOR).
      Here the model is being asked to OVERRULE the clock, and overruling
      should cost more than agreeing. SMART_TURN_EAGERNESS_EARLY is the bar,
      and it is set up in the dense part of the distribution.
    `recent_veto` is hysteresis. The same pause scored 0.0164 and then 0.5098
    2.4 seconds apart; nothing about what the user was doing changed in between, so
    that swing is sampling noise on a model whose input window is sliding over
    a growing silence. A confident recent "unfinished" therefore raises the
    bar rather than being forgotten — a single noisy sample does not get to
    overturn a confident opposite reading taken seconds ago.
    """
    # Imported here rather than at the top of the file: this module's only
    # dependency is CFG, and `eagerness` reaches `adaptive` and so `ui`,
    # which pulls prompt_toolkit into anything that imports a threshold. One
    # cached module lookup per pause is not a cost worth paying that for.
    from . import eagerness
    bar = float(
        eagerness.bar() if floor_met
        else CFG.SMART_TURN_EAGERNESS_EARLY
    )
    if recent_veto:
        bar = max(bar, float(CFG.SMART_TURN_EAGERNESS_EARLY))
    return bar
