#!/usr/bin/env python3
"""Does the remote session's own state machine ever lie about what state it
is in?

remote-build-plan.md remote/6: `vori/remote/lifecycle.py` is pure — no I/O,
no thread, no clock of its own — specifically so every transition in
`OFF -> WAITING -> CONNECTED <-> DROPPED -> ENDING -> OFF` can be driven
exactly, on a fake clock, without a socket or a real two minutes anywhere in
the room. That is the whole value of the file, and this is the test that
cashes it in: every named transition, both timeouts, the one-session refusal,
and the leading-zero passcode wire §2.1 requires.

Run:  uv run scripts/test_remote_lifecycle.py
"""
from __future__ import annotations

import itertools
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.remote.lifecycle import (  # noqa: E402
    RemoteLifecycle, SessionAlreadyActive, State,
)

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


def test_full_lifecycle(fails: list) -> None:
    """The whole happy chain, once, with every intermediate state read back:
    open, a fresh pairing, connect, drop, silent re-pair, a deliberate end,
    close."""
    m = RemoteLifecycle()
    check(fails, m.state is State.OFF,
          "starts OFF",
          f"starts {m.state} instead of OFF")

    pairing = m.open(now=0.0, duration_seconds=1800)
    check(fails, m.state is State.WAITING,
          "open() moves OFF -> WAITING",
          f"open() left state at {m.state}")
    check(fails, pairing.token == m.token and pairing.passcode == m.passcode,
          "open() returns the same credential it stores",
          "the returned Pairing disagrees with the instance's own fields")
    check(fails, pairing.expires_at == 1800.0,
          "expires_at is now + duration",
          f"expires_at was {pairing.expires_at}, wanted 1800.0")

    check(fails, m.connect(now=5.0) is True,
          "connect() moves WAITING -> CONNECTED",
          "connect() from WAITING was refused")
    check(fails, m.state is State.CONNECTED, "state reads CONNECTED",
          f"state reads {m.state} after connect()")

    check(fails, m.drop(now=10.0) is True,
          "drop() moves CONNECTED -> DROPPED",
          "drop() from CONNECTED was refused")
    check(fails, m.state is State.DROPPED, "state reads DROPPED",
          f"state reads {m.state} after drop()")
    check(fails, m.token is not None and m.passcode is not None,
          "the credential survives a drop — nothing to re-pair with otherwise",
          "drop() cleared the credential")

    check(fails, m.connect(now=15.0) is True,
          "a silent re-pair moves DROPPED -> CONNECTED",
          "connect() from DROPPED (the re-pair case) was refused")
    check(fails, m.state is State.CONNECTED, "state reads CONNECTED again",
          f"state reads {m.state} after re-pair")

    check(fails, m.end("takeover", now=20.0) is True,
          "end() moves CONNECTED -> ENDING",
          "end() from CONNECTED was refused")
    check(fails, m.state is State.ENDING and m.end_reason == "takeover",
          "state and reason both read the end() call",
          f"state={m.state} reason={m.end_reason!r} after end('takeover')")
    check(fails, m.token is not None,
          "the credential is still readable during ENDING — the controller "
          "needs it to tell the server which session to invalidate",
          "the credential was wiped before close()")

    check(fails, m.close(now=21.0) is True,
          "close() moves ENDING -> OFF",
          "close() from ENDING was refused")
    check(fails, m.state is State.OFF, "state reads OFF",
          f"state reads {m.state} after close()")
    check(fails, m.token is None and m.passcode is None,
          "close() wipes the credential — it must not survive into the "
          "next open()",
          "close() left a stale token/passcode behind")
    check(fails, m.end_reason == "takeover",
          "end_reason survives close() for one more read (the fact of why, "
          "never the token, is what a caller may want to note)",
          "close() erased end_reason")


