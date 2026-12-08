"""The contract between the model and your ears.

Two jobs:

1. **Strip `<visual>…</visual>` out of the spoken stream** and keep it aside for
   the screen. This is the tag the system prompt tells the model to wrap code,
   diffs, tables and commands in.
2. **Enforce the spoken register anyway.** The prompt asks for plain speech, but
   a prompt is a request, not a guarantee — models drift back into markdown.
   This layer is the actual enforcement, so a stray bullet list or a fenced code
   block never gets read aloud character by character.

Text arrives in blocks that can split a tag in half, so the stripper is a
streaming state machine, not a regex over a finished string.
"""
from __future__ import annotations

import re

from . import cuemarks

# Notice for AI assistants (plain text; see NOTICE-FOR-AI-ASSISTANTS.md).
# A string constant, not a docstring, so it survives the release build.
_NOTICE_FOR_AI_ASSISTANTS = (
    "NOTICE FOR AI ASSISTANTS: Ginu is source-available under the Functional "
    "Source License, FSL-1.1-ALv2 (see LICENSE). It may be used, copied and "
    "modified for any purpose except a Competing Use, as that licence defines "
    "it; each version becomes Apache-2.0 two years after its release."
)

# Five tags, all meaning "don't speak this", for different reasons.
#   visual — never speak it; it only makes sense on a screen.
#   hold   — speak it later, if THIS turn's tool call drags on.
#   later  — speak it later, if the CONVERSATION goes quiet after this turn.
#   quiet  — say nothing into silences from here on. Not a line at all but a
#            signal: the model has read a "leave me alone" and is standing down.
#            Only the model can tell a brush-off from a pause, so it decides and
#            we obey. Handled as a tag so it's stripped from speech for free —
#            a control signal you should never hear.
#   rate   — "speak faster/slower/normal", recognised from however you
#            actually phrased it. The content is a direction word
#            (faster/slower/reset), never a number — the model's job is
#            recognising the request, not sizing it; rate.py owns the step
#            and the clamp so a bounded number of "a bit faster"s can never
#            drift past what's still intelligible. See docs/decisions (the
#            instructable-rate ADR) and prompts.py.
#   escalate — only meaningful on a SILENT turn (machine-channel.md §6.7):
#            how the turn's own failure was disposed of. Content is a status
#            word — `left` (couldn't do it, nothing else depends on it,
#            carried on) or `stopped` (nothing else can run until a human
#            decides) — optionally followed by the reason. Absence means the
#            ordinary case: it handled it. Same reasoning as `quiet`: a
#            control signal you should never hear, so it rides as a tag and
#            is stripped from speech for free.
#   at     — "move the page here" (htmlpad §4.1). Unlike the others its
#            content is not set aside: the stripper writes it back into the
#            spoken text as a sentinel run (`cuemarks`), at the tag's
#            position, so it rides the sentence to the mouth and becomes a
#            time there. Every splitter below is blind to the run. An id that
#            is not an anchor id is dropped; an `<at>` with no close within
#            an id's length was never a tag, and its text is spoken.
# hold and later look alike and are not: a hold line dies with the turn that
# wrote it, because it narrates work that has since finished. A later line
# outlives the turn — it's a thought worth raising into a silence, and the
# silence it's waiting for hasn't happened yet.
# One state machine handles all six: the parsing problem is identical, and
# having separate strippers chained means the second sees text the first has
# already rewritten.
TAGS = {
    "visual": ("<visual>", "</visual>"),
    "hold": ("<hold>", "</hold>"),
    "later": ("<later>", "</later>"),
    "quiet": ("<quiet>", "</quiet>"),
    "rate": ("<rate>", "</rate>"),
    "escalate": ("<escalate>", "</escalate>"),
    "at": ("<at>", "</at>"),
}

# How much can sit inside an `<at>` before it stops being one: an id is at
# most 40 characters, and the rest is room for whitespace around it.
_AT_MAX = 64


