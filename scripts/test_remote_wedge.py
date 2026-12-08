#!/usr/bin/env python3
"""Can `remote status` and `remote off` ever describe two different sessions?
They could: `taskctl remote status` would say the session is dropped with time
left while `taskctl remote off` said "remote is already off". Both verbs read
one lifecycle — but they
asked it two different questions. `status()` rendered the raw `state` field,
so a window nobody had ticked (a dead session loop, a controller nobody
drives) went on reading live. `off()` went through `end()`, which runs
`_apply_time()` *inside the question* and can therefore take the expiry
transition itself and then report the state it just created as "already
off" — and, separately, returns the same False for a session stranded in
ENDING, where it did nothing at all. That second arm is the wedge: `open()`
refuses ("a remote session is already ending"), `end()` refuses, and the one
verb whose job is to clear it answers "already off" and returns.

This test builds the split directly — no server, no phone, no socket. The
lifecycle is driven by hand into each half-disagreeing shape, the controller
is read and then told to clear it, and the assertion in every case is the
same one: **the two verbs agree, and `off` always ends with nothing held.**

Run:  uv run scripts/test_remote_wedge.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.remote.controller import RemoteController  # noqa: E402
from vori.remote.lifecycle import RemoteLifecycle, State  # noqa: E402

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


def wait_for(pred: Callable[[], bool], timeout: float = 3.0) -> bool:
    """The peer is let go on the remote thread, not in `off()`'s own call —
    `_close_peer` is loop-thread work by design (`_session_loop`'s `finally`
    is the only thing in the controller that closes one). `off()` starting
    that loop is what this file checks; that the loop then finishes is a
    thread hop, and a thread hop is waited for, not assumed."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


def settled(ctl) -> bool:
    """`off` is done when every half has let go — the window AND the peer.
    Waits, because the second half is released a thread hop later."""
    return wait_for(lambda: not ctl.snapshot().live)


class StubPeer:
    """Enough of a MacPeer for `snapshot()` to count it as held. Nothing in
    this file ever calls it — the disagreement IS the peer being here."""

    connected = True
    state_mode = True
    capability: dict = {}

    def close(self) -> None:
        self.connected = False

    def send(self, obj: dict) -> None:
        pass


class StubWake:
    """WakeLock's shape, without spawning caffeinate for a test."""

    def __init__(self) -> None:
        self._reasons: set[str] = set()

    def acquire(self, reason: str) -> None:
        self._reasons.add(reason)

    def release(self, reason: str) -> None:
        self._reasons.discard(reason)

    @property
    def reasons(self) -> frozenset[str]:
        return frozenset(self._reasons)


class StubClient:
    """`_off` calls exactly one thing on the server, and this records it —
    which is how the test can say `off` really went and told the server,
    rather than short-circuiting on local state the way it used to."""

    def __init__(self) -> None:
        self.ends = 0

    def end_session(self):
        self.ends += 1
        return None


def _controller(clock: list, lifecycle: RemoteLifecycle, wakes=None):
    """No base_url: this test is not about the server, and an unset one means
    `open()` cannot be reached by accident. Everything else is the real
    controller — the real `snapshot()`, the real `_off`, the real strings.
    """
    ctl = RemoteController(
        base_url="", secret_path="/dev/null",
        now=lambda: clock[0], lifecycle=lifecycle, wakelock=wakes)
    ctl._client = StubClient()      # `_off`'s one server call, recorded
    return ctl


def test_a_window_nobody_ticks_reads_as_ending_not_as_live(fails: list) -> None:
    """Half one, exactly as observed: the window is DROPPED (the phone
    walked out; the room is held open) and its time runs out while nothing
    drives `tick()` — the session loop is dead, so no one ever will.

    `status()` used to render the raw field here and go on counting down a
    window that had already ended. Now it reads the same snapshot `off()`
    acts on, and both say the same thing.
    """
    print(f"\n{BOLD}the window ran out with nothing ticking it{OFF}\n")
    clock = [1000.0]
    lc = RemoteLifecycle()
    lc.open(now=clock[0], duration_seconds=1800)
    lc.connect(now=clock[0] + 10)
    lc.drop(now=clock[0] + 20)          # the phone walked out
    ctl = _controller(clock, lc)

    check(fails, ctl.status().startswith("remote is dropped — 30 minutes left"),
          "with the window still open, status() reports the countdown",
          f"status() read {ctl.status()!r}")

    clock[0] += 1801                    # ...and its time runs out, unticked
    status = ctl.status()
    check(fails, not status.startswith("remote is dropped"),
          "the window's time runs out with nothing ticking it, and status() "
          "stops reporting it as live",
          f"status() still read {status!r} — the raw state field, "
          f"not the one off() acts on")

    off = ctl.off()
    check(fails, off.ok, "off() succeeds", f"off() returned {off!r}")
    check(fails, "already off" not in off.message,
          "off() does NOT answer 'already off' about a session it was "
          "asked to clear",
          f"off() said {off.message!r}")
    check(fails, ctl.status() == "remote is off",
          "...and status() agrees with it afterwards: nothing is left",
          f"status() read {ctl.status()!r} after off()")
    check(fails, lc.state is State.OFF,
          "the lifecycle itself reaches OFF",
          f"the lifecycle was left in {lc.state}")
    ctl.stop()


