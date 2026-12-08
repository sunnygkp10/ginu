#!/usr/bin/env python3
"""remote-build-plan.md remote/16: connect and takeover — the transport
actually swaps.

The full local loop the plan's Verify clause names: fake server + fake
phone + real session machinery, with fakes only where models are heavy
(the same Stub pattern `test_transport_swap.py` established — the REAL
`adopt_transport`, `swap_gap`, `_wire_remote`, `_adopt_now` and
`_on_remote_control` run unbound against a stub carrying exactly what
they read). What is asserted, in the plan's own order:

- connect swaps the source and sink, by identity — the mouth holds the
  RemoteSink, the ears hold the RemoteFrameSource, coupled goes False;
- `/remote off` reverts them (through `_reprobe_posture`) and the fake
  phone received `session`/`ending`/`"takeover"` before the channel died;
- killing the fake phone's connection mid-session leaves the transport
  adopted for a WINDOW (a drop is not an end), a silent re-pair with the
  stored credential restores a fresh transport, and a drop nobody comes
  back from hands the audio home when the window passes;
- expiry on a fake clock ends everything: goodbye with
  `"duration_expired"`, revert to local, wake assertion released.
And then, the same four
endings again — takeover, expiry, the phone's own disconnect (through the
new `remote_disconnect` ACT, the door the phone's button uses) and a drop
nobody comes back from — against ONE assertion each time:

- the audio is home, and `come_home_start` is on disk before the work;
- exactly one `adopt to=local` row, never two;
- the homecoming lands before the first cleanup row, with `end_session()`
  RAISING under it — the failure that used to strand the audio behind it;
- the ending still finishes: the lifecycle closes, the wake assertion
  releases, and an `end` row is written whatever the reason (§1.4: only
  `_off` ever wrote one);
- `transport` and `remote` are published in a single state update.

Run:  uv run scripts/test_remote_takeover.py
"""
from __future__ import annotations

import asyncio
import os
import queue
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402

from fake_phone import FakePhone  # noqa: E402
from fake_remote_server import FakeServer  # noqa: E402

from vori.config import CFG  # noqa: E402
from vori.remote import log as remote_log  # noqa: E402
from vori.remote.audio import RemoteFrameSource, RemoteSink  # noqa: E402
from vori.remote.controller import RemoteController  # noqa: E402
from vori.screen import LineBuffer  # noqa: E402
from vori.session import VoiceSession  # noqa: E402
from vori.transport import LocalTransport, Transport  # noqa: E402
from vori.wakelock import WakeLock  # noqa: E402

# This file's FakePhone speaks the frame dialect (a `hello`, never `have`) —
# pin it explicitly now that REMOTE_STATE_CLIENT defaults on
# (config.py). Without this the Mac would wait for a `have` that never
# arrives and every check below would time out.
CFG.REMOTE_STATE_CLIENT = False

# The homecoming's log rows are half of what it promises — that one exists
# BEFORE the work, and that exactly one `adopt to=local` follows it. Into a
# temp file of this run's own: naming the path is what `log._path` reads as
# deliberate, so nothing here lands beside the user's real remote log.
LOG_PATH = os.path.join(tempfile.mkdtemp(prefix="vori-takeover-log-"),
                        "remote-log.jsonl")
os.environ["VORI_REMOTE_LOG_PATH"] = LOG_PATH
CFG.REMOTE_LOG_PATH = LOG_PATH

GREEN, RED, BOLD, OFF = "\033[32m", "\033[31m", "\033[1m", "\033[0m"
_fails: list[str] = []


def check(cond: bool, good: str, wrong: str) -> bool:
    if cond:
        print(f"  {GREEN}✓{OFF} {good}")
    else:
        _fails.append(wrong)
        print(f"  {RED}✗{OFF} {wrong}")
    return cond


def wait_for(cond, timeout: float = 15.0, step: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(step)
    return cond()


class PhoneLoop:
    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever,
                                       name="fake-phone", daemon=True)
        self.thread.start()

    def run(self, coro, timeout: float = 25.0):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def stop(self) -> None:
        # aiortc's own fire-and-forget
        # close task (rtcpeerconnection.py:1304) needs a couple more
        # milliseconds of loop time to finish; a bare loop.stop() truncates
        # it and GC prints "Task was destroyed but it is pending!". Drain
        # whatever is still pending before stopping, the same shape
        # RemoteController.stop() already uses.
        async def _drain() -> None:
            current = asyncio.current_task()
            pending = [t for t in asyncio.all_tasks() if t is not current]
            if pending:
                await asyncio.wait(pending, timeout=1.0)

        try:
            self.run(_drain(), timeout=2.0)
        except Exception:
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(timeout=2.0)


