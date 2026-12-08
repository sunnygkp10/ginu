#!/usr/bin/env python3
"""The window owns the session, not the peer.
If `remote open 8h` was run, the session is held for eight hours. It ends ONLY
when (a) the window expires, or (b) the user explicitly disconnects. A peer
disappearing — a page refresh, a dropped network, a locked screen — is just an
empty room, NOT the end of the session.

Everything here is stated as what a person would see, not as which flag a
state machine is holding — `test_pause.py` stayed green through a real
regression because its assertions had been rewritten to match internal
state, and the same trap is wide open in a file about a state machine. So:
"the session is still open with hours left and a returning phone gets in",
never "`_lifecycle.state is State.DROPPED`".

Three behaviours, against the real `RemoteController` and the in-process
`FakeServer` (remote/4):

1. THE EMPTY ROOM. A phone that goes away — the exact shape of a page
   reload, which is what prompted the ruling — leaves the session open for
   the rest of its window, and the phone that comes back gets in without
   anybody touching the Mac.
2. THE RELOAD THE MAC HAS NOT NOTICED YET. The common shape of a refresh,
   and the one the remote log is full of: the page dies without saying so,
   the Mac's own peer takes ~30 s of ICE consent freshness to admit it, and
   the new page's offer lands long before that. The offer supersedes the
   stale peer (fix), and the session must come out of it
   CONNECTED to the new phone with the window untouched.

3. THE SERVER THAT FORGOT. The Mac holds an 8 h window; the server loses it
   (a restart, or an `/api/session/end` from a second process holding the
   same Mac secret). The Mac used to poll the remains every two seconds
   until the window ran out, with no way in for anyone. Now it gives the
   window back — under a fresh code (Astra H3): the old QR and passcode
   must never work again.

WebRTC is stubbed: this file is about who owns a session's lifetime, and
`MacPeer` is `test_remote_rtc.py`'s subject. The signalling underneath is
real HTTP against the fake server, because the 409 that starts case 3 can
only be produced there.

Run:  uv run scripts/test_remote_hold.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_remote_server import FakeServer  # noqa: E402

from vori.config import CFG  # noqa: E402
from vori.remote import rtc as rtc_module  # noqa: E402
from vori.remote.controller import RemoteController  # noqa: E402

SECRET = "test-secret-for-the-hold-tests"
LOG_PATH = os.path.join(tempfile.mkdtemp(prefix="voriholdlog"), "remote-log.jsonl")
# Named on purpose, so `log._path` uses it verbatim rather than diverting
# anything launched out of scripts/ to its own sibling file.
os.environ["VORI_REMOTE_LOG_PATH"] = LOG_PATH
CFG.REMOTE_LOG_PATH = LOG_PATH

GREEN, RED, DIM, BOLD, OFF = "\033[32m", "\033[31m", "\033[2m", "\033[1m", "\033[0m"
_fails: list[str] = []


def check(cond: bool, good: str, wrong: str) -> bool:
    if cond:
        print(f"  {GREEN}✓{OFF} {good}")
    else:
        _fails.append(wrong)
        print(f"  {RED}✗{OFF} {wrong}")
    return cond


def wait_for(cond, timeout: float = 10.0, step: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(step)
    return cond()


def log_rows() -> list[dict]:
    try:
        with open(LOG_PATH) as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except FileNotFoundError:
        return []


# -- the phone, as far as the server is concerned ---------------------------


class Phone:
    """Just enough of vori-web's connect.ts to be let into a session: pair
    with the token and passcode once, rejoin with the credential after
    that, and post an offer the Mac's poll can find."""

    def __init__(self, base_url: str) -> None:
        self._base = base_url.rstrip("/")
        self.credential: str | None = None

    def _post(self, path: str, payload: dict) -> tuple[int, dict]:
        req = urllib.request.Request(
            f"{self._base}{path}",
            data=json.dumps(payload).encode(),
            headers={"content-type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as res:
                return res.status, json.loads(res.read() or b"{}")
        except urllib.error.HTTPError as e:      # noqa: F821 (urllib.error via urllib.request)
            return e.code, json.loads(e.read() or b"{}")

    def pair(self, token: str, passcode: str) -> bool:
        status, body = self._post("/api/pair", {"token": token, "passcode": passcode})
        if status == 200:
            self.credential = body["credential"]
        return status == 200

    def rejoin(self) -> bool:
        """What a freshly reloaded page does: present the credential it
        found in storage. No passcode — it was never stored."""
        assert self.credential is not None
        status, body = self._post("/api/pair", {"credential": self.credential})
        return status == 200

    def offer(self, sdp: str) -> bool:
        status, _ = self._post(
            "/api/signal/offer", {"credential": self.credential, "sdp": sdp})
        return status == 200


# -- the peer, minus the WebRTC --------------------------------------------


class StubPeer:
    """`MacPeer`'s surface as the controller uses it. The channel opens when
    the test says so, and closes when the test says so — which is the only
    thing these cases are about."""

    built: list["StubPeer"] = []

    def __init__(self, *, protocol_version: int, turn=None, debug=None,
                 state_mode: bool = False) -> None:
        self.state_mode = state_mode
        self.capability: dict = {}
        self.columns: int | None = None
        self.hello: dict | None = None
        self.transport_state = "new"
        self._open = False
        self.sent: list[dict] = []
        self.closed_by_controller = False
        self.on_connected = lambda: None
        self.on_closed = lambda: None
        self.on_columns = lambda columns: None
        self.on_track = lambda track: None
        self.on_state_message = lambda op, b: None
        self._closed_fired = False
        StubPeer.built.append(self)

    # what the controller reads
    @property
    def connected(self) -> bool:
        return self._open

    @property
    def idle_s(self):
        return None                     # never armed: nothing to time out

    @property
    def age_s(self):
        # How long this peer has existed — read by `_adopt_offer` on the
        # supersede path. Stubbed at zero: these cases are about
        # a reload over a live peer, not about how long it had been trying.
        return 0.0

    @property
    def channel_state(self):
        return "open" if self._open else "closed"

    # what the controller calls
    def add_track(self, track) -> None:
        pass

    def on(self, msg_type, callback) -> None:
        pass

    def send(self, obj) -> bool:
        self.sent.append(obj)
        return self._open

    async def answer(self, offer_sdp: str) -> str:
        self.transport_state = "connected"
        return f"answer-to-{offer_sdp}"

    async def close(self) -> None:
        self.closed_by_controller = True
        self.fire_close()

    # what the TEST drives
    def open_channel(self) -> None:
        self._open = True
        self.on_connected()

    def fire_close(self) -> None:
        """The peer connection ended — a drop, or the tail of a teardown
        that started a long time ago."""
        if self._closed_fired:
            return
        self._closed_fired = True
        self._open = False
        self.transport_state = "closed"
        self.on_closed()


class Harness:
    def __init__(self, duration_s: int = 8 * 3600) -> None:
        self.server = FakeServer(SECRET).start()
        secret_dir = tempfile.mkdtemp(prefix="voriholdsecret")
        self.secret_path = os.path.join(secret_dir, "remote")
        with open(self.secret_path, "w") as fh:
            fh.write(SECRET)
        os.chmod(self.secret_path, 0o600)
        self.controller = RemoteController(
            base_url=self.server.base_url,
            secret_path=self.secret_path,
            offer_poll_s=0.05)
        self.peer_closed: list[StubPeer] = []
        self.controller.on_peer_closed = self.peer_closed.append
        self.duration_s = duration_s
        self.pairing = None

    def open(self):
        result = self.controller.open(self.duration_s)
        assert result.ok, result.message
        self.pairing = result.pairing
        return result

    def connect_phone(self, phone: Phone, sdp: str) -> StubPeer:
        """Post an offer and wait for the Mac to adopt it, then let the
        channel come up — the whole of a phone arriving."""
        before = len(StubPeer.built)
        assert phone.offer(sdp)
        assert wait_for(lambda: len(StubPeer.built) > before), "the Mac never adopted the offer"
        peer = StubPeer.built[-1]
        peer.open_channel()
        assert wait_for(lambda: self.controller.indicator() == "connected"), \
            "the Mac never counted the phone as attached"
        return peer

    def stop(self) -> None:
        try:
            self.controller.off()
        finally:
            self.controller.stop()
            # The loop thread is a daemon carrying a cancelled task; give it
            # a beat to finish unwinding rather than printing asyncio's
            # "Task was destroyed but it is pending" over the results.
            time.sleep(0.4)
            self.server.stop()


def run(fn) -> None:
    StubPeer.built.clear()
    real = rtc_module.MacPeer
    rtc_module.MacPeer = StubPeer       # type: ignore[assignment]
    h = Harness()
    try:
        fn(h)
    finally:
        rtc_module.MacPeer = real       # type: ignore[assignment]
        h.stop()


# -- 1. the empty room ------------------------------------------------------


def test_empty_room(h: Harness) -> None:
    print(f"\n{BOLD}a phone that goes away leaves the room empty, not the session over{OFF}\n")
    h.open()
    phone = Phone(h.server.base_url)
    assert phone.pair(h.pairing.token, h.pairing.passcode), "the phone couldn't pair"
    peer = h.connect_phone(phone, "offer-1")

    # The page reloads. Nothing on the Mac is told; the connection simply
    # stops existing, which is what a dead tab looks like from here.
    peer.fire_close()

    check(wait_for(lambda: h.controller.indicator() == "waiting"),
          "the Mac notices nobody is attached",
          "the Mac still thinks a phone is attached after the page died")
    status = h.controller.status()
    check("remote is dropped" in status and "8 hours" in status,
          f"the session is still open with the window's time left — {status!r}",
          f"the session did not survive the phone going away — {status!r}")

    # And the fresh page gets back in, presenting only what survived a
    # reload. Nobody typed a passcode and nobody looked at the Mac.
    check(phone.rejoin(), "the reloaded page is let back into the same session",
          "the reloaded page was refused by the session it belongs to")
    h.connect_phone(phone, "offer-2")
    check(h.controller.indicator() == "connected",
          "and it is talking again",
          "the reloaded page paired but never reattached")
    check(h.controller.remote_fact() != "",
          "the Mac counts it as the live phone",
          "the Mac holds no live phone after the reload")


# -- 2. the zombie ----------------------------------------------------------


def test_reload_over_a_live_peer(h: Harness) -> None:
    print(f"\n{BOLD}a refresh the Mac hasn't noticed yet still ends with the phone talking{OFF}\n")
    h.open()
    phone = Phone(h.server.base_url)
    assert phone.pair(h.pairing.token, h.pairing.passcode)
    old = h.connect_phone(phone, "offer-1")

    # The page dies without telling anyone. The Mac's own peer will take
    # ~30 s of ICE consent freshness to notice, and the reloaded page is
    # back in under three — so its offer arrives while the Mac still holds
    # a peer it believes is healthy. This is the ordering the remote log
    # shows: `peer_superseded` with the previous channel still open.
    assert phone.rejoin(), "the reloaded page was refused"
    new = h.connect_phone(phone, "offer-2")

    check(new is not old and old.closed_by_controller,
          "the Mac drops the stale connection and adopts the new one",
          "the Mac kept the dead connection and never took the new offer")
    check(h.controller.indicator() == "connected",
          "and comes out of it with the phone attached",
          "the session did not end up connected after the refresh")
    status = h.controller.status()
    check("8 hours" in status,
          f"with the whole window still on it — {status!r}",
          f"the refresh cost the session part of its window — {status!r}")

    rows = [r for r in log_rows() if r.get("event") == "peer_closed"]
    check(rows and all(r.get("superseded") is False for r in rows),
          "and no close ever landed on a peer another had replaced",
          "a peer_closed ran the drop path while a live peer was installed "
          "— DROPPED and the audio revert are firing under a phone that is "
          "mid-sentence")


# -- 3. the server that forgot ----------------------------------------------


def test_server_forgot(h: Harness) -> None:
    print(f"\n{BOLD}a server that forgets an 8h window is given it back{OFF}\n")
    h.open()
    phone = Phone(h.server.base_url)
    assert phone.pair(h.pairing.token, h.pairing.passcode)
    h.connect_phone(phone, "offer-1")
    token = h.server.session_token()

    # The server restarts, or a second Mac process ends the session on its
    # way past. Nothing tells this Mac.
    h.server.forget_session()
    check(h.server.session_token() is None, "the server has no record of the session",
          "the fake server didn't actually forget")

    check(wait_for(lambda: h.server.session_token() is not None, timeout=8.0),
          "the Mac hands the window back rather than polling the remains",
          "the Mac never re-registered — a phone could not get in for the "
          "rest of the window")
    # Astra H3: the old secrets died with the relay's record of the device.
    # Re-registering them made any copy of the QR or passcode taken earlier
    # in the window — a photo of the screen — a working way in again.
    check(h.server.session_token() != token
          and h.server.session_passcode() != h.pairing.passcode,
          "under a FRESH token and passcode, never the ones it opened with",
          "the Mac re-registered the original token or passcode — an old "
          "copy of the QR works again")
    shown = h.controller.pairing_display()
    check(shown is not None and shown.get("passcode") == h.server.session_passcode()
          and h.server.session_token() in (shown.get("url") or ""),
          "and the code on the Mac's screen is the new one",
          f"the screen shows {shown!r}, not what the relay now holds")
    intruder = Phone(h.server.base_url)
    check(not intruder.pair(h.pairing.token, h.pairing.passcode),
          "a copy of the original QR and passcode is refused",
          "the original QR and passcode still pair")
    newcomer = Phone(h.server.base_url)
    check(newcomer.pair(h.server.session_token() or "", h.server.session_passcode() or ""),
          "while the new code pairs",
          "the new code does not pair")
    left = h.server.session_duration()
    check(left is not None and 0 < left <= h.duration_s,
          f"for what the window actually has left, not a fresh 8h ({left}s)",
          f"the re-registered duration is not the remaining window ({left}s)")

    # And the ruling's other half: the session itself never wobbled.
    check(h.controller.indicator() == "connected",
          "the phone on the other end never noticed",
          "re-registering disturbed a live session")

    wait_for(lambda: any(r.get("event") == "session_reregistered" for r in log_rows()),
             timeout=5.0)
    row = next((r for r in log_rows() if r.get("event") == "session_reregistered"), None)
    check(row is not None and row.get("ok") is True,
          "and it is written down",
          "no session_reregistered row")
    check(row is not None and "token" not in row and "passcode" not in row,
          "without the credential (ruling 3)",
          "the re-registration row carries the credential")


def test_server_burned_the_token(h: Harness) -> None:
    """Five wrong passcodes against the real token (ADR 0007) end the
    session on the relay and tombstone that token. docs/bugs.md #3 closed
    the Mac resurrecting the SAME token after a burn. Since Astra H3 the
    re-register never presents the old token at all, so the burn ends in a
    fresh code instead of a closed session (security-fix plan §2, burn
    option ii, chosen for beta): the guesser holds only the dead token, and
    the new passcode is unrelated to the one they were guessing. Pinned
    here so the change of behaviour is deliberate, not accidental."""
    print(f"\n{BOLD}a burned token is never re-registered — a fresh code replaces it{OFF}\n")
    h.open()
    phone = Phone(h.server.base_url)
    assert phone.pair(h.pairing.token, h.pairing.passcode)
    h.connect_phone(phone, "offer-1")
    token = h.pairing.token

    h.server.burn_token(token)
    check(wait_for(lambda: h.server.session_token() not in (None, token), timeout=8.0),
          "the Mac gives the window back under a fresh token",
          f"the relay holds {h.server.session_token()!r} after the burn")
    check(not Phone(h.server.base_url).pair(token, h.pairing.passcode),
          "the burned token stays dead",
          "the burned token pairs again")
    check(h.controller.status().startswith("remote is connected"),
          f"and the session lives on — {h.controller.status()!r}",
          f"the session did not survive the burn — {h.controller.status()!r}")


def test_reregister_retry_keeps_the_old_pairing(h: Harness) -> None:
    """A re-register the relay can't take yet (a 503 while it restarts, a
    429 at capacity) must not adopt the candidate it offered: nothing is
    registered under it, so showing it would put a QR on screen that no
    phone can use. The lifecycle keeps what it had; the next attempt mints
    another."""
    print(f"\n{BOLD}a re-register the relay can't take yet changes nothing on the Mac{OFF}\n")
    h.open()
    phone = Phone(h.server.base_url)
    assert phone.pair(h.pairing.token, h.pairing.passcode)
    h.connect_phone(phone, "offer-1")

    h.server.fail_next_opens(1000, status=503)
    h.server.forget_session()
    check(wait_for(lambda: any(r.get("event") == "session_reregistered"
                               and r.get("ok") is False for r in log_rows()),
                   timeout=8.0),
          "the Mac asked, and the relay couldn't take it",
          "the Mac never tried to re-register")
    check(h.controller._lifecycle.token == h.pairing.token,
          "the lifecycle still holds what it had — the refused candidate was "
          "never adopted",
          "a candidate the relay refused was committed anyway")
    check(h.controller.pairing_display() is None,
          "and no QR is put up that nothing on the relay would honour",
          f"a dead QR went on screen: {h.controller.pairing_display()!r}")


def test_waiting_window_forgotten(h: Harness) -> None:
    """A window nobody has scanned yet, forgotten by the relay: its QR is
    dead until the relay holds whatever the screen shows, so it is given
    back under a fresh code too — and the screen shows that one."""
    print(f"\n{BOLD}an unscanned window the relay forgot comes back under a new code{OFF}\n")
    h.open()
    token = h.pairing.token
    h.server.forget_session()
    check(wait_for(lambda: h.server.session_token() not in (None, token), timeout=8.0),
          "the Mac re-registers it under a fresh token",
          f"the relay holds {h.server.session_token()!r}")
    shown = h.controller.pairing_display()
    check(shown is not None and shown.get("passcode") == h.server.session_passcode(),
          "and the screen shows the code the relay now holds",
          f"the screen shows {shown!r}")
    check(Phone(h.server.base_url).pair(h.server.session_token(),
                                        h.server.session_passcode()),
          "which pairs",
          "the new code does not pair")


def main() -> int:
    print(f"{BOLD}remote: the window owns the session{OFF}")
    print(f"{DIM}  log: {LOG_PATH}{OFF}")
    for fn in (test_empty_room, test_reload_over_a_live_peer, test_server_forgot,
               test_server_burned_the_token, test_reregister_retry_keeps_the_old_pairing,
               test_waiting_window_forgotten):
        run(fn)
    print()
    if _fails:
        print(f"{RED}{BOLD}{len(_fails)} failed{OFF}")
        for f in _fails:
            print(f"  {RED}·{OFF} {f}")
        return 1
    print(f"{GREEN}{BOLD}all good{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
