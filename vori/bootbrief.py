"""The boot brief — a pure composition of what wants the user and what landed
since the last session.

Session continuity design §A.2 (`~/.vori/vault/projects/session-continuity/
design.md`). This module reads nothing and pushes nothing: it is handed the
output of four readers — `streams.all()`, `work.view()`, `TaskStore.all()`,
`state.boundary.boundary()` — and returns text. Wiring it into `start()` and
pushing it through the outbound queue is step 10b, deliberately a different
change, so this half stays unit-testable with fixtures alone.
BAND 2 IS GONE. It named every owned stream in every brief —
§A.2's own rule, and D.3's invariant that "an owned stream appears in every
boot brief until it is done or parked". That rule is superseded: the register
is silent context
carried in the per-turn marker (`Work.owned_marker`), and at most ONE item
ever surfaces in conversation, only when something genuinely needs the user. A brief that opens by reciting the
register would bury the answer on the first breath of every session.
What is left is what the brief was always FOR: band 1, the things that want
the user — a blocked lane with a question, a parked permission ask, finished and
unmerged work, their own reminders — and band 3, what landed while they were
away. Neither is a list of what is being carried; both are things only the user
can move.
"""
from __future__ import annotations

from . import tasks as tasks_mod
from . import wakeup
from .streams import Stream

# §A.2: "at most three items in band 1 and at most two in band 3." Band 2
# carries no cap — D3 requires an owned stream in EVERY brief until it is
# done or parked, and §A.2's band-2 description names no naming budget.
BAND1_NAME_CAP = 3
BAND3_NAME_CAP = 2

FALLBACK = "Nothing is running and nothing is waiting on you."

_WORDS = {0: "no", 1: "one", 2: "two", 3: "three", 4: "four", 5: "five",
          6: "six", 7: "seven", 8: "eight", 9: "nine", 10: "ten"}


def _word(n: int) -> str:
    return _WORDS.get(n, str(n))


def _plural(n: int, noun: str) -> str:
    return noun if n == 1 else f"{noun}s"


def _display(rec: "tasks_mod.TaskRecord") -> str:
    return rec.title or rec.label


def _band1_items(tasks: list, owned_slugs: set[str],
                  carried_asks: list[str]) -> list[str]:
    """§A.2 band 1, in its fixed sub-order. Within each sub-type, most
    recently touched first — the same recency principle §A.2 states for
    streams, applied here to the field that actually moved."""
    items: list[str] = []
    # 1. blocked with a non-empty question — regardless of stream
    blocked = sorted((r for r in tasks
                       if r.status == tasks_mod.BLOCKED and r.question),
                      key=lambda r: r.blocked_since, reverse=True)
    items.extend(f"{_display(r)} is asking: {r.question}" for r in blocked)
    # 2. carried permission asks — already re-queued by state.restore at
    # boot (session.py:978-987), outside this function's four inputs. The
    # caller may hand already-composed one-line descriptions; the brief
    # only counts and orders them, it never re-pushes the ask itself.
    items.extend(carried_asks)
    # 3. finished but unmerged — stopped moving, only the user can unstick it
    unmerged = sorted((r for r in tasks
                        if r.status == tasks_mod.FINISHED and r.done_at == 0
                        and r.worktree_path),
                       key=lambda r: r.updated_at, reverse=True)
    items.extend(f"{_display(r)} is finished and unmerged" for r in unmerged)
    # 4. executor:"me" reminders — ONLY when their stream is owned (§D.3,
    # §A.2.4); an unfiled reminder belongs to the streams view, not here.
    reminders = sorted((r for r in tasks
                         if r.executor == "me" and r.status == tasks_mod.QUEUED
                         and r.stream in owned_slugs),
                        key=lambda r: r.queued_at, reverse=True)
    items.extend(f"reminder: {_display(r)}" for r in reminders)
    return items


def _band1_sentence(items: list[str]) -> str:
    if not items:
        return ""
    total = len(items)
    named = items[:BAND1_NAME_CAP]
    remaining = total - len(named)
    verb = "wants" if total == 1 else "want"
    lead = (f"{_word(total).capitalize()} {_plural(total, 'thing')} {verb} you: "
            + ", ".join(named))
    if remaining > 0:
        lead += f", and {_word(remaining)} more"
    return lead + "."