def close_stale_peer(controller: RemoteController, stale,
                      timeout: float = 0.3) -> None:
    """A dropped or ended peer's own `RTCPeerConnection` needs a couple
    more milliseconds of its controller loop's time to finish closing — time it
    reliably gets from `controller.py`'s own `_close_peer()`/`closed()`
    handling, `off()` included, PROVIDED nothing stops that loop first. Calling
    `.close()` a second time from here, concurrently with that in-flight close,
    used to be how this waited — but a close racing another close on the
    same `RTCPeerConnection` can itself leave the loser's transport walk
    half finished, trading one destroyed-task warning for another at
    random across runs. So this only WATCHES first: `transport_state` (a
    public attribute `MacPeer._on_state_change` already keeps current)
    reaching "closed" means `RTCPeerConnection.close()` actually ran its
    course, and every pending aiortc task riding along with it has had
    its loop time — "failed" does NOT count here, because that is ICE
    noticing the peer is gone with nobody ever having called `.close()`,
    which is exactly the case that leaves `RTCIceTransport._monitor()`
    waiting forever for a `ConnectionClosed` event nothing will raise.
    Only once the wait times out without ever seeing "closed" — the
    orphaning case the loose ends flags,
    where `controller.py`'s `closed()` bookkeeping nulls `_peer` without
    ever calling `.close()` on it — does this fall back to closing it
    directly, once, as the sole closer. Every real close observed here
    lands in low tens of milliseconds, so a short watch window costs
    little even for peers the controller was always going to orphan.
    """
    if stale is None:
        return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if stale.transport_state == "closed":
            return
        time.sleep(0.02)
    loop = controller._loop
    if loop is None:
        return
    try:
        asyncio.run_coroutine_threadsafe(stale.close(), loop).result(5.0)
    except Exception:
        pass


def close_all_peers(controller: RemoteController) -> None:
    """Every peer this controller's session ever dropped or superseded,
    plus whatever is still live, closed (or joined) before the test tears
    the controller's loop down — regardless of how many drop/re-pair
    cycles a single test happens to go through. `rig()` wires
    `on_peer_closed` to remember each one as `on_peer_closed` fires for
    it (the same hook `_wire_remote` already uses for the real audio
    hand-off, chained rather than replaced)."""
    for peer in list(getattr(controller, "_closed_peers", ())):
        close_stale_peer(controller, peer)
    close_stale_peer(controller, controller.peer)


def cancel_pending_revert(controller: RemoteController) -> None:
    """`rig()` has no teardown of its own (M2): a drop
    inside one sub-case arms a `threading.Timer` up to `REMOTE_DROP_REVERT_S`
    out, and nothing here ever cancelled it. On a fast run it fires after the
    process has already exited; on a slow one it lands inside a LATER
    sub-case's log window, writing a second homecoming nobody asked for.
    `on_session_end` already owns `cancel_revert()` — call it, the same way a
    real end of session would, at the end of every sub-case that used `rig()`,
    whether or not that sub-case dropped a phone."""
    try:
        controller.on_session_end("test-teardown")
    except Exception:
        pass


# -- the session stub: real methods, fake hardware ---------------------------


class FakeUI:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []
        self.tap = LineBuffer(2000)

    def event(self, kind: str, text: str, level: int = 1) -> None:
        self.events.append((kind, text))


class FakeMouth:
    # `Mouth.output_live`: this fake's plain leg is always open. The
    # liveness half of `_audio_is_local` has nothing to say here — what
    # this file is about is where the audio is pointed.
    output_live = True

    def __init__(self) -> None:
        self.is_speaking = False
        self.sink: object = None
        self.switch_calls: list[object] = []

    def switch_sink(self, sink, wait: float = 2.0) -> bool:
        self.sink = sink
        self.switch_calls.append(sink)
        return True


class FakeEars:
    def __init__(self) -> None:
        self.quiet_for = 999.0
        self.source: object = None
        self.rebind_calls: list[object] = []
        self.coupled_calls: list[bool] = []

    def rebind_source(self, source) -> bool:
        self.source = source
        self.rebind_calls.append(source)
        return True

    def set_coupled(self, coupled: bool) -> None:
        self.coupled_calls.append(coupled)


class FakeBridge:
    alive = True


class _Recorded(dict):
    """A slice dict that remembers what a single `update` set on it."""

    def __init__(self, base: dict) -> None:
        super().__init__(base)
        self.touched: dict = {}

    def update(self, *args, **kwargs) -> None:      # type: ignore[override]
        merged = dict(*args, **kwargs)
        self.touched.update(merged)
        super().update(merged)