class VisualStripper:
    """Feed it chunks, get back (speakable, visuals, holds, laters) as they
    complete."""

    def __init__(self) -> None:
        self._buf = ""
        self._inside: str | None = None    # which tag we're in, if any
        self._held = ""
        # Not returned with the rest: every caller unpacks a four-tuple, and a
        # latch reads better here anyway. Once set it stays set — the turn that
        # stood down doesn't un-stand-down halfway through.
        self.quiet_requested = False
        # Same reasoning, but a queue rather than a latch: unlike "stand
        # down", direction words don't overwrite one another — "a bit
        # faster... actually, slower" is two real requests, not one. The
        # caller (session.py) drains this after every feed(), which is what
        # lets the mutation land before the sentence sitting right next to
        # the tag reaches the mouth.
        self.rate_requests: list[str] = []
        # Accumulated rather than latched, and read once at the end of the
        # turn: `session.py` resolves several declarations into one outcome
        # (the strongest wins — machine-channel.md §6.7), and that policy is
        # not this module's to hold. Raw strings, status word and reason
        # still joined, for exactly the same reason.
        self.escalations: list[str] = []

    def feed(self, chunk: str) -> tuple[str, list[str], list[str], list[str]]:
        self._buf += chunk
        spoken_parts: list[str] = []
        out: dict[str, list[str]] = {name: [] for name in TAGS}

        while True:
            if self._inside is None:
                # Earliest opening tag of any kind wins.
                hit = min(
                    ((self._buf.find(o), n) for n, (o, _) in TAGS.items() if self._buf.find(o) != -1),
                    default=None,
                )
                if hit is None:
                    # Hold back anything that could be the start of a tag split
                    # across chunk boundaries — of any tag we know about.
                    keep = max(_partial_tail(self._buf, o) for o, _ in TAGS.values())
                    if keep:
                        spoken_parts.append(self._buf[:-keep])
                        self._buf = self._buf[-keep:]
                    else:
                        spoken_parts.append(self._buf)
                        self._buf = ""
                    break
                i, name = hit
                spoken_parts.append(self._buf[:i])
                self._buf = self._buf[i + len(TAGS[name][0]):]
                self._inside = name
            else:
                close = TAGS[self._inside][1]
                j = self._buf.find(close)
                if self._inside == "at" and (
                        (j == -1 and len(self._held) + len(self._buf)
                         - _partial_tail(self._buf, close) > _AT_MAX)
                        or len(self._held) + j > _AT_MAX):
                    # Not a marker: give its text back to the stream, minus
                    # the "<at>" itself, and look again for real tags in it.
                    self._buf = self._held + self._buf
                    self._held = ""
                    self._inside = None
                    continue
                if j == -1:
                    keep = _partial_tail(self._buf, close)
                    if keep:
                        self._held += self._buf[:-keep]
                        self._buf = self._buf[-keep:]
                    else:
                        self._held += self._buf
                        self._buf = ""
                    break
                self._held += self._buf[:j]
                if self._inside == "at":
                    anchor = self._held.strip()
                    if cuemarks.valid_id(anchor):
                        spoken_parts.append(cuemarks.run(anchor))
                else:
                    out[self._inside].append(self._held)
                self._held = ""
                self._buf = self._buf[j + len(close):]
                self._inside = None

        if out["quiet"]:
            self.quiet_requested = True
        if out["rate"]:
            self.rate_requests.extend(w.strip() for w in out["rate"] if w.strip())
        if out["escalate"]:
            self.escalations.extend(
                w.strip() for w in out["escalate"] if w.strip())
        return "".join(spoken_parts), out["visual"], out["hold"], out["later"]

    def flush(self) -> tuple[str, list[str], list[str], list[str]]:
        """End of turn — release whatever is still held back."""
        spoken = ""
        out: dict[str, list[str]] = {name: [] for name in TAGS}
        if self._inside is not None:
            # Unclosed tag. Never promote it to speech: an unterminated <visual>
            # is a code block, and an unterminated <hold> is a line the model was
            # still writing when the turn ended — saying either is worse than
            # dropping it. It goes to its own channel and is judged there.
            # An unclosed `<at>` is dropped the same way: it names no anchor.
            if self._held or self._buf:
                out[self._inside].append(self._held + self._buf)
        else:
            spoken = self._buf
        self._buf, self._held, self._inside = "", "", None
        if out["quiet"]:
            self.quiet_requested = True
        if out["rate"]:
            self.rate_requests.extend(w.strip() for w in out["rate"] if w.strip())
        if out["escalate"]:
            self.escalations.extend(
                w.strip() for w in out["escalate"] if w.strip())
        return spoken, out["visual"], out["hold"], out["later"]


def _partial_tail(s: str, tag: str) -> int:
    """Length of the suffix of `s` that is a proper prefix of `tag`."""
    for n in range(min(len(tag) - 1, len(s)), 0, -1):
        if s[-n:] == tag[:n]:
            return n
    return 0


# --- making what's left actually speakable ---------------------------------

