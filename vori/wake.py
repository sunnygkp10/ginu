"""Hearing your own name through a speech recogniser.
The named-only mic state sends every muted
utterance here and nowhere else: the words are checked for the wake word and
then discarded — they never reach the model, the screen, the voiceprint, or
the rhythm estimate. This module is the whole detector; there is no separate
acoustic model, because the ASR is already resident and already ran. What
makes it "never transcription" in the addendum's sense is not which engine
looked at the audio but where the text is allowed to go: nowhere, unless it
was the name.

Matching is deliberately loose, per the addendum's tuning note: a false
accept costs one "I'm here" you didn't want; a false reject is you saying
the machine's name at it, twice, while it ignores you.

And it has to be loose in the direction the recogniser actually errs, which
is not spelling. Whisper has rendered "vori" as "vory" and "vorey" — vowel
drift off the same stem, which a prefix match catches — but the live
transcript has also carried "Hey Wori", and an earlier session heard the
whole name as "Woody". Those share no stem with "vori" at all: the first
swaps the initial /v/ for /w/, the second turns the /r/ into the flap an
American ear writes as a "d". A prefix match on "vor" can never fire on
either, and that is the single largest reason the wake word died live.

So the test is phonetic, not orthographic: both the name and the token are
reduced to a consonant/vowel skeleton in which /v/ and /w/ are one sound,
/r/ and /d/ are one sound, back vowels are one sound and front vowels are
another. "vori", "wori", "woody", "worry", "vory", "warri" and "vari" all
reduce to the same four symbols; "very", "were", "wire" and "video" do not,
because their first vowel is front where the name's is back. See `_code`.

What that costs, stated rather than hidden: a handful of real English words
code the same as the name — "worry", "wore", "wary", "wordy", "wadi".
"worry" is on the list on purpose, because the recogniser produces it FOR
the name. The rest are the price, and the address window is what keeps the
price small: the word has to be in the first three of the utterance with
nothing but a greeting or a hesitation in front of it, so "I wouldn't worry"
is silent and only "worry about it" as an opener would misfire. One unwanted
"I'm here" against a wake word that finally works is exactly the trade §E
asks for. If this ever needs tightening, tighten the address window, not the
sound classes — merging or splitting a class moves far more than it looks.

The name must arrive as an ADDRESS, not a mention: it has to be one of the
first few words. "hey vori, status?" wakes; a muted conversation that
happens to discuss vori twenty words in does not.
"""

from __future__ import annotations

import re

from . import brand
from .config import CFG

# Words that read as calling a name rather than starting a sentence with it.
# Optional — a bare "vori?" is also an address.
_GREETINGS = {"hey", "hi", "hello", "yo", "ok", "okay", "oi", "so",
              "hay", "hai", "heya", "hiya", "hye"}

# Said on the way to the name rather than instead of it. The address window
# always claimed to cover "um, hey vori" (see below), but the check below
# demanded every earlier token be a GREETING, so a single hesitation refused
# the one utterance whose whole job is to end the muted state — and hesitating
# is exactly what you do when you aren't sure it's listening. These cost
# nothing to allow: none of them is a word that turns a call into a mention.
# "a" joined this list because of a specific miss: the recogniser swallowed a
# leading "hey" and wrote "A worry" for "hey vori" — one row in 954, but the
# cause was this one missing token. The false-accept surface it opens is bounded to the
# same words the address window already accepts bare at position 0
# ("worry", "wordy", "wadi", "wary" — the price §4 already names, from
# `_code` colliding with ordinary English) now one slot later ("a worry",
# "a wordy…"); it does not admit any word that wasn't already a risk.
_FILLERS = {"um", "uh", "umm", "uhh", "erm", "er", "ah", "eh", "mm",
            "well", "there", "and", "right", "a"}

# Anything that may precede the name and still leave it an address.
_PRE_NAME = _GREETINGS | _FILLERS

# How deep into the utterance the name may sit and still be an address.
# Position 0 is "vori, ...", 1 covers "hey vori", 2 covers "um, hey vori".
_ADDRESS_WINDOW = 3

_TOKEN = re.compile(r"[a-z0-9']+")


def _norm(word: str) -> str:
    return word.strip().lower()