def test_a_stranded_ending_is_cleared(fails: list) -> None:
    """Half two, the wedge proper. A phone disconnect (or any end) moved the
    window to ENDING, and the session loop — the only thing that ever runs
    `_finish_end`, and only once — died before it could finish.

    `off()` used to ask `end()`, which answers False for ENDING, and render
    that as "remote is already off" without touching anything. Now ENDING is
    a live shape and off tears it down.
    """
    print(f"\n{BOLD}a session stranded in ENDING{OFF}\n")
    clock = [2000.0]
    lc = RemoteLifecycle()
    lc.open(now=clock[0], duration_seconds=3600)
    lc.connect(now=clock[0] + 5)
    lc.end("phone_disconnect", now=clock[0] + 60)      # ENDING, 54 min left
    ctl = _controller(clock, lc)
    ctl._peer = StubPeer()              # the loop died with the peer in hand

    check(fails, lc.state is State.ENDING,
          "the lifecycle is sitting in ENDING with 54 minutes still on it "
          "(the observed wedge, constructed directly)",
          f"the lifecycle was {lc.state}")
    check(fails, ctl.status() == "remote is ending",
          "status() reports the state that exists, not a live countdown",
          f"status() read {ctl.status()!r}")

    off = ctl.off()
    check(fails, off.ok, "off() reports success on the wedged session",
          f"off() returned {off!r}")
    check(fails, "already off" not in off.message,
          "off() does NOT say 'already off' about a session stranded in "
          "ENDING — the answer that left the wedge unrecoverable",
          f"off() said {off.message!r}")
    check(fails, "stranded in ending" in off.message,
          "...it says what it found and tore down instead",
          f"off() said {off.message!r}, which does not name the ENDING")
    check(fails, ctl._client.ends == 1,
          "off() actually told the server to end the session — the step the "
          "early return used to skip",
          f"the server was called {ctl._client.ends} time(s)")
    check(fails, lc.state is State.OFF,
          "the lifecycle reaches OFF — the transition `_finish_end` never got",
          f"the lifecycle was left in {lc.state}")
    check(fails, settled(ctl),
          "nothing is left held",
          f"still live: {ctl.snapshot()!r}")
    check(fails, ctl.status() == "remote is off",
          "status() agrees: off",
          f"status() read {ctl.status()!r}")
    ctl.stop()


def test_a_shut_window_holding_a_phone_is_not_off(fails: list) -> None:
    """The two halves disagreeing in the other direction: the window says
    OFF — every lifecycle transition ran — while the process still holds the
    phone and the wake assertion. `status()` used to render the window and
    call that "remote is off"; `off()` then said "already off" and left the
    peer object and the assertion held forever.
    """
    print(f"\n{BOLD}a shut window that never let go{OFF}\n")
    clock = [3000.0]
    lc = RemoteLifecycle()              # never opened: the window is OFF
    wakes = StubWake()
    wakes.acquire("remote session")
    ctl = _controller(clock, lc, wakes=wakes)
    ctl._peer = StubPeer()

    status = ctl.status()
    check(fails, status != "remote is off",
          "status() does not claim 'remote is off' while a phone and the "
          "wake assertion are still held",
          f"status() read {status!r} with a peer and the wake lock held")
    check(fails, "off" in status,
          "...and it names the verb that will clear it",
          f"status() read {status!r}")

    off = ctl.off()
    check(fails, off.ok, "off() succeeds", f"off() returned {off!r}")
    check(fails, "already off" not in off.message,
          "off() does not say 'already off' about a session it is still "
          "holding half of",
          f"off() said {off.message!r}")
    check(fails, settled(ctl),
          "the teardown let go of both halves",
          f"still live: {ctl.snapshot()!r}")
    check(fails, wakes.reasons == frozenset(),
          "the wake assertion was released",
          f"the wake lock still holds {sorted(wakes.reasons)}")
    check(fails, ctl.status() == "remote is off",
          "and only now does status() read 'remote is off' — every half "
          "agrees",
          f"status() read {ctl.status()!r}")
    ctl.stop()