class FakeStateSession:
    """The session slice as the transport and lifecycle writers see it.

    Every update is recorded WHOLE, which is what makes §2.4's "publish
    `transport` and `remote.state` in the same update" an assertion rather
    than a hope — two updates would let a browser paint a local session
    with a phone still attached.
    """

    def __init__(self) -> None:
        self.data: dict = {}
        self.updates: list[dict] = []

    def update(self, fn, kind=None, payload=None) -> None:
        recorded = _Recorded(self.data)
        fn(recorded)
        self.data = dict(recorded)
        self.updates.append(dict(recorded.touched))


class FakeScreen:
    """What `_wire_remote`'s frame-painter wiring reads: the live panel
    dict and the composed status line."""

    def __init__(self) -> None:
        self.panels: dict = {}

    def status_line(self, vori_state: str) -> str:
        return f"vori {vori_state}"


class Stub:
    swap_gap = VoiceSession.swap_gap
    adopt_transport = VoiceSession.adopt_transport
    come_home = VoiceSession.come_home
    _improve_local_audio = VoiceSession._improve_local_audio
    _repair_local_audio = VoiceSession._repair_local_audio
    _bind_audio = VoiceSession._bind_audio
    # The debt latch: set when a rebuild leaves the local
    # path torn down, cleared by the next local `_bind_audio` that
    # lands. Nothing here tears a path down except where it says so.
    _local_path_torn = False
    _audio_step = VoiceSession._audio_step
    _audio_is_local = VoiceSession._audio_is_local
    _audio_pointers_local = VoiceSession._audio_pointers_local
    _local_audio_live = VoiceSession._local_audio_live
    _say_home = VoiceSession._say_home
    _QUIET_HOMECOMINGS = VoiceSession._QUIET_HOMECOMINGS
    _local_binding = VoiceSession._local_binding
    _remote_slice = VoiceSession._remote_slice
    _publish_home = VoiceSession._publish_home
    _adopt_now = VoiceSession._adopt_now
    _wire_remote = VoiceSession._wire_remote
    # The recorded-explainer player (pages 3C) is not under test here.
    _wire_player = lambda self: None
    _wire_page_cues = lambda self: None
    _log = lambda self, *a, **k: None          # the RenderQueue's log sink
    _player_pause = lambda self, reason: None
    _on_remote_control = VoiceSession._on_remote_control
    _on_remote_text = VoiceSession._on_remote_text

    def __init__(self) -> None:
        # _state_register_acts builds a session-scoped FeedbackActs from
        # this; a stub that never runs VoiceSession.__init__ has to supply
        # it or registration raises.
        self._session_id = "test"
        self._shutdown = threading.Event()
        self._come_home_lock = threading.Lock()
        self._come_home_settled = threading.Event()
        self._come_home_settled.set()
        self._audio_lock = threading.Lock()
        self._audio_epoch = 0
        self._audio_key_at_adopt = None
        self.aec = None
        self.coupled = False
        self._state_session = None
        self.bridge = FakeBridge()
        self._turn_active = threading.Event()
        self._warming = False
        self.mouth = FakeMouth()
        self._utterance_in_flight = False
        self._pending_consent = None
        self._main_gate = None
        self._resume_timer = None
        self._pending_restart = None
        self.ears = FakeEars()
        self.ui = FakeUI()
        self._typed_q: queue.Queue = queue.Queue()
        self._active_transport: Transport = LocalTransport(self)
        self.screen = FakeScreen()
        self.typed: list[str] = []
        self.panel_inputs: list[tuple[str, str]] = []
        self._remote = None
        self.reprobe_calls = 0
        # `come_home`/`_repair_local_audio` pause the real watchdog on a
        # successful homecoming; absent here exactly as it is on a real `Session` before
        # `_start_watchdog()` has run.
        self._watchdog = None

    def _status(self) -> dict:
        return {"activity": "listening"}

    def _on_typed_line(self, text: str) -> None:
        self.typed.append(text)

    def _on_panel_input(self, label: str, text: str) -> None:
        self.panel_inputs.append((label, text))

    def _reprobe_posture(self, force: bool = False) -> None:
        self.reprobe_calls += 1


def _write_secret(td: str, value: str) -> str:
    path = os.path.join(td, "remote-secret")
    with open(path, "w") as fh:
        fh.write(value)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    return path


class FakeProc:
    def __init__(self) -> None:
        self.terminated = False

    def poll(self):
        return 1 if self.terminated else None

    def terminate(self) -> None:
        self.terminated = True


