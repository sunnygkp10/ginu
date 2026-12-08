"""Cue marks: where in a spoken sentence the page should move (htmlpad §4.2).

The model writes `<at>anchor-id</at>` in its reply. The stripper
(`speech_filter.VisualStripper`) turns that into a *sentinel run* —
`SENTINEL_OPEN + id + SENTINEL_CLOSE` — at the tag's position, and from
there the run rides the spoken text, invisible to every splitter, until
`take()` pulls it out as a character offset into the clean text. Nothing
downstream of `take()` ever sees a sentinel.

The two sentinels are private-use code points: they cannot appear in model
output by accident, no `speakable()` regex matches them, and `str.strip()`
leaves them alone.

Pure functions, no session state. One parser for live replies and for a
recorded explainer's narration (§4.1: "One parser").
"""
from __future__ import annotations

import re

SENTINEL_OPEN = ""
SENTINEL_CLOSE = ""

#: An anchor id (§4.1). Anything else inside a tag is dropped, never spoken.
ID_PATTERN = re.compile(r"[a-z][a-z0-9-]{0,39}")

# A whole run, or else a lone sentinel of either kind. A run's content has
# no whitespace and is not much longer than an id, so a stray open can never
# swallow the words between it and some later close.
_RUN = re.compile(
    f"{SENTINEL_OPEN}([^{SENTINEL_OPEN}{SENTINEL_CLOSE}\\s]{{0,64}}){SENTINEL_CLOSE}"
    f"|[{SENTINEL_OPEN}{SENTINEL_CLOSE}]")

Mark = tuple[int, str]          # (character offset into the clean text, id)

# Names the narration parser and the recording timeline (layer 3B) use.
ID_RE = ID_PATTERN
_TAG = re.compile(r"<at>(.*?)</at>", re.S)
_STRAY = re.compile(f"[{SENTINEL_OPEN}{SENTINEL_CLOSE}]")


def sentinel(anchor_id: str) -> str:
    return SENTINEL_OPEN + anchor_id + SENTINEL_CLOSE


def tags_to_sentinels(text: str) -> str:
    """Rewrite every `<at>id</at>` as a sentinel run, whatever the id says
    (`take` decides which ids are valid). Stray sentinel characters already
    in the text are dropped first so they cannot forge a marker."""
    text = _STRAY.sub("", text)
    # An invalid id is dropped here: `take` only recognises whitespace-free
    # runs, so a run like "Bad Id" would otherwise leak its words as text.
    return _TAG.sub(
        lambda m: sentinel(m.group(1).strip()) if valid_id(m.group(1).strip()) else "", text)


def valid_id(anchor: str) -> bool:
    return ID_PATTERN.fullmatch(anchor) is not None


def run(anchor: str) -> str:
    """The sentinel run for one anchor id, as the stripper writes it."""
    return SENTINEL_OPEN + anchor + SENTINEL_CLOSE


def has_marks(text: str) -> bool:
    """Is there a sentinel anywhere in `text`? The fast-path test every
    caller makes before doing any work, so a reply with no marker is never
    touched."""
    return SENTINEL_OPEN in text or SENTINEL_CLOSE in text


def take(text: str) -> tuple[str, list[Mark]]:
    """Remove every sentinel run from `text`.

    Returns the clean text and, for each run whose id matches
    `ID_PATTERN`, its character offset in the clean text: the index of the
    first character after the marker, so a mark takes effect at the next
    spoken word (§4.1). Ids that do not match are dropped, as is a lone
    sentinel of either kind. Several marks at one point keep their order.

    A run standing between two spaces ("risk <at>x</at> is") would leave
    two spaces behind; one is taken with it, so the clean text reads as if
    the marker had never been there. Likewise a run at the very start or
    end does not leave whitespace behind that the text did not have.

    Text without a sentinel comes back as the same object with no marks.
    """
    if not has_marks(text):
        return text, []
    acc = ""
    marks: list[Mark] = []
    i, end = 0, len(text)
    for m in _RUN.finditer(text):
        acc += text[i:m.start()]
        i = m.end()
        # Spaces either side of the run would read as a double space once it
        # is gone (speakable() collapsed none of them: the run stood between).
        # Keep one, on the left, and the mark points just past it.
        lead = len(text) - len(text[i:].lstrip(" \t")) - i
        trail = len(acc) - len(acc.rstrip(" \t"))
        if trail + lead >= 2 or (lead and not acc):
            if trail:
                acc = acc[:len(acc) - trail + 1]
            i += lead
            if not trail and acc:
                acc += " "
        anchor = m.group(1)
        if anchor is not None and valid_id(anchor):
            marks.append((len(acc), anchor))
    removed_at_end = i >= end
    acc += text[i:]
    clean = acc
    if removed_at_end and clean != clean.rstrip() and text == text.rstrip():
        clean = clean.rstrip()
        marks = [(min(off, len(clean)), a) for off, a in marks]
    return clean, marks


# --- splitting text that carries runs -----------------------------------------

def _nonspace(s: str) -> int:
    return sum(1 for ch in s if not ch.isspace())


