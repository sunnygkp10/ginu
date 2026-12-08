#!/usr/bin/env python3
"""Can the context be reset WITHOUT throwing the conversation away?

`ctxswap.py` resets it by killing the process and reseeding a replacement from
a written handover. `compaction.py` resets it by asking the live process to
compact itself — the CLI's own `/compact`, sent as an ordinary user turn down
the pipe vori already owns. The process is never replaced.

That the CLI does this at all is a fact about the installed binary, and it was
established by measurement rather than by reading documentation. Those numbers
belong in docs/context-swap.md, not here; what belongs here is everything that
can go wrong on OUR side of the pipe. So this drives the REAL
`CompactController`, the REAL `ContextMeter` and the REAL `Turn` against one
stub — a fake bridge in place of the `claude` subprocess — and asserts the
five things that can hurt, in the order they can hurt:
  1. THE GAP. Compacting mid-turn or mid-sentence holds the process the user is
     waiting on. Every blocking condition has to be honoured.
  2. ABANDONMENT. It holds the turn lock, so if it cannot be given up the
     instant the user speaks, this feature is a stall generator. And unlike the
     swap's seed, giving up must cost NOTHING — no state moved, nothing
     half-done.
  3. THE OUTCOME IS READ OFF THE STATUS EVENT, not guessed from the result.
     A successful compaction's result is an empty string with an all-zero
     usage block; so is a good deal else.
  4. A REFUSAL CHANGES NOTHING. "Not enough messages to compact" is an
     ordinary answer, and it must not be scored as a reset that happened.
  5. NOTHING IS EVER KILLED. The whole argument for this design is that no
     process, no parked tool call and no pointer moves. Assert it directly.

Nothing here opens an audio device or spawns a `claude`. There is a live voice
session on this machine and it owns the microphone.

    python scripts/test_compaction.py
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Keep the real log out of the way of a test run, the same way test_ctxswap
# does — `context._default_path` already redirects anything under scripts/,
# and naming it here means the assertions own the file.
os.environ.setdefault("VORI_CTX_LOG", "0")

from vori import clock, compaction, context  # noqa: E402
from vori.cli_bridge import ClaudeBridge, Turn  # noqa: E402
from vori.config import CFG  # noqa: E402

GREEN, RED, DIM, BOLD, OFF = (
    "\033[32m", "\033[31m", "\033[2m", "\033[1m", "\033[0m")


def ok(msg: str) -> None:
    print(f"  {GREEN}✓{OFF} {msg}")


def bad(fails: list, msg: str) -> None:
    fails.append(msg)
    print(f"  {RED}✗{OFF} {msg}")


def check(fails: list, cond: bool, good: str, wrong: str) -> bool:
    if cond:
        ok(good)
    else:
        bad(fails, wrong)
    return cond


# -- the one stub --------------------------------------------------------------


class FakeBridge:
    """A `claude` subprocess that never was.

    `outcome` is what the CLI's status event will say about the compaction:
    "success", "failed", or None for a bridge that never gets that far.
    `hang` makes `wait_for_turn` never finish, which is how the abandonment
    path is reached. Records everything sent, because half of what this file
    asserts is "was exactly one word sent to exactly one process".
    """

    def __init__(self, outcome: str | None = "success", hang: bool = False,
                 error: str = "", tokens: int = 98_000):
        self.outcome = outcome
        self.hang = hang
        self.error = error
        self.tokens = tokens
        self.alive = True
        self.sent: list[str] = []
        self.stopped = False
        self.interrupts = 0
        self._ready = threading.Event()

    def send(self, text: str) -> Turn:
        self.sent.append(text)
        if not self.hang:
            self._ready.set()
        return Turn(text_blocks=[], tool_calls=[], seq=len(self.sent))

    def wait_for_turn(self, timeout: float = 600.0, turn: Turn | None = None):
        if not self._ready.wait(timeout=min(timeout, 0.05)):
            return None
        # Built the way the real bridge builds it: the compaction outcome
        # arrives on a status event and is stamped on the turn, and a
        # successful compaction's own result carries no usage at all.
        done = Turn(text_blocks=[], tool_calls=[], seq=1)
        if self.outcome is not None:
            done.compacted = self.outcome == "success"
            done.compact_error = self.error
        return done

    def interrupt(self) -> None:
        self.interrupts += 1
        self._ready.set()          # the CLI answers an interrupt immediately

    def stop(self) -> None:        # nothing in this design may ever call it
        self.stopped = True
        self.alive = False


class FakeSession:
    """Everything `CompactController` is allowed to know about a session.

    Two contract methods, not the swap's four: there is no bridge to build and
    no pointer to install. If this class ever needs `swap_build_bridge` or
    `swap_install`, the compactor has started replacing processes and that is
    the bug.
    """

    def __init__(self, bridge: FakeBridge | None = None):
        self.bridge = bridge or FakeBridge()
        self.meter = context.ContextMeter(log_path=os.devnull)
        self.meter.tokens = 98_000
        self._busy = threading.Lock()
        self._shutdown = threading.Event()
        self._warming = False
        self.logged: list[str] = []
        self.gap_open = True
        self.gap_reason = "a turn is running"
        self.yielding = False

    def _log(self, line: str) -> None:
        self.logged.append(line)

    def swap_gap(self):
        return (True, "") if self.gap_open else (False, self.gap_reason)

    def swap_yield(self) -> bool:
        return self.yielding


def controller(session: FakeSession) -> compaction.CompactController:
    """A controller with no thread. Every test below drives `_tick` or `_run`
    directly, because a one-second poll loop in a test is a flake generator
    and the loop is not what any of this is about."""
    return compaction.CompactController(session)


# -- 1. the gap ----------------------------------------------------------------


def test_gap(fails: list) -> None:
    print(f"\n{BOLD}1. a compaction only ever happens in a real gap{OFF}")
    print(f"   {DIM}it holds the process the user is waiting on, so every doubt "
          f"waits — there is no deadline{OFF}")

    s = FakeSession()
    s.gap_open = False
    c = controller(s)
    c._forced = "by hand"
    c._tick()
    check(fails, not s.bridge.sent,
          "no gap — nothing was sent",
          f"sent {s.bridge.sent!r} with no gap")
    check(fails, c.state == compaction.IDLE,
          "and the controller stayed idle",
          f"state went to {c.state!r} with no gap")

    # The turn lock is the second half of the same guarantee: the gap can read
    # open in the microsecond before a real turn takes the lock.
    s = FakeSession()
    c = controller(s)
    s._busy.acquire()
    try:
        started = c._run("by hand")
    finally:
        s._busy.release()
    check(fails, not started and not s.bridge.sent,
          "the turn lock is held — nothing was sent",
          "compacted straight through a held turn lock")

    # A gap that closes between the tick's check and the lock being taken.
    s = FakeSession()
    c = controller(s)
    s.gap_open = False
    check(fails, not c._run("by hand") and not s.bridge.sent,
          "the gap is re-read under the lock",
          "the gap was not re-checked after taking the lock")

    s = FakeSession(FakeBridge())
    s.bridge.alive = False
    c = controller(s)
    check(fails, not c._run("by hand") and not s.bridge.sent,
          "a dead bridge is not compacted",
          "sent /compact to a dead bridge")


# -- 2. abandonment ------------------------------------------------------------


def test_abandonment(fails: list) -> None:
    print(f"\n{BOLD}2. the user speaks, and it lets go{OFF}")
    print(f"   {DIM}the lock it holds is the one the user's turn is waiting on; "
          f"giving up must cost nothing{OFF}")

    s = FakeSession(FakeBridge(hang=True))
    c = controller(s)
    s.yielding = True
    t0 = clock.now()
    started = c._run("by hand")
    took = clock.now() - t0

    check(fails, not started, "abandoned rather than completed",
          "reported a compaction after being asked to yield")
    check(fails, took < 1.0,
          f"let go in {took * 1000:.0f}ms, well inside one poll",
          f"took {took:.2f}s to let go — that is a stall")
    check(fails, s.bridge.interrupts == 1,
          "interrupted the CLI exactly once",
          f"interrupted {s.bridge.interrupts} times")
    check(fails, not s._busy.locked(),
          "the turn lock was released",
          "the turn lock was still held after abandoning")
    check(fails, not s._warming,
          "`_warming` was cleared, so the next reply reaches the room",
          "left `_warming` set — the next real answer would be silent")

    # The cost of abandoning: nothing moved. This is the whole difference from
    # abandoning a handover, which wastes a generated answer and maybe a
    # second process.
    check(fails, s.meter.swaps == 0 and s.meter.tokens == 98_000,
          "nothing was recorded as reset — the history is untouched",
          "an abandoned compaction still moved the meter")
    check(fails, not s.bridge.stopped and s.bridge.alive,
          "the process is alive and still the same process",
          "abandoning a compaction killed something")
    check(fails, c.state == compaction.IDLE,
          "and it is back to idle",
          f"state stuck at {c.state!r} after abandoning")

    # A hand-armed `/swap` survives being interrupted. Arming it was the
    # decision, not the moment; dropping it on the first interruption would
    # make the hand-driven path the one that never actually runs.
    s = FakeSession(FakeBridge(hang=True))
    c = controller(s)
    c.request("/swap")
    s.yielding = True
    c._run("/swap")
    check(fails, c._forced == "/swap",
          "a hand-armed /swap is still armed after being abandoned",
          "abandoning threw away the /swap that was armed by hand")
    s.yielding = False
    s.bridge.hang = False
    s.bridge._ready.set()
    c._tick()
    # Two sends: the abandoned attempt got its word out before it was cut off,
    # and the retry is the second. That the first one was sent and then given
    # up is exactly the case this is about.
    check(fails, s.bridge.sent == [compaction.COMPACT] * 2 and not c._forced,
          "and it runs at the next gap, then disarms",
          f"the re-armed /swap did not run: sent={s.bridge.sent!r} "
          f"forced={c._forced!r}")


# -- 3. the outcome comes off the status event ---------------------------------


def test_outcome(fails: list) -> None:
    print(f"\n{BOLD}3. the CLI says whether it compacted; we never guess{OFF}")
    print(f"   {DIM}a successful compaction's result is an empty string with "
          f"an all-zero usage block — so is a good deal else{OFF}")

    # The bridge's own parser, driven with the real event shapes recorded off
    # the installed CLI. This is the seam where a CLI change would break us.
    for outcome, error, want_compacted in (
            ("success", "", True),
            ("failed", "Not enough messages to compact.", False)):
        bridge = ClaudeBridge.__new__(ClaudeBridge)
        bridge._lock = threading.Lock()
        bridge.session_id = "3225dbd8-013f-4b16-997e-93f5e2267b93"
        bridge._current = Turn(text_blocks=[], tool_calls=[])
        bridge._handle({"type": "system", "subtype": "status",
                        "status": "compacting", "session_id": bridge.session_id})
        check(fails, not bridge._current.compacted,
              "'compacting' alone is not an outcome",
              "the start of a compaction was read as a finished one")
        bridge._handle({"type": "system", "subtype": "status", "status": None,
                        "compact_result": outcome, "compact_error": error,
                        "session_id": bridge.session_id})
        check(fails, bridge._current.compacted is want_compacted,
              f"compact_result {outcome!r} read as compacted="
              f"{want_compacted}",
              f"compact_result {outcome!r} gave "
              f"compacted={bridge._current.compacted}")
        if error:
            check(fails, bridge._current.compact_error == error,
                  "and the CLI's own reason was kept",
                  "dropped the reason the CLI gave")

    # The post-compaction `init` carries the SAME session id — the clearest
    # evidence on the wire that this is one conversation, not two. Reading it
    # as a new session would be the bug that turns this design back into the
    # one it replaces.
    bridge = ClaudeBridge.__new__(ClaudeBridge)
    bridge._lock = threading.Lock()
    bridge.session_id = "3225dbd8-013f-4b16-997e-93f5e2267b93"
    bridge._current = Turn(text_blocks=[], tool_calls=[])
    bridge._handle({"type": "system", "subtype": "init",
                    "session_id": "a-different-one"})
    check(fails, bridge.session_id == "3225dbd8-013f-4b16-997e-93f5e2267b93",
          "the session id survives the post-compaction init",
          "an init event after compaction overwrote the session id")


# -- 4. a refusal changes nothing ----------------------------------------------


def test_refusal(fails: list) -> None:
    print(f"\n{BOLD}4. a refusal is an answer, not a reset{OFF}")
    print(f"   {DIM}'not enough messages' is ordinary; scoring it as a reset "
          f"would zero the meter's context size against a fiction{OFF}")

    s = FakeSession(FakeBridge(outcome="failed",
                               error="Not enough messages to compact."))
    c = controller(s)
    check(fails, not c._run("by hand"),
          "a refusal is not reported as a compaction",
          "a refused compaction was reported as done")
    check(fails, s.meter.swaps == 0,
          "the meter did not count it",
          "the meter counted a compaction that did not happen")
    check(fails, s.meter.tokens == 98_000,
          "and the context size is still the real one",
          "the meter forgot how big the context is")
    check(fails, not s.logged,
          "nothing was written to the transcript",
          f"wrote {s.logged!r} for a compaction that did not happen")
    check(fails, "Not enough messages to compact." in c.describe(),
          "the CLI's reason is visible on /swap",
          f"describe() hides the reason: {c.describe()!r}")

    # Three of those and it stands down, because each one costs a real turn.
    s = FakeSession(FakeBridge(outcome="failed", error="broken"))
    c = controller(s)
    for _ in range(3):
        s.bridge._ready.clear()
        c._run("by hand")
    check(fails, c._cooldown_until > clock.now(),
          "three failures buy a cooldown rather than a loop",
          "it will retry a broken mechanism every second forever")

    s = FakeSession()
    c = controller(s)
    c._cooldown_until = clock.now() + 600
    c._forced = "by hand"
    c._tick()
    check(fails, not s.bridge.sent,
          "and the cooldown is honoured",
          "compacted during its own cooldown")


# -- 5. the success path, and what it must NOT do ------------------------------


def test_success(fails: list) -> None:
    print(f"\n{BOLD}5. it compacts, and nothing is killed{OFF}")
    print(f"   {DIM}no process, no pointer, no parked tool call — that is the "
          f"whole argument for this design{OFF}")

    s = FakeSession()
    bridge = s.bridge
    c = controller(s)
    check(fails, c._run("past the threshold"),
          "a clean compaction reports done",
          "a clean compaction did not report done")

    check(fails, bridge.sent == [compaction.COMPACT],
          f"sent exactly one thing, and it was {compaction.COMPACT!r}",
          f"sent {bridge.sent!r}")
    check(fails, s.bridge is bridge and bridge.alive and not bridge.stopped,
          "the same process is still the conversation",
          "the process was replaced or stopped")
    check(fails, not hasattr(s, "installed") and not hasattr(s, "built"),
          "no bridge was built and none was installed",
          "the compactor reached for the swap's build/install contract")

    check(fails, s.meter.swaps == 1,
          "the meter counted one context reset",
          f"the meter counted {s.meter.swaps}")
    check(fails, s.meter.tokens == 0,
          "and forgot the old size, so the trigger re-reads it from the "
          "next real turn",
          "the meter kept the pre-compaction size and would re-fire at once")
    check(fails, any("compact" in line for line in s.logged),
          "the transcript records that it happened",
          f"the transcript says {s.logged!r}")
    check(fails, not s._warming and not s._busy.locked(),
          "the lock is released and the room is live again",
          "left the session warming or locked")

    # The turn it spends is silent. A compaction that reached the mouth would
    # speak an empty string at best and an error at worst.
    check(fails, c.state == compaction.IDLE,
          "back to idle, ready for the next threshold crossing",
          f"state stuck at {c.state!r}")

    # `note_turn` exists only so the session can hold either controller. It
    # must be inert: there is no window here and nothing to journal.
    before = (s.meter.swaps, list(s.logged), list(bridge.sent))
    c.note_turn("the user said something", "and it replied")
    check(fails, (s.meter.swaps, s.logged, bridge.sent) == before,
          "note_turn is inert — there is no window to journal",
          "note_turn had a side effect")


# -- 6. the strategy switch ----------------------------------------------------


def test_strategy(fails: list) -> None:
    print(f"\n{BOLD}6. the old path is still there, and reachable{OFF}")
    print(f"   {DIM}CTX_STRATEGY picks the mechanism; both are held behind "
          f"one session attribute{OFF}")

    from vori import ctxswap

    check(fails, CFG.CTX_STRATEGY in {"compact", "swap"},
          f"CTX_STRATEGY is {CFG.CTX_STRATEGY!r}",
          f"CTX_STRATEGY is {CFG.CTX_STRATEGY!r}, which is neither")

    surface = ("start", "stop", "request", "note_turn", "describe")
    missing = [m for m in surface
               if not hasattr(compaction.CompactController, m)
               or not hasattr(ctxswap.SwapController, m)]
    check(fails, not missing,
          "both controllers answer the same five calls",
          f"the two controllers disagree on {missing}")

    check(fails, compaction.IDLE == ctxswap.IDLE,
          "and share the IDLE the session compares against",
          "the two IDLE constants have drifted apart")

    s = FakeSession()
    c = controller(s)
    check(fails, c.request("/swap") == "armed — the next real gap",
          "/swap arms one by hand",
          f"/swap said {c.request('/swap')!r}")
    c.state = compaction.COMPACTING
    check(fails, "already" in c.request("/swap"),
          "and refuses to arm a second while one is running",
          "armed a second compaction on top of a running one")


def main() -> int:
    print(f"{BOLD}compaction — resetting the context without losing it{OFF}")
    fails: list[str] = []
    started = time.time()
    for test in (test_gap, test_abandonment, test_outcome, test_refusal,
                 test_success, test_strategy):
        test(fails)
    print()
    if fails:
        print(f"{RED}{len(fails)} failed{OFF}")
        for f in fails:
            print(f"  - {f}")
        return 1
    print(f"{GREEN}all good{OFF} ({time.time() - started:.1f}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
