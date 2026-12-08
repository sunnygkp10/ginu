#!/usr/bin/env python3
"""A late result from an abandoned turn must not land on the next turn.
The last gap left open by the turn handle, and the one the handle cannot
close by itself (§"What the handle does NOT fix", background in
the false-finish race).

`CLIBridge.send` will, if its interrupt wait expires, say so and open a new
turn anyway — leaving TWO turns owed a `result` on a process that is only
ever meant to have one in flight. `_handle`'s result branch used to write
whatever arrived next onto `self._current`, with no check that the result
belonged to the turn it was writing to. So the abandoned turn's late result
landed on the turn that replaced it, carrying its `is_error`, its cost and
its usage block, and set `_turn_done`. A waiter holding a handle on the NEW
turn then woke, found `turn is self._current` — true, it really was its own
turn — and was handed its own object wearing somebody else's verdict. The
handle matched, so it defended nothing.

The fix gives the result branch a turn identity of its own. A `result` event
carries no turn id, so the identity available is queue position: one result
per message, in order, so the oldest turn still owed one is whose result this
is. `send` is the only thing that can put a second turn in that queue, and it
only does so on the path where it gave up waiting.

What is asserted here, and every one of them is a NEGATIVE:

  §1  A late result does not free a waiter on the turn that replaced it, and
      does not write onto it. Paired with §4 so a fix that simply stops
      freeing anybody fails too.
  §2  The abandoned turn keeps its OWN accounting. An orphan result is real
      spend against a real context read; it is booked, not binned.
  §3  It is not silent. Both turn ids reach the log, because a late result is
      itself proof that the interrupt wait timed out.
  §4  The ordinary path — one turn, one result — is untouched.
  §5  The three deliberately handle-less drains still work, and get STRICTER:
      a drain over an outstanding orphan keeps waiting rather than returning
      on somebody else's result, which is exactly what a drain is for.
  §6  An orphan whose result never arrives is given up on, so a CLI that
      genuinely drops one cannot leave the bridge running a turn behind for
      the life of the process.

Run:  python scripts/test_late_result.py

Red-proof:  VORI_TURNRESULT_OLD_WIRING=1 python scripts/test_late_result.py
      restores the pre-fix result branch — `_claim_result` goes back to
      "always `self._current`, never an orphan", which is the identity check
      and nothing else — and the run goes 26/44: every assertion in §1, §2
      and §3 that is about the late result drops, plus §5's orphan drain and
      §6's expiry notice, which are the same check read from two other
      angles. §4 stays whole under both, which is the control — a "fix" that
      simply stopped freeing anybody would fail there instead. If the
      old-wiring run passes, this file is not testing what it claims to.
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-lateresult-"), "home")

from vori import cli_bridge, ui                                    # noqa: E402
from vori.cli_bridge import ClaudeBridge, Turn                     # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []

OLD_WIRING = os.environ.get("VORI_TURNRESULT_OLD_WIRING") == "1"


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def note(line: str) -> None:
    print(f"      \033[2m{line}\033[0m")


# -- the log, captured rather than printed ----------------------------------
# `cli_bridge` reports through `ui.event`; §3 is an assertion about what it
# says, so the lines are collected instead of scrolling past.
_said: list[str] = []
ui.event = lambda kind, text, level=1: _said.append(text)   # type: ignore


def said_since(mark: int) -> list[str]:
    return _said[mark:]


if OLD_WIRING:
    # The branch as it shipped: the result goes onto whatever the bridge is
    # currently doing, and always frees the waiters. Patched at
    # `_claim_result` rather than by rewriting the branch, so the ONLY thing
    # restored is the identity check being absent — the writing, the logging
    # and the expiry path are all still the new code.
    print("\n\033[33m  VORI_TURNRESULT_OLD_WIRING=1 — the result branch "
          "writes onto `_current` unconditionally. §1-§3 are expected to "
          "FAIL.\033[0m")
    ClaudeBridge._claim_result = (                              # type: ignore
        lambda self: (self._current, False, []))


# ---------------------------------------------------------------------------
# a real bridge, with the subprocess replaced and nothing else
# ---------------------------------------------------------------------------
class FakeStdin:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.closed = False

    def write(self, s: str) -> None:
        self.lines.append(s.strip())

    def flush(self) -> None:
        pass


def bridge_with_fake() -> tuple[ClaudeBridge, FakeStdin]:
    b = ClaudeBridge(on_text=lambda t: None)
    stdin = FakeStdin()
    b.proc = SimpleNamespace(stdin=stdin, poll=lambda: None)
    return b, stdin


def result_event(*, is_error: bool, subtype: str = "success",
                 cost: float = 0.0, cache_read: int = 0,
                 cache_creation: int = 0, inp: int = 0, out: int = 0) -> dict:
    return {
        "type": "result", "subtype": subtype, "is_error": is_error,
        "total_cost_usd": cost, "duration_api_ms": 1234,
        "usage": {"cache_read_input_tokens": cache_read,
                  "cache_creation_input_tokens": cache_creation,
                  "input_tokens": inp, "output_tokens": out},
    }


class Waiter:
    """A thread doing exactly what `_send_turn` does: wait, naming its turn."""

    def __init__(self, bridge: ClaudeBridge, turn: Turn, timeout: float = 5.0):
        self.returned = threading.Event()
        self.turn: Turn | None = None
        self._t = threading.Thread(
            target=self._run, args=(bridge, turn, timeout), daemon=True)
        self._t.start()
        # Give it a moment to actually reach the wait, so "still blocked"
        # below means blocked rather than not yet started.
        time.sleep(0.05)

    def _run(self, bridge, turn, timeout):
        self.turn = bridge.wait_for_turn(timeout=timeout, turn=turn)
        self.returned.set()


# The abandonment path is unreachable without this: `send` waits ten real
# seconds for the interrupt before it gives up, and that branch is the only
# thing in the codebase that can strand a turn.
cli_bridge.INTERRUPT_DRAIN_S = 0.05


def abandoned_pair() -> tuple[ClaudeBridge, Turn, Turn]:
    """Turn A, abandoned past the interrupt timeout; turn B, in flight."""
    b, _ = bridge_with_fake()
    a = b.send("the first thing")
    turn_b = b.send("the second thing")     # interrupts A, waits, gives up
    return b, a, turn_b


# ---------------------------------------------------------------------------
# §1 — a late result frees nobody it does not belong to
# ---------------------------------------------------------------------------
print("\n\033[1m1. A's late result does not land on B\033[0m")

b, turn_a, turn_b = abandoned_pair()
check("A and B are different turns, both owed a result",
      (turn_a.seq, turn_b.seq, turn_a.resulted, turn_b.resulted),
      (1, 2, False, False))
check("...and B is the turn the bridge is running", b._current is turn_b)

waiter = Waiter(b, turn_b)
check("B's waiter is blocked", not waiter.returned.is_set())

mark = len(_said)
b._handle(result_event(is_error=True, cost=0.0421, cache_read=9000,
                       cache_creation=100, inp=50, out=7))
time.sleep(0.2)

check("A's late result does NOT free B's waiter", not waiter.returned.is_set())
check("...the bridge is still not idle", not b._turn_done.is_set())
check("...B did not inherit A's is_error", turn_b.is_error, False)
check("...nor A's cost", turn_b.cost_usd, 0.0)
check("...nor A's usage block",
      (turn_b.cache_read, turn_b.cache_creation, turn_b.input_tokens,
       turn_b.output_tokens), (0, 0, 0, 0))
check("...nor A's context reading", turn_b.context_tokens, 0)
check("...and B is still owed a result of its own", turn_b.resulted, False)

# and B's own result, when it comes, is B's
b._handle(result_event(is_error=False, cost=0.0012, cache_read=11, inp=3, out=2))
check("B's own result frees B's waiter", waiter.returned.wait(2.0))
check("...and hands back B itself", waiter.turn is turn_b)
check("...carrying B's numbers, not A's",
      (turn_b.is_error, turn_b.cost_usd, turn_b.context_tokens),
      (False, 0.0012, 14))
check("...and the bridge is idle again", b._turn_done.is_set())


# ---------------------------------------------------------------------------
# §2 — the orphan keeps its own accounting
# ---------------------------------------------------------------------------
print("\n\033[1m2. the abandoned turn is booked, not binned\033[0m")

check("A carries the verdict that arrived for it", turn_a.is_error, True)
check("...and the money it actually spent", turn_a.cost_usd, 0.0421)
check("...and the context it actually read", turn_a.context_tokens, 9150)
check("...and says it has been accounted for", turn_a.resulted, True)
check("...while still being marked superseded", turn_a.superseded, True)
check("...and B's result did not overwrite it",
      (turn_a.cost_usd, turn_a.output_tokens), (0.0421, 7))


# ---------------------------------------------------------------------------
# §3 — it is not silent
# ---------------------------------------------------------------------------
print("\n\033[1m3. a late result is evidence, so it is said\033[0m")

late = [line for line in said_since(mark) if "late result" in line]
check("the late result is reported", len(late), 1)
line = late[0] if late else ""
for label in ("1", "2"):
    check(f"...naming turn {label}", f"turn {label}" in line)
check("...and saying what the orphan cost", "0.0421" in line)
if late:
    note(late[0])

abandon_lines = [line for line in _said if "never resulted within" in line]
check("and the abandonment itself was reported when it happened",
      len(abandon_lines) >= 1)
if abandon_lines:
    note(abandon_lines[0])


# ---------------------------------------------------------------------------
# §4 — the ordinary path is untouched
# ---------------------------------------------------------------------------
print("\n\033[1m4. one turn, one result: nothing changed\033[0m")

b2, stdin2 = bridge_with_fake()
only = b2.send("just the one")
w2 = Waiter(b2, only)
check("a lone turn's waiter is blocked until its result", not w2.returned.is_set())
b2._handle(result_event(is_error=False, cost=0.005, cache_read=400, inp=20, out=9))
check("...then freed by it", w2.returned.wait(2.0))
check("...and handed its own turn", w2.turn is only)
check("...with its own numbers",
      (only.cost_usd, only.context_tokens, only.resulted), (0.005, 420, True))
check("...and nothing was queued as an orphan", b2._orphans, [])

# a plain interrupt-and-result — the ordinary supersede, no abandonment
b3, _ = bridge_with_fake()
first = b3.send("first")
threading.Thread(
    target=lambda: (time.sleep(0.02),
                    b3._handle(result_event(is_error=False,
                                            subtype="error_during_execution"))),
    daemon=True).start()
second = b3.send("second")      # interrupt answered in time: no orphan
check("an interrupt answered in time strands nothing", b3._orphans, [])
check("...and the interrupted turn is still marked interrupted",
      (first.was_interrupted, first.is_error), (True, False))
check("...while the new turn stays clean",
      (second.was_interrupted, second.is_error, second.resulted),
      (False, False, False))


# ---------------------------------------------------------------------------
# §5 — the handle-less drains still work, and get stricter
# ---------------------------------------------------------------------------
# session.py:7390, compaction.py:235 and ctxswap.py:323 are deliberately
# handle-less: they wait for the bridge-wide EVENT — "nothing is in flight
# that could land inside the next turn's wait" — which is a fact about the
# process, not about a turn. Nothing here may change that, and one thing
# here improves it.
print("\n\033[1m5. the deliberately handle-less drain\033[0m")

b4, _ = bridge_with_fake()
b4.send("a turn to drain")
threading.Thread(
    target=lambda: (time.sleep(0.05),
                    b4._handle(result_event(is_error=False,
                                            subtype="error_during_execution"))),
    daemon=True).start()
b4.interrupt()
drained = b4.wait_for_turn(timeout=5.0)          # exactly the drain's call
check("a drain returns once the interrupted turn results", drained is not None)
check("...and the bridge is idle behind it", b4._turn_done.is_set())

b5, orphan_a, live_b = abandoned_pair()
b5._handle(result_event(is_error=True, cost=0.01))    # the orphan's, late
check("a drain over an outstanding orphan does NOT return on its result",
      b5.wait_for_turn(timeout=0.2), None)
note("which is the whole point of a drain: the result it is waiting for is "
     "the one that could otherwise land inside the next turn's wait")
b5._handle(result_event(is_error=False, cost=0.02))   # the live turn's
check("...and returns once the live turn results too",
      b5.wait_for_turn(timeout=1.0) is live_b)


# ---------------------------------------------------------------------------
# §6 — an orphan that never arrives is given up on
# ---------------------------------------------------------------------------
print("\n\033[1m6. a result that never comes does not wedge the bridge\033[0m")

_grace = cli_bridge.ORPHAN_RESULT_GRACE_S
try:
    cli_bridge.ORPHAN_RESULT_GRACE_S = 0.05
    b6, lost_a, live = abandoned_pair()
    check("the abandoned turn is queued", len(b6._orphans), 1)
    time.sleep(0.12)
    mark6 = len(_said)
    b6._handle(result_event(is_error=False, cost=0.03, cache_read=77))
    check("past the grace, the result goes to the live turn",
          (live.cost_usd, live.resulted), (0.03, True))
    check("...the lost turn got nothing", lost_a.resulted, False)
    check("...the bridge is idle rather than a turn behind",
          b6._turn_done.is_set())
    check("...and giving up was said out loud",
          any("giving up on it" in line for line in said_since(mark6)))
finally:
    cli_bridge.ORPHAN_RESULT_GRACE_S = _grace

# restart and process death owe nothing either
b7, _, _ = abandoned_pair()
check("an orphan survives until something clears it", len(b7._orphans), 1)
b7.proc = SimpleNamespace(stdout=iter(()), stdin=FakeStdin(), poll=lambda: 1)
b7._read_stdout()
check("a dead process clears what it owed", b7._orphans, [])


print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
