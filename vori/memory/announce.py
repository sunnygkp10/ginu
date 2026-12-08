"""Notification on write.

    "When a memory is created, show it *then*, while the user still
    remembers saying the thing. Today a note is written silently and
    first met a week later on a page, out of context, impossible to
    judge."

One line, in the conversation, at the moment of the write. Not a modal,
not a card, not a toast — `ui.KIND_MARK` at `QUIET`, the same register as
`✂ interrupted` and `📎 attached`: something changed about how the lines
around it should be read.

**A sink, not a UI import.** `propose()` is deep in the memory package and
has no business knowing a terminal exists; the session installs a callable
here at boot and removes it at shutdown. With nothing installed — a test, a
`taskctl` process, the dreamer running headless — every call is a no-op,
which is also the honest behaviour: there is no conversation to show a line
in.

**Three deliberate silences.**
*The dreamer.* Its passes run on idle, fifteen minutes after the user stopped
talking, and a pass writes several notes at once. Six lines arriving into a
conversation nobody is having is the noisy failure §4's open risk warns
about, and it misses the point besides: the value is "while the user still
remembers saying the thing", and by then they do not. The dreamer reports
through its own pass record. Only `actor="user"` writes — the ones that
happen inside a turn, seconds after the user said it — are announced.

*Confirmations.* `duplicate` re-asserts a note that already exists. §4.2 is
about a memory being *created*; a confirmation creates nothing, and they
happen constantly.

*Failures.* A write that did not land has nothing to show, and a memory
system that cannot announce itself must never cost the turn it happened on.
Every path here swallows.
"""
from __future__ import annotations

import threading
from typing import Callable

_lock = threading.RLock()
_sink: Callable[[str], None] | None = None

#: What each verdict is called out loud. `duplicate` is absent on purpose
#: (see the module docstring) and an unknown verdict is silence rather
#: than a guess — a new verdict should have to choose its own words.
_PHRASE = {
    "new": "remembered",
    "refinement": "updated what I remember",
    "contradiction": "changed what I remember",
}

#: A title longer than this is cut. Titles are short by contract, so this
#: only ever catches an imported file's first line.
TITLE_CHARS = 72


def set_sink(fn: Callable[[str], None] | None) -> None:
    """Install (or, with `None`, remove) the thing that shows the line."""
    global _sink
    with _lock:
        _sink = fn


def written(*, verdict: str, title: str, actor: str = "user") -> str:
    """Announce one memory write. Returns the line shown, or `""`.

    The return value is what the tests read: whether a line *would* be
    shown is a decision this module makes, and asserting it should not
    require standing up a terminal.
    """
    try:
        if actor != "user":
            return ""
        phrase = _PHRASE.get(verdict, "")
        if not phrase:
            return ""
        title = " ".join(str(title or "").split())
        if not title:
            return ""
        if len(title) > TITLE_CHARS:
            title = title[:TITLE_CHARS - 1].rstrip() + "…"
        line = f"   ✎ {phrase} — {title}"
        with _lock:
            fn = _sink
        if fn is not None:
            fn(line)
        return line
    except Exception:
        return ""
