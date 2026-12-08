"""Things Whisper says that nobody said.

Whisper is trained heavily on YouTube captions, and on trailing silence it does
what that corpus taught it to: it emits the phrase that usually comes next.
"Thank you." "Thanks for watching!" "Please subscribe." "Bye." There is no
speech behind any of it — the model is completing a genre, not transcribing a
room.

Two defences, and the asymmetry between them is the whole design.

## 1. The whole utterance is the artifact — reject it
`is_real_speech` — the long-standing check. If, once punctuation is stripped,
the entire transcript IS one of these phrases, nothing was said and the turn is
discarded. The list here can afford to be generous, including things the user
genuinely says a lot — "so", "you", "okay.", a bare full stop — because the
test is total: it only fires when that word was the ONLY thing in the buffer,
and a turn consisting of nothing but "so" is not a turn worth sending.

## 2. The artifact is stuck on the end of real speech — strip it
`strip_hallucinated_tail` — new, and the reason is not tidiness.
Utterances can arrive with "Thank you." appended that nobody said. The
whole-utterance test cannot see that case at all — "...and that is the last of
the boxes. Thank you."
matches nothing in the set and sails through.
It matters because of WHERE the partial transcript is read. `ears` publishes a
live partial while the user is still talking, and `_end_of_turn_frames` asks
`endpoint.endpoint_state` of it on every frame of every pause: a partial that
reads as a finished sentence SHORTENS the required silence to
END_OF_TURN_COMPLETE_FACTOR of the floor. A hallucinated "Thank you." on the
tail turns an unfinished thought into a complete-looking one, so the artifact
was plausibly pushing the gate toward firing early on exactly the mid-thought
pauses that end in the user being cut off. Stripping has to happen BEFORE
the endpoint gate sees the partial, not merely before the turn is dispatched —
by dispatch time the damage is already done.

## Why the two lists are different, and must stay different

`_TAIL_ARTIFACTS` is deliberately much narrower than `WHOLE_UTTERANCE`. A word
that is safe to drop when it is the entire utterance is NOT safe to drop off
the end of a real sentence:
    "so"      alone → nothing was said.
    "...pushing it further, so"  → the user is mid-thought, and the "so" is the
                                   single most informative token in the buffer:
                                   `endpoint.DANGLING` contains it, and it is
                                   what buys the user the unbounded hold.
Strip that from the tail and you would destroy the evidence that keeps the user from
being cut off — the exact failure this module exists to prevent, caused by the
fix for it. Same for "you", "okay.", ".", "!", "?". Two lists, not one.

## The accepted cost

A genuine trailing thank-you gets eaten. "I want to thank you" becomes "I want
to". That is fine and was weighed explicitly: a thank-you is a courtesy, never
an instruction, so losing one costs nothing anybody will notice. Not stripping
costs a mid-thought pause read as a finished sentence, which is the expensive
direction and the one already paid for once.

## 3. The decoder is stuck in a loop — collapse it
`collapse_repeats`. Greedy Whisper sometimes repeats one
phrase until it hits its token cap, about one pass
in 150. The backends now re-decode
such a pass once at temperature 0.2; this is the backstop for what loops
anyway. A phrase of two or more words repeated three or more times in a row
collapses to one occurrence. A single word has to repeat eight or more times,
so "no, no, no, no" and "yeah yeah" are speech and stay.
"""
from __future__ import annotations

import re

# Fires only when it is the ENTIRE transcript. Generous on purpose — see above.
WHOLE_UTTERANCE = {
    "you", "thank you.", "thanks for watching!", "thank you.", "bye.", "。",
    "thanks for watching.", "you're welcome.", "subscribe", "[blank_audio]",
    "(silence)", "so", ".", "!", "?", "okay.", "thank you very much.",
}

# Fires on the END of real speech. Only the unambiguous ones: every entry is a
# phrase that carries no instruction and that the user has no reason to end a working
# sentence with. Nothing from WHOLE_UTTERANCE that the user genuinely says belongs
# here, however often Whisper hallucinates it.
#
# Enumerated, not derived. A bare "thanks" is a common Whisper silence artifact
# too and is deliberately ABSENT: the list was specified phrase by phrase, and
# quietly widening a list whose whole safety argument is its narrowness is how
# it stops being narrow. Add it if the logs earn it.
_TAIL_ARTIFACTS = (
    "thanks for watching",
    "thank you very much",
    "thank you",
    "you're welcome",
    "bye",
    "please subscribe",     # only as the prefix of the specified "subscribe"
    "subscribe",
    "[blank_audio]",
    "(silence)",
)

# Longest first, so "thank you very much" is consumed whole rather than leaving
# "very much" behind after "thank you" matches.
_TAIL_SORTED = tuple(sorted(_TAIL_ARTIFACTS, key=len, reverse=True))

# What separates a stripped tail from the speech before it. Anything that is
# not a letter, digit or apostrophe — so the match is word-boundary aligned and
# "...for the thankyou note" is untouched.
_WORDISH = re.compile(r"[a-z0-9']")
_TRAILING_JUNK = " \t\n.!?,;:…\"')]。"


def _norm(text: str) -> str:
    """Lowercased, curly apostrophes flattened, trailing punctuation removed.

    The apostrophe flattening is not cosmetic: Whisper emits "you're welcome",
    "You're welcome." and "Youre welcome" for the same non-event, and a list
    that only matched one spelling would look like it worked.
    """
    t = text.lower().replace("’", "'").replace("ʼ", "'")
    return t.rstrip(_TRAILING_JUNK)