def test_illegal_transitions_are_refused(fails: list) -> None:
    """Every mutator, called from a state it doesn't apply to, changes
    nothing and says so by returning False — never an exception, since these
    are ordinary races (a stray ICE callback after teardown), not programmer
    error."""
    m = RemoteLifecycle()
    check(fails, m.connect(now=0.0) is False,
          "connect() from OFF is refused",
          "connect() from OFF was accepted")
    check(fails, m.drop(now=0.0) is False,
          "drop() from OFF is refused",
          "drop() from OFF was accepted")
    check(fails, m.end("takeover", now=0.0) is False,
          "end() from OFF is refused",
          "end() from OFF was accepted")
    check(fails, m.close(now=0.0) is False,
          "close() from OFF is refused",
          "close() from OFF was accepted")

    m.open(now=0.0, duration_seconds=1800)
    check(fails, m.drop(now=1.0) is False,
          "drop() from WAITING (nobody connected yet) is refused",
          "drop() from WAITING was accepted")
    check(fails, m.close(now=1.0) is False,
          "close() from WAITING is refused — only ENDING closes",
          "close() from WAITING was accepted")
    check(fails, m.state is State.WAITING,
          "none of the refused calls above moved state off WAITING",
          f"a refused call still left state at {m.state}")


def test_second_open_refusal(fails: list) -> None:
    """Spec §4.3: a second open while a session is live errors out — it
    never replaces the first. Checked from WAITING, CONNECTED and ENDING:
    the refusal is "not OFF", not "not WAITING"."""
    m = RemoteLifecycle()
    m.open(now=0.0, duration_seconds=1800)
    first_token = m.token
    try:
        m.open(now=1.0, duration_seconds=1800)
        bad(fails, "a second open() while WAITING was silently accepted")
    except SessionAlreadyActive:
        ok("a second open() while WAITING raises SessionAlreadyActive")
    check(fails, m.token == first_token,
          "the refused open() left the original credential untouched",
          "the refused open() replaced the credential anyway")

    m.connect(now=2.0)
    try:
        m.open(now=3.0, duration_seconds=900)
        bad(fails, "open() while CONNECTED was silently accepted")
    except SessionAlreadyActive:
        ok("open() while CONNECTED also raises SessionAlreadyActive")

    m.end("takeover", now=4.0)
    try:
        m.open(now=5.0, duration_seconds=900)
        bad(fails, "open() while ENDING was silently accepted")
    except SessionAlreadyActive:
        ok("open() while ENDING also raises SessionAlreadyActive — the old "
           "session isn't gone until close()")


def test_expiry(fails: list) -> None:
    """Duration is the security bound (ruling 4) — it must end the session
    on its own, on a fake clock, whether anyone is connected or not."""
    m = RemoteLifecycle()
    m.open(now=0.0, duration_seconds=100)
    check(fails, m.tick(now=50.0) is False,
          "tick() before expiry changes nothing",
          "tick() before expiry moved state anyway")
    check(fails, m.state is State.WAITING,
          "still WAITING at t=50 of a 100s session",
          f"state is {m.state} at t=50, expected WAITING")
    check(fails, m.tick(now=100.0) is True,
          "tick() at the expiry instant fires",
          "tick() at exactly expires_at did not fire")
    check(fails, m.state is State.ENDING and m.end_reason == "duration_expired",
          "expiry lands in ENDING with reason duration_expired",
          f"state={m.state} reason={m.end_reason!r} after expiry")

    m2 = RemoteLifecycle()
    m2.open(now=0.0, duration_seconds=100)
    m2.connect(now=1.0)
    check(fails, m2.tick(now=100.0) is True and m2.state is State.ENDING,
          "expiry also fires while CONNECTED, not just while WAITING",
          f"expiry while CONNECTED left state at {m2.state}")

    m3 = RemoteLifecycle()
    m3.open(now=0.0, duration_seconds=100)
    check(fails, m3.connect(now=100.0) is False,
          "a connect() arriving exactly at expiry loses the race — expiry "
          "wins, never the other way round",
          "connect() at the expiry instant was accepted anyway")
    check(fails, m3.state is State.ENDING,
          "the losing connect() still applied the expiry as a side effect "
          "(every mutator ticks time first)",
          f"state is {m3.state}, expected ENDING")


