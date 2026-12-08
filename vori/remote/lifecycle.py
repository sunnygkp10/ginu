"""The remote session's own state, decided nowhere near a socket.

remote-build-plan.md remote/6: one session's shape — `OFF -> WAITING ->
CONNECTED <-> DROPPED -> ENDING -> OFF` — with no I/O, no thread and no
clock of its own. Every method takes `now` from the caller (the controller's
event loop, or a test) instead of reading the wall clock, for the same
reason the rest of this codebase separates duration math from `time.time()`
(`clock.py`): a state machine that reads its own clock cannot be driven
deterministically through an expiry in a test, and a real session's poll
loop already has a `now` to hand it.

Holding the token and passcode here rather than logging them anywhere is not
an oversight — it is the whole point of this file's shape. The rule: the
pairing token never reaches any log file, the transcript included. This module
has no
print statement, no debug-line call, no file handle anywhere in it — the
simplest possible proof that a credential it holds cannot leak into one.
Every caller that reads `.token`/`.passcode` off this object inherits that
obligation — keep them off anything that gets written to disk.

Duration bounds (30 min - 12 h, ruling 4) are not this module's job: they
are the security bound on the credential's lifetime, enforced once, by
`remote/9`'s duration parser, before a value ever reaches `open()`. This
file trusts the `duration_seconds` it is given, the same way it trusts its
caller not to invent a `now` that runs backwards.
"""
from __future__ import annotations

import enum
import secrets
from dataclasses import dataclass
from typing import Callable

# Spec §5.2: the QR "vanishes ... after a couple of minutes unclaimed" — a
# session nobody scanned is not the same failure as a session that ran out,
# but both end the same way here (through ENDING, so the server-side
# credential still dies with an `/api/session/end` call).
UNCLAIMED_TIMEOUT_S = 120.0


class State(enum.Enum):
    OFF = "off"
    WAITING = "waiting"
    CONNECTED = "connected"
    DROPPED = "dropped"
    ENDING = "ending"


class SessionAlreadyActive(Exception):
    """`open()` while a session is already live. Spec §4.3: error out, never
    replace — this is what makes silent replacement impossible to write by
    accident; a caller cannot get past this without deciding what to do."""


@dataclass(frozen=True)
class Pairing:
    """What `open()` hands back — everything the QR and the passcode line
    need, and nothing that should outlive the session in a log line."""

    token: str
    passcode: str
    expires_at: float


@dataclass(frozen=True)
class Window:
    """The window's bookkeeping as of one `now`, with time already applied.

    `snapshot()` builds one of these and never mutates anything; `state` is
    what `self.state` *would read* if the pending transition had been taken.
    That is the point of it existing at all: before this, `state` was read
    raw by one caller and after `_apply_time` by another, and the two
    answers could differ by a whole session's worth of meaning. A caller
    asking "is there a window open" was reading a field; a caller asking
    whether there was anything left to end was reading a field that had just
    been moved by the question. One reading, both questions.

    `live` is the window half of the answer and only that half — the
    controller adds what it holds on top (a peer, the wake assertion) and
    the two together are what "a session exists" means.
    """

    state: State
    end_reason: str | None
    expires_at: float | None
    remaining_s: int
    live: bool