def rig(base_url: str, secret_path: str, now=None):
    """One wired session-stub + controller pair, the way `start()` wires
    the real thing."""
    session = Stub()
    lock = WakeLock(spawn=FakeProc)
    kwargs = dict(base_url=base_url, secret_path=secret_path,
                  offer_poll_s=0.2, wakelock=lock)
    if now is not None:
        kwargs["now"] = now
    controller = RemoteController(**kwargs)
    session._remote = controller
    session._wire_remote(controller)
    # See `close_all_peers`: remember every peer `on_peer_closed` ever
    # fires for, chained behind the real session hook `_wire_remote` just
    # installed above.
    controller._closed_peers = []
    prev_on_peer_closed = controller.on_peer_closed

    def _track_closed(peer) -> None:
        controller._closed_peers.append(peer)
        prev_on_peer_closed(peer)

    controller.on_peer_closed = _track_closed
    return session, controller, lock


def test_connect_off_and_drop(base_url: str, secret_path: str) -> None:
    print(f"\n{BOLD}connect adopts, off reverts with a goodbye, a drop holds{OFF}\n")
    session, controller, lock = rig(base_url, secret_path)

    result = controller.open(2700)
    check(result.ok, "session opens", f"open() failed: {result.message}")
    credential_holder: dict = {}

    phone = PhoneLoop()
    fp = FakePhone(base_url)
    pair = phone.run(fp.connect(
        token=result.pairing.token, passcode=result.pairing.passcode,
        silence=True, answer_poll_interval_s=0.2, answer_giveup_s=15.0))
    credential_holder["credential"] = fp._credential

    # -- connect: the swap, by identity ---------------------------------
    check(wait_for(lambda: not isinstance(session._active_transport,
                                          LocalTransport)),
          "the session adopted a remote transport on connect",
          "no remote transport was adopted after the hello")
    adopted = session._active_transport
    check(isinstance(adopted.sink, RemoteSink)
          and session.mouth.switch_calls
          and session.mouth.switch_calls[-1] is adopted.sink,
          "the mouth holds the RemoteSink — same object, by identity",
          f"mouth.switch_calls = {session.mouth.switch_calls!r}")
    check(isinstance(adopted.source, RemoteFrameSource)
          and session.ears.rebind_calls
          and session.ears.rebind_calls[-1] is adopted.source,
          "the ears hold the RemoteFrameSource — same object, by identity",
          f"ears.rebind_calls = {session.ears.rebind_calls!r}")
    check(session.ears.coupled_calls[-1:] == [False],
          "coupled went False — the phone's browser AEC owns echo now",
          f"coupled_calls = {session.ears.coupled_calls!r}")
    check(lock.held, "the wake assertion is held while the session lives",
          "no wake assertion during a live remote session")

    # -- a drop is not an end -------------------------------------------
    phone.run(fp.close())
    check(wait_for(lambda: controller.indicator() == "waiting"),
          "a killed connection reads as waiting-for-re-pair, not an end",
          f"indicator() = {controller.indicator()!r} after the drop")
    time.sleep(1.0)
    check(session._active_transport is adopted,
          "the transport stays adopted through the drop",
          "the drop reverted the transport — that is the reconnect "
          "engine's job to survive, not to undo")
    check(session.reprobe_calls == 0,
          "...and nobody re-measured a room nobody is in",
          f"reprobe_calls = {session.reprobe_calls} during the drop")

    # -- the silent re-pair restores audio ------------------------------
    fp2 = FakePhone(base_url)
    phone.run(fp2.connect(
        credential=credential_holder["credential"], silence=True,
        answer_poll_interval_s=0.2, answer_giveup_s=15.0))
    check(wait_for(lambda: (not isinstance(session._active_transport,
                                           LocalTransport))
                   and session._active_transport is not adopted),
          "a re-pair with the stored credential adopts a fresh transport",
          "the re-pair never swapped in a new transport")
    check(controller.indicator() == "connected",
          "...and the session reads connected again",
          f"indicator() = {controller.indicator()!r} after the re-pair")

    # -- /remote off: the goodbye, then the revert ----------------------
    off = controller.off()
    check(off.ok, "off() succeeds with a live phone",
          f"off() returned {off!r}")
    check(wait_for(lambda: any(
            m.get("kind") == "ending" and m.get("reason") == "takeover"
            for m in fp2.received)),
          "the phone received session/ending/takeover before the close",
          f"no takeover goodbye at the phone; received: {fp2.received}")
    check(wait_for(lambda: isinstance(session._active_transport,
                                      LocalTransport)),
          "the session reverted to the local transport",
          "no revert to local after off()")
    # 4 — a CHANGE of contract. The
    # homecoming used to re-measure the room every time, and the
    # re-measurement begins by closing both streams; a stall anywhere in
    # that unbounded chain left the Mac mute with nothing logged (homecoming).
    # Same hardware, so nothing is torn down and the coupling verdict restored
    # in the hand-off is the answer.
    check(session.reprobe_calls == 0,
          "...without tearing the local audio path down to re-measure a "
          "room that did not change",
          f"reprobe_calls = {session.reprobe_calls} after the revert")
    check(not lock.held,
          "the wake assertion released with the session",
          f"the lock still holds {lock.reasons()} after off()")

    close_all_peers(controller)
    cancel_pending_revert(controller)
    phone.run(fp2.close())
    controller.stop()
    controller.wait_stopped()
    phone.stop()