# What may follow the stem in a mangled rendering of the name: vowel drift
# and doubled consonants ("vory", "vorey", "vorrie"), never fresh consonants
# ("vortex", "vorpal" are different words, not mishearings).
_DRIFT = set("aeiouyr'")


# -- the phonetic skeleton ----------------------------------------------------
#
# One letter per row, mapped to the sound-class the recogniser confuses within
# and (mostly) not across. Deliberately small: every class added is a class of
# ordinary English words that can now wake the machine, so only the confusions
# actually observed in the transcript are here.
#
#   W  /v/ ~ /w/    "vori" heard as "wori" — the observed swap, and the one
#                   English speakers of many first languages produce anyway.
#   R  /r/ ~ /d/    the intervocalic flap: "vori" heard as "woody". This is
#                   the pair that no spelling-based match can ever bridge.
#   A  back vowel   a, o, u — "vori" ~ "vari" ~ "warri". Whisper picks a
#                   vowel colour off a 200ms syllable and is often wrong
#                   about which back vowel it was.
#   I  front vowel  e, i, y — the name's final /i/, spelled -i, -y, -ey, -ie.
#
# Every other letter maps to itself, which is what keeps this tight: "t" in
# "vortex" and "l" in "world" are consonants the name does not contain, and
# they survive into the code and refuse the match.
#
# Crucially A and I are NOT merged. That single decision is what separates
# the name from the common words nearest it: "very", "were", "wire", "weird"
# and "video" all put a FRONT vowel where the name has a back one, and so
# code differently. Merge the vowels and "were you around?" wakes the room.
_CLASSES = {
    **{c: "W" for c in "vw"},
    **{c: "R" for c in "rd"},
    **{c: "A" for c in "aou"},
    **{c: "I" for c in "eiy"},
    # /g/ ~ /j/: "Ginu" heard as "Jino". Same bargain as the rest: only the
    # confusion actually observed (transcript).
    **{c: "G" for c in "gj"},
}


def _code(word: str) -> str:
    """The sound skeleton of a word, with runs collapsed.

    Collapsing runs is what makes doubling free: "worry" and "wori" both
    code WARI, and so do "vorrie" and "vorey". It also means a spelling that
    writes one sound as two letters ("oo" in "woody") costs nothing.
    """
    out: list[str] = []
    for ch in word:
        sym = _CLASSES.get(ch)
        if sym is None:
            if not ch.isalpha():
                continue        # apostrophes and digits carry no sound here
            sym = ch
        if not out or out[-1] != sym:
            out.append(sym)
    return "".join(out)


# -- the loose tier -----------------------------------------------------------
#
# Whisper wrote "hey vori" as "hey buddy" / "hi
# buddy" and `_code` could not bridge it, because the first consonant is /b/.
# Rather than add b to the exact classes (which would let a bare "body" or
# "bury" wake the room), a SECOND, coarser skeleton exists: b/v/w are one
# sound and every vowel is one vowel. "vori", "buddy", "body", "bori",
# "very", "vari", "wary" all reduce to WVRV. It is only consulted right after
# a greeting, and it never counts as an exact wake: the session unmutes on it
# provisionally and takes it back if nothing addressed to it follows
# (`VoiceSession._soft_wake_begin`). The price of the coarse vowels is paid in
# that retreat, not in a longer word list.
_LOOSE_CLASSES = {
    **{c: "W" for c in "bvw"},
    **{c: "R" for c in "rd"},
    **{c: "V" for c in "aeiouy"},
    **{c: "G" for c in "gj"},
}


def _loose_code(word: str) -> str:
    out: list[str] = []
    for ch in word:
        sym = _LOOSE_CLASSES.get(ch)
        if sym is None:
            if not ch.isalpha():
                continue
            sym = ch
        if not out or out[-1] != sym:
            out.append(sym)
    return "".join(out)


def _is_loose_name(token: str, name: str) -> bool:
    return bool(token) and _loose_code(token) == _loose_code(name)


