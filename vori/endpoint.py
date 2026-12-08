"""Did you actually finish that sentence?

The old turn-end rule was silence alone: 1100ms of quiet meant you were done.
That single number has to serve two incompatible cases — "that's fine" (done
after 200ms) and "so I think we should..." (not done after two seconds) — so it
was set to the pessimistic value and every fast turn paid for the slow ones.
Measured across 24 turns it was a flat 1.09s tax, ~16% of the time from you
stopping to hearing a reply.

This decides from the words instead. Silence only opens the question; the
transcript answers it. A finished sentence goes straight through, a dangling one
buys more patience than it ever had before.

Deliberately text-only and dependency-free. The trained turn detectors (LiveKit,
Pipecat) do better on prosody — a stretched final syllable reads as "still
talking" and no word list will catch it — but they're a model download and a
inference budget, and on this corpus the cheap version already catches the cases
that were actually going wrong. `endpoint_state()` is the seam: swap the body
for a model, keep the callers.
"""

from __future__ import annotations

import re

# Ending on one of these means a sentence is still being assembled. Every word
# here is one that CANNOT end an English sentence, or is a hesitation noise.
# Pronouns are deliberately absent: "do it", "after you", "that's me" are all
# complete, and including them cost more false holds than it saved cut-offs.
DANGLING = frozenset("""
and but so or nor because cause since although though unless until while
whereas whether if when whenever wherever that which who whom whose
to of in on at for with from by about into onto over under above below
between among against during through across toward towards within without
like as than per via
the a an my your our their its this these those some any every each no
another other both either neither much many few several such
is are was were am be been being will would can could should shall may
might must do does did have has had gonna wanna gotta
not very really quite pretty just also too then
uh um er erm hmm mm mmm eh ah oh well basically actually literally
kind sort lot bunch couple
""".split())

# Whisper transcribes a trailing-off voice as an ellipsis and a clean stop as a
# full stop or question mark. That turns out to be the single strongest signal
# available, and it costs nothing — it's already in the text.
_TRAILED_OFF = re.compile(r"(\.\.\.|…|[,;:\-–—])\s*$")
_FINISHED = re.compile(r"[.!?]['\"\)]?\s*$")

_WORD = re.compile(r"[a-z']+")


def endpoint_state(text: str) -> str:
    """"done" | "dangling" — is this a whole thought?

    Called once per detected pause, on text we had to transcribe anyway, so it
    adds no round trip of its own.
    """
    t = (text or "").strip()
    if not t:
        return "dangling"

    # Order matters: "so..." is both trailed-off AND ends on a dangling word,
    # but "I think." ends cleanly and must not be second-guessed.
    if _TRAILED_OFF.search(t):
        return "dangling"

    words = _WORD.findall(t.lower())
    if not words:
        return "dangling"
    if words[-1] in DANGLING:
        return "dangling"

    # A bare "yeah" or "okay" with no stop is a floor-holder, not a turn. With
    # punctuation ("Okay.") it's a real, if short, answer.
    if len(words) <= 2 and not _FINISHED.search(t):
        return "dangling"

    return "done"


def is_complete(text: str) -> bool:
    return endpoint_state(text) == "done"


# -- three-way turn state ----------------------------------------------------
#
# Turn-taking is properly three predictions, not one (Apple's "Talking Turns",
# ICLR 2025; acoustic+LLM fusion work): CONTINUE — the speaker is
# pausing mid-thought, stay silent; BACKCHANNEL — they acknowledged without
# taking the floor; TURN_CHANGE — they are done, respond. The binary
# endpointer above answers continue-vs-turn-change and keeps its callers; this
# adds the third label on top.
#
# The backchannel vocabulary is `barge.is_backchannel`, not a second list —
# "got it" is the same act whether it lands over our speech (the barge path)
# or into a silence (here), and two lists is how they drift.
# Nothing consumes BACKCHANNEL yet, deliberately. Producing a spoken "mm-hm"
# in response — or declining to treat one as a turn — sits directly on the
# echo stack, the most fragile layer; the label exists so that activation
# later is a consumer change, not a classifier change., §3.1.

TURN_CHANGE, CONTINUE, BACKCHANNEL = "turn-change", "continue", "backchannel"


def turn_state(text: str) -> str:
    """turn-change | continue | backchannel — what does this silence mean?

    Asked, like `endpoint_state`, only once a pause has opened the question.
    Order matters: a backchannel IS a complete-looking utterance ("okay."
    passes the binary test), so it must be recognised before completeness is
    consulted, or it would always read as a turn.
    """
    from . import barge

    t = (text or "").strip()
    if t and barge.is_backchannel(t):
        return BACKCHANNEL
    return TURN_CHANGE if endpoint_state(t) == "done" else CONTINUE
