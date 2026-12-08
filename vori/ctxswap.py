"""The conversation is rebuilt, not carried.

Decision 0022. The model process is a child on a pipe; vori is the parent and
owns the microphone, the voice, the screen and the workers. Vori talks to that
child through exactly one object, `session.bridge`, so replacing the whole
conversation is a pointer assignment — and everything hard about it is
scheduling, not plumbing.

The shape, in order:
1. **The cut.** A turn index `x`, taken in the instant between two turns —
   the turn lock is tried, never waited on, and held for a file size and a
   list copy. Everything up to `x` is in the transcript on disk; everything
   after it is journalled here, whole, as it happens.
2. **The note** is written by a SEPARATE, cheaper process — the engine's
   summary model, one turn, no tools — reading the transcript up to `x`.
   No lock is held and the live conversation is never asked for anything, so
   nothing the user does can abandon it. Previously the outgoing process wrote
   it on a silent turn under the turn lock and gave up the moment the user spoke:
   most starts never finished.
3. **The replacement is built entirely in the background** — spawned, seeded
   with the note, the last exchanges before `x` verbatim and every exchange
   since `x` so far, and made to answer that one turn so it pays its own cold
   start where the user cannot hear it. While it waits for a gap, anything
   said meanwhile is folded into it the same way, still off the lock.
4. **The pointer moves at a real gap**, under the session's turn lock: replay
   the few turns not yet folded, move the pointer, let go; the old process is
   killed afterwards. There is no deadline. If there is no gap, it waits.

Three properties this file is responsible for, all of them named as open risks
in 0022 and none of them optional:
**It must never be able to make the user wait.** The only lock holds are the cut
(microseconds, try-only) and the final catch-up (the turns since the last
fold, usually none). Everything else runs off the turn path entirely.

**Nothing said after the cut is lost, and nothing is said twice.** Every turn
after `x` lands in the journal; the seed, each fold and the final catch-up
each drain it atomically, so every turn reaches the replacement exactly once.
The in-flight case needs nothing extra and is worth stating because it is easy
to get wrong: an outbound item is taken from the queue *outside* the lock and
delivered *inside* it, so if the swap wins that race the item is simply
delivered to the new bridge. The queue itself is session state and survives
the swap untouched.

**A parked approval survives.** An armed consent token — a question asked and a
spoken yes expected — blocks the swap outright, and so does a tool call paused
inside the old process on its own permission ask. Killing the process holding
a paused `can_use_tool` would kill the tool call the answer is about, and
0021 makes both the endpoint gate and the barge-in classifier depend on
knowing an answer is expected. Waiting is free; getting this wrong starts
eating spoken approvals again.

The session side of the contract is four methods, so this file can be driven
by a fake in a test with no audio, no CLI and no session at all:
`swap_gap()`, `swap_build_summariser()`, `swap_build_bridge()`,
`swap_install()`. (`swap_yield()` was the fifth; nothing here asks it any
more, because nothing here can be abandoned. `compaction.py` still does.)
"""
from __future__ import annotations

import collections
import os
import threading
import time
from dataclasses import dataclass, field

from . import bootbrief, clock, handover_window as hw, prompts, ui
from .config import CFG

IDLE = "idle"
SUMMARISING = "summarising"  # a separate process is writing the note
BUILDING = "building"        # replacement spawned, swallowing the seed
READY = "ready"              # replacement warm, waiting for a gap
DONE = "done"                # controller stopped


# One exchange side, bounded. Was 600 characters, which cut a long dictation
# off a third of the way in — and the catch-up exists precisely because what
# the user said most recently matters most. 8,000 characters is ~9 minutes of
# continuous speech at 150 words a minute, longer than any one utterance the
# capture path produces, so real speech arrives whole. The bound is only for
# the pathological entry — a pasted log, a worker report carrying a file —
# and even a catch-up of several at the bound is a few thousand tokens of
# prefill on a cached prefix: well under a second of turn lock. Same figure as
# the handover's own cap in `storage/sessions.py`. Past it, the head and the
# tail both survive (the ask is usually at the end) and the cut is marked.
_ENTRY_CHARS = 8_000
_ENTRY_TAIL = 2_000