def _is_name(token: str, name: str, after_greeting: bool = False) -> bool:
    """Does this transcribed token plausibly mean the wake word?

    Three ways to pass, and a token needs only one.

    The phonetic one is the load-bearing test: the token's sound skeleton
    equals the name's. For "vori" that skeleton is WARI, which is what
    "wori", "woody", "worry", "vory", "warri" and "vari" all reduce to —
    every rendering the live transcript has actually produced — while
    "very", "were", "wire", "video", "vortex", "world" and "voracious" do
    not. It is a full-word equality on the code rather than a prefix, so a
    longer word cannot swallow the name: "warrior" codes WARIAR and stays
    asleep.

    The orthographic one is the rule that shipped, kept because it is
    already tight and already tested: the name's first three characters,
    then vowel-and-r drift, then a length cap. It catches stem-preserving
    manglings the phonetic code happens to miss, and it cannot loosen
    anything the code already accepts.
    """
    if not token:
        return False
    # What the recogniser actually wrote for the default name. The sound
    # classes cover these too; the list is the floor if they are ever retuned.
    if name == _norm(brand.WAKE_WORD) and token in brand.WAKE_ALIASES:
        return True
    if _code(token) == _code(name):
        return True
    # The recogniser sometimes eats the leading consonant outright: "hey vori"
    # came back as "hey Ori". Allowed only when `after_greeting` — the word
    # sitting immediately after a "hey" is effectively always the name, so the
    # looseness is spent in the one position that can afford it and nowhere
    # else. A bare "ori" or "audi" opening a sentence still does not wake it.
    if after_greeting and _code(token) == _code(name)[1:]:
        return True
    stem = name[:3]
    # The bare stem is not the name: "gin" is a word, and "vor" was never a
    # rendering anyone produced.
    if len(token) <= len(stem):
        return False
    if not token.startswith(stem) or len(token) > len(name) + 2:
        return False
    return set(token[len(stem):]) <= _DRIFT


def match(text: str, name: str | None = None) -> str | None:
    """Was that the wake word? None = no; otherwise the remainder.

    Exact tier only — see `match_ex` for the loose one.

    The remainder is what follows the name — "hey vori, what's the status"
    returns "what's the status", so waking and asking can be one breath.
    A bare "hey vori" returns "" (matched, nothing further said), which the
    session treats as "resume where you were".
    """
    return match_ex(text, name, allow_loose=False)[0]


def match_ex(text: str, name: str | None = None, *,
             allow_loose: bool = True) -> tuple[str | None, bool]:
    """`match` plus whether the hit was only a near-sounding one.

    Returns (remainder, loose). The exact tier (`_is_name`) is tried at
    every position first, so a loose reading can never shadow an exact one.
    A loose hit requires a greeting in front of the token — "hey buddy" and
    never a bare "buddy" — and is reported with loose=True so the caller can
    treat the wake as provisional.
    """
    name = _norm(name or CFG.WAKE_WORD)
    if not name:
        return None, False
    lowered = (text or "").lower()
    tokens = list(_TOKEN.finditer(lowered))
    loose_hit: tuple[str, bool] | None = None
    for pos, m in enumerate(tokens[:_ADDRESS_WINDOW]):
        # Everything before the name must be greeting-shaped, or this is a
        # sentence about vori rather than a call to it. Computed before the
        # match, because an actual greeting in front of it is what earns the
        # token the loosest of the tests.
        before = [t.group() for t in tokens[:pos]]
        if not all(w in _PRE_NAME for w in before):
            continue
        greeted = any(w in _GREETINGS for w in before)
        rest = text[m.end():].strip().lstrip(",.!?;:—– ").strip()
        if _is_name(m.group(), name, after_greeting=greeted):
            return rest, False
        if (allow_loose and loose_hit is None and greeted
                and _is_loose_name(m.group(), name)):
            loose_hit = (rest, True)
    return loose_hit if loose_hit is not None else (None, False)


# -- door 2: the spoken request to go quiet (addendum §A) ---------------------
#
# Whole-utterance matches only, and a short list on purpose. "hold on" inside
# "hold on, that's wrong" is a barge-in doing its job; only "hold on" as the
# entire turn is a request to stand down. The list errs conservative — a
# missed quiet-request costs one more spoken reply, a false one mutes the mic
# mid-conversation, and those costs are nowhere near symmetric.

_QUIET_REQUESTS = {
    "stay quiet", "be quiet", "quiet please", "go quiet", "hold on",
    "give me a minute", "give me a moment", "give me a second", "give me a sec",
    "mute yourself", "mute", "go on mute", "go mute", "please mute",
    "mute please", "mute yourself please", "go on mute please",
    "hold on a minute", "hold on a moment", "hold on a second", "hold on a sec",
    "wait a minute", "one minute", "one moment", "one second", "one sec",
}


