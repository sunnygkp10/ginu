"""Personal memory: the second retrieval path.

Work memory answers **"what is the rule here"**, and the user's words are
a good proxy for the note that matters, so cosine against the turn text is
exactly right. `retrieve.recall` is that path and stays as it is.
Personal memory answers **"what is going on with the user"**, and similarity is
the wrong tool, because they will never say the words that match the note.
The worked example: the user mentions in passing that they have joined a choir;
three weeks later a plain "morning" arrives, and vori should already know that
and know
what they were in the middle of. Nothing in "morning" retrieves it.

So this is a genuinely different read, not the same one pointed at another
folder:

- **ordered by open-ness and recency, never by cosine.** There is no query
  text here at all — the function takes an index and a clock.
- **offered unprompted at the start of a session**, not matched on demand.
  It rides the first turn's context, whatever that turn happens to be.
- **thread-shaped.** A personal note is open until something closes it
  (`notes.new_note` opens one by default; `set_thread` closes it). A
  closed thread stays visible for `CLOSED_WINDOW_DAYS` — "we wrapped that
  up last week" is worth knowing, "we wrapped that up in March" is not —
  and then drops out.

What keeps the list short is the cap, not a cutoff: open threads come
first, newest first, then recently-closed ones, and `limit` cuts. An old
open thread nobody ever closed sinks under newer ones and falls off the
end on its own, which is the right failure mode for a store nobody
prunes.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from ..storage.index import Index
from ..storage.schema import (parse_frontmatter, render_frontmatter,
                              utcnow)
from .notes import PERSONAL_SCOPE

OPEN = "open"
CLOSED = "closed"

#: How long a closed thread stays in the catch-up. A week: long enough
#: that the next session or two still knows how something ended, short
#: enough that the list is about what is live.
CLOSED_WINDOW_DAYS = 7.0

#: How many threads the catch-up block ever carries, and how many of them
#: get their body. Small on purpose — this is offered on a turn the user
#: did not ask it for, and it competes with what they actually said.
DEFAULT_LIMIT = 6
BODIES_FOR_TOP = 3


@dataclass
class Thread:
    path: str
    entry: dict[str, Any]
    state: str                  # open | closed
    at: float                   # epoch of the stamp it is ordered by

    @property
    def id(self) -> str:
        return str(self.entry.get("id") or "")

    @property
    def title(self) -> str:
        return str(self.entry.get("title") or "")


def _stamp(value: Any) -> float:
    try:
        return datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc).timestamp()
    except (ValueError, TypeError):
        return 0.0


def state_of(entry: dict[str, Any]) -> str:
    """A note's thread state. Anything that is not explicitly closed is
    open, which is what makes this work on notes written before the field
    existed: the vault's `about-me` scope was empty when the field landed,
    but an imported or hand-written note carries no `thread` either, and
    treating it as closed would hide it forever."""
    return CLOSED if str(entry.get("thread") or "") == CLOSED else OPEN


def catch_up(index: Index, *, limit: int = DEFAULT_LIMIT,
             closed_window_days: float = CLOSED_WINDOW_DAYS,
             now: float | None = None) -> list[Thread]:
    """What has been going on with the user, most live first.

    Open threads newest-first, then threads closed inside the window,
    newest-first. No text, no embeddings, no scoring.
    """
    now = time.time() if now is None else now
    rows: list[Thread] = []
    for rel, e in index.list(kind="memory", scope=PERSONAL_SCOPE,
                             status="active"):
        state = state_of(e)
        at = _stamp(e.get("last_confirmed")) or _stamp(e.get("created"))
        if state == CLOSED:
            # A closed thread is ordered and aged by when it CLOSED, not
            # by when the fact in it was last confirmed. Those are
            # different events — "the user joined a choir" may have been
            # confirmed three weeks ago and finished this morning — and
            # using the wrong one hides a thread the week after it ends,
            # which is the week it is most worth knowing about.
            at = _stamp(e.get("closed_at")) or at
        if state == CLOSED and closed_window_days >= 0:
            age_days = (now - at) / 86400.0 if at else 1e6
            if age_days > closed_window_days:
                continue
        rows.append(Thread(rel, e, state, at))
    rows.sort(key=lambda t: (0 if t.state == OPEN else 1, -t.at, t.path))
    return rows[:limit] if limit else rows


def render(vault, threads: list[Thread], *,
           bodies_for_top: int = BODIES_FOR_TOP,
           now: float | None = None) -> str:
    """The catch-up as a prompt block. One line per thread, bodies for
    the top few — `retrieve.render_context`'s shape, so the two memory
    blocks read as one system."""
    now = time.time() if now is None else now
    lines: list[str] = []
    for i, t in enumerate(threads):
        age = (now - t.at) / 86400.0 if t.at else None
        when = ("" if age is None else
                "today" if age < 1 else
                f"{int(age)}d ago" if age < 60 else f"{int(age / 30)}mo ago")
        mark = "open" if t.state == OPEN else "closed"
        lines.append(f"- ({mark}) {t.title}" + (f" — {when}" if when else ""))
        if i < bodies_for_top:
            try:
                _, body = parse_frontmatter(vault.read(t.path))
                body = body.strip()
                if body:
                    lines.append("  " + body.replace("\n", "\n  "))
            except OSError:
                pass
    return "\n".join(lines)


#: The label the block wears in the prompt. Says both halves of what it
#: is: personal, and *not asked for* — so the model treats it as
#: something it happens to know rather than as an answer that was
#: requested, and does not feel obliged to read it back.
BLOCK_LABEL = ("[memory — personal, what has been going on with the user "
               "(offered at the start of the session, not asked for; use "
               "it if it is relevant, don't recite it)")


def catch_up_block(vault, index: Index, *, limit: int = DEFAULT_LIMIT,
                   now: float | None = None,
                   keep: Callable[[Thread], bool] | None = None,
                   ) -> tuple[str, list[Thread]]:
    """`(prompt block, the threads in it)` — `("", [])` when there is
    nothing open and nothing recently closed, which is the honest answer
    for an empty `about-me` scope and must stay silence rather than a
    heading with no content.

    `keep` drops threads after the limit is applied, never backfilling:
    the session passes it to leave out notes this conversation already
    carries, and a dropped thread is not replaced by the seventh."""
    threads = catch_up(index, limit=limit, now=now)
    if keep is not None:
        threads = [t for t in threads if keep(t)]
    if not threads:
        return "", []
    return f"{BLOCK_LABEL}:\n{render(vault, threads, now=now)}]", threads


# ── opening and closing a thread ─────────────────────────────────────────

def set_thread(*, vault, index: Index, writer, note_id: str,
               state: str, actor: str = "user", now: str | None = None) -> str:
    """Open or close one note's thread. Returns the commit.

    A state change is a frontmatter edit and nothing else: the body is
    untouched, so the embedding stays true and nothing has to be
    re-indexed for meaning. `last_confirmed` is deliberately *not*
    touched — closing a thread is not confirming the fact in it, and
    moving that stamp would say the user stood behind it again when all
    they said was that it finished. `closed_at` carries the closing
    instead, and reopening clears it: a thread that is open again has no
    ending to age from.
    """
    from .forget import resolve

    if state not in (OPEN, CLOSED):
        raise ValueError(f"thread state must be {OPEN} or {CLOSED}, not {state!r}")
    rel = resolve(index, note_id=note_id)
    meta, body = parse_frontmatter(vault.read(rel))
    meta = dict(meta)
    meta["thread"] = state
    if state == CLOSED:
        meta["closed_at"] = now or utcnow()
    else:
        meta.pop("closed_at", None)
    return writer.write_sync(
        [(rel, render_frontmatter(meta, body))], actor=actor,
        reason=f"memory-thread-{state}",
        summary=f"{actor}: mark {rel} {state}")
