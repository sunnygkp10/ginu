"""Speaking when nobody asked.

One queue for everything the system wants to say that you did not just ask for.
Two sources feed it and they must not be built separately: banked proactive
lines the model wrote during a normal turn, and reports from work that finished
while you were talking about something else. Two mechanisms would race to talk
over each other, which is worse than either alone.

The queue itself is deliberately dumb — it holds items, expires them, and hands
back one at a time. Everything about *when* to speak lives in the gap detector
in `session.py`, which reads state that already exists rather than listening
again.

Three rules are load-bearing, and each is here because the obvious version is
worse:

**Expiry.** A suggestion that made sense four minutes ago is noise now. An item
that dies unspoken is dropped without comment — it does not become an apology.

**One at a time.** Two queued thoughts spoken back to back is the clearest
possible signal that a machine is emptying a buffer.

**Backing off.** Anything that speaks on a clock becomes annoying quickly, so
the silence needed grows every time a line is spent, and nudges you don't answer
buy silence until you speak again. The failure mode this avoids is not "it said
something unhelpful" — it's "it keeps talking at me".
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field

from . import clock, tasklog
from .config import CFG

# Sources. Kept as constants because the gap detector treats them differently:
# a report is a fact and outranks an idea, a task report additionally coalesces
# with its siblings, and narration is opportunistic gap-filler that a user turn
# voids outright.
BANKED = "banked"
REPORT = "report"
TASK = "task"
NARRATION = "narration"
# The attention-queue poke: a standing
# reminder about N unclosed finishes, re-derived from disk on its own clock.
# It is nothing but one more source on THIS queue — no parallel timer, no
# separate delivery path — so it inherits the gap test, one-line-at-a-time
# release, expiry and the mode/OUTBOUND gating for free.
ATTENTION = "attention"

# Priority is deliberately BELOW REPORT/TASK: a specific worker's own
# "finished" line is the primary notification (session.py's `_on_worker_event`
# — untouched by this spec) and must win a tie against the backstop that
# exists only for when that primary line was missed. It sits ABOVE NARRATION
# and BANKED: unlike a banked idea or a progress note, it is a fact re-read
# from disk, not something the model merely prepared to say — the same
# "facts before ideas" ordering REPORT/TASK already get over BANKED.
_PRIORITY = {BANKED: 0, NARRATION: 5, ATTENTION: 8, REPORT: 10, TASK: 10}

# Refs that are a line for the user rather than a fact the model owes itself, and
# so never qualify as "driving" (`take_driving`) however TASK/REPORT-shaped
# they look. A permission ask is a question into a room with nobody in it;
# a `stream_closed` receipt is the sentence a judgement-based closure was
# allowed on condition of saying. Spending either on a silent turn would
# consume it without anyone hearing it.
# The ref on a block the engine streamed with no turn of ours open.
ENGINE_UNBIDDEN = "engine_unbidden"
NOT_DRIVING_REFS = frozenset({"permission", "stream_closed", "profile_ask"})

#: Tags of lines that are instructions TO THE MODEL (pick up the owned work),
#: not news for the user. The driving door's watcher exclusion does not apply to
#: them, and under a mute they are delivered silently (swapstall F5).
WORK_ORDER_TAGS = ("nightwatch:owned:", "nightwatch:stream:", "swap:owned:")


def is_work_order(item) -> bool:
    return (getattr(item, "ref", "") == "owned_work"
            or str(getattr(item, "tag", "")).startswith(WORK_ORDER_TAGS))


@dataclass(order=False)
class Item:
    text: str
    source: str = BANKED
    priority: int = 0
    queued_at: float = 0.0
    expires_at: float = float("inf")
    # Which task this line is about, so a stale report can be dropped when
    # its task is cancelled, and siblings can coalesce.
    tag: str = ""
    # Which EVENT under that tag, for revalidation: a "blocked" line must die
    # the moment the worker unblocks, while its sibling "finished" line under
    # the same tag stays true. The tag alone cannot tell them apart.
    ref: str = ""
    # Delivered as context to the model (it folds the news into conversation
    # the way a person would) rather than read verbatim by the mouth.
    via_model: bool = False
    # An owed reply: the answer to a request of the user's that the engine took
    # off-thread (a background job). The user is waiting for it, so it is not an
    # unprompted line — it speaks at the first idle moment, passes a
    # stand-down, and never counts as an unanswered nudge.
    owed: bool = False

    def alive(self, now: float) -> bool:
        return now < self.expires_at


@dataclass
class OutboundQueue:
    """Thread-safe, small, and bounded. Nothing here blocks."""

    _items: list[Item] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    # state/9: fired after any mutation, outside the lock, enqueue-only on
    # the far side. The queue knows nothing about state; the session wires
    # its attention sync here.
    on_change = None

    def _changed(self) -> None:
        cb = self.on_change
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def snapshot(self) -> list[Item]:
        with self._lock:
            return [Item(**i.__dict__) for i in self._items]

    def push(
        self,
        text: str,
        source: str = BANKED,
        priority: int | None = None,
        ttl: float | None = None,
        tag: str = "",
        via_model: bool = False,
        ref: str = "",
        owed: bool = False,
    ) -> None:
        text = text.strip()
        if not text:
            return
        now = clock.now()
        if ttl is None:
            ttl = (
                CFG.OUTBOUND_REPORT_TTL_MS if source in {REPORT, TASK}
                else CFG.OUTBOUND_TTL_MS
            ) / 1000
        item = Item(
            text=text,
            source=source,
            priority=_PRIORITY.get(source, 0) if priority is None else priority,
            queued_at=now,
            expires_at=now + ttl if ttl > 0 else float("inf"),
            tag=tag,
            via_model=via_model,
            ref=ref,
            owed=owed,
        )
        with self._lock:
            # Self-wakes answering one request share a tag, and the newest
            # supersedes: a stale "I'm checking now" must not play ahead of
            # the answer that replaced it.
            if ref == ENGINE_UNBIDDEN and tag:
                self._items = [i for i in self._items
                               if not (i.ref == ENGINE_UNBIDDEN and i.tag == tag)]
            # A duplicate line is worse than a missing one: hearing the same
            # thought twice reads as a stuck process, not as emphasis.
            if any(i.text == item.text for i in self._items):
                return
            self._items.append(item)
            # A queue that never empties is a queue that is always interrupting.
            # When items arrive faster than gaps appear, drop the cheap ones
            # rather than lower the bar for what counts as a gap. A
            # non-expiring TASK/REPORT fact delivered to the model is never
            # among the cheap ones — it dies unspoken only by actually being
            # spoken, so it is excluded from eviction entirely, even if that
            # means the queue outgrows OUTBOUND_MAX_ITEMS.
            over = len(self._items) - CFG.OUTBOUND_MAX_ITEMS
            if over > 0:
                protected = {
                    id(i) for i in self._items
                    if (i.via_model and i.source in (TASK, REPORT)
                        and i.expires_at == float("inf"))
                    # A self-wake is news the user has not heard; ttl=0.0 on it
                    # means never dropped, so the cap cannot drop it either.
                    or i.ref == ENGINE_UNBIDDEN
                }
                evictable = [i for i in self._items if id(i) not in protected]
                # Items that will expire on their own are spent first; only
                # once none remain does a non-expiring, unprotected item go.
                evictable.sort(
                    key=lambda i: (i.expires_at == float("inf"), i.priority, i.queued_at)
                )
                doomed = evictable[:over]
                for i in doomed:
                    self._items.remove(i)
                    tasklog.write({
                        "ts": round(clock.wall(), 3), "kind": "outbound_evicted",
                        "source": i.source, "tag": i.tag, "priority": i.priority,
                        "text": i.text,
                    })
        self._changed()

    def peek_owed(self) -> Item | None:
        now = clock.now()
        with self._lock:
            return next((i for i in self._items if i.owed and i.alive(now)),
                        None)

    def take_owed(self) -> Item | None:
        """The oldest waiting owed reply, if any — the one door through which
        an item may leave while the pacing is standing down."""
        now = clock.now()
        try:
            with self._lock:
                self._items = [i for i in self._items if i.alive(now)]
                owed = [i for i in self._items if i.owed]
                if not owed:
                    return None
                best = min(owed, key=lambda i: i.queued_at)
                self._items.remove(best)
                return best
        finally:
            self._changed()

    def take(self) -> Item | None:
        """Highest priority, oldest first. Expired items die here, silently.
        Task reports coalesce on the way out: three finished tickets become
        one announcement, not three.
        Coalescing happens at pickup rather than push, so a report that
        arrives while another is already waiting still merges — the queue is
        where they meet.
        """
        now = clock.now()
        try:
            with self._lock:
                self._items = [i for i in self._items if i.alive(now)]
                if not self._items:
                    return None
                best = max(self._items, key=lambda i: (i.priority, -i.queued_at))
                self._items.remove(best)
                if best.source != TASK:
                    return best
                return self._take_siblings(best)
        finally:
            self._changed()

    def take_driving(self, exclude_prefix: str | tuple[str, ...] = ()
                     ) -> Item | None:
        """Highest priority, oldest first — same rule as `take()` — but
        restricted to what the model owes ITSELF, not what it owes the user.

        Called only while pause or the self-mute freeze would otherwise
        block the whole queue (session.py's `_outbound_loop`): a finished
        task, a report, is a fact that keeps the work moving whether or not
        anyone is listening, so it still goes out. Two exclusions, both for
        the same reason — nobody is in the room:
        - `via_model=False` items never qualify, whatever their source. A
          banked line goes STRAIGHT TO THE MOUTH (`_deliver_outbound`) —
          the wake report and `Session.report`'s direct announcements are
          TASK/REPORT-sourced but never touch the model at all, so "reach
          the model" (the fix this method exists for) does not apply to
          them; they are a line for the user exactly like BANKED/NARRATION.
        - a fresh permission ask (`ref == "permission"`) never qualifies
          even though it is TASK-sourced and via_model — asking a question
          into a room with nobody in it is not "driving", it is waiting
          for an answer that cannot come. `ref == "stream_closed"` is the
          same class for the same reason: it is the receipt for a
          commitment the session closed on its own judgement, and its
          entire purpose is that the user hears it. Spending it on a silent turn
          would close the entry quietly, which is the one thing that
          closure was allowed on condition of not doing.
        `exclude_prefix` is the caller's own third exclusion, by tag. It
        exists for the waved-off case: "muted, not paused" delivers through
        this door NOT silently, i.e. straight into a room where we have
        just been told to leave it. A watcher line there would be the one
        thing a stand-down is for. Excluded, it simply stays on the queue
        (it no longer expires) until the user's next utterance folds it in.
        """
        now = clock.now()
        try:
            with self._lock:
                self._items = [i for i in self._items if i.alive(now)]
                candidates = [i for i in self._items
                              if i.source in (TASK, REPORT) and i.via_model
                              and i.ref not in NOT_DRIVING_REFS
                              and (is_work_order(i)
                                   or not (exclude_prefix
                                           and i.tag.startswith(
                                               exclude_prefix)))]
                if not candidates:
                    return None
                best = max(candidates, key=lambda i: (i.priority, -i.queued_at))
                self._items.remove(best)
                if best.source != TASK:
                    return best
                return self._take_siblings(best)
        finally:
            self._changed()

    def take_folded(self) -> list[Item]:
        """Every via_model TASK/REPORT item, popped as a batch rather than
        one at a time — session-continuity step 11a: a fresh user turn folds
        pending news straight into itself instead of leaving it to wait for
        a conversational gap that a live exchange may never open.

        A permission ask stays behind: it needs `_deliver_outbound`'s own
        arming (`_pending_consent`) to make a later "yes" recognisable as an
        answer, which a passing mention inside someone else's turn can't do.
        """
        now = clock.now()
        with self._lock:
            self._items = [i for i in self._items if i.alive(now)]
            matched, rest = [], []
            for i in self._items:
                if (i.via_model and i.source in (TASK, REPORT)
                        and i.ref != "permission"):
                    matched.append(i)
                else:
                    rest.append(i)
            self._items = rest
        if matched:
            self._changed()
        return matched

    def take_tagged(self, prefix: str | tuple[str, ...]) -> list[Item]:
        """Every item whose tag starts with `prefix`, popped as a batch.

        Exists for one caller and one reason: `_resume_from_pause` begins by
        clearing this queue, because past the report TTL the queue has
        already silently lost whatever aged out and so cannot be the source
        of truth for a resume — the attention queue on disk can, and every
        other kind of item on here is re-derived from disk there.

        A nightwatch line is the exception the clear was never told about.
        It has no disk-backed re-derivation: the watcher is a separate
        process, it said this once, and if the queue drops it nobody will
        ever say it again. So it is rescued rather than re-derived, and
        travels verbatim into the resume message. Order is preserved —
        these are one-liners in the order they were raised.
        """
        with self._lock:
            matched, rest = [], []
            for i in self._items:
                (matched if i.tag.startswith(prefix) else rest).append(i)
            self._items = rest
        if matched:
            self._changed()
        return matched

    def _take_siblings(self, best: Item) -> Item:
        """Caller holds the lock. Same band only: an urgent line carries its
        own news alone — dragging routine completions into it would deliver
        them at urgent timing, which is exactly the promotion the priority
        bands exist to prevent.

        A permission ask never rides along as a sibling, whatever its
        priority: folding it into "Also: ..." text would spend it as
        flavour in someone else's announcement instead of the live question
        it is — the consent-arming in `_deliver_outbound` only ever looks at
        the *lead* item's `ref`, so a swallowed ask would vanish from the
        queue without ever actually being asked.
        """
        siblings = [i for i in self._items
                    if i.source == TASK and i.priority == best.priority
                    and i.ref != "permission"]
        if not siblings:
            return best
        for s in siblings:
            self._items.remove(s)
        joined = " Also: ".join([best.text] + [s.text for s in siblings])
        return Item(
            text=joined, source=TASK, priority=best.priority,
            queued_at=best.queued_at, expires_at=best.expires_at,
            tag=best.tag, via_model=best.via_model, ref=best.ref,
        )

    def drop_tag(self, tag: str, source: str | None = None) -> None:
        """A task was cancelled — or its narration switched off — so its
        unspoken news is void. `source` narrows the drop: cancelling kills
        everything under the tag, while "stop telling me" kills only the
        narration and leaves a genuine completion to be reported."""
        if not tag:
            return
        with self._lock:
            self._items = [i for i in self._items
                           if i.tag != tag
                           or (source is not None and i.source != source)]
        self._changed()

    def drop_ref(self, tag: str, ref: str) -> None:
        """One specific claim under a tag turned out to be over — the classic
        case being a blocked worker that got its answer: the question was an
        open loop with no expiry, so the *event ending it* is the only thing
        that can retire it. Silent on purpose; announcing that something no
        longer needs saying would be saying it."""
        if not tag or not ref:
            return
        with self._lock:
            self._items = [i for i in self._items
                           if not (i.tag == tag and i.ref == ref)]
        self._changed()

    def user_turn(self) -> None:
        """A fresh user utterance. The queue defers to it; it never competes.
        This is the hana fix (diagnosed against
        recordings/session-20260817-105453.md): banked narration about a
        worker outlived the topic and kept getting spent into gaps, so the
        old worker was re-raised turn after turn while a fresh spoken request
        went unserved. Three moves, one rule — a user turn is by definition
        not a gap:

        - BANKED lines die: ideas aimed at the previous topic.
        - NARRATION lines die: gap-filler about work in progress; the work is
          still owned and still reported when it *finishes* — dropping the
          play-by-play abandons nothing.
        - TASK/REPORT facts survive (finished work stays true), but collapse
          to the newest item per tag: three stale states of the same worker
          delivered verbatim is the queue competing with the conversation.
        """
        now = clock.now()
        with self._lock:
            kept: list[Item] = []
            newest_by_tag: dict[str, Item] = {}
            for i in self._items:
                if not i.alive(now) or i.source in {BANKED, NARRATION}:
                    continue
                if i.source in {TASK, REPORT} and i.tag:
                    prev = newest_by_tag.get(i.tag)
                    if prev is None or i.queued_at > prev.queued_at:
                        newest_by_tag[i.tag] = i
                    continue
                kept.append(i)
            self._items = kept + list(newest_by_tag.values())
        self._changed()

    def peek_priority(self) -> int:
        """The strongest waiting claim, for the when-to-speak policy."""
        now = clock.now()
        with self._lock:
            self._items = [i for i in self._items if i.alive(now)]
            return max((i.priority for i in self._items), default=-1)

    def peek_alive(self) -> bool:
        now = clock.now()
        with self._lock:
            self._items = [i for i in self._items if i.alive(now)]
            return bool(self._items)

    def clear(self, source: str | None = None) -> None:
        with self._lock:
            if source is None:
                self._items.clear()
            else:
                self._items = [i for i in self._items if i.source != source]
        self._changed()

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)


class Pacing:
    """How long the room has to stay quiet before a line is worth spending.

    Separate from the queue because it is about you, not about the items: it
    grows when we speak unprompted and resets when you say something. Keeping
    the two apart means a burst of arriving reports cannot reset the patience
    that your silence earned.
    """

    def __init__(self) -> None:
        self._base = CFG.OUTBOUND_GAP_MS / 1000
        self._gap = self._base
        self._nudge_base = CFG.SILENCE_NUDGE_MS / 1000
        self._nudge_gap = self._nudge_base
        self._unanswered = 0
        self._silent_until = 0.0
        # state/9: same contract as the queue's hook.
        self.on_change = None

    def _changed(self) -> None:
        cb = self.on_change
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def describe(self) -> dict:
        """The adaptive values, for the attention slice. silent_until is
        monotonic; the slice translation to wall time happens at the writer."""
        return {"gap_s": round(self._gap, 1),
                "nudge_gap_s": round(self._nudge_gap, 1),
                "unanswered": self._unanswered,
                "muted": self.muted,
                "silent_until": self._silent_until}

    @property
    def gap(self) -> float:
        return self._gap

    @property
    def nudge_gap(self) -> float:
        """Shorter base, same backoff, same mute.

        A live question earns a shorter fuse than a banked leftover, but it must
        not be a metronome: unanswered, it doubles out and then stops. Asking on
        a fixed timer is the thing that makes someone close the window.
        """
        return self._nudge_gap

    @property
    def muted(self) -> bool:
        """Two nudges you didn't answer means stop until you speak."""
        if clock.now() < self._silent_until:
            return True
        return self._unanswered >= CFG.OUTBOUND_IGNORED_LIMIT

    @property
    def ignored(self) -> bool:
        """We spoke unprompted and nothing came back, OUTBOUND_IGNORED_LIMIT
        times. The half of `muted` that is about the user; the other half,
        `stand_down`'s cooldown, is us being told to leave it, which says
        nothing about whether the user is still there."""
        return self._unanswered >= CFG.OUTBOUND_IGNORED_LIMIT

    def stand_down(self) -> None:
        """You told us to leave it. Stop offering, and don't let a reply undo it.

        Deliberately outside the `_unanswered` count that `user_spoke` resets:
        answering "no, leave me alone" is still answering, so the ordinary reset
        would read a brush-off as engagement and ask again seconds later. A
        cooldown rather than a kill — "don't ask again" means for a good while,
        and a mute with no way back is its own kind of broken.
        """
        self._silent_until = clock.now() + CFG.SILENCE_NUDGE_MUTE_MS / 1000
        self._changed()

    def end_stand_down(self) -> None:
        """A fresh request of the user's ends a stand-down: `<quiet>` means stop
        nudging me, not stop answering what I ask next."""
        if self._silent_until:
            self._silent_until = 0.0
            self._changed()

    def spent(self) -> None:
        """We just spoke unprompted. Ask for more silence before the next one."""
        self._unanswered += 1
        cap = CFG.OUTBOUND_MAX_GAP_MS / 1000
        self._gap = min(self._gap * CFG.OUTBOUND_GAP_GROWTH, cap)
        self._nudge_gap = min(self._nudge_gap * CFG.OUTBOUND_GAP_GROWTH, cap)
        self._changed()

    def user_spoke(self) -> None:
        """You said something. Whatever we banked is welcome again."""
        self._unanswered = 0
        self._gap = self._base
        self._nudge_gap = self._nudge_base
        self._changed()
