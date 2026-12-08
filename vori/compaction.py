"""The conversation is kept, not rebuilt.

Decision 0022 built `ctxswap.py`: when the history got heavy, ask the live
process to write a prose handover, spawn a replacement, feed it the handover,
move the pointer, kill the original. It is careful, well-scheduled code, and
the thing it is careful about is throwing the conversation away. Only the
words the model chose to write down survive; every intermediate conclusion it
reached and never said is gone with the process.
That premise turned out to be wrong, and it was wrong for a boring reason: the
CLI has had its own compaction the whole time, and it is reachable from the
pipe vori already owns. Sending the literal text `/compact` as an ordinary
user turn over stream-json makes the CLI compact ITSELF, in place. The process
is not replaced. The session id does not change. Measured against the
installed CLI (2.1.260), in exactly the mode `cli_bridge`
spawns:

    context before   98,098 tokens
    context after     8,269 tokens   (-92%, one turn, 19.3 s)
    three facts planted before the boundary, all three answered after

and a second run confirmed the two properties the scheduling depends on:

  - **A compaction can be abandoned.** Interrupted 2.0 s in, it answered the
    interrupt in 2.0 s with `compact_result: "failed"`.
  - **Abandoning it costs nothing.** The history was left whole — 95,852
    tokens, unchanged, not half-summarised — the next real turn answered
    normally, and a later compaction succeeded.

So the whole apparatus of `ctxswap.py` — the seed prompt, the second process,
the cold-start warm-up, the journal, the catch-up replay, the generation
counter guarding a build against a conversation that moved underneath it —
exists to solve problems that only arise because we were killing the process.
None of them arise here. What is left is: wait for a gap, take the turn lock,
send one word, and be ready to give it up.

`ctxswap.py` is kept, unchanged, behind `CFG.CTX_STRATEGY` — partly so the two
can be compared on the same trigger and the same gap rules, and partly because
"we measured it and chose" is worth being able to re-run rather than remember.

The session contract is a SUBSET of the swap's four methods: `swap_gap()` and
`swap_yield()`, and nothing else. There is no bridge to build and no pointer
to install, which is the clearest statement of the difference between the two
designs that this file can make.
"""
from __future__ import annotations

import threading
import time

from . import clock, ui
from .config import CFG
from .ctxswap import IDLE

COMPACTING = "compacting"   # the live process is summarising itself
DONE = "done"               # controller stopped

# What we send. Not a prompt and not a message to the model — it is the CLI's
# own slash command, intercepted before the request is built, which is why it
# arrives as bare text with nothing wrapped around it. Anything appended here
# would be read as an argument to the command.
COMPACT = "/compact"