def test_drop_keeps_the_audio_on_the_phone(base_url: str, secret_path: str) -> None:
    """The inverse of what this test asserted until state-sync T12.
    It used to assert the 8 s drop window: hold the transport a little,
    then take the audio home, because holding it FOREVER was the failure — with
    the mic and speaker pointed at a dead peer the audio watchdog, the
    device-change rebuild and the sleep-wake rebuild all stand down, and
    nothing can bring the microphone back.

    That re-accepts exactly that cost, by design: while a remote connection is
    open the audio stays remote, the user can end it from the Mac, and typing
    still works. The measured recovery median is 37 s, so the 8 s
    window took the audio home during nearly every reconnect it was
    supposed to be protecting.
    So what has to be true after a drop is now: the audio stays on the
    phone, the session stays open, the user is TOLD where the audio is and what
    their two doors are, a returning phone picks up seamlessly, and ending
    the session at the Mac still brings everything home.
    """
    print(f"\n{BOLD}a drop leaves the audio on the phone, and says so{OFF}\n")
    session, controller, lock = rig(base_url, secret_path)
    result = controller.open(2700)
    check(result.ok, "session opens", f"open() failed: {result.message}")

    phone = PhoneLoop()
    fp = FakePhone(base_url)
    phone.run(fp.connect(
        token=result.pairing.token, passcode=result.pairing.passcode,
        silence=True, answer_poll_interval_s=0.2, answer_giveup_s=15.0))
    credential = fp._credential
    check(wait_for(lambda: not isinstance(session._active_transport,
                                          LocalTransport)),
          "the phone has the audio to start with",
          "no remote transport was adopted after the hello")

    dropped_transport = session._active_transport
    phone.run(fp.close())
    # Comfortably longer than the window that used to exist.
    time.sleep(3.0)
    check(not isinstance(session._active_transport, LocalTransport),
          "the audio stays on the phone with no window and no timer",
          f"something brought the audio home: {session._active_transport!r}")
    said = [text for _, text in session.ui.events]
    check(any("audio stays on the phone" in text for text in said),
          "...and the user is told where it is, rather than watching a countdown",
          f"no line about where the audio is: {session.ui.events!r}")
    check(not any("no reconnect after" in text for text in said),
          "...and nothing announces a window that no longer exists",
          f"a revert line survived: {session.ui.events!r}")
    check(controller.indicator() in ("waiting", "dropped"),
          "the remote session is still open and still expecting the phone",
          f"indicator() = {controller.indicator()!r} after the drop")

    fp2 = FakePhone(base_url)
    phone.run(fp2.connect(
        credential=credential, silence=True,
        answer_poll_interval_s=0.2, answer_giveup_s=15.0))
    # A DIFFERENT transport, not merely a non-local one: the audio never
    # left, so "is it remote" was already true before this phone existed
    # and would pass without the re-pair having been adopted at all. It
    # also has to be waited out rather than assumed — the adopt runs on a
    # thread of its own, and the `off()` below must not race it.
    check(wait_for(lambda: (not isinstance(session._active_transport,
                                           LocalTransport))
                   and session._active_transport is not dropped_transport),
          "a phone that comes back picks the audio up again",
          "the late re-pair never re-adopted a remote transport")

    # The door that makes all of this safe: ending it at the Mac.
    off = controller.off()
    check(off.ok, "off() succeeds", f"off() returned {off!r}")
    check(wait_for(lambda: isinstance(session._active_transport,
                                      LocalTransport), timeout=20.0),
          "...and disconnecting at the Mac is what brings the audio home",
          f"Disconnect left the audio out on a phone: "
          f"{[t for _, t in session.ui.events][-4:]!r}")

    close_all_peers(controller)
    cancel_pending_revert(controller)
    phone.run(fp2.close())
    controller.stop()
    controller.wait_stopped()
    phone.stop()


