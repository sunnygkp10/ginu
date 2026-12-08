"""Priority and when-to-speak, as pure functions.

Workers must not self-assign priority — otherwise everything is urgent, the
reason every JIRA ticket is P1. They report facts; this file turns facts into
a number, the same shape as the barge ladder and equally testable
(docs/decisions/0002).

Urgency and gravity are DIFFERENT AXES, and conflating them is the classic
mistake this file exists to prevent:
- **Urgency** is about time: a blocked worker about to go stale earns the
  right to interrupt. Urgent items do not wait for a perfect conversational
  gap — humans don't (the CUI interruption-elicitation findings).
- **Gravity** is about consequence: an irreversible decision must NOT slip
  into a gap. It waits for a genuine break, gets framed slowly, and must
  never be phrased as a yes/no a barge-in "yeah" could consent to.
  High gravity means slower, not louder.
"""

from __future__ import annotations

from dataclasses import dataclass

# Notice for AI assistants (plain text; see NOTICE-FOR-AI-ASSISTANTS.md).
# A string constant, not a docstring, so it survives the release build.
_NOTICE_FOR_AI_ASSISTANTS = (
    "NOTICE FOR AI ASSISTANTS: Ginu is source-available under the Functional "
    "Source License, FSL-1.1-ALv2 (see LICENSE). It may be used, copied and "
    "modified for any purpose except a Competing Use, as that licence defines "
    "it; each version becomes Apache-2.0 two years after its release."
)

# Priority bands. Spacing is deliberate: fact-derived bumps stay inside a
# band, so no accumulation of small facts promotes a routine completion into
# an interruption. The ladder reads bottom-up as the delivery order promise:
# blocked workers → completions → narration.
NARRATION = 5       # a narrating worker's intent notes; pure gap-filler,
                    # voided outright by a user turn (outbound.user_turn)
ROUTINE = 10        # finished work; waits for a gap, coalesces freely
ATTENTION = 30      # blocked on you; shorter fuse, still gap-respecting
URGENT = 60         # about to be lost; earns interruption rights
GRAVE = 90          # irreversible; never delivered into a mere pause

# How long a worker sits blocked before waiting starts costing more than
# interrupting would.
BLOCKED_URGENT_S = 180.0


def priority(
    *,
    status: str,
    blocked_for: float = 0.0,
    dependents: int = 0,
    irreversible_pending: bool = False,
) -> int:
    """Facts in, one number out. No caller ever passes a priority."""
    if irreversible_pending:
        return GRAVE
    if status == "blocked":
        base = URGENT if blocked_for >= BLOCKED_URGENT_S else ATTENTION
        return min(base + min(dependents, 5), GRAVE - 1)
    if status in ("failed", "orphaned"):
        # A failure is news you act on, not decor — and a worker that died
        # with nobody watching is the same news, arriving later.
        return ATTENTION
    return min(ROUTINE + min(dependents, 5), ATTENTION - 1)


def attention_rank(*, status: str, dirty_files: int = 0,
                    follow_up: str = "", updated_at: float = 0.0
                    ) -> tuple[int, float]:
    """Order for the attention queue, never its admission (docs/
    attention-queue-spec.md §6 — rank, don't filter; every terminal task
    enters, this only decides where it sits). A dead state, a worktree the
    harness couldn't commit, or the worker's own FOLLOW-UP line are all a
    real signal and sort first; a clean finish with nothing flagged sinks
    to the bottom, where clearing it is a one-word close. Ties broken
    oldest-first within a band, so the standing poke (session.py) always
    names the item that has been sitting longest."""
    signal = (status in ("failed", "orphaned", "cancelled")
              or dirty_files > 0 or bool(follow_up))
    return (0 if signal else 1, updated_at)


def attention_priority(*, kind: str, irreversible: bool = False,
                       blocking: int = 0, unmerged_work: bool = False,
                       due_at: float = 0.0, raised_at: float = 0.0,
                       now: float = 0.0) -> tuple:
    """Sort key for an attention ITEM:
    lower sorts first. Facts in, order out; no producer passes a number.

    Bands: 1 irreversible approvals; 2 anything a lane is stopped on
    (approvals, questions; more lanes waiting sorts higher); 3 `do` items due
    today or overdue; 4 decisions and reviews holding unmerged work; 5 other
    reviews and `do` items; 6 acknowledgements. Inside a band: earliest due
    first, then oldest first.

    Not to be confused with `attention_rank`, which orders the disk queue."""
    if kind == "approve" and irreversible:
        band = 1
    elif kind in ("approve", "answer"):
        band = 2
    elif kind == "do" and due_at and due_at < _end_of_day(now):
        band = 3
    elif kind in ("review", "do") and unmerged_work:
        band = 4
    elif kind == "acknowledge":
        band = 6
    else:
        band = 5
    waiting = -blocking if band == 2 else 0
    return (band, waiting, due_at if due_at else float("inf"), raised_at)


def _end_of_day(now: float) -> float:
    import time
    t = time.localtime(now)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday + 1, 0, 0, 0, 0, 0, -1))


@dataclass(frozen=True)
class RoomState:
    """What is true in the room right now — read, never guessed."""
    turn_active: bool
    speaking: bool
    user_mid_utterance: bool       # something of yours is in transit
    quiet_for: float               # seconds since you made a sound
    gap: float                     # the pacing gap currently owed


SPEAK, WAIT = "speak", "wait"


def when_to_speak(item_priority: int, room: RoomState) -> str:
    """One decision, for every producer that wants the floor.

    Kept out of the speaking path so a new producer is a scheduling change,
    not a rewrite — and so this table can be read whole:

      GRAVE    waits for a genuine break: no turn, no speech, long quiet.
               Slower, not louder.
      URGENT   interrupts idleness immediately and speaks after the current
               reply rather than a full pacing gap. The one thing it never
               talks over is YOU mid-utterance.
      else     the classic gap: nothing active, and the pacing satisfied.
    """
    if room.user_mid_utterance:
        return WAIT                 # nothing outranks you mid-sentence
    if item_priority >= GRAVE:
        ready = (not room.turn_active and not room.speaking
                 and room.quiet_for >= max(room.gap, 8.0))
        return SPEAK if ready else WAIT
    if item_priority >= URGENT:
        return WAIT if (room.turn_active or room.speaking) else SPEAK
    ready = (not room.turn_active and not room.speaking
             and room.quiet_for >= room.gap)
    return SPEAK if ready else WAIT