class RemoteLifecycle:
    """One session's worth of state. One instance per live session; the
    controller (remote/9) owns it and reopens a fresh instance, or resets
    this one via `open()` after `close()`, per session.

    `token_source`/`passcode_source` exist for the same reason `now` is a
    parameter rather than a read of the wall clock: a test that wants a
    specific passcode (to check the leading-zero case, wire §2.1) should not
    have to monkeypatch `secrets`.
    """

    def __init__(
        self,
        *,
        unclaimed_timeout_s: float = UNCLAIMED_TIMEOUT_S,
        token_source: Callable[[], str] = lambda: secrets.token_urlsafe(24),
        passcode_source: Callable[[], int] = lambda: secrets.randbelow(1_000_000),
    ) -> None:
        self._unclaimed_timeout_s = unclaimed_timeout_s
        self._token_source = token_source
        self._passcode_source = passcode_source

        self.state = State.OFF
        self.token: str | None = None
        self.passcode: str | None = None
        self.expires_at: float | None = None
        self.end_reason: str | None = None
        self._unclaimed_deadline: float | None = None

    # -- the one external entry point that can refuse ------------------------

    def open(self, now: float, duration_seconds: float) -> Pairing:
        """Register a new session. Refuses — does not replace — a live one."""
        if self.state is not State.OFF:
            raise SessionAlreadyActive(
                f"a remote session is already {self.state.value}")
        self.token = self._token_source()
        self.passcode = f"{self._passcode_source():06d}"
        self.expires_at = now + duration_seconds
        self._unclaimed_deadline = now + self._unclaimed_timeout_s
        self.end_reason = None
        self.state = State.WAITING
        return Pairing(self.token, self.passcode, self.expires_at)

    # -- events the transport layer reports -----------------------------------

    def connect(self, now: float) -> bool:
        """The phone's data channel came up — first pairing (from WAITING)
        or a silent re-pair after a drop (from DROPPED). False and no
        change from any other state, including a state `_apply_time` just
        moved us out of (an offer that lands the instant duration expires
        loses to the expiry, never the other way round)."""
        self._apply_time(now)
        if self.state not in (State.WAITING, State.DROPPED):
            return False
        self.state = State.CONNECTED
        self._unclaimed_deadline = None
        return True

    def extend(self, now: float, duration_seconds: float) -> bool:
        """Push the expiry out without touching the token, the passcode, the
        peer, or the state — the top-up `remote extend` reaches for while a
        session is WAITING/CONNECTED/DROPPED, so a live phone never gets torn
        down and re-paired just to buy more time. False (no-op) from OFF or
        ENDING — nothing live there to extend; the caller wants `open()`
        instead. `_apply_time` runs first so a duration that already expired
        the instant this is called reads as ENDING, never silently revived."""
        self._apply_time(now)
        if self.state in (State.OFF, State.ENDING):
            return False
        self.expires_at = now + duration_seconds
        return True

    def drop(self, now: float) -> bool:
        """ICE went `disconnected`/`failed`. The transport stays adopted
        (remote/2's concern, not this file's) — only the state reflects that
        nobody is currently on the other end."""
        self._apply_time(now)
        if self.state is not State.CONNECTED:
            return False
        self.state = State.DROPPED
        return True

    def rotate_pairing(self, now: float) -> Pairing | None:
        """A fresh token and passcode for a live session whose relay record
        is gone — offered, NOT committed.

        Astra H3 (security-fix plan §2): `_reregister` used to re-open the
        relay under the SAME token and passcode, so a QR or passcode copied
        at any point in the window — a photo of the screen, a shoulder —
        became a working way in again every time the relay forgot the
        session. The relay has lost the device binding; the secrets that
        led to it die with it. The controller registers this candidate with
        the relay first and only then `commit_pairing`s it, so a refused or
        unanswered re-register leaves this object exactly as it was and the
        next attempt mints another. WAITING rotates too: the relay forgot
        that session just the same, and the QR on screen is dead until the
        relay holds whatever it shows. None from OFF/ENDING: nothing live.
        """
        self._apply_time(now)
        if self.state not in (State.WAITING, State.CONNECTED, State.DROPPED):
            return None
        return Pairing(self._token_source(), f"{self._passcode_source():06d}",
                       self.expires_at)

    def commit_pairing(self, pairing: Pairing, now: float) -> bool:
        """Adopt a `rotate_pairing` candidate the relay has accepted, and
        make it showable: re-arming `_unclaimed_deadline` — the same field
        `open()` sets and `connect()` clears — is what makes
        `pairing_visible()` show it.

        Deliberately does NOT move `state` to WAITING and never will:
        `indicator()` reads `state` to tell "nobody has ever paired" from
        "connected"/"dropped", and a session a phone was mid-call on a
        moment ago is not the first of those. The expiry is not moved
        either — a re-register hands back the time the window has left,
        never a fresh one.

        From WAITING the secrets swap but the unclaimed deadline stays where
        `open()` put it: that QR was already showing, and a relay that keeps
        forgetting must not keep an unscanned window alive past its couple
        of minutes (spec §5.2). False (nothing changed) from OFF/ENDING.
        """
        self._apply_time(now)
        if self.state not in (State.WAITING, State.CONNECTED, State.DROPPED):
            return False
        self.token = pairing.token
        self.passcode = pairing.passcode
        if self.state is not State.WAITING:
            self._unclaimed_deadline = now + self._unclaimed_timeout_s
        return True

    def end(self, reason: str, now: float) -> bool:
        """A deliberate close: `/remote off` ("takeover"), the phone's
        `control`/`disconnect` ("phone_disconnect"), or anything else the
        caller names — this file doesn't police the wire's reason vocabulary,
        only the transition. False from OFF/ENDING: nothing there to end."""
        self._apply_time(now)
        if self.state in (State.OFF, State.ENDING):
            return False
        self._begin_end(reason, now)
        return True

    def tick(self, now: float) -> bool:
        """No event arrived; ask whether time alone changed anything —
        expiry, or the unclaimed-QR timeout. The controller's 2 s offer-poll
        loop (remote/13) is the natural place to call this; every other
        mutator already calls it internally, so a caller that never ticks
        explicitly still can't hold a session open past its expiry."""
        return self._apply_time(now)

    def close(self, now: float) -> bool:
        """Finalises ENDING -> OFF once the caller's own I/O — telling the
        phone, telling the server, releasing the wake lock — is done.
        Wipes the credential; `end_reason` survives one more read for
        whoever logs the *fact* that the session ended (never the token)."""
        if self.state is not State.ENDING:
            return False
        self.state = State.OFF
        self.token = None
        self.passcode = None
        self.expires_at = None
        self._unclaimed_deadline = None
        return True

    # -- read-only ------------------------------------------------------------

    def snapshot(self, now: float) -> Window:
        """The window, as of `now`, with time already taken into account and
        nothing mutated. **The** read: everything that wants to know what
        this session is doing goes through here, so that no two callers can
        disagree about it.

        The two ways they used to disagree are both in this one method's
        history. `status()` read `self.state` raw, so a window nobody had
        ticked — a dead session loop, a controller nobody drives — went on
        reading "dropped, 54 minutes left" after its time was up. `off()`
        read it through `_apply_time`, which could take the expiry transition
        *inside the question* and then answer "already off" about the state
        it had just created. Same field, two questions, two answers, one of
        them false. There is now one question.

        Pure: no mutation, no clock of its own, so it is as safe from the
        paint thread's repaint as it is from the executor.
        """
        state, end_reason = self.state, self.end_reason
        if state not in (State.OFF, State.ENDING):
            if state is State.WAITING and self._unclaimed_deadline is not None \
                    and now >= self._unclaimed_deadline:
                state, end_reason = State.ENDING, "unclaimed_timeout"
            elif self.expires_at is not None and now >= self.expires_at:
                state, end_reason = State.ENDING, "duration_expired"
        remaining = 0
        if self.expires_at is not None:
            remaining = max(0, int(self.expires_at - now))
        return Window(state=state, end_reason=end_reason,
                      expires_at=self.expires_at, remaining_s=remaining,
                      live=state is not State.OFF)

    # -- read-only, for the pairing display (remote/8) -------------------------

    def pairing_visible(self, now: float) -> Pairing | None:
        """The pairing to *show* right now, or None — a pure read, no
        transition. The paint thread calls this every repaint (remote/8's
        pull-based rule), and paint threads never mutate this machine; the
        actual WAITING→ENDING transition on timeout stays with whoever
        drives `tick()` (the controller's poll loop). Checking the deadlines
        here anyway means the QR vanishes from the screen the moment it is
        due to, even if the next tick is a second away — display truth and
        state truth converge, and display is allowed to get there first.

        WAITING always has an `_unclaimed_deadline` (`open()` sets it,
        `connect()` is the only thing that clears it) — CONNECTED/DROPPED
        only has one when `commit_pairing()` armed it, which is exactly
        the test for "this CONNECTED/DROPPED session is pairable right
        now." No separate flag needed: one field answers both questions.
        """
        if self.state not in (State.WAITING, State.CONNECTED, State.DROPPED):
            return None
        if self._unclaimed_deadline is None or now >= self._unclaimed_deadline:
            return None
        if self.expires_at is not None and now >= self.expires_at:
            return None
        assert self.token is not None and self.passcode is not None
        return Pairing(self.token, self.passcode, self.expires_at)

    # -- internal --------------------------------------------------------------

    def _apply_time(self, now: float) -> bool:
        """The mutating arm of `snapshot()` — the same decision, taken for
        real. Written as a thin wrapper so the two can never drift: whatever
        a caller *reads* as due is exactly what this *does*."""
        reading = self.snapshot(now)
        if reading.state is self.state:
            return False                        # time alone changed nothing
        self._begin_end(reading.end_reason or "ended", now)
        return True

    def _begin_end(self, reason: str, now: float) -> None:
        self.end_reason = reason
        self.state = State.ENDING