def split_blind(text: str, split) -> list[str]:
    """`split(text)` as if no sentinel run were in it, with each run put back.

    `split` is any splitter that only ever moves or drops whitespace —
    `speech_filter`'s sentence splitters, which strip, rejoin with a space
    and cut at commas. The runs are taken out, `split` decides on the text
    without them, and each run goes back in front of the same non-space
    character it stood in front of (so after any whitespace there), in the
    piece holding that character. A run after the last such character goes
    at the end of the last piece.

    So the property §4.2 asks for holds by construction: removing the runs
    from what this returns gives exactly `split` of the text without them.
    A lone sentinel is carried the same way as a run.
    """
    runs: list[tuple[int, str]] = []     # (non-space chars before it, run)
    parts: list[str] = []
    k = i = 0
    for m in _RUN.finditer(text):
        seg = text[i:m.start()]
        parts.append(seg)
        k += _nonspace(seg)
        runs.append((k, m.group(0)))
        i = m.end()
    parts.append(text[i:])
    pieces = split("".join(parts))
    if not runs:
        return pieces
    out: list[str] = []
    c = r = 0
    for idx, piece in enumerate(pieces):
        buf: list[str] = []
        for ch in piece:
            if not ch.isspace():
                while r < len(runs) and runs[r][0] <= c:
                    buf.append(runs[r][1])
                    r += 1
                c += 1
            buf.append(ch)
        if idx == len(pieces) - 1:
            buf.extend(run_ for _, run_ in runs[r:])
            r = len(runs)
        out.append("".join(buf))
    return out


# --- from a group's offsets to a sentence's, and to seconds -------------------

def _char_at(sentence: str, j: int) -> int:
    """Index in `sentence` of its `j`-th non-space character, or its length
    when there are not that many."""
    seen = 0
    for idx, ch in enumerate(sentence):
        if not ch.isspace():
            if seen == j:
                return idx
            seen += 1
    return len(sentence)


class MarkGroup:
    """The marks of one emitted group of text, handed out sentence by
    sentence as the group is split (§4.2 step 4).

    Sentences are in-order pieces of the group they were split from, so
    each is found by forward search from a cursor. The search is over
    non-space characters only: the splitters strip, rejoin with a space and
    cut at commas, and none of that moves a word. A mark goes to the
    sentence holding the character it stands before; a mark after the
    group's last word goes to the sentence that ends the group, at its end.

    `place` returns None when a sentence cannot be found from the cursor —
    the caller then takes the remaining marks with `fail()` and attaches
    them at the start of that sentence, so a mark is never lost.
    """

    def __init__(self, text: str, marks: list[Mark]) -> None:
        self._nw = "".join(ch for ch in text if not ch.isspace())
        self._pending: list[tuple[int, str]] = [
            (_nonspace(text[:off]), anchor)
            for off, anchor in sorted(marks, key=lambda m: m[0])]
        self._cursor = 0

    @property
    def done(self) -> bool:
        return not self._pending

    def place(self, sentence: str) -> list[Mark] | None:
        s_nw = "".join(ch for ch in sentence if not ch.isspace())
        if not s_nw:
            return []
        at = self._nw.find(s_nw, self._cursor)
        if at < 0:
            return None
        end = at + len(s_nw)
        last = end == len(self._nw)
        out: list[Mark] = []
        keep: list[tuple[int, str]] = []
        for k, anchor in self._pending:
            if k < end or last:
                out.append((_char_at(sentence, max(0, k - at)), anchor))
            else:
                keep.append((k, anchor))
        self._pending = keep
        self._cursor = end
        return out

    def fail(self) -> list[Mark]:
        """Every mark not yet placed, at offset 0."""
        out = [(0, anchor) for _, anchor in self._pending]
        self._pending = []
        return out


def rebase(text: str, marks: list[Mark], pieces: list[str]) -> list[list[Mark]]:
    """Each piece's marks, re-based to the piece: `MarkGroup` over a whole
    list at once. A piece that cannot be found takes every mark still
    unplaced, at its start."""
    group = MarkGroup(text, marks)
    out: list[list[Mark]] = []
    for piece in pieces:
        placed = group.place(piece)
        out.append(group.fail() if placed is None else placed)
    return out


def mark_times(cues: list[tuple[float, int]] | None, offsets: list[Mark],
               end: float | None = None) -> list[tuple[float, str]]:
    """Seconds for each mark in a sentence (§4.3).

    `cues` is the sentence's word clock, (seconds, characters said by
    then), each timed to the start of the word ending at that character.
    A mark at offset `o` gets the time of the first cue whose characters
    exceed `o` — the instant the karaoke lights the first character after
    the marker, so page and highlight share one clock. With no cues every
    mark is 0.0 (it fires as the sentence starts). A mark after the last
    word gets `end`, the sentence's length in seconds, or the last cue's
    time when that is not given.
    """
    if not cues:
        return [(0.0, anchor) for _, anchor in offsets]
    tail = float(end) if end is not None else float(cues[-1][0])
    out: list[tuple[float, str]] = []
    for off, anchor in offsets:
        t = next((float(s) for s, chars in cues if chars > off), tail)
        out.append((t, anchor))
    return out