def strip_hallucinated_tail(text: str) -> str:
    """Remove caption-corpus artifacts from the END of a transcript.

    Applied repeatedly, because Whisper cheerfully emits "Thank you. Thank you."
    into a long silence. Returns "" when the whole thing was artifact — which
    is the right answer for a partial (an empty partial means "nothing to
    judge", and the gate falls back to the full floor) and is caught by
    `is_real_speech` on the utterance path.
    Never touches anything but the tail. An artifact word in the middle of a
    sentence is a word the user said.
    """
    if not text:
        return text
    out = text
    for _ in range(4):          # a bound, not a limit — 2 is the most seen
        norm = _norm(out)
        if not norm:
            return ""
        for phrase in _TAIL_SORTED:
            if not norm.endswith(phrase):
                continue
            head = norm[: len(norm) - len(phrase)]
            # Word-boundary aligned: "...to thank you" strips, "...a fanbye"
            # does not. An empty head means the artifact was the whole thing.
            if head and _WORDISH.match(head[-1]):
                continue
            # Cut the ORIGINAL at the same word, not the normalised copy —
            # `_norm` only lowercases, flattens apostrophes one-for-one and
            # trims from the right, so the head's length is a valid index into
            # the original text.
            #
            # Keep the full stop. `endpoint.endpoint_state` reads a trailing
            # [.!?] as the single strongest "this sentence is finished" signal
            # it has, so stripping "...we can push. Thank you." down to
            # "...we can push" would trade one distortion of the gate for its
            # mirror image — the artifact stops making unfinished speech look
            # finished, and starts making finished speech look unfinished.
            # Separators go, terminators stay.
            out = out[:len(head)].rstrip(" \t\n,;:-–—")
            break
        else:
            return out
    return out


def is_real_speech(text: str) -> bool:
    """Did anything actually get said? The whole-utterance test."""
    t = text.strip().lower()
    if len(t) < 2:
        return False
    if t.strip(".!?,… ") in {h.strip(".!?,… ") for h in WHOLE_UTTERANCE}:
        return False
    return any(c.isalnum() for c in t)


def clean(text: str) -> str | None:
    """Both defences, in the order that keeps them honest.

    The whole-utterance test runs on the ORIGINAL, so a bare "Thank you." is
    still rejected by the path that has always rejected it and still shows up
    in the debug line as what Whisper actually produced. Only then is the tail
    stripped. Returns None for "nothing was said".
    """
    if not is_real_speech(text):
        return None
    stripped = strip_hallucinated_tail(collapse_repeats(text))
    # Stripping can empty a transcript the whole-utterance test passed —
    # "Bye. Thank you." is two artifacts and no speech.
    return stripped if is_real_speech(stripped) else None


# n-grams of 2..12 words collapse at 3 consecutive repeats; one word at 8.
_REPEAT_MAX_N = 12
_REPEAT_MIN = {1: 8}
_REPEAT_MIN_PHRASE = 3
_WORD_EDGE = re.compile(r"^[^\w']+|[^\w']+$")


def _key(token: str) -> str:
    return _WORD_EDGE.sub("", token.lower().replace("’", "'"))


def collapse_repeats(text: str) -> str:
    """Collapse a phrase the decoder looped on down to one occurrence.

    Compared on words with case and edge punctuation ignored, so "Right back."
    and "right back," are the same phrase. The first occurrence is kept as
    written. Text with no run of repeats is returned untouched.
    """
    if not text:
        return text
    tokens = text.split()
    keys = [_key(t) for t in tokens]
    out: list[str] = []
    i, total = 0, len(tokens)
    collapsed = False
    while i < total:
        hit = 0
        for n in range(1, _REPEAT_MAX_N + 1):
            if i + n > total:
                break
            if not keys[i]:
                break
            gram = keys[i:i + n]
            reps = 1
            while keys[i + reps * n:i + (reps + 1) * n] == gram:
                reps += 1
            if reps >= _REPEAT_MIN.get(n, _REPEAT_MIN_PHRASE):
                hit = n * reps
                out.extend(tokens[i:i + n])
                break
        if hit:
            collapsed = True
            i += hit
        else:
            out.append(tokens[i])
            i += 1
    return " ".join(out) if collapsed else text


# ── 4. a pass that is the prompt, or almost nothing, over real audio ─────

# Below this many words a second, on audio longer than MIN_AUDIO_S, the model
# did not transcribe the clip: 5-41 s of audio came back as the single word
# "vori." more than eighty times. 0.3 w/s is one word in 3.3 s, well under slow speech.
MIN_WORDS_PER_S = 0.3
MIN_AUDIO_S = 3.0


def _prompt_norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s']", " ", text.lower()).split())


def is_prompt_echo(text: str, prompt: str | None, audio_s: float = 0.0) -> bool:
    """True when `text` is just a prefix or suffix of the rendered Whisper
    prompt — the model reading its own prompt back over silence or noise.
    A fragment of one or two words is only refused on audio long enough that
    it cannot be a short real utterance ("reviewer"), since a single word
    that happens to be in the prompt is also a word the user can say."""
    t = _prompt_norm(text)
    p = _prompt_norm(prompt or "")
    if not t or not p:
        return False
    if not (p.startswith(t) or p.endswith(t)):
        return False
    return len(t.split()) >= 3 or audio_s > MIN_AUDIO_S


def is_too_sparse(text: str, audio_s: float) -> bool:
    """True when a pass over more than `MIN_AUDIO_S` of audio yielded fewer
    than `MIN_WORDS_PER_S` words a second."""
    if audio_s <= MIN_AUDIO_S:
        return False
    return len(text.split()) / audio_s < MIN_WORDS_PER_S