def test_already_off_is_said_only_when_every_half_agrees(fails: list) -> None:
    """The one case where "already off" is the true answer: a controller
    that has never opened anything and holds nothing. Both verbs are asked
    in both orders, and they may not contradict each other either way."""
    print(f"\n{BOLD}'already off' is reserved for the real thing{OFF}\n")
    clock = [4000.0]
    ctl = _controller(clock, RemoteLifecycle())

    check(fails, ctl.status() == "remote is off",
          "status() reads off on a controller that never opened",
          f"status() read {ctl.status()!r}")
    off = ctl.off()
    check(fails, off.ok and off.message == "remote is already off",
          "off() says 'already off' — and may, because status() agrees",
          f"off() said {off.message!r}")
    check(fails, ctl.status() == "remote is off",
          "...and it still agrees after off()",
          f"status() read {ctl.status()!r}")

    # The reverse order, on a fresh controller: off first, then status.
    ctl2 = _controller(clock, RemoteLifecycle())
    off2 = ctl2.off()
    check(fails, off2.ok and off2.message == "remote is already off",
          "off()-then-status() on a controller that never opened agrees too",
          f"off() said {off2.message!r}")
    check(fails, ctl2.status() == "remote is off",
          "status() is off",
          f"status() read {ctl2.status()!r}")
    check(fails, "already off" not in ctl2.status(),
          "and neither verb borrows the other's word for it",
          f"status() read {ctl2.status()!r}")
    ctl.stop()
    ctl2.stop()


def test_the_whole_ladder_never_disagrees(fails: list) -> None:
    """Every state of the machine, in order, through one controller — the
    property this file exists for, stated once as a sweep: at no point does
    `status()` claim a session while `off()` says there is nothing to end,
    and after every `off()` nothing is left held and status() says so."""
    print(f"\n{BOLD}every state, one controller, no disagreement{OFF}\n")
    clock = [5000.0]
    lc = RemoteLifecycle()
    ctl = _controller(clock, lc)
    ctl._peer = StubPeer()

    steps = [
        ("never opened", None),
        ("opened, waiting", lambda: lc.open(now=clock[0], duration_seconds=3600)),
        ("a phone attached", lambda: lc.connect(now=clock[0] + 5)),
        ("the phone gone", lambda: lc.drop(now=clock[0] + 10)),
        ("time run out, unticked", lambda: clock.__setitem__(0, clock[0] + 3601)),
        ("a phone back on a shut window", None),
    ]
    for label, step in steps:
        if step is not None:
            step()
        status = ctl.status()
        off = ctl.off()
        agreed = ("already off" not in off.message) or status == "remote is off"
        check(fails, agreed,
              f"{label}: status() and off() agree",
              f"{label}: status() said {status!r} while off() said "
              f"{off.message!r}")
        check(fails, settled(ctl),
              f"{label}: off() left nothing held",
              f"{label}: still live after off(): {ctl.snapshot()!r}")
        check(fails, ctl.status() == "remote is off",
              f"{label}: status() reads off once every half has let go",
              f"{label}: status() read {ctl.status()!r} after off()")

    ctl.stop()


def main() -> int:
    fails: list[str] = []
    test_a_window_nobody_ticks_reads_as_ending_not_as_live(fails)
    test_a_stranded_ending_is_cleared(fails)
    test_a_shut_window_holding_a_phone_is_not_off(fails)
    test_already_off_is_said_only_when_every_half_agrees(fails)
    test_the_whole_ladder_never_disagrees(fails)

    print(f"\n{BOLD}summary{OFF}")
    if fails:
        print()
        for f in fails:
            print(f"  {RED}✗{OFF} {f}")
        print(f"\n  {RED}{len(fails)} failed{OFF}")
        return 1
    print(f"  {GREEN}all checks passed{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