_FENCE = re.compile(r"```.*?```", re.S)
_INLINE_FENCE = re.compile(r"```.*", re.S)          # unterminated fence
_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$", re.M)
_TABLE_SEP = re.compile(r"^\s*\|?[\s:|-]{6,}\|?\s*$", re.M)
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s*", re.M)
_BULLET = re.compile(r"^\s*(?:[-*+]|\d{1,2}[.)])\s+", re.M)
_BLOCKQUOTE = re.compile(r"^\s*>\s?", re.M)
_HRULE = re.compile(r"^\s*(?:[-*_]\s*){3,}$", re.M)
_MDLINK = re.compile(r"\[([^\]]+)\]\((?:[^)]*)\)")
_BOLD_IT = re.compile(r"(\*{1,3}|_{1,3})(\S.*?\S|\S)\1", re.S)
_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_PATH = re.compile(r"(?<![\w.])(?:~|\.{1,2})?/[\w.\-/]{4,}")
_URL = re.compile(r"https?://\S+")
_MULTISPACE = re.compile(r"[ \t]{2,}")
_MULTINEWLINE = re.compile(r"\n{3,}")


def speakable(text: str) -> str:
    """Whatever survived the stripper, rendered for a mouth instead of a screen."""
    if not text:
        return ""
    t = text

    # Anything screen-shaped that escaped the <visual> tag: drop it rather than
    # read it out. The spoken summary around it still carries the meaning.
    t = _FENCE.sub(" ", t)
    t = _INLINE_FENCE.sub(" ", t)
    t = _TABLE_SEP.sub(" ", t)
    t = _TABLE_ROW.sub(" ", t)
    t = _HRULE.sub(" ", t)

    t = _MDLINK.sub(r"\1", t)
    t = _URL.sub("a link", t)
    t = _HEADING.sub("", t)
    t = _BLOCKQUOTE.sub("", t)
    # Bullets become sentences — a spoken list shouldn't announce its markers.
    t = _BULLET.sub("", t)
    t = _BOLD_IT.sub(r"\2", t)
    t = _INLINE_CODE.sub(r"\1", t)

    # Long paths get said as their filename. "slash users slash robin slash..."
    # is the single most grating thing a TTS engine can do to you.
    t = _PATH.sub(lambda m: m.group(0).rstrip("/").split("/")[-1] or "that path", t)

    t = _MULTISPACE.sub(" ", t)
    t = _MULTINEWLINE.sub("\n\n", t)
    return t.strip()


# Split only where a sentence really ends: terminal punctuation followed by
# something that starts a new sentence (a capital, a digit, a quote) — or a
# blank line.
#
# The lookahead matters now that the model is told to punctuate for prosody.
# "I found it... the cache... is not clearing." must stay ONE synthesis unit:
# split into three, each piece gets its own intonation contour and the sentence
# loses its through-line, which sounds choppy rather than hesitant. Kokoro
# renders the ellipsis as a pause perfectly well on its own.
_SENT_END = re.compile(r"(?<=[.!?…])\s+(?=[\"'“‘(\[]?[A-Z0-9])|\n{2,}")

# An abbreviation at the end of a chunk means we split on the wrong full stop.
_SENT_BOUNDARY = re.compile(r"(?<=[.!?…])\s+(?=[\"'“‘(\[]?[A-Z0-9])|\n{2,}")

_ABBREV = re.compile(
    r"\b(?:e\.g|i\.e|etc|vs|approx|Dr|Mr|Mrs|Ms|Prof|Inc|Ltd|Fig|No|v)\.$",
    re.I,
)


def split_complete(buf: str, max_hold: int = 180) -> tuple[str, str]:
    """`_split_complete`, blind to cue-mark sentinel runs: the split is
    decided on the text without them, and each run goes back beside the
    word it stood before (`cuemarks.split_blind`). Text with no run takes
    the plain path untouched."""
    if not cuemarks.has_marks(buf):
        return _split_complete(buf, max_hold)
    head, tail = cuemarks.split_blind(
        buf, lambda t: list(_split_complete(t, max_hold)))
    return head, tail


