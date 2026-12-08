"""The handover as a sliding window: a full-detail recent tier, then one
line per older topic, each ending in a pointer into the verbatim transcript.

Why the program does this and not the model: a summary of a summary only
degrades, and a note that grows by a paragraph per swap is not bounded across
a day. So the shape is fixed here — the transcript is shown to the summariser
with real file line numbers, an older topic is one line ending in
`(→ session-X.md L10-58)`, the program checks every pointer against the file
on disk, and past the size cap the OLDEST lines are merged into grouped lines.
The recent tier is never shrunk to make room.

Nothing here writes to the memory store. The Dreamer owns memory; a pointer
into the transcript is all an older topic gets.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

RECENT_HEADING = "## Recent"
OLDER_HEADING = "## Older"
SWAP_MARK = ("── last swap was here: everything below this line is new since "
             "then; everything above is older ──")

_OLDER_RE = re.compile(r"^#{1,3}\s*older\b.*$", re.I | re.M)
_PTR_RE = re.compile(r"\(→\s*([^()]*?)\)\s*$")
_SEG_RE = re.compile(r"^\s*([\w.\-]+\.md)\s+L(\d+)(?:\s*-\s*L?(\d+))?\s*$")
_LINE_CAP = 240            # one older line, topic text only
_GROUP_CAP = 300


# -- numbering the record --------------------------------------------------------


def number_lines(text: str, mark_after: int | None = None) -> tuple[str, int]:
    """`text` with each non-blank line prefixed `L<n> ` — n the real 1-based
    line in the file, so a pointer is a seek, not a search. `mark_after` puts
    the swap marker after that line number. `(numbered, total_lines)`."""
    out: list[str] = []
    lines = text.split("\n")
    for n, line in enumerate(lines, 1):
        if line.strip():
            out.append(f"L{n} {line}")
        if mark_after is not None and n == mark_after:
            out.append(SWAP_MARK)
    return "\n".join(out), len(lines)


def count_lines(path: str, upto: int | None = None) -> int:
    try:
        with open(path, "rb") as f:
            data = f.read(upto) if upto else f.read()
    except OSError:
        return 0
    return data.decode("utf-8", "replace").count("\n") + (
        0 if data.endswith(b"\n") or not data else 1)


# -- pointers --------------------------------------------------------------------


@dataclass
class Item:
    names: list[str]                   # topic names (one for a plain line)
    text: str                          # the rendered one-liner, no pointer
    spans: list[tuple[str, int, int]]  # (file, first line, last line)
    group: bool = False

    def render(self) -> str:
        return f"- {self.text} (→ {'; '.join(_fmt(s) for s in self.spans)})"


def _fmt(span: tuple[str, int, int]) -> str:
    f, a, b = span
    return f"{f} L{a}-{b}" if b != a else f"{f} L{a}"


def parse_pointer(line: str) -> tuple[str, list[tuple[str, int, int]]] | None:
    """`(text, spans)` of an older-tier bullet, or None when it has no
    well-formed pointer at all."""
    m = _PTR_RE.search(line)
    if not m:
        return None
    spans = []
    for seg in m.group(1).split(";"):
        s = _SEG_RE.match(seg)
        if not s:
            return None
        a = int(s.group(2))
        b = int(s.group(3) or a)
        spans.append((s.group(1), a, b))
    text = line[:m.start()].strip()
    text = re.sub(r"^[-*•]\s*", "", text)
    return (text, spans) if text and spans else None


def resolves(span: tuple[str, int, int], directory: str,
             _cache: dict | None = None) -> bool:
    """The file is in the session directory and the range is inside it."""
    f, a, b = span
    if f != os.path.basename(f) or a < 1 or b < a:
        return False
    path = os.path.join(directory, f)
    cache = _cache if _cache is not None else {}
    if path not in cache:
        cache[path] = count_lines(path) if os.path.exists(path) else 0
    return b <= cache[path]


def read_span(span: tuple[str, int, int], directory: str) -> str:
    """The verbatim transcript text a pointer names (what the receiving
    model does with `Read`; here so the test can check the same thing)."""
    f, a, b = span
    with open(os.path.join(directory, f), encoding="utf-8",
              errors="replace") as fh:
        return "".join(fh.readlines()[a - 1:b])


# -- the note --------------------------------------------------------------------


def split_note(note: str) -> tuple[str, list[str]] | None:
    """`(recent_part, older_bullets)`; None when the note has no Older
    section (a first handover, or a model that ignored the shape)."""
    m = _OLDER_RE.search(note)
    if not m:
        return None
    recent = note[:m.start()].rstrip()
    bullets = [ln.strip() for ln in note[m.end():].splitlines()
               if ln.strip().startswith(("-", "*", "•"))]
    return recent, bullets


@dataclass
class Result:
    note: str
    kept: int = 0
    dropped: int = 0          # older lines with no resolvable pointer
    collapsed: int = 0        # lines merged into a group to meet the cap
    over_cap: bool = False
    items: list[Item] = field(default_factory=list)


def _topic(text: str) -> str:
    return re.split(r"\s+[—–]\s+|:\s", text, 1)[0].strip()[:60]


def _group_text(names: list[str]) -> str:
    out, used = [], 0
    for i, n in enumerate(names):
        if used + len(n) > _GROUP_CAP and out:
            out.append(f"+{len(names) - i} more")
            break
        out.append(n)
        used += len(n) + 2
    return "Earlier topics: " + "; ".join(out)


def _merge(a: Item, b: Item) -> Item:
    spans: dict[str, tuple[int, int]] = {}
    for f, x, y in a.spans + b.spans:
        lo, hi = spans.get(f, (x, y))
        spans[f] = (min(lo, x), max(hi, y))
    names = a.names + b.names
    return Item(names=names, text=_group_text(names),
                spans=[(f, lo, hi) for f, (lo, hi) in sorted(spans.items())],
                group=True)


def compose(recent: str, items: list[Item]) -> str:
    older = "\n".join(i.render() for i in items)
    return f"{recent}\n\n{OLDER_HEADING}\n{older}".strip() if items else recent


def enforce(note: str, directory: str, cap: int,
            reserved: int = 0) -> Result:
    """Check every older line's pointer against disk, then fit the cap.

    A line whose pointer does not resolve is dropped rather than kept with a
    pointer that leads nowhere — the point of the pointer is that it can be
    opened. `reserved` is the size of what the program appends afterwards.
    """
    parts = split_note(note)
    if parts is None:
        return Result(note=note.strip(),
                      over_cap=len(note) + reserved > cap)
    recent, bullets = parts
    cache: dict = {}
    items: list[Item] = []
    dropped = 0
    for b in bullets:
        got = parse_pointer(b)
        if got is None or not all(resolves(s, directory, cache)
                                  for s in got[1]):
            dropped += 1
            continue
        text, spans = got
        if len(text) > _LINE_CAP:
            text = text[:_LINE_CAP - 1].rstrip() + "…"
        items.append(Item(names=[_topic(text)], text=text, spans=spans))
    items.sort(key=lambda i: (i.spans[0][0], i.spans[0][1]))   # oldest first
    collapsed = 0
    while (len(compose(recent, items)) + reserved > cap
           and len(items) > 1):
        items[:2] = [_merge(items[0], items[1])]
        collapsed += 1
    final = compose(recent, items)
    return Result(note=final, kept=len(items), dropped=dropped,
                  collapsed=collapsed,
                  over_cap=len(final) + reserved > cap, items=items)
