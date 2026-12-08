"""What did you actually mean by talking over it?

The acoustic trigger in `ears.py` used to be the whole decision: level plus VAD
crossed a bar, so the audio died. That forced the bar into a lose-lose — set it
low and a door tick kills the reply, set it high and you have to half-shout.

So the trigger is demoted to a *question*. It ducks the output, buys ~500ms of
your voice at the lower echo floor that ducking creates, and answers the
question from the transcript instead. A false trigger then costs a brief dip in
volume rather than a lost sentence, and that's what pays for the low bar.

Three outcomes, not two: noise, backchannel, speech.

The word list here is NOT the one in `endpoint.py`, and the two must never be
merged. The same words mean opposite things depending on who holds the floor:
"yeah" while IT is talking means *keep going*, while YOU are talking means
*I'm still thinking*. Both suppress an action, but not the same action.
...and there is a third thing the same word can mean, which is what
`awaiting_answer` is for. If the last thing we said ended in a question mark,
"yes" is not a nod and not a hesitation — it is the answer. That distinction
is NOT in the text and no amount of work on the word list can find it: the
word is genuinely identical between a nod and an approval. It is in what WE
just said, so the caller has to bring it. Previously it did not, and
every spoken approval to a permission ask was classified as a backchannel and
discarded — the failure being fixed here.
"""

from __future__ import annotations

import re

# Said while it is speaking, these mean "I'm still with you, carry on" — they
# are not a request for the floor. Kept deliberately short: every entry is a
# word that is useless as an instruction on its own, so treating it as an
# interruption can only ever be wrong.
#
# Note what is absent. "no", "stop", "wait" and "sorry" are all plausible
# noises to make while listening, but each is also a complete instruction to
# stop talking, and getting those wrong is the expensive direction.
BACKCHANNEL = frozenset("""
yeah yep yup yes ok okay right sure uhhuh mhm mmhm hm hmm mm mmm ah oh
i see gotcha got exactly true nice cool alright fine good great
""".split())

# Multi-word backchannels that survive as a whole utterance.
BACKCHANNEL_PHRASES = frozenset({
    "i see", "got it", "makes sense", "that makes sense", "fair enough",
    "of course", "go on", "keep going", "carry on", "uh huh", "mm hmm",
})

# Longest utterance we'll even consider calling a backchannel. Past this you
# said something with content in it, whatever the words were.
_MAX_BACKCHANNEL_WORDS = 3

_WORD = re.compile(r"[a-z']+")


def is_backchannel(text: str) -> bool:
    """Is this you nodding along rather than asking for the floor?"""
    t = (text or "").strip().lower()
    if not t:
        return False

    # A question is never a backchannel, however short. "Right?" is a demand
    # for an answer; "Right." is agreement.
    if "?" in t:
        return False

    words = _WORD.findall(t)
    if not words or len(words) > _MAX_BACKCHANNEL_WORDS:
        return False

    if " ".join(words) in BACKCHANNEL_PHRASES:
        return True

    # Every word has to be a filler. "yeah but" is not a backchannel — "but"
    # is the start of an objection, and that deserves the floor.
    return all(w in BACKCHANNEL for w in words)


def classify(text: str, is_echo: bool = False,
             awaiting_answer: bool = False, repeated: bool = False) -> str:
    """"echo" | "noise" | "backchannel" | "speech".

    `is_echo` comes from the caller because deciding it needs the list of what
    was just spoken, which lives in the session. Reuse that check rather than
    writing a second one here.

    `awaiting_answer` comes from the caller for the same reason and a stronger
    one: it is a fact about what WE said, which this module has never seen. It
    suspends the backchannel verdict entirely — while we are waiting on an
    answer, "yes" and "ok" and "sure" and "fine" are the answer, and every one
    of them is on the BACKCHANNEL list. No word-list change can fix that,
    because the word really is the same in both cases.

    Suspending it wholesale is safe without a second length test: the session
    only reports `awaiting_answer` while the utterance has stayed under a few
    words, and `is_backchannel` already refuses anything longer than
    `_MAX_BACKCHANNEL_WORDS`. The two windows agree by construction, so adding
    a check here would be a second place for them to drift apart.
    `repeated` is the third fact this module cannot see, and it comes from the
    caller for the same reason as the other two: it is about the conversation,
    not the words. Nodding along happens once. Saying it AGAIN, seconds later,
    over the same reply, is not a nod — it is somebody who has now tried twice
    to get a word in and been ignored twice, and the second attempt is
    evidence about the first. 4 s: three short acknowledgements inside about
    that long over one reply were all discarded as agreement.
    The word list cannot fix this either, and for a sharper reason than the
    other two: the words are not merely identical to a nod, they are a nod.
    What makes them a bid is that the user said one already.
    """
    t = (text or "").strip()
    if is_echo:
        return "echo"
    # Nothing transcribable came out of the window, so the level meter was
    # reacting to something that isn't speech.
    if not _WORD.findall(t.lower()):
        return "noise"
    if not awaiting_answer and not repeated and is_backchannel(t):
        return "backchannel"
    return "speech"