def _band3_items(tasks: list, previous_started_at: float) -> list[str]:
    landed = sorted((r for r in tasks
                      if r.done_at > 0 and r.done_at >= previous_started_at
                      and r.reported_at == 0),
                     key=lambda r: r.done_at, reverse=True)
    return [_display(r) for r in landed]


def _band3_sentence(items: list[str]) -> str:
    if not items:
        return ""
    total = len(items)
    named = items[:BAND3_NAME_CAP]
    remaining = total - len(named)
    verb = "has" if total == 1 else "have"
    lead = (f"{_word(total).capitalize()} {_plural(total, 'thing')} {verb} landed: "
            + ", ".join(named))
    if remaining > 0:
        lead += f", and {_word(remaining)} more"
    return lead + "."


def compose_boot_brief(*, streams: list[Stream], view: dict, tasks: list,
                        boundary: dict,
                        carried_asks: list[str] | None = None) -> str:
    """The boot brief, §A.2. Pure: no reads, no pushes — everything it needs
    is an argument.

    `streams` — `streams.all()`. `view` — `work.view()` (only `view["streams"]`
    is read, for the done/remaining already derived there). `tasks` —
    `TaskStore.all()`. `boundary` — `state.boundary.boundary()`.
    `carried_asks` is an optional list of already-composed one-line
    descriptions for band 1's "carried permission asks" (§A.2 item 2) — that
    population lives outside this function's four inputs (it comes from
    `state.restore`, at boot), so it defaults to none and the caller may
    supply it once 10b wires that source up.
    """
    owned_slugs = {s.slug for s in streams if s.state == "owned"}
    band1 = _band1_sentence(
        _band1_items(tasks, owned_slugs, list(carried_asks or ())))
    previous_started_at = float((boundary.get("previous") or {}).get(
        "started_at", 0.0) or 0.0)
    band3 = _band3_sentence(_band3_items(tasks, previous_started_at))

    bands = [b for b in (band1, band3) if b]
    if not bands:
        return FALLBACK
    return " ".join(bands)


def compose_since_you_left(*, gap_s: float, brief: str,
                            unanswered: str | None = None) -> str:
    """T6, resume-continuity design §8.1 — the resumed boot's push, in
    place of the plain boot brief for this one turn. `brief` is
    `compose_boot_brief`'s own output (band 1 then band 3): this wraps it
    word for word, it never recomputes or re-derives it. `unanswered`,
    when given, is the user's last message's own text, exactly as logged — never
    truncated or reworded here.

    Pure, like the rest of this module: no reads, no pushes, no clock of
    its own. The caller degrades to the plain brief if this raises (R5).
    """
    lines = [
        "[continuity — resumed: this is the same conversation, picked up "
        f"after {wakeup.describe(gap_s)}.",
        f"Since you left: {brief}",
    ]
    if unanswered:
        lines.append(
            f'Your last message before the gap got no reply: "{unanswered}" '
            "— answer it if it still matters.")
    return "\n".join(lines) + "]"


def compose_fresh_pointer(*, ended_at: float, ended_how: str,
                           transcript_path: str, now: float) -> str:
    """T6, resume-continuity design §8.2 — one structural line appended to
    the plain boot brief on a fresh boot (case B: back past the window),
    naming where the previous conversation's own record lives. It never
    carries a word of that record — 0022's rule applied at the session
    boundary: a confident reconstruction is the dangerous failure, so the
    program states the pointer every time rather than leaving it to
    memory. Case C (the "start fresh" verb/button) carries no pointer at
    all, so this is only ever called from
    the boot path.

    Pure: `now` is a parameter, not read from the clock, so this stays
    unit-testable with fixtures alone.
    """
    ago = wakeup.describe(max(0.0, now - ended_at))
    return (f"[The previous conversation ended {ago} ago ({ended_how}). "
            f"Its record is on disk: {transcript_path} — read it if the user "
            "refers to something you do not have.]")