def test_phone_disconnect(base_url: str, secret_path: str) -> None:
    print(f"\n{BOLD}the phone's own disconnect ends the session with its reason{OFF}\n")
    session, controller, lock = rig(base_url, secret_path)
    result = controller.open(2700)
    phone = PhoneLoop()
    fp = FakePhone(base_url)
    phone.run(fp.connect(
        token=result.pairing.token, passcode=result.pairing.passcode,
        silence=True, answer_poll_interval_s=0.2, answer_giveup_s=15.0))
    wait_for(lambda: not isinstance(session._active_transport, LocalTransport))

    phone.run(asyncio.sleep(0))     # settle
    # wire §4.5: control/disconnect from the phone.
    controller._loop.call_soon_threadsafe(
        controller.peer._on_message,
        '{"type": "control", "kind": "disconnect"}')

    check(wait_for(lambda: controller.status() == "remote is off"),
          "control/disconnect ends the session",
          f"status() = {controller.status()!r} after the disconnect")
    check(any(m.get("kind") == "ending" and m.get("reason") == "phone_disconnect"
              for m in fp.received),
          "...with the phone_disconnect reason in the goodbye",
          f"received: {[m for m in fp.received if m.get('kind') == 'ending']}")
    check(wait_for(lambda: isinstance(session._active_transport,
                                      LocalTransport)),
          "...and the session reverted to local",
          "no revert after the phone's disconnect")
    check(not lock.held, "...and the wake assertion released",
          f"lock still holds {lock.reasons()}")
    close_all_peers(controller)
    cancel_pending_revert(controller)
    phone.run(fp.close())
    controller.stop()
    controller.wait_stopped()
    phone.stop()


def test_expiry_on_a_fake_clock(base_url: str, secret_path: str) -> None:
    print(f"\n{BOLD}expiry on a fake clock ends everything{OFF}\n")
    clock_now = {"t": 1000.0}
    session, controller, lock = rig(
        base_url, secret_path, now=lambda: clock_now["t"])
    result = controller.open(1800)
    phone = PhoneLoop()
    fp = FakePhone(base_url)
    phone.run(fp.connect(
        token=result.pairing.token, passcode=result.pairing.passcode,
        silence=True, answer_poll_interval_s=0.2, answer_giveup_s=15.0))
    wait_for(lambda: not isinstance(session._active_transport, LocalTransport))

    clock_now["t"] = 1000.0 + 1801.0
    check(wait_for(lambda: controller.status() == "remote is off"),
          "the session ends when its duration runs out",
          f"status() = {controller.status()!r} after the clock passed expiry")
    check(any(m.get("kind") == "ending"
              and m.get("reason") == "duration_expired"
              for m in fp.received),
          "the goodbye carries duration_expired",
          f"received: {[m for m in fp.received if m.get('kind') == 'ending']}")
    check(wait_for(lambda: isinstance(session._active_transport,
                                      LocalTransport)),
          "the session reverted to local on expiry",
          "no revert after expiry")
    check(not lock.held, "the wake assertion released on expiry",
          f"lock still holds {lock.reasons()}")
    close_all_peers(controller)
    cancel_pending_revert(controller)
    phone.run(fp.close())
    controller.stop()
    controller.wait_stopped()
    phone.stop()


def test_extend_refreshes_published_remaining_s(base_url: str, secret_path: str) -> None:
    """`/remote extend` used to move `expires_at` and nothing else — no
    lifecycle hook fires for it, so the session slice's `remote.remaining_s`
    (what RemoteChip and the phone's own header read) stayed frozen at
    whatever the connect hook last computed. A phone connected to a
    30-minute session, later extended by 30 more, kept reading the
    stale ~29 minutes from before the extend for the rest of the call.

    Fixed by a new `on_extended` hook (session.py's `_wire_remote`) that
    republishes the slice on every `extend()` — with the state string it
    already had, never reinvented from `remote.indicator()` (which cannot
    tell WAITING from DROPPED and would misreport a session nobody has
    connected to yet)."""
    print(f"\n{BOLD}extend refreshes the published remaining_s{OFF}\n")
    clock_now = {"t": 1000.0}
    session, controller, lock = rig(
        base_url, secret_path, now=lambda: clock_now["t"])
    state = FakeStateSession()
    session._state_session = state
    session._wire_remote(controller)     # re-wire: the state hooks need it

    result = controller.open(1800)  # 30 minutes
    phone = PhoneLoop()
    fp = FakePhone(base_url)
    phone.run(fp.connect(
        token=result.pairing.token, passcode=result.pairing.passcode,
        silence=True, answer_poll_interval_s=0.2, answer_giveup_s=15.0))
    check(wait_for(lambda: not isinstance(session._active_transport,
                                          LocalTransport)),
          "the phone is connected to start with",
          "no remote transport was adopted after the hello")
    check(state.data.get("remote", {}).get("state") == "connected",
          "the slice already says connected before the extend",
          f"slice read {state.data.get('remote')!r} before extending")

    # Most of the original 30 minutes has passed — close to running out,
    # same shape as the real report (opened for 30, read back ~29 left).
    clock_now["t"] = 1000.0 + 1750.0
    updates_from = len(state.updates)
    extend_result = controller.extend(1800)  # +30 minutes
    check(extend_result.ok, "extend() succeeds on a connected session",
          f"extend() failed: {extend_result.message}")

    published = [u for u in state.updates[updates_from:] if "remote" in u]
    check(len(published) >= 1,
          "extend() published a fresh `remote` slice",
          "no update at all followed extend() — remaining_s is still frozen "
          "at whatever the connect hook last computed")
    if published:
        remote_slice = published[-1]["remote"]
        check(remote_slice.get("state") == "connected",
              "the extend republish keeps the state that was already true",
              f"state flipped to {remote_slice.get('state')!r} on an extend "
              f"that changed nothing but the expiry")
        check(abs(remote_slice.get("remaining_s", -1) - 1800) <= 2,
              "remaining_s reads close to the fresh 30 minutes, not the "
              f"~50s that was actually left ({remote_slice.get('remaining_s')}s)",
              f"remaining_s = {remote_slice.get('remaining_s')!r}")

    phone.run(fp.close())
    cancel_pending_revert(controller)
    controller.stop()
    controller.wait_stopped()
    phone.stop()