class CompactController:
    """Decides nothing about *what* is kept — the CLI decides that — and
    everything about *when*.

    Deliberately the same shape as `SwapController` (`start`, `stop`,
    `request`, `note_turn`, `describe`) so the session holds one attribute and
    `/swap` reads either. Two of those methods do materially less work here,
    and that is the feature rather than an omission.
    """

    def __init__(self, session) -> None:
        self.s = session
        self.state = IDLE
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._forced = ""            # a reason, set by /swap
        self._attempts = 0
        self._abandoned = 0
        self._failures = 0
        self._last_error = ""
        self._cooldown_until = 0.0

    # -- lifecycle ------------------------------------------------------------

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="compaction")
        self._thread.start()

    def stop(self) -> None:
        self.state = DONE

    def request(self, why: str = "asked for by hand") -> str:
        """`/swap`. Arms one compaction regardless of the threshold.

        Same deliberate wording as the swap's: it forces the *decision*, never
        the moment. The gap rules are the ones that keep this from being felt,
        and a hand-driven run that skipped them would be exercising something
        other than the mechanism that ships.
        """
        with self._lock:
            if self.state != IDLE:
                return f"already {self.state}"
            self._forced = why
        return "armed — the next real gap"

    def note_turn(self, said: str, replied: str) -> None:
        """Nothing to do, and the reason is the point.

        The swap journals every turn spoken between writing its seed and
        moving its pointer, because those turns went to a process about to be
        killed and were in no seed. Here there is no window and no second
        process: a turn that lands while a compaction is in flight either
        interrupted it (and the compaction was abandoned, history whole) or
        arrived after it (and is in the history like any other). There is
        nothing that can be stranded, so there is nothing to replay.
        """

    # -- the loop -------------------------------------------------------------

    def _loop(self) -> None:
        while self.state != DONE and not self.s._shutdown.is_set():
            time.sleep(1.0)
            try:
                self._tick()
            except Exception as e:
                # Same safety argument as the swap's, and a stronger one: a
                # compaction that fails leaves the process untouched and still
                # serving. The worst outcome of a bug in this file is a
                # conversation that stayed big.
                with self._lock:
                    self.state = IDLE
                ui.event("error", f"[compact] {e}", ui.DEBUG)

    def _tick(self) -> None:
        if self.state != IDLE:
            return
        if clock.now() < self._cooldown_until:
            return
        why = self._forced or self._due()
        if not why:
            return
        ok, _blocked = self.s.swap_gap()
        if not ok:
            return
        self._run(why)

    def _due(self) -> str:
        due, why = self.s.meter.should_swap()
        return why if due else ""

    def _failed(self, reason: str) -> None:
        """Three failures that were not the user speaking, and it stops trying.

        Each attempt costs a real turn on the live process, so a mechanism
        that is simply broken must not spend one every second forever. Ten
        minutes later the trigger — which never stopped measuring — asks
        again.
        """
        self._failures += 1
        self._last_error = reason
        if self._failures < 3:
            return
        with self._lock:
            self._forced = ""
            self._failures = 0
        self._cooldown_until = clock.now() + 600
        self.s.meter.event("compact_cooldown", reason=reason, minutes=10)
        ui.event(ui.KIND_NOTICE, f"[compact] standing down for 10 minutes — {reason}",
                 ui.DEBUG)

    # -- the whole mechanism --------------------------------------------------

    def _run(self, why: str) -> bool:
        """One turn on the live process, in a silence, abandoned if the user speaks.

        Holds the session's turn lock throughout, which makes abandonment the
        load-bearing part exactly as it is for the swap's handover: a captured
        utterance is already waiting on this lock, so the moment one exists we
        interrupt, drain the interrupted turn inside the lock (never leave a
        result event to land inside the NEXT turn's wait) and let go.

        The difference from the handover is what abandoning costs. Giving up a
        seed wastes a real generated answer and, if the build had started, a
        second process. Giving up a compaction wastes the wait and nothing
        else — verified, the history is left whole rather than half-summarised.
        """
        session = self.s
        if not session._busy.acquire(blocking=False):
            return False
        started = clock.now()
        try:
            # Re-read under the lock. Everything the gap check looks at is set
            # by other threads, and the interesting failures all live in the
            # microsecond between deciding and acting. Nothing is counted or
            # logged until past here — an attempt that never sent anything is
            # not an attempt.
            ok, _why = session.swap_gap()
            if not ok:
                return False
            bridge = session.bridge
            if bridge is None or not bridge.alive:
                return False
            self._attempts += 1
            session.meter.event("compact_start", why=why,
                                attempt=self._attempts)
            ui.event(ui.KIND_NOTICE, f"[compact] {why} — compacting in place",
                     ui.DEBUG)
            with self._lock:
                self.state = COMPACTING
            before = session.meter.tokens
            session._warming = True     # this turn is not for the room
            try:
                handle = bridge.send(COMPACT)
            except Exception as e:
                self._failed(f"could not send: {e}")
                return False
            deadline = started + CFG.CTX_COMPACT_TIMEOUT
            turn = None
            while clock.now() < deadline:
                turn = bridge.wait_for_turn(timeout=0.15, turn=handle)
                if turn is not None:
                    break
                if session.swap_yield():
                    bridge.interrupt()
                    # Drained here, inside the lock, on purpose (the swap's
                    # handover turn did the same until it moved off the
                    # lock). Releasing first would let a real turn `send()` before the
                    # interrupted one's result arrived, and that result would
                    # satisfy the real turn's wait with an empty reply.
                    bridge.wait_for_turn(timeout=5.0)
                    self._abandoned += 1
                    session.meter.event("compact_abandoned",
                                        after=clock.now() - started,
                                        total=self._abandoned)
                    ui.event(ui.KIND_NOTICE,
                             "[compact] abandoned — you spoke", ui.DEBUG)
                    return False
            took = clock.now() - started
            if turn is None:
                self._failed(f"no answer in {CFG.CTX_COMPACT_TIMEOUT:.0f}s")
                return False
            if getattr(turn, "superseded", False) or turn.was_interrupted:
                # Something else took the process while we were waiting. Not a
                # failure of the mechanism, and not worth a strike.
                return False
            if not turn.compacted:
                # The CLI says so itself, on the status event: "Not enough
                # messages to compact" is the ordinary one and is a not-yet
                # rather than a fault — but it still bought a turn, so it
                # still counts toward the cooldown. Nothing was changed.
                reason = turn.compact_error or "the CLI did not say it compacted"
                session.meter.event("compact_failed", reason=reason, took=took)
                ui.event(ui.KIND_NOTICE, f"[compact] refused — {reason}", ui.DEBUG)
                self._failed(reason)
                return False
        finally:
            session._warming = False
            with self._lock:
                if self.state != DONE:
                    self.state = IDLE
            session._busy.release()

        # Past the lock: the process is the same process, holding the same
        # conversation, and now holding much less of it.
        with self._lock:
            # Only here. A `/swap` armed by hand and then abandoned because the user
            # spoke is still armed — the point of arming it was the decision,
            # not the moment, and dropping it on the first interruption would
            # make the hand-driven path the one that never runs. `_failed`
            # disarms it after three real failures; nothing else does.
            self._forced = ""
        self._failures = 0
        self._last_error = ""
        note = session.meter.note_swap()
        session.meter.event("compact_done", took=took, before=before,
                            calibrate=note or "")
        session._log("*context compacted — the conversation is the same one*")
        saved = f"from {before // 1000}k · " if before else ""
        ui.event(ui.KIND_NOTICE,
                 f"[compact] compacted in {took:.0f}s · {saved}same process"
                 + (f" · {note}" if note else ""), ui.DEBUG)
        return True

    # -- for the status surfaces ---------------------------------------------

    def describe(self) -> str:
        parts = [self.state]
        if self._forced:
            parts.append("forced")
        if self._abandoned:
            parts.append(f"{self._abandoned} abandoned")
        if self._last_error:
            parts.append(self._last_error)
        return " · ".join(parts)
