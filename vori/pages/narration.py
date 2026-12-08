"""Narration files for a recording (htmlpad design §14.2, task 3B.1).

A narration is markdown: `## <section-id>` then prose, with `<at>id</at>`
markers inline. `parse` splits it into sections and, for each, returns the
clean text and every marker's character offset in it.

Only `## ` headings are sections. Any other heading level is prose and
stays in the text of the section it sits in. Text before the first section
(a title, a note) belongs to no section and is not narrated. A section
heading whose id does not match the anchor-id pattern, or a marker with a
malformed id, is reported with its line number, all at once.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .. import cuemarks
from ..speech_filter import _CLAUSE_END, sentences, speakable

_H2 = re.compile(r"^##[ \t]+(.*?)[ \t]*$")
_AT = re.compile(r"<at>(.*?)</at>", re.S)


@dataclass
class Section:
    id: str
    text: str
    marks: list[tuple[int, str]] = field(default_factory=list)
    line: int = 0       # line of the `## id` heading, 1-based


class NarrationError(ValueError):
    """Every problem in a narration, each as `(line, message)`."""

    def __init__(self, problems: list[tuple[int, str]]):
        self.problems = problems
        super().__init__("; ".join(f"line {n}: {m}" for n, m in problems))


def parse(md: str) -> list[Section]:
    problems: list[tuple[int, str]] = []
    raw: list[tuple[str, int, list[str]]] = []   # id, heading line, body lines
    # Body lines are kept with their own line numbers so a bad marker is
    # reported where it was written.
    bodies: list[list[tuple[int, str]]] = []
    in_fence = False
    for n, line in enumerate(md.splitlines(), 1):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        m = None if in_fence else _H2.match(line)
        if m:
            ident = m.group(1)
            if not cuemarks.ID_RE.fullmatch(ident):
                problems.append((n, f"section id {ident!r} is not a valid id "
                                    f"({cuemarks.ID_RE.pattern})"))
                ident = ""
            raw.append((ident, n, []))
            bodies.append([])
        elif raw:
            bodies[-1].append((n, line))

    seen: dict[str, int] = {}
    out: list[Section] = []
    for (ident, hn, _), body in zip(raw, bodies):
        if ident:
            if ident in seen:
                problems.append((hn, f"section id {ident!r} repeats line {seen[ident]}"))
            seen.setdefault(ident, hn)
        for ln, text in body:
            for t in _AT.finditer(text):
                if not cuemarks.ID_RE.fullmatch(t.group(1).strip()):
                    problems.append((ln, f"marker id {t.group(1)!r} is not a valid id "
                                         f"({cuemarks.ID_RE.pattern})"))
            # An opening tag with no close would be spoken as text.
            stripped = _AT.sub("", text)
            if "<at>" in stripped or "</at>" in stripped:
                problems.append((ln, "unclosed <at> marker"))
        joined = "\n".join(t for _, t in body)
        clean, marks = cuemarks.take(cuemarks.tags_to_sentinels(joined))
        lead = len(clean) - len(clean.lstrip())
        clean = clean.strip()
        marks = [(min(max(o - lead, 0), len(clean)), i) for o, i in marks]
        if ident:
            out.append(Section(ident, clean, marks, hn))
    if problems:
        raise NarrationError(sorted(problems))
    return out


MAX_SENTENCE = 160
_TERMINAL = re.compile(r'[.!?…]["\'”’)\]]*$')


@dataclass
class Planned:
    text: str
    marks: list[tuple[int, str]] = field(default_factory=list)


def _split_long(s: str, limit: int = MAX_SENTENCE) -> list[str]:
    """Break a sentence over `limit` characters at the last clause break
    before it (a space if it has none, the limit itself as a last resort)."""
    out: list[str] = []
    s = s.strip()
    while len(s) > limit:
        cut = 0
        for m in _CLAUSE_END.finditer(s):
            if m.start() > limit:
                break
            if m.start() > 0 and m.end() < len(s):
                cut = m.end()
        if cut <= 0:
            cut = s.rfind(" ", 0, limit)
        if cut <= 0:
            cut = limit
        head = s[:cut].strip()
        out.append(head)
        s = s[cut:].strip()
    if s:
        out.append(s)
    return out


def plan(section: Section) -> list[Planned]:
    """The sentences a section is spoken as, each with the markers that fall
    in it. Reads the text the way a live reply does (`speakable`, then the
    mouth's own `sentences`), so a recording and a live turn sound alike."""
    text = section.text
    for off, ident in sorted(section.marks, reverse=True):
        text = text[:off] + cuemarks.sentinel(ident) + text[off:]
    clean, marks = cuemarks.take(speakable(text))
    # `sentences` also cuts run-ons at 240 characters; such a cut leaves a
    # piece with no terminal punctuation. Join those back so the 160 rule
    # below is the only one that decides where a long sentence breaks.
    whole: list[str] = []
    carry = ""
    for sent in sentences(clean):
        carry = (carry + " " + sent).strip()
        if _TERMINAL.search(carry):
            whole.append(carry)
            carry = ""
    if carry:
        whole.append(carry)
    pieces: list[str] = []
    for sent in whole:
        pieces.extend(_split_long(sent))
    pieces = [p for p in pieces if p]
    return [Planned(p, m) for p, m in zip(pieces, cuemarks.rebase(clean, marks, pieces))]
