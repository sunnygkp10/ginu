#!/usr/bin/env python3
"""A remote window lasts as long as the Mac says it does — on the relay too.
The relay refused a 12 h open (its host row caps a session at four), a 1 h
open went through, and `remote extend 12h` then answered as though twelve hours
were left without asking the relay anything. The relay expired the
session at one hour. The Mac's re-register then asked for the full local
remainder, over the cap again and again, and said nothing
until it finally blamed a relay restart that never happened. The phone,
away from the desk, was locked out for the day.

Each case is stated as what a person would see, against the real
`RemoteController` and the in-process `FakeServer`, with the fake's host
row and extend route set the way the Prod relay's are (or aren't):
1. An extend reaches the relay: the relay's own deadline moves, and the
   Mac's countdown is the relay's.
2. An extend past the host's cap is refused, names the cap, says when the
   session really ends, and moves nothing — on either side.
3. An older relay without the extend route: refused honestly, nothing moves
   locally. (The Mac-only extension is exactly bug.)
4. An open past the cap says what the cap is, not the bare code.
5. A relay that has lost the session and definitively won't take it back
   ends the session, says so, and stops counting down hours of a window
   no phone can reach.
6. Which re-register refusals are worth retrying at all.
7. The conversation line for that ending is words, not a code.

Run:  uv run scripts/test_remote_extend.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_remote_hold as hold  # noqa: E402  (sets the log path, the stubs)

from vori.remote import rtc as rtc_module  # noqa: E402
from vori.remote.client import RemoteClientError  # noqa: E402
from vori.session import _remote_end_line  # noqa: E402

BOLD, OFF = hold.BOLD, hold.OFF
check, wait_for = hold.check, hold.wait_for

HOUR = 3600


def run(fn, duration_s: int = HOUR) -> None:
    hold.StubPeer.built.clear()
    real = rtc_module.MacPeer
    rtc_module.MacPeer = hold.StubPeer  # type: ignore[assignment]
    h = hold.Harness(duration_s=duration_s)
    try:
        fn(h)
    finally:
        rtc_module.MacPeer = real       # type: ignore[assignment]
        h.stop()


def near(value: int | None, want: int, slack: int = 5) -> bool:
    return value is not None and abs(value - want) <= slack


# -- 1 -----------------------------------------------------------------------


def test_extend_reaches_the_relay(h: hold.Harness) -> None:
    print(f"\n{BOLD}an extend moves the relay's deadline, not just the Mac's{OFF}\n")
    h.server.set_host_limits(max_session_seconds=4 * HOUR)
    h.open()
    phone = hold.Phone(h.server.base_url)
    assert phone.pair(h.pairing.token, h.pairing.passcode)
    h.connect_phone(phone, "offer-1")

    result = h.controller.extend(4 * HOUR)
    check(result.ok, f"the extend is accepted — {result.message!r}",
          f"an extend within the cap was refused — {result.message!r}")
    check("4 hours" in result.message and "until" in result.message,
          "and says how long and until when",
          f"the reply doesn't say how long or until when — {result.message!r}")
    check(near(h.server.session_remaining(), 4 * HOUR),
          f"the relay itself now holds four hours ({h.server.session_remaining()}s)",
          f"the relay still holds its old deadline ({h.server.session_remaining()}s) "
          f"— the extension only happened on the Mac")
    status = h.controller.status()
    check("4 hours" in status, f"the Mac's countdown agrees — {status!r}",
          f"the Mac's countdown disagrees with the relay — {status!r}")
    check(h.controller.indicator() == "connected",
          "and the phone on the other end never noticed",
          "extending disturbed the connected phone")
    check(phone.rejoin(), "the phone's credential still works afterwards",
          "the extension broke the phone's credential")


# -- 2 -----------------------------------------------------------------------


def test_extend_past_the_cap(h: hold.Harness) -> None:
    print(f"\n{BOLD}an extend past the relay's cap is refused, with the real numbers{OFF}\n")
    h.server.set_host_limits(max_session_seconds=4 * HOUR)
    h.open()

    result = h.controller.extend(12 * HOUR)
    check(not result.ok, "twelve hours on a four-hour relay is refused",
          f"the Mac accepted twelve hours the relay will never honour — {result.message!r}")
    check("at most 4 hours" in result.message,
          f"and the refusal names the cap — {result.message!r}",
          f"the refusal doesn't say what the relay allows — {result.message!r}")
    check("1 hour left" in result.message and "until" in result.message,
          "and says when the session really ends",
          f"the refusal doesn't say when the session ends — {result.message!r}")
    status = h.controller.status()
    check("1 hour" in status, f"the Mac still counts down the real hour — {status!r}",
          f"the Mac's window moved anyway — {status!r}")
    check(near(h.server.session_remaining(), HOUR),
          "and so does the relay", "the relay's deadline moved on a refusal")


# -- 3 -----------------------------------------------------------------------


def test_relay_without_extend(h: hold.Harness) -> None:
    print(f"\n{BOLD}a relay that can't extend gets an honest no, not a Mac-only yes{OFF}\n")
    h.server.set_host_limits(supports_extend=False)
    h.open()

    result = h.controller.extend(2 * HOUR)
    check(not result.ok, "the extend is refused",
          f"the Mac extended a session the relay knows nothing about — {result.message!r}")
    check("can't extend" in result.message and "1 hour left" in result.message,
          f"and says why, and when it really ends — {result.message!r}",
          f"the refusal doesn't explain itself — {result.message!r}")
    status = h.controller.status()
    check("1 hour" in status, f"the Mac's countdown didn't move — {status!r}",
          f"the Mac's countdown moved without the relay — {status!r}")


# -- 4 -----------------------------------------------------------------------


def test_open_past_the_cap(h: hold.Harness) -> None:
    print(f"\n{BOLD}an open past the cap says what the cap is{OFF}\n")
    h.server.set_host_limits(max_session_seconds=4 * HOUR)
    result = h.controller.open(12 * HOUR)
    check(not result.ok, "twelve hours is refused", "the open went through past the cap")
    check("at most 4 hours" in result.message and "12 hours" in result.message,
          f"in words, with both numbers — {result.message!r}",
          f"the refusal is a bare code — {result.message!r}")
    check(h.controller.status() == "remote is off", "and nothing is left open",
          f"a refused open left state behind — {h.controller.status()!r}")


# -- 5 -----------------------------------------------------------------------


def test_relay_refuses_to_take_it_back(h: hold.Harness) -> None:
    print(f"\n{BOLD}a relay that won't take a lost session back ends it, out loud{OFF}\n")
    ended: list[str] = []
    h.controller.on_session_end = ended.append
    h.open()        # 8 h on a relay with no cap yet

    # The host's cap comes down to one hour and the relay loses the session:
    # every re-register now asks for more than the relay will ever grant —
    # the shape, where the Mac asked 804 times.
    h.server.set_host_limits(max_session_seconds=HOUR)
    h.server.forget_session()

    check(wait_for(lambda: h.controller.status().startswith("remote is off"), timeout=8.0),
          f"the Mac stops showing time left — {h.controller.status()!r}",
          f"the Mac still counts down a session no phone can reach — "
          f"{h.controller.status()!r}")
    check("relay lost" in h.controller.status(),
          "and its status says why",
          f"the status doesn't say the relay lost it — {h.controller.status()!r}")
    check(wait_for(lambda: ended == ["relay_lost"], timeout=3.0),
          "the session is told it ended, and why",
          f"the session's end hook saw {ended!r}")
    time.sleep(0.3)
    rows = [r for r in hold.log_rows() if r.get("event") == "session_reregistered"
            and r.get("message") == "max_session_seconds"]
    check(len(rows) == 1, "one refused re-register, not one every 30 s",
          f"{len(rows)} refused re-registers")


# -- 6 -----------------------------------------------------------------------


def test_which_refusals_retry() -> None:
    from vori.remote.controller import _reregister_may_retry
    print(f"\n{BOLD}only a refusal that can lift by itself is retried{OFF}\n")
    for status, want in ((None, True), (429, True), (500, True), (503, True),
                         (400, False), (401, False), (403, False), (409, False)):
        got = _reregister_may_retry(RemoteClientError(status=status, message="x"))
        check(got is want, f"{status}: {'retry' if want else 'final'}",
              f"{status} was treated as {'retryable' if got else 'final'}")


# -- 7 -----------------------------------------------------------------------


def test_end_line_is_words() -> None:
    print(f"\n{BOLD}the relay_lost ending reads as words{OFF}\n")
    line = _remote_end_line("relay_lost")
    check("relay_lost" not in line and "no phone could reach it" in line
          and "Open a new one" in line,
          f"{line.strip()!r}", f"the ending is a bare code — {line!r}")
    check(_remote_end_line("expired") == "   remote session ended (expired)",
          "every other reason keeps its old line",
          f"another reason's line changed — {_remote_end_line('expired')!r}")


def main() -> int:
    print(f"{BOLD}remote: the window lasts as long as the Mac says{OFF}")
    for fn in (test_extend_reaches_the_relay, test_extend_past_the_cap,
               test_relay_without_extend, test_open_past_the_cap):
        run(fn)
    run(test_relay_refuses_to_take_it_back, duration_s=8 * HOUR)
    test_which_refusals_retry()
    test_end_line_is_words()
    print()
    if hold._fails:
        print(f"\033[31m{BOLD}{len(hold._fails)} failed{OFF}")
        for f in hold._fails:
            print(f"  · {f}")
        return 1
    print(f"\033[32m{BOLD}all good{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