def test_unclaimed_timeout(fails: list) -> None:
    """Spec §5.2: a QR nobody scans dies on its own ~2 minutes after open(),
    well inside even the shortest legal duration (30 min, ruling 4)."""
    m = RemoteLifecycle(unclaimed_timeout_s=120.0)
    m.open(now=0.0, duration_seconds=1800)
    check(fails, m.tick(now=119.0) is False,
          "no timeout one second early",
          "the unclaimed timeout fired early")
    check(fails, m.tick(now=120.0) is True,
          "the unclaimed timeout fires at 120s",
          "the unclaimed timeout did not fire at 120s")
    check(fails, m.state is State.ENDING and m.end_reason == "unclaimed_timeout",
          "unclaimed timeout lands in ENDING with reason unclaimed_timeout",
          f"state={m.state} reason={m.end_reason!r} after the unclaimed timeout")

    m2 = RemoteLifecycle(unclaimed_timeout_s=120.0)
    m2.open(now=0.0, duration_seconds=1800)
    m2.connect(now=60.0)
    check(fails, m2.tick(now=200.0) is False,
          "once connected, the unclaimed timeout no longer applies — a real "
          "session that outlives 2 minutes must not be killed by it",
          "a CONNECTED session was ended by the unclaimed-QR timeout")
    check(fails, m2.state is State.CONNECTED,
          "still CONNECTED well past the unclaimed deadline",
          f"state is {m2.state}, expected CONNECTED")


def test_extend(fails: list) -> None:
    """The live-testing gap: `open()` refuses outright once a
    session is live (spec §4.3), so a walk mid-session needs a different
    door — `extend()` pushes `expires_at` out without touching the token,
    the passcode, or the state, from WAITING, CONNECTED and DROPPED alike.
    OFF and ENDING have nothing live to extend and are refused."""
    m = RemoteLifecycle()
    pairing = m.open(now=0.0, duration_seconds=1800)
    check(fails, m.extend(now=10.0, duration_seconds=3600) is True,
          "extend() succeeds from WAITING",
          "extend() from WAITING was refused")
    check(fails, m.expires_at == 3610.0,
          "extend() resets expires_at to now + the new duration",
          f"expires_at is {m.expires_at}, wanted 3610.0")
    check(fails, m.token == pairing.token and m.passcode == pairing.passcode,
          "extend() leaves the credential untouched — no re-pair forced",
          "extend() changed the token or passcode")
    check(fails, m.state is State.WAITING,
          "extend() does not change state",
          f"extend() left state at {m.state}")

    m.connect(now=20.0)
    check(fails, m.extend(now=30.0, duration_seconds=7200) is True,
          "extend() succeeds from CONNECTED — the case that matters: a "
          "live peer must not be torn down just to buy more time",
          "extend() from CONNECTED was refused")
    check(fails, m.state is State.CONNECTED,
          "extend() from CONNECTED leaves the peer's state untouched",
          f"extend() left state at {m.state}")
    check(fails, m.expires_at == 7230.0,
          "extend() from CONNECTED still resets expires_at to now + duration",
          f"expires_at is {m.expires_at}, wanted 7230.0")

    m.drop(now=40.0)
    check(fails, m.extend(now=50.0, duration_seconds=1800) is True,
          "extend() succeeds from DROPPED too — still waiting on a silent "
          "re-pair, not gone",
          "extend() from DROPPED was refused")
    check(fails, m.state is State.DROPPED,
          "extend() from DROPPED leaves state at DROPPED",
          f"extend() left state at {m.state}")

    m2 = RemoteLifecycle()
    check(fails, m2.extend(now=0.0, duration_seconds=1800) is False,
          "extend() from OFF is refused — nothing live to extend",
          "extend() from OFF was accepted")
    check(fails, m2.state is State.OFF,
          "the refused extend() from OFF leaves state at OFF",
          f"state is {m2.state} after a refused extend()")

    m3 = RemoteLifecycle()
    m3.open(now=0.0, duration_seconds=1800)
    m3.end("takeover", now=1.0)
    check(fails, m3.extend(now=2.0, duration_seconds=1800) is False,
          "extend() from ENDING is refused — the session is already on its "
          "way out",
          "extend() from ENDING was accepted")

    m4 = RemoteLifecycle()
    m4.open(now=0.0, duration_seconds=100)
    check(fails, m4.extend(now=100.0, duration_seconds=1800) is False,
          "an extend() arriving exactly at the old expiry loses the race, "
          "same as connect() — expiry is applied first, every call",
          "extend() at the expiry instant revived an already-expired session")
    check(fails, m4.state is State.ENDING,
          "the losing extend() still applied the expiry as a side effect",
          f"state is {m4.state}, expected ENDING")