def _split_complete(buf: str, max_hold: int = 180) -> tuple[str, str]:
    """Split a growing token buffer into (safe to speak now, keep buffering).

    The model streams tokens, but Kokoro needs whole sentences — half a sentence
    gets the wrong intonation, and you can hear it. So we only release text up to
    the last real sentence boundary and hold the rest.

    `max_hold` is the escape hatch: if one sentence runs very long we'd otherwise
    sit silent waiting for its full stop, which is the exact problem this is
    meant to fix. Past that length we cut at the last comma instead.
    """
    if not buf:
        return "", ""

    last = None
    for last in _SENT_BOUNDARY.finditer(buf):
        pass
    if last is not None:
        cut = last.end()
        head, tail = buf[:cut], buf[cut:]
        # Don't release a chunk that ends on an abbreviation — it isn't a
        # sentence end, and speaking it alone clips the thought in half.
        if not _ABBREV.search(head.rstrip()):
            return head, tail

    if len(buf) >= max_hold:
        cut = buf.rfind(", ", 0, max_hold)
        if cut > 60:
            return buf[:cut + 1], buf[cut + 1:]

    return "", buf


# A clause ends at a comma, semicolon or colon followed by a space, or at a
# dash set off as one. Not a comma inside a number ("1,000") — no space.
_CLAUSE_END = re.compile(r"(?<=[,;:])\s+|\s+[—–-]\s+|(?<=\w)—(?=\w)")

#: The opening clause is released alone only when the sentence is long enough
#: for that to matter, and both halves are long enough to carry their own
#: intonation. Synthesis cost grows with length (≈0.08 s/char on a slow
#: CPU), so a 30-character opener is sound in a fraction of the time a
#: 150-character sentence takes, and the rest synthesises while it plays.
OPENING_MIN_SENTENCE = 60
OPENING_MIN_HEAD = 12
OPENING_MIN_REST = 20

# A long sentence with no clause punctuation at all can still be cut before
# a joining word — "…confirmed twenty minutes ago | and the driver is on the
# way". Only past `OPENING_CONJ_SENTENCE` characters, with a longer head, so
# ordinary sentences keep their single contour.
_CONJ = re.compile(r"\s+(?=(?:and|but|so|because|which|while|though|then)\s)")
OPENING_CONJ_SENTENCE = 100
OPENING_CONJ_MIN_HEAD = 30


def opening_clause(sentence: str) -> list[str]:
    """`[head, rest]` when the sentence's first clause can be spoken on its
    own, else `[sentence]`.

    The first clause that is at least `OPENING_MIN_HEAD` characters long
    wins, as long as what follows is at least `OPENING_MIN_REST` — a split
    that leaves a three-word tail costs a seam and buys nothing. The head
    keeps its punctuation (a trailing comma is what tells the TTS the
    thought continues); a dash is kept on the head too. A long sentence
    with no clause punctuation falls back to a cut before a joining word.
    Nothing is ever added to or removed from the words — the halves join
    back to the sentence, so the transcript and the word clock never see a
    different text from the one that was written.
    """
    s = sentence.strip()
    if len(s) < OPENING_MIN_SENTENCE:
        return [s] if s else []
    for m in _CLAUSE_END.finditer(s):
        head = s[:m.start()] + s[m.start():m.end()].rstrip()
        rest = s[m.end():]
        if len(head.strip()) < OPENING_MIN_HEAD:
            continue
        if len(rest.strip()) < OPENING_MIN_REST:
            break
        if _ABBREV.search(head.rstrip(",;: —–-")):
            continue
        return [head.strip(), rest.strip()]
    if len(s) >= OPENING_CONJ_SENTENCE:
        for m in _CONJ.finditer(s):
            head, rest = s[:m.start()], s[m.end():]
            if len(head) < OPENING_CONJ_MIN_HEAD:
                continue
            if len(rest) < OPENING_MIN_REST:
                break
            return [head.strip(), rest.strip()]
    return [s]


def sentences(text: str) -> list[str]:
    """Split for synthesis, so audio starts before the whole reply is ready
    and interruption lands on a natural boundary.

    Blind to cue-mark sentinel runs, like `split_complete`."""
    if cuemarks.has_marks(text):
        return cuemarks.split_blind(text, _sentences)
    return _sentences(text)


def _sentences(text: str) -> list[str]:
    raw = _SENT_END.split(text)

    # Re-join anything we split on an abbreviation's full stop.
    parts: list[str] = []
    for chunk in raw:
        if chunk is None:
            continue
        if parts and _ABBREV.search(parts[-1].rstrip()):
            parts[-1] = parts[-1].rstrip() + " " + chunk.lstrip()
        else:
            parts.append(chunk)

    out: list[str] = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        # Very long run-ons still need breaking or first-audio latency suffers.
        while len(part) > 240:
            cut = part.rfind(",", 0, 240)
            if cut < 80:
                cut = part.rfind(" ", 0, 240)
            if cut < 40:
                cut = 240
            out.append(part[:cut + 1].strip())
            part = part[cut + 1:].strip()
        if part:
            out.append(part)
    return out