_AFFIRMATIVES = {
    "yes", "yeah", "yep", "yes please", "yeah please", "sure", "please",
    "go ahead", "yes go ahead", "do it", "yes do it", "okay", "ok",
    "please do", "yes please do", "yeah please do", "yeah go ahead",
    "yeah do it",
}

# The courtesy around a quiet request, never its substance. "Yes, please
# The whole-utterance match misses a polite form, which then reaches the model
# and parks at the consent gate — a second ask for something just said out
# loud. Only these words are peeled, and
# only from the ends; what is left must still be a whole entry above, so
# "please mute the tab" stays a sentence about a tab.
_COURTESY_LEADS = (
    ("yes",), ("yeah",), ("yep",), ("okay",), ("ok",), ("please",),
    ("just",), ("can", "you"), ("could", "you"), ("will", "you"),
)
_COURTESY_TAILS = (
    ("please",), ("now",), ("for", "now"), ("for", "a", "while"),
)


def _without_courtesy(words: list[str]) -> str:
    changed = True
    while changed and words:
        changed = False
        for lead in _COURTESY_LEADS:
            if tuple(words[:len(lead)]) == lead and len(words) > len(lead):
                words, changed = words[len(lead):], True
        for tail in _COURTESY_TAILS:
            if tuple(words[-len(tail):]) == tail and len(words) > len(tail):
                words, changed = words[:-len(tail)], True
    return " ".join(words)


def is_affirmative(text: str) -> bool:
    """A bare yes. Only meaningful as the answer to a question Ginu just
    asked ("do you want me to go on mute?"); never a request on its own."""
    words = " ".join(_TOKEN.findall((text or "").lower()))
    return words in _AFFIRMATIVES


def is_quiet_request(text: str) -> bool:
    tokens = _TOKEN.findall((text or "").lower())
    return (" ".join(tokens) in _QUIET_REQUESTS
            or _without_courtesy(tokens) in _QUIET_REQUESTS)


# -- the deterministic overrides -------
#
# "vori, stop" is the guaranteed way out; "vori, ignore that" additionally
# discards whatever the accumulator is holding. Both are string checks on the
# transcript and nothing else: they run before every probabilistic gate —
# echo, owner, endpoint, and any classifier Phase 2 adds — because they are
# the safety valves for when those gates misjudge, and a safety valve a model
# can veto is not one. The name in front is what makes them deterministic
# WITHOUT making them dangerous: a bare "stop" mid-reply stays the barge
# path's problem (barge.py deliberately keeps it off the backchannel list so
# the classifier sees it), but the name plus a stop word is unambiguous, and
# unambiguous means no model gets a vote.
# The lists are whole-remainder matches, same conservatism as
# _QUIET_REQUESTS and for the same asymmetry: a missed stop costs one more
# spoken sentence before the barge path catches it; a false one kills a
# reply the user wanted. "vori, stop the build" is a task, not an override, and
# the whole-match rule is what keeps it one.

STOP = "stop"
IGNORE = "ignore"

_STOP_REQUESTS = {
    "stop", "stop it", "stop that", "stop talking", "shut up",
    "cancel", "cancel that", "enough",
}

_IGNORE_REQUESTS = {
    "ignore that", "ignore it", "ignore", "never mind", "nevermind",
    "forget it", "forget that", "scratch that", "drop it", "drop that",
}


def command_words(rest: str | None) -> str | None:
    """The command half of `command`, for a caller that already ran `match`.

    Split out because the session runs the matcher exactly once per
    utterance and hands its verdict to every consumer — the override check,
    the named-only door, the voice fast path — rather than each of them
    re-asking (test_wake counts the offers, deliberately).
    """
    if not rest:
        return None
    words = " ".join(_TOKEN.findall(rest.lower()))
    if words in _STOP_REQUESTS:
        return STOP
    if words in _IGNORE_REQUESTS:
        return IGNORE
    return None


def command(text: str, name: str | None = None) -> str | None:
    """STOP, IGNORE, or None — was that a spoken override?

    Rides the same phonetic name matcher as waking, so every rendering of
    the name the recogniser actually produces ("wori", "worry stop") still
    carries the command — the override must not be the one path that demands
    a clean transcription.
    """
    return command_words(match(text, name))