def test_rotate_and_commit_pairing(fails: list) -> None:
    """The relay-forgot recovery, Astra H3 (security-fix plan §2): when the
    relay loses a live session, `_reregister` gives it back under a FRESH
    token and passcode — the old ones must not work again, or any copy of
    the QR taken earlier in the window is a way back in. The candidate is
    offered first and committed only once the relay has taken it; the
    session's own state is never touched."""
    seq = itertools.count(1)
    codes = itertools.count(111111, 111111)
    m = RemoteLifecycle(unclaimed_timeout_s=120.0,
                        token_source=lambda: f"tok-{next(seq)}",
                        passcode_source=lambda: next(codes))
    pairing = m.open(now=0.0, duration_seconds=1800)
    m.connect(now=10.0)
    check(fails, m.pairing_visible(now=11.0) is None,
          "CONNECTED shows no pairing before anything re-arms one",
          "a freshly-connected session showed a pairing nobody asked for")

    fresh = m.rotate_pairing(now=20.0)
    check(fails, fresh is not None
          and fresh.token != pairing.token and fresh.passcode != pairing.passcode,
          "rotate_pairing() offers a token AND passcode unlike the live ones",
          f"rotate_pairing() offered {fresh!r} against the original {pairing!r}")
    check(fails, fresh is not None and fresh.expires_at == pairing.expires_at,
          "with the window's own expiry, not a fresh one",
          "rotate_pairing() moved the expiry")
    check(fails, m.token == pairing.token and m.pairing_visible(now=21.0) is None,
          "offering is not committing — the lifecycle still holds the old "
          "pairing and shows nothing",
          "rotate_pairing() changed the lifecycle before the relay took it")

    # A candidate the relay refused is simply dropped; the next attempt
    # mints another.
    fresh2 = m.rotate_pairing(now=50.0)
    assert fresh2 is not None
    check(fails, m.commit_pairing(fresh2, now=51.0) is True,
          "commit_pairing() succeeds from CONNECTED",
          "commit_pairing() was refused from CONNECTED")
    check(fails, m.state is State.CONNECTED,
          "state is untouched — CONNECTED stays CONNECTED, never WAITING",
          f"commit_pairing() moved state to {m.state}")
    shown = m.pairing_visible(now=52.0)
    check(fails, shown is not None
          and shown.token == fresh2.token and shown.passcode == fresh2.passcode
          and shown.token != pairing.token and shown.passcode != pairing.passcode,
          "the screen shows the NEW pairing — never the original one again",
          f"pairing_visible() returned {shown!r}")

    check(fails, m.pairing_visible(now=51.0 + 120.0) is None,
          "the re-armed window has its own 120s unclaimed timeout",
          "a re-armed pairing stayed visible past its own unclaimed deadline")
    check(fails, m.state is State.CONNECTED,
          "and letting that window lapse still never ends the session",
          f"state is {m.state} after the re-armed window lapsed")

    m.drop(now=200.0)
    again = m.rotate_pairing(now=201.0)
    check(fails, again is not None and m.commit_pairing(again, now=201.0),
          "rotate and commit also work from DROPPED",
          "rotate/commit was refused from DROPPED")
    check(fails, m.connect(now=203.0) is True,
          "a phone that scans it reconnects normally",
          "connect() refused a re-pair after commit_pairing()")
    check(fails, m.pairing_visible(now=204.0) is None,
          "connect() clears the re-armed deadline — the QR is gone again "
          "once someone is in",
          "the pairing stayed visible after a successful re-pair")

    # WAITING: the relay forgot a session nobody had scanned yet. Its QR is
    # dead until the relay holds whatever it shows, so it rotates too — but
    # the unclaimed deadline stays where open() put it.
    w = RemoteLifecycle(unclaimed_timeout_s=120.0)
    first = w.open(now=0.0, duration_seconds=1800)
    cand = w.rotate_pairing(now=100.0)
    check(fails, cand is not None and w.commit_pairing(cand, now=100.0),
          "WAITING rotates and commits too",
          "WAITING refused to rotate — its QR would stay dead")
    shown = w.pairing_visible(now=101.0)
    check(fails, shown is not None and shown.token != first.token,
          "and shows the new code",
          f"WAITING still shows {shown!r}")
    check(fails, w.pairing_visible(now=120.0) is None and w.state is State.WAITING,
          "without extending its original couple of unclaimed minutes",
          "a rotation in WAITING kept the unscanned QR up past its deadline")

    m2 = RemoteLifecycle()
    check(fails, m2.rotate_pairing(now=0.0) is None,
          "rotate_pairing() refuses from OFF — nothing live",
          "rotate_pairing() offered a pairing from OFF")
    m2.open(now=0.0, duration_seconds=1800)
    cand2 = m2.rotate_pairing(now=1.0)
    m2.end("takeover", now=2.0)
    check(fails, m2.rotate_pairing(now=3.0) is None,
          "rotate_pairing() refuses from ENDING",
          "rotate_pairing() offered a pairing from ENDING")
    check(fails, cand2 is not None and m2.commit_pairing(cand2, now=3.0) is False
          and m2.token != cand2.token,
          "and a candidate cannot be committed into an ending session",
          "commit_pairing() adopted a pairing into ENDING")