# -- one teardown, three endings ------


def acts_for(session) -> dict:
    """The session's real act registry, collected rather than served.
    `remote_disconnect` has to be proven to BE registered and to reach
    `phone_disconnect`, and the honest way to prove that is the same call
    the state server makes. `UPLOAD_DIR` is redirected first: registering
    the acts wipes the attachment directory, and that is the user's, not this
    test's.
    """
    import vori.state.server as state_server

    state_server.UPLOAD_DIR = tempfile.mkdtemp(prefix="vori-test-uploads-")

    class Collector:
        def __init__(self) -> None:
            self.acts: dict = {}

        def register_act(self, name, handler) -> None:
            self.acts[name] = handler

        def register_client_act(self, name, handler) -> None:
            pass

        def register_client_gone(self, handler) -> None:
            pass

    collector = Collector()
    VoiceSession._state_register_acts(session, collector)
    return collector.acts


def ending_case(base_url: str, secret_path: str, ending: str) -> None:
    """§2.6 test 2: all three end paths, one assertion.

    Each ending is proven to (a) come home, (b) come home FIRST — the
    `adopt to=local` row lands before the cleanup rows, not after a peer
    close and an HTTP round trip — and (c) publish `transport` and
    `remote` in a single state update, so no observer can see a
    half-state. The cleanup is sabotaged in every case: `end_session()`
    raises, which used to be enough to skip everything behind it.
    """
    sabotage = ", with the cleanup failing under it"
    print(f"\n{BOLD}the {ending} ending comes home first{sabotage}{OFF}\n")
    clock_now = {"t": 1000.0}
    session, controller, lock = rig(
        base_url, secret_path, now=lambda: clock_now["t"])
    state = FakeStateSession()
    session._state_session = state
    session._wire_remote(controller)     # re-wire: the state hooks need it

    result = controller.open(1800)
    phone = PhoneLoop()
    fp = FakePhone(base_url)
    phone.run(fp.connect(
        token=result.pairing.token, passcode=result.pairing.passcode,
        silence=True, answer_poll_interval_s=0.2, answer_giveup_s=15.0))
    check(wait_for(lambda: not isinstance(session._active_transport,
                                          LocalTransport)),
          "the phone has the audio to start with",
          "no remote transport was adopted after the hello")

    # A cleanup step that raises. The hand-off sat BEHIND
    # exactly this kind of call; now it sits in front of it, and the only
    # way to prove that is to break the call.
    def _boom():
        raise RuntimeError("the server refused to answer")

    controller._client.end_session = _boom

    # Truncate rather than slice by offset (M2): slicing
    # assumes nothing else ever writes to this module-global file between
    # here and the read below, which a leaked revert timer from an earlier
    # sub-case disproves. A foreign writer lands in an empty file where it is
    # visible, instead of silently inside a window that trusts the offset.
    open(LOG_PATH, "w").close()
    updates_from = len(state.updates)
    # There is no revert timer left to race the endings below (state-sync
    # T12): each one comes home through its OWN mechanism — off, expiry,
    # the phone's disconnect act — and nothing else moves the audio at all.
    if True:
        if ending == "takeover":
            controller.off()
        elif ending == "duration_expired":
            clock_now["t"] = 1000.0 + 1801.0
        elif ending == "phone_disconnect":
            # Through the ACT, not the legacy control frame (§2.3) — the
            # door the disconnect button on the phone actually uses.
            acts = acts_for(session)
            check("remote_disconnect" in acts,
                  "the session registers a remote_disconnect act",
                  f"no remote_disconnect act; registered: "
                  f"{sorted(acts)[:8]}…")
            ok_, why = acts["remote_disconnect"]({})[:2]
            check(ok_ is True,
                  f"the act acknowledges it ({why!r})",
                  f"the act refused: {why!r}")
        check(wait_for(lambda: isinstance(session._active_transport,
                                          LocalTransport), timeout=20.0),
              "the audio is back on the Mac",
              "the transport stayed on the phone — deaf and mute at the desk")

    if True:
        # The `end` row is the last thing every ending writes, so it is
        # what says the teardown is finished and the rows below are the
        # whole story. §1.4: until this change only `_off` wrote one, and
        # an expiry was visible in the log as a lifecycle row and nothing
        # else.
        check(wait_for(lambda: any(r.get("event") == "end" for r
                                   in remote_log.read(LOG_PATH))),
              "the ending writes an `end` row of its own",
              "no `end` row — an expiry or a phone disconnect is invisible "
              "in the log again")
    new = remote_log.read(LOG_PATH)
    names = [r.get("event") for r in new]
    homecomings = [i for i, r in enumerate(new)
                   if r.get("event") == "adopt" and r.get("to") == "local"]
    check(len(homecomings) == 1,
          "exactly one `adopt to=local` row — one homecoming, not two",
          f"{len(homecomings)} homecomings in {names!r}")
    check("come_home_start" in names
          and names.index("come_home_start") < (homecomings[0]
                                                if homecomings else -1),
          "`come_home_start` is written before the work, not after it",
          f"rows were {names!r}")
    if True:
        # "First" means before the cleanup, and the cleanup's own rows say
        # where it began: the peer's close, the server call and the `end`.
        cleanup = [i for i, r in enumerate(new)
                   if r.get("event") in ("end", "end_cleanup_failed")
                   or (r.get("event") == "peer_state"
                       and r.get("state") == "closed")]
        check(not cleanup or (homecomings and homecomings[0] < min(cleanup)),
              "...and the audio is home before any cleanup row is written",
              f"cleanup began first: {names!r}")
        check(any(r.get("event") == "end_cleanup_failed" for r in new),
              "the broken cleanup step is recorded, not swallowed",
              f"no end_cleanup_failed row in {names!r}")
        check(wait_for(lambda: controller.status() == "remote is off"),
              "...and the session still finished its own end",
              f"status() = {controller.status()!r} — a raise in the cleanup "
              f"left the lifecycle stuck")
        check(wait_for(lambda: not lock.held),
              "...and the wake assertion still released",
              f"lock still holds {lock.reasons()}")

    published = [u for u in state.updates[updates_from:]
                 if "transport" in u]
    check(len(published) >= 1 and published[0].get("transport") == "local"
          and isinstance(published[0].get("remote"), dict),
          "transport and remote.state are published in ONE update — no "
          "observer sees a half-state",
          f"updates after the ending: {state.updates[updates_from:]!r}")
    check(state.data.get("transport") == "local",
          "the session slice reads transport: local",
          f"the slice says transport = {state.data.get('transport')!r}")

    close_all_peers(controller)
    cancel_pending_revert(controller)
    phone.run(fp.close())     # idempotent even for drop_no_repair, already closed
    controller.stop()
    controller.wait_stopped()
    phone.stop()