# How much record the summariser reads. ~75k tokens: inside the summary model's
# window on every engine with room for the request and the note, and more than
# a context that tripped the 160k-token threshold usually SPOKE — most of that
# was tool output, which never reaches the transcript. Longer, the oldest part
# is cut, and the request says so.
_HISTORY_CHARS = 300_000


def _clip(text: str) -> str:
    text = (text or "").strip()
    if len(text) <= _ENTRY_CHARS:
        return text
    head = _ENTRY_CHARS - _ENTRY_TAIL
    cut = len(text) - _ENTRY_CHARS
    return (f"{text[:head].rstrip()} […{cut} characters cut for length…] "
            f"{text[-_ENTRY_TAIL:].lstrip()}")


def _age(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 2:
        return "a few minutes"
    if minutes < 90:
        return f"about {minutes} minutes"
    hours = seconds / 3600
    return f"about {hours:.0f} hours"


@dataclass
class _Cut:
    """Point `x`: what the note covers, fixed in one instant between turns."""

    turn: int                         # turns noted before the cut
    transcript: str                   # this session's transcript file
    offset: int                       # its size at the cut, in bytes
    recent: list[tuple[str, str]] = field(default_factory=list)
    record: list[tuple[str, str]] = field(default_factory=list)


class SwapController:
    """Decides nothing about *what* is kept; decides everything about *when*.

    One thread, one state machine, and no path through it that can block a
    turn for longer than a short catch-up takes to land.
    """

    def __init__(self, session) -> None:
        self.s = session
        self.state = IDLE
        self._thread: threading.Thread | None = None
        self._journal: list[tuple[str, str]] = []
        self._lock = threading.Lock()
        self._forced = ""            # a reason, set by /swap
        # The engine a Settings change asked the conversation to move to
        # (engine switching). Sticky, unlike `_forced`: an
        # attempt discarded for any reason — no gap in half an hour, a
        # fingerprint that moved, a failed build — leaves it set, and the
        # next idle tick begins again. Cleared only when a replacement on
        # this platform is installed, when the person picks the platform
        # the conversation is already on, or when the switch gives up
        # (`_failed`), which says so.
        self._target = ""
        self._replacement = None
        self._built_for: tuple | None = None
        self._ready_at = 0.0
        self._attempts = 0
        self._failures = 0
        self._cooldown_until = 0.0
        # Every turn this process has seen, whole. `_recent` is the verbatim
        # tail that crosses into the seed. `_record` is the fallback the
        # summariser reads when there is no transcript on disk to read —
        # incognito writes none — bounded by the same budget the transcript
        # read is.
        self._turns = 0
        self._recent: collections.deque[tuple[str, str]] = collections.deque(
            maxlen=max(1, CFG.CTXSWAP_VERBATIM_TURNS))
        self._record: collections.deque[tuple[str, str]] = collections.deque()
        self._record_chars = 0
        self._cut_at: _Cut | None = None
        # Which attempt is current. `_discard` can be called from another
        # thread — `stop()` on the way down — while this one is still inside
        # `_summarise` or `_build`, and without a generation the build would
        # finish and install a replacement for an attempt that had already
        # been thrown away. Every install checks that its generation is still
        # the live one.
        self._gen = 0
        # The sliding window across swaps. `_prev_note` is the last handover
        # that actually took effect (the model's note, after the window was
        # enforced, without the board); `_mark` is (transcript, line) where
        # that swap cut. Both are staged by `_summarise` and committed only
        # when a replacement is installed — a swap that never happened must
        # not demote topics the live process still holds in full.
        self._prev_note = ""
        self._mark: tuple[str, int] | None = None
        self._staged: tuple[str, tuple[str, int]] | None = None

    # -- lifecycle ------------------------------------------------------------

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="ctxswap")
        self._thread.start()

    def stop(self) -> None:
        self.state = DONE
        self._discard("session shutting down")

    def request(self, why: str = "asked for by hand",
                target: str | None = None) -> str:
        """`/swap`. Arms one swap regardless of the threshold.

        Deliberately not "swap now": the gap rules are the same ones, so this
        forces the *decision*, never the moment. It is how the mechanism gets
        exercised in a real session before it is trusted to fire on its own.

        `target` is an engine switch: the replacement is built on that
        platform, with its model and its prompt, and installed at the next
        real gap like any other swap. A person asked for it, so it clears
        the failure cooldown, and an attempt already in flight for any
        other platform is thrown away rather than left to land first —
        a same-engine rebuild a second before the switch is a cold start
        paid twice.
        """
        if not target:
            with self._lock:
                if self.state != IDLE:
                    return f"already {self.state}"
                self._forced = why
            return "armed — the next real gap"
        with self._lock:
            in_flight = self.state in (SUMMARISING, BUILDING, READY)
            built_for = self._built_for[0] if self._built_for else None
            same = in_flight and self._target == target and (
                self.state != READY or built_for == target)
        if same:
            return f"already moving to {target} — {self.state}"
        if in_flight:
            self._discard(f"engine switch to {target}")
        with self._lock:
            self._target = target
            self._forced = why
            self._failures = 0
        self._cooldown_until = 0.0
        return f"moving to {target} at the next real gap"

    def cancel_target(self) -> None:
        """The person picked the platform the conversation is already on:
        no switch is owed, and an attempt built for the old target is
        thrown away."""
        with self._lock:
            had, self._target = self._target, ""
            if had:
                self._forced = ""        # armed by the switch; owed nothing now
            building = self.state in (SUMMARISING, BUILDING, READY)
        if had and building:
            self._discard(f"engine switch to {had} withdrawn")

    @property
    def target(self) -> str:
        """The platform a pending engine switch is moving to, or ""."""
        return self._target

    # -- the journal ----------------------------------------------------------

    def note_turn(self, said: str, replied: str) -> None:
        """A finished turn on the live process. Called for every one.
        From the session's turn path, on the turn thread, under the turn lock,
        after the turn is in the transcript — the user's, a silence nudge, a
        background task update, a permission ask. Always remembered; also
        journalled when a cut has been taken, because then it is past `x` and
        in nothing the replacement has been given yet.

        No cap that restarts the attempt. There was one (twice the verbatim
        depth, so 20 turns) from when the note was written by the live process
        and a long window meant the note was stale. Now a READY replacement
        has each turn folded into it off the lock as it happens (`_fold`), so
        the journal only ever holds what arrived since the last tick, and a
        long window costs nothing but the replacement's own context.
        """
        entry = (_clip(said), _clip(replied))
        with self._lock:
            self._turns += 1
            self._recent.append(entry)
            self._record.append(entry)
            self._record_chars += len(entry[0]) + len(entry[1])
            while self._record_chars > _HISTORY_CHARS and len(self._record) > 1:
                gone = self._record.popleft()
                self._record_chars -= len(gone[0]) + len(gone[1])
            if self.state in (SUMMARISING, BUILDING, READY):
                self._journal.append(entry)

    def _drain_journal(self) -> list[tuple[str, str]]:
        with self._lock:
            entries, self._journal = self._journal, []
        return entries

    # -- the loop -------------------------------------------------------------

    def _loop(self) -> None:
        while self.state != DONE and not self.s._shutdown.is_set():
            time.sleep(1.0)
            try:
                self._tick()
            except Exception as e:
                # A swap that fails must cost nothing but the attempt. The old
                # process is still there and still serving; that is the whole
                # safety argument, and it holds for our own bugs too.
                self._discard(f"failed: {e}")
                ui.event("error", f"[ctxswap] {e}", ui.DEBUG)

    def _tick(self) -> None:
        if self.state == IDLE:
            if clock.now() < self._cooldown_until:
                return
            why = self._forced or self._switch_due() or self._due()
            if not why:
                return
            # No gap needed to start: nothing below touches the live process
            # until the pointer moves, and that step keeps every gap rule.
            self._begin(why)
            return
        if self.state == READY:
            if clock.now() - self._ready_at > CFG.CTXSWAP_GAP_WAIT:
                # No deadline on the swap, but a fully-built replacement held
                # open all night is a second process and a second cache paid
                # for nothing. It rebuilds next time the threshold says so.
                self._discard("no gap in "
                              f"{CFG.CTXSWAP_GAP_WAIT / 60:.0f} minutes")
                return
            if not self._try_swap():
                self._fold()

    def _due(self) -> str:
        due, why = self.s.meter.should_swap()
        return why if due else ""

    def _live_platform(self) -> str | None:
        return getattr(self.s.bridge, "platform", None) or None

    def _switch_due(self) -> str:
        """A pending engine switch, re-armed after an attempt was discarded.
        Already there (the live bridge is on it) settles it instead."""
        target = self._target
        if not target:
            return ""
        if target == self._live_platform():
            # Got there another way (the brain was rebuilt on the new
            # setting): nothing left to move.
            with self._lock:
                if self._target == target:
                    self._target = ""
            settled = getattr(self.s, "swap_switch_settled", None)
            if settled is not None:
                try:
                    settled()
                except Exception:      # noqa: BLE001
                    pass
            return ""
        return f"engine switch to {target}"

    def _fingerprint(self, target: str | None) -> tuple:
        """What a replacement is built for, compared again at the pointer
        move: the platform, its model, the permission mode. Each is read
        once, at spawn, so a change to any of them while building makes
        the replacement the wrong process. With no switch pending this is
        the live bridge's platform and exactly the model the old
        two-value fingerprint read."""
        from . import models
        platform = target or self._live_platform()
        if target:
            model = models.switch_model(models.MAIN, platform=target)[0]
        else:
            model = models.resolve(models.MAIN, platform=platform)
        return (platform, model, CFG.PERMISSION_MODE)

    def _begin(self, why: str) -> None:
        cut = self._cut()
        if cut is None:
            return                           # a turn is running; next tick
        with self._lock:
            gen = self._gen
            target = self._target if self._target != self._live_platform() else ""
        self._attempts += 1
        self.s.meter.event("swap_start", why=why, attempt=self._attempts,
                           cut=cut.turn, **self.s.meter.swap_facts())
        ui.event(ui.KIND_NOTICE,
                 f"[ctxswap] {why} — summarising up to turn {cut.turn}",
                 ui.DEBUG)
        seed = self._summarise(cut, target)
        with self._lock:
            if self._gen != gen:
                return                       # discarded under us; leave it
        if not seed:
            with self._lock:
                self.state = IDLE
                self._journal = []
                self._cut_at = None
            self._failed("the handover did not come back usable")
            return
        # Session history (memory page): this is the one durable copy of
        # the note — the replacement only ever sees it wrapped in the seed
        # message, and that message's own record lives in the CLI's own
        # transcript, keyed by a CLI session id nothing here tracks.
        # Same incognito gate as every other write in this session (R8).
        if not CFG.INCOGNITO:
            from .storage import sessions as session_log
            session_log.record_handover(self.s._session_id, seed)
        with self._lock:
            if self._gen != gen:
                return
            self.state = BUILDING
        self._announce()
        replacement = self._build(seed, cut, target)
        if replacement is None:
            with self._lock:
                stale = self._gen != gen
            if not stale:
                self._discard("replacement would not come up")
                self._failed("replacement would not come up")
            return
        with self._lock:
            if self._gen != gen:
                # Discarded while we were building — the session is going
                # down, or something else ended the attempt. This replacement
                # belongs to an attempt that no longer exists.
                stale, self._replacement = replacement, None
                threading.Thread(target=_kill, args=(stale,), daemon=True,
                                 name="ctxswap-reap").start()
                return
            self._replacement = replacement
            self.state = READY
            self._ready_at = clock.now()
            self._failures = 0
        self._announce()
        self.s.meter.event("swap_ready", seed_chars=len(seed))
        ui.event(ui.KIND_NOTICE, "[ctxswap] replacement warm — waiting for a gap",
                 ui.DEBUG)

    def _failed(self, reason: str) -> None:
        """Three failures in a row, and it stops trying for a while.

        Each attempt costs a summariser call and possibly a process, so a
        mechanism that is simply broken — no credential for the summary
        model, a CLI that will not start — must not spend one every second
        forever. The cooldown is not a retreat: the trigger is still
        measuring, and ten minutes later it asks again.
        """
        self._failures += 1
        if self._failures < 3:
            return
        with self._lock:
            self._forced = ""
            self._failures = 0
            gave_up, self._target = self._target, ""
        self._cooldown_until = clock.now() + 600
        if gave_up:
            # Three attempts at a switch the user asked for: stop, and say so,
            # rather than retry every ten minutes behind the user's back. The old
            # engine is still serving; nothing was lost but the attempt.
            told = getattr(self.s, "swap_switch_failed", None)
            if told is not None:
                try:
                    told(gave_up, reason)
                except Exception as e:      # noqa: BLE001
                    ui.event(ui.KIND_NOTICE,
                             f"[ctxswap] switch-failed notice: {e}", ui.DEBUG)
        self.s.meter.event("swap_cooldown", reason=reason, minutes=10)
        ui.event(ui.KIND_NOTICE, f"[ctxswap] standing down for 10 minutes — {reason}",
                 ui.DEBUG)

    # -- step one: the cut ----------------------------------------------------

    def _cut(self) -> _Cut | None:
        """Fix `x`, in an instant when no turn is running.
        The turn lock is TRIED, never waited on, and held for a stat and a
        list copy. That is what makes the boundary exact: `_send_turn` writes
        a turn to the transcript and calls `note_turn` inside the same lock,
        so with the lock in hand every turn so far is both on disk and
        counted, and every turn after this is journalled. If a turn is
        running the cut is simply retried next tick — between the user's turns the
        lock is free, however much the user talks.
        """
        session = self.s
        bridge = session.bridge
        if bridge is None or not bridge.alive or session._shutdown.is_set():
            return None
        if not session._busy.acquire(blocking=False):
            return None
        try:
            path = session._transcript_path
            try:
                offset = os.path.getsize(path)
            except OSError:
                offset = 0
            with self._lock:
                cut = _Cut(turn=self._turns, transcript=path, offset=offset,
                           recent=list(self._recent),
                           record=list(self._record))
                self.state = SUMMARISING
                self._journal = []           # the journal opens HERE
                self._cut_at = cut
            self._announce()
            return cut
        finally:
            session._busy.release()

    # -- step two: the note, by somebody else ---------------------------------

    def _history(self, cut: _Cut) -> tuple[str, bool]:
        """The record up to `x`: this conversation's transcripts, oldest
        first, the current one read only to the cut. The turns this process
        noted, when there is nothing on disk. `(text, elided)`.

        Every file is headed by its name and every line carries its real
        line number, so the summariser's pointers are seeks, not searches
        (handover_window). The last swap's cut is marked in the current
        file: what is below it is the recent tier.
        """
        parts: list[str] = []
        for path in self._earlier_transcripts(cut.transcript):
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    body, _ = hw.number_lines(f.read())
                parts.append(f"── {os.path.basename(path)} ──\n{body}")
            except OSError:
                pass
        if cut.offset:
            try:
                with open(cut.transcript, "rb") as f:
                    raw = f.read(cut.offset).decode("utf-8", "replace")
                mark = self._mark if self._mark and self._mark[0] == cut.transcript else None
                body, _ = hw.number_lines(raw, mark[1] if mark else None)
                parts.append(f"── {os.path.basename(cut.transcript)} ──\n{body}")
            except OSError:
                pass
        text = "\n\n".join(p.strip() for p in parts if p.strip())
        if not text:
            text = prompts._exchanges(cut.record)
        if len(text) > _HISTORY_CHARS:
            return text[-_HISTORY_CHARS:], True
        return text, False

    def _earlier_transcripts(self, current: str) -> list[str]:
        """Transcript files of earlier vori sessions in the SAME conversation.

        A conversation resumed across a restart carries the earlier
        sessions' history in the CLI's context, but this session's
        transcript starts at the restart. Without these the note would
        silently cover only the part since then. Best-effort: anything that
        fails here leaves the current transcript, which is still right.
        """
        try:
            decision = getattr(self.s, "_continuity_decision", None)
            conv = getattr(decision, "conversation_id", "") or ""
            if not conv:
                return []
            from .storage import sessions as session_log
            seen: list[str] = []
            for row in session_log.conversation_rows(conv, days=7):
                sid = str(row.get("session") or "")
                if sid and sid not in seen:
                    seen.append(sid)
            folder = os.path.dirname(current)
            paths = [os.path.join(folder, f"session-{sid}.md") for sid in seen]
            return [p for p in paths
                    if os.path.abspath(p) != os.path.abspath(current)
                    and os.path.exists(p)]
        except Exception:
            return []

    def _summarise(self, cut: _Cut, target: str = "") -> str | None:
        """One turn on a separate summary-model process. No lock, no yield.
        The live conversation is never asked for anything and the user's talking
        reaches none of this, which is the whole change: the note no longer
        depends on the user being quiet. The process is the engine's own — built by
        the same `bridge_for` seam as the replacement, so it runs wherever the
        conversation does — on the engine's summary model, with no tools.

        On an engine switch the source engine writes it first: its
        credentials are the ones known to work, and the transcript is its
        own. If that comes back with nothing usable — signed out, rate
        limited, down, the likeliest reasons to switch at all — the
        target's summary model is asked instead, once.
        """
        session = self.s
        history, elided = self._history(cut)
        if not history.strip():
            return None
        seed = self._ask_summariser(session.swap_build_summariser(),
                                    history, elided)
        if seed is None and target:
            ui.event(ui.KIND_NOTICE,
                     f"[ctxswap] source summariser gave nothing — asking "
                     f"{target}'s", ui.DEBUG)
            seed = self._ask_summariser(
                session.swap_build_summariser(platform=target),
                history, elided)
        if seed is None:
            return None
        board = self._task_board()
        # The sliding window: pointers checked against disk, the cap met by
        # collapsing the oldest one-liners. The recent tier is not touched.
        directory = os.path.dirname(cut.transcript)
        kept = hw.enforce(seed, directory, CFG.CTXSWAP_NOTE_CAP,
                          reserved=len(board) + 2 if board else 0)
        seed = kept.note
        session.meter.event("swap_window", older=kept.kept,
                            dropped=kept.dropped, collapsed=kept.collapsed,
                            over_cap=kept.over_cap, chars=len(seed))
        if len(seed) < 200:
            return None
        self._staged = (seed, (cut.transcript,
                               hw.count_lines(cut.transcript, cut.offset)))
        if board:
            seed = f"{seed}\n\n{board}"
        session._log(f"*context swap: handover written, {len(seed)} chars*")
        return seed

    def _ask_summariser(self, summariser, history: str,
                        elided: bool) -> str | None:
        """One summariser, one turn, then killed. The note, or None."""
        if summariser is None:
            return None
        session = self.s
        started = clock.now()
        turn = None
        try:
            summariser.start()
            handle = summariser.send(prompts.summary_message(
                history, CFG.CTXSWAP_VERBATIM_TURNS, elided=elided,
                previous=self._prev_note))
            turn = summariser.wait_for_turn(
                timeout=CFG.CTXSWAP_SEED_TIMEOUT, turn=handle)
        except Exception as e:
            ui.event("error", f"[ctxswap] summariser failed: {e}", ui.DEBUG)
            turn = None
        finally:
            _kill(summariser)
        if turn is None or turn.is_error:
            return None
        if getattr(turn, "superseded", False) or turn.was_interrupted:
            return None
        seed = turn.full_text.strip()
        session.meter.event("swap_seed", chars=len(seed),
                            took=clock.now() - started, read=len(history),
                            elided=elided)
        if len(seed) < 200:
            # A handover that short is not a handover. Better to carry the
            # history another window than to rebuild from nothing.
            ui.event(ui.KIND_NOTICE,
                     f"[ctxswap] seed was {len(seed)} chars — not using it",
                     ui.DEBUG)
            return None
        return seed

    def _task_board(self) -> str:
        """The board, appended by the program. Best-effort: a board that
        cannot be read leaves the note as the model wrote it."""
        try:
            return prompts.task_board_section(self._task_records(),
                                              clock.wall())
        except Exception:
            return ""

    def _task_records(self) -> list:
        """The same records `taskctl list` reports — the pool's own store,
        read without reconciling. (`tasks.store` was never a module-level
        name; `_build` read it inside a bare except for as long as it has
        existed, so the fresh boot brief never composed.)"""
        from . import tasks
        pool = getattr(self.s, "_pool", None)
        store = getattr(pool, "store", None) or tasks.TaskStore()
        return store.all()

    # -- step two: the replacement, entirely in the background ----------------

    def _build(self, seed: str, cut: _Cut, target: str = ""):
        """Spawn, seed, and make it answer once so it pays its own cold start.

        The seed is the note, the verbatim exchanges up to the cut, and every
        exchange since the cut so far — drained from the journal here, so
        each of them is in this message and nowhere else.
        Nothing here touches the turn lock or the live bridge. The old process
        is answering the user normally throughout, which is the point: the ~2.3–4.4 s
        a fresh process costs on its first turn is spent where it cannot be
        heard.
        """
        from . import models, streams, state, tasks

        session = self.s
        started = clock.now()
        # The fingerprint is read BEFORE the build so a change that lands
        # while the process spawns is caught at the pointer move, not
        # baked into both sides of the comparison.
        self._built_for = self._fingerprint(target or None)
        replacement = (session.swap_build_bridge(platform=target) if target
                       else session.swap_build_bridge())
        if replacement is None:
            return None
        try:
            replacement.start()
            # Compose a fresh brief reflecting current state, not boot state.
            fresh_brief = None
            try:
                all_streams = streams.all()
                view = session._work.view() if session._work else {"streams": []}
                all_tasks = self._task_records()
                boundary = state.boundary.boundary()
                fresh_brief = bootbrief.compose_boot_brief(
                    streams=all_streams,
                    view=view,
                    tasks=all_tasks,
                    boundary=boundary,
                )
            except Exception:
                pass  # If brief composition fails, proceed without it
            since = self._drain_journal()
            handle = replacement.send(prompts.seed_message(
                seed,
                transcript=session._transcript_path,
                transcript_dir=CFG.TRANSCRIPT_DIR,
                age=_age(clock.wall() - session._session_started_at),
                brief=fresh_brief,
                recent=cut.recent,
                since=since,
            ))
            turn = replacement.wait_for_turn(
                timeout=CFG.CTXSWAP_BUILD_TIMEOUT, turn=handle)
        except Exception as e:
            ui.event("error", f"[ctxswap] build failed: {e}", ui.DEBUG)
            _kill(replacement)
            return None
        if turn is None or turn.is_error:
            _kill(replacement)
            return None
        session.meter.event("swap_built", took=clock.now() - started,
                            ctx=turn.context_tokens, since=len(since))
        return replacement

    # -- step three: the pointer moves ----------------------------------------

    def _try_swap(self) -> bool:
        from . import models

        session = self.s
        replacement = self._replacement
        if replacement is None or not replacement.alive:
            self._discard("replacement died before it was used")
            return False
        ok, why = session.swap_gap()
        if not ok:
            return False
        if not session._busy.acquire(blocking=False):
            return False
        lock_held_at = clock.now()
        try:
            # Re-read under the lock. Everything the gap check looks at is set
            # by other threads, and the interesting failures all live in the
            # microsecond between deciding and acting.
            ok, why = session.swap_gap()
            if not ok:
                return False
            with self._lock:
                if self._replacement is not replacement:
                    return False     # discarded between deciding and acting
            if self._built_for != self._fingerprint(
                    self._target if self._target != self._live_platform()
                    else None):
                # /model, /permission or the engine changed under us. All
                # are read once, at spawn, so the replacement is the wrong
                # process now. A pending switch survives the discard and
                # is rebuilt on the next idle tick (`_switch_due`).
                self._discard("model, permission mode or engine changed "
                              "while building")
                return False
            if not self._catch_up(replacement):
                # Conversation that happened during the window could not be
                # handed over. Losing a built replacement costs one cache
                # write; losing what the user said costs the thing this is for.
                self._discard("catch-up would not land")
                return False
            old = session.bridge
            session.swap_install(replacement)
            session.bridge = replacement
            switched = (getattr(replacement, "platform", None)
                        != getattr(old, "platform", None))
            with self._lock:
                if self._target and self._target == getattr(
                        replacement, "platform", None):
                    self._target = ""
                self._replacement = None
                self.state = IDLE
                self._forced = ""
                self._failures = 0
                self._cut_at = None
                self._gen += 1       # this attempt is over; it succeeded
                if self._staged:
                    self._prev_note, self._mark = self._staged
                    self._staged = None
        finally:
            lock_hold_ms = (clock.now() - lock_held_at) * 1000
            session._busy.release()
        # Outside the lock: `stop()` waits up to five seconds on a process
        # that is no longer anybody's conversation, and holding the turn lock
        # for that would put the wait back into exactly the place all of this
        # exists to take it out of.
        threading.Thread(target=_kill, args=(old,), daemon=True,
                         name="ctxswap-reap").start()
        note = session.meter.note_swap()
        session.meter.event("swap_done", waited=clock.now() - self._ready_at,
                            lock_hold_ms=lock_hold_ms, calibrate=note or "")
        session._log("*context swap: conversation rebuilt from the handover*"
                     if not switched else
                     f"*engine switch: conversation moved to "
                     f"{replacement.platform} from the handover*")
        # The replacement was told to say `ok` and wait. Anything that was
        # mid-flight in the old process died with it, and nothing else will
        # tell the new one to carry on (swapstall).
        resume = getattr(session, "swap_resume", None)
        if resume is not None:
            try:
                resume()
            except Exception as e:      # noqa: BLE001 — never undo a landed swap
                ui.event(ui.KIND_NOTICE, f"[ctxswap] resume nudge failed: {e}",
                         ui.DEBUG)
        ui.event(ui.KIND_NOTICE, "[ctxswap] swapped" + (f" · {note}" if note else ""),
                 ui.DEBUG)
        return True

    def _catch_up(self, replacement, event: str = "swap_catchup") -> bool:
        """Replay the journal into the replacement, oldest first.

        Under the turn lock from `_try_swap`, where it is usually empty —
        `_fold` has already handed over everything up to the last tick. Off
        the lock from `_fold`. When it is not empty, it is the most recent
        thing that has been said and therefore matters more than the seed.
        Drained before sending: if the send fails the attempt is discarded,
        and the old process, which heard all of it, carries on.
        """
        entries = self._drain_journal()
        if not entries:
            return True
        try:
            handle = replacement.send(prompts.catchup_message(entries))
            turn = replacement.wait_for_turn(timeout=60.0, turn=handle)
        except Exception:
            return False
        self.s.meter.event(event, entries=len(entries),
                           chars=sum(len(a) + len(b) for a, b in entries))
        return turn is not None and not turn.is_error

    def _fold(self) -> None:
        """READY and no gap: hand the replacement what has been said, now.

        The replacement is nobody's conversation yet, so talking to it needs
        no lock — only the final step does. Folding as it happens keeps the
        catch-up under the lock down to the turns of the last second, however
        long the wait for a gap turns out to be, and is why a long window no
        longer restarts the attempt.
        """
        with self._lock:
            replacement = self._replacement
            if replacement is None or not self._journal:
                return
            gen = self._gen
        if self._catch_up(replacement, event="swap_fold"):
            return
        with self._lock:
            if self._gen != gen:
                return                       # already ended elsewhere
        self._discard("could not fold the window into the replacement")

    # -- giving up ------------------------------------------------------------

    def _discard(self, reason: str) -> None:
        with self._lock:
            replacement, self._replacement = self._replacement, None
            self._journal = []
            self._forced = ""
            self._cut_at = None
            # Anything currently mid-build belongs to the attempt this ends.
            self._gen += 1
            if self.state != DONE:
                self.state = IDLE
        self._announce()
        if replacement is not None:
            threading.Thread(target=_kill, args=(replacement,), daemon=True,
                             name="ctxswap-reap").start()
        if reason:
            self.s.meter.event("swap_discarded", reason=reason)
            ui.event(ui.KIND_NOTICE, f"[ctxswap] discarded — {reason}", ui.DEBUG)

    # -- for the status surfaces ---------------------------------------------

    def _announce(self) -> None:
        """Tell the Settings page which stage a pending engine switch is in.
        Best-effort: a banner never gets to break a swap."""
        if not self._target:
            return
        stage = {SUMMARISING: "handover", BUILDING: "starting",
                 READY: "waiting"}.get(self.state, "preparing")
        try:
            from . import models
            models.note_engine_switch_stage(stage)
        except Exception:      # noqa: BLE001
            pass

    def describe(self) -> str:
        parts = [self.state]
        if self._target:
            parts.append(f"switching to {self._target}")
        if self._forced:
            parts.append("forced")
        if self._cut_at is not None:
            parts.append(f"cut at turn {self._cut_at.turn}")
        if self._journal:
            parts.append(f"{len(self._journal)} turns to replay")
        return " · ".join(parts)


def _kill(bridge) -> None:
    """Silence it first, then end it.

    Its read thread is still live and still holding whatever callbacks it was
    built with. A stray delta arriving from a process nobody is talking to any
    more must not reach the mouth, the transcript or the stripper — so the
    callbacks are cut before the process is, and the ordering is the whole
    point of this function existing.
    """
    if bridge is None:
        return
    try:
        bridge.on_text = lambda text: None
        bridge.on_block_end = lambda: None
        bridge.on_tool_use = lambda name, inp: None
        bridge.on_tool_result = lambda result: None
        bridge.on_user_echo = lambda text: None
        bridge.on_permission = lambda rid, name, inp: None
    except Exception:
        pass
    try:
        bridge.stop()
    except Exception:
        pass