def test_passcode_leading_zero(fails: list) -> None:
    """Wire §2.1: the passcode is a 6-digit STRING; a leading zero must
    survive formatting. Injected passcode_source drives the exact case that
    a real `secrets.randbelow` call would only hit 1-in-10 of the time."""
    m = RemoteLifecycle(passcode_source=lambda: 213)
    pairing = m.open(now=0.0, duration_seconds=1800)
    check(fails, pairing.passcode == "000213",
          "passcode 213 renders as the six-character string '000213'",
          f"passcode rendered as {pairing.passcode!r}, expected '000213'")
    check(fails, isinstance(pairing.passcode, str),
          "passcode is a str, not an int — the leading zero has nowhere to "
          "survive on the wire otherwise",
          f"passcode is a {type(pairing.passcode).__name__}")

    m2 = RemoteLifecycle(passcode_source=lambda: 999999)
    pairing2 = m2.open(now=0.0, duration_seconds=1800)
    check(fails, pairing2.passcode == "999999",
          "the top of the range renders with no truncation",
          f"passcode rendered as {pairing2.passcode!r}, expected '999999'")


def test_token_never_printed(fails: list) -> None:
    """The load-bearing constraint: the token must never
    reach a log file. This module can't prove what callers do with `.token`,
    but it can prove it never writes one anywhere itself — grep its own
    source for the write primitives that would make that possible."""
    src = Path(__file__).resolve().parent.parent / "vori" / "remote" / "lifecycle.py"
    text = src.read_text()
    # Deliberately excludes "open(" — the module's own state-machine method
    # is named that, and a substring match can't tell it apart from a file
    # write. The other four are unambiguous and cover every way this module
    # could put a byte on disk.
    banned = ["print(", "logging.", "ui.event", ".write("]
    hits = [b for b in banned if b in text]
    check(fails, not hits,
          "lifecycle.py contains no logging/printing primitive",
          f"lifecycle.py contains {hits} — a path for the token to reach disk")


def main() -> int:
    fails: list = []
    test_full_lifecycle(fails)
    test_illegal_transitions_are_refused(fails)
    test_second_open_refusal(fails)
    test_expiry(fails)
    test_extend(fails)
    test_unclaimed_timeout(fails)
    test_rotate_and_commit_pairing(fails)
    test_passcode_leading_zero(fails)
    test_token_never_printed(fails)

    print(f"\n{BOLD}summary{OFF}")
    if fails:
        print()
        for f in fails:
            print(f"  {RED}✗{OFF} {f}")
        return 1
    print(f"  {BOLD}every transition lands where the plan says it does{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