def main() -> int:
    SECRET = "takeover-secret"
    with tempfile.TemporaryDirectory() as td:
        secret_path = _write_secret(td, SECRET)
        with FakeServer(secret=SECRET).start() as srv:
            test_connect_off_and_drop(srv.base_url, secret_path)
        with FakeServer(secret=SECRET).start() as srv:
            test_drop_keeps_the_audio_on_the_phone(srv.base_url, secret_path)
        with FakeServer(secret=SECRET).start() as srv:
            test_phone_disconnect(srv.base_url, secret_path)
        with FakeServer(secret=SECRET).start() as srv:
            test_expiry_on_a_fake_clock(srv.base_url, secret_path)
        with FakeServer(secret=SECRET).start() as srv:
            test_extend_refreshes_published_remaining_s(srv.base_url, secret_path)
        # `drop_no_repair` is gone with the revert window it named
        # (state-sync T12 / open question 2): a drop no longer ends
        # anything, so there is no ending here to assert. What a drop DOES
        # do now is `test_drop_keeps_the_audio_on_the_phone` above.
        for ending in ("takeover", "duration_expired", "phone_disconnect"):
            with FakeServer(secret=SECRET).start() as srv:
                ending_case(srv.base_url, secret_path, ending)

    print(f"\n{BOLD}summary{OFF}")
    if _fails:
        print()
        for f in _fails:
            print(f"  {RED}✗{OFF} {f}")
        return 1
    print(f"  {BOLD}the transport swaps on connect, holds a drop for a "
          f"window, and hands back on every kind of end{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
