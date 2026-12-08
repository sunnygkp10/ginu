#!/usr/bin/env python3
"""The audio comes home, and the session is usable afterwards.
Every previous test in this family
asserted a POINTER: `_active_transport is a LocalTransport`,
`mouth.switch_calls == [..., None]`. Every one of them passed while the user
sat at the desk typing because nothing worked, and they passed because a
pointer is not a sound. `_active_transport` said local, the mouth was still
wired to a phone that had gone, and `come_home` read the pointer, agreed with
itself and refused.

So this file asserts two things and only two things, on every path:

    the Mac's speaker made the sound        (`room.heard()`)
    the Mac's microphone reached the session (`room.said()`)

Everything else here is scaffolding to get a real session into a broken
state and then ask those two questions. `Room` is a small audio model, not
a mock: a sink is somewhere audio LANDS, so speech into a dead phone's
sink is recorded as landing nowhere, exactly as it does in the room. The
tests that need a real ending drive the real `RemoteController` against a
fake server and a fake phone (the `test_remote_takeover.py` rig); the
tests that need a hang drive the real `VoiceSession` methods directly,
because a hang is not something a phone can be asked to cause.

The paths, from §3 of the design:
  1. `/remote off` — the phone closes cleanly
  2. the phone vanishes / ICE fails — the drop window expires
  3. the duration expires
  4. the phone's own disconnect button
  5. a teardown that half-completes (the server call raises under it)
  6. AN ADOPT THAT HANGS PART-WAY  ← the bug, path 11
  7. A REPROBE THAT NEVER RETURNS  ← path 12
  8. a reprobe that finishes after a phone connected ← path 13
  9. coming home twice
 10. the local devices refusing to reopen

Run:  uv run scripts/test_audio_homecoming.py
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

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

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

# The fake phone speaks the frame dialect, like test_remote_takeover.py's.
CFG.REMOTE_STATE_CLIENT = False
CFG.REMOTE_DROP_REVERT_S = 1.0          # the window, shortened for a test

LOG_PATH = os.path.join(tempfile.mkdtemp(prefix="vori-homecoming-log-"),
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
    return bool(cond)


def wait_for(cond, timeout: float = 15.0, step: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(step)
    return bool(cond())


def _spoken(where: list, text: str) -> bool:
    return any(isinstance(item, str) and item == text for item in where)


def rows(event: str) -> list[dict]:
    return [r for r in remote_log.read(LOG_PATH) if r.get("event") == event]


# ---------------------------------------------------------------------------
# The room: where sound actually goes.
# ---------------------------------------------------------------------------


class Room:
    """One Mac, one microphone, one speaker, and somewhere for sound to be
    lost. Nothing here is a spy — every list is a place audio physically
    ends up, and the assertions read them the way the user would: did I hear it,
    did it hear me.
    """

    def __init__(self) -> None:
        self.speaker: list[str] = []     # came out of the Mac
        self.nowhere: list[str] = []     # spoken into a closed device
        self.elsewhere: list[str] = []   # went to some other machine's sink
        self.heard_by_vori: list[str] = []   # reached the session
        # True while something else (the AEC helper, another process) owns
        # the local devices, so a plain stream cannot be opened on them.
        # This is §2.2: coming home used to ask PortAudio for a device the
        # canceller was still holding, and the failure mode of that is dead
        # air with nothing raised.
        self.devices_busy = False


class RoomSink:
    """A phone's speaker. `alive` goes False when the phone is gone — after
    which audio played into it is audio nobody hears, which is the whole of
    "it's basically saying nothing"."""

    def __init__(self, room: Room, name: str = "phone") -> None:
        self.room = room
        self.name = name
        self.alive = True
        self.played: list[str] = []

    def play(self, text: str) -> None:
        self.played.append(text)
        if not self.alive:
            self.room.nowhere.append(text)

    def flush(self) -> None:
        pass


class RoomSource:
    """A phone's microphone."""

    def __init__(self) -> None:
        self.on_audio = lambda frame: None
        self.alive = True

    def says(self, text: str) -> None:
        if self.alive:
            self.on_audio(text)

    def stop(self) -> None:
        self.alive = False


class RoomMouth:
    """`Mouth`, reduced to the one thing this file is about: where does a
    spoken sentence land."""

    def __init__(self, room: Room) -> None:
        self.room = room
        self.is_speaking = False
        # The real `Mouth.silent_for`: 0.0 while we are audible, otherwise
        # seconds since the room went quiet. The peer tick reads it to know
        # whether a quiet microphone is a failure or a person being polite.
        self.quiet_for = 999.0
        self.sink = None
        self.stream_open = True
        self.switch_calls: list[object] = []
        # A `switch_sink` that never returns: `hangs` arms it, `release`
        # lets it finish. Two events, because waiting on a set one returns
        # instantly and would prove nothing.
        self.hangs = threading.Event()
        self.release = threading.Event()
        # The shape, not the full hang above: `switch_sink`'s own
        # short wait times out and the leg lands a beat later anyway, on its
        # own thread — same as `Mouth._mode_ready`. None means "instant",
        # matching every other test in this file.
        self.late_delay: float | None = None
        self._mode_ready = threading.Event()
        self._mode_ready.set()

    def switch_sink(self, sink, wait: float = 2.0) -> bool:
        if self.hangs.is_set():
            self.release.wait(30.0)
        self.sink = sink
        self.switch_calls.append(sink)
        if self.late_delay is not None:
            delay = self.late_delay
            self._mode_ready.clear()

            def _land() -> None:
                time.sleep(delay)
                # Same as the real dispatcher (`Mouth._play_loop`): only the
                # switch whose sink is still current when it fires actually
                # lands. A superseded call's own `_land` finding `self.sink`
                # already moved on is a no-op, not a stale write.
                if self.sink is sink:
                    self.stream_open = True
                    self._mode_ready.set()

            threading.Thread(target=_land, daemon=True).start()
            return self._mode_ready.wait(timeout=wait)
        if sink is None:
            # A plain stream on the local device — which can fail to open,
            # and today does so at DEBUG verbosity and nowhere else.
            self.stream_open = not self.room.devices_busy
            return self.stream_open
        self.stream_open = True
        return True

    @property
    def silent_for(self) -> float:
        return 0.0 if self.is_speaking else self.quiet_for

    @property
    def output_live(self) -> bool:
        """`Mouth.output_live`: is the plain leg's device actually open.

        The same shape as the real one — the flag is only about the plain
        leg, so an injected sink answers False here and `alive` on the sink
        is the question instead.
        """
        return self.sink is None and self.stream_open

    def sink_settled(self, sink) -> bool:
        return (self.sink is sink and self.stream_open
                and self._mode_ready.is_set())

    def reopen_output(self) -> bool:
        if self.sink is not None:
            return False
        self.stream_open = not self.room.devices_busy
        return self.stream_open

    def close_output(self) -> bool:
        if self.sink is not None:
            return False
        self.stream_open = False
        return True

    def stop(self, salvage: bool = False) -> None:
        pass

    # -- what a person experiences ---------------------------------------
    def speak(self, text: str) -> None:
        sink = self.sink
        if isinstance(sink, RoomSink):
            sink.play(text)
        elif sink is not None:
            # Something else's speaker — a real `RemoteSink` in the tests
            # that drive a real phone. Wherever it went, it was not the Mac.
            self.room.elsewhere.append(text)
        elif self.stream_open:
            self.room.speaker.append(text)
        else:
            self.room.nowhere.append(text)


class RoomEars:
    """`Ears`, same reduction: does the Mac's own microphone reach us."""

    def __init__(self, room: Room) -> None:
        self.room = room
        self.quiet_for = 999.0
        self.source = None
        self.stream_open = True
        self.coupled: object = None
        self.rebind_calls: list[object] = []
        # A `rebind_source` that never returns — the hang. Two
        # events for the same reason the mouth has two.
        self.blocks = threading.Event()
        self.release = threading.Event()

    def rebind_source(self, source) -> bool:
        if self.blocks.is_set():
            self.release.wait(30.0)
        if self.source is not None:
            self.source.on_audio = lambda frame: None
        self.source = source
        self.rebind_calls.append(source)
        if source is None:
            self.stream_open = not self.room.devices_busy
            return self.stream_open
        source.on_audio = self._feed
        self.stream_open = True
        return True

    def reopen_input(self) -> bool:
        if self.source is not None:
            return False
        self.stream_open = not self.room.devices_busy
        return self.stream_open

    def close_input(self) -> bool:
        if self.source is not None:
            return False
        self.stream_open = False
        return True

    def set_coupled(self, coupled: bool) -> None:
        self.coupled = coupled

    def mark_alive(self) -> None:
        pass

    def _feed(self, frame) -> None:
        self.room.heard_by_vori.append(frame)

    # -- what a person experiences ---------------------------------------
    def mac_mic_says(self, text: str) -> None:
        """The user speaks into the room. It reaches the session only if the Mac's
        own capture stream is what the ears are listening to."""
        if self.source is None and self.stream_open:
            self._feed(text)


class FakeUI:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []
        self.tap = LineBuffer(2000)

    def event(self, kind: str, text: str, level: int = 1) -> None:
        self.events.append((kind, text))


class FakeScreen:
    def __init__(self) -> None:
        self.panels: dict = {}

    def status_line(self, vori_state: str) -> str:
        return f"vori {vori_state}"


class FakeBridge:
    alive = True


class Session:
    """The real methods, unbound, against a stub carrying exactly what they
    read — the pattern test_transport_swap.py established. Everything under
    test here is `VoiceSession`'s own code."""

    swap_gap = VoiceSession.swap_gap
    adopt_transport = VoiceSession.adopt_transport
    come_home = VoiceSession.come_home
    _bind_audio = VoiceSession._bind_audio
    # The debt latch: set when a rebuild leaves the local
    # path torn down, cleared by the next local `_bind_audio` that
    # lands. Nothing here tears a path down except where it says so.
    _local_path_torn = False
    # Plan C3: a rebuild deferred under a phone is owed to the homecoming.
    _device_switch_owed = False
    _audio_step = VoiceSession._audio_step
    _settle_audio_step = VoiceSession._settle_audio_step
    _AUDIO_STEP_SETTLE_BUDGET_S = VoiceSession._AUDIO_STEP_SETTLE_BUDGET_S
    _audio_is_local = VoiceSession._audio_is_local
    _audio_pointers_local = VoiceSession._audio_pointers_local
    _local_audio_live = VoiceSession._local_audio_live
    _say_home = VoiceSession._say_home
    _QUIET_HOMECOMINGS = VoiceSession._QUIET_HOMECOMINGS
    _local_binding = VoiceSession._local_binding
    _device_key = VoiceSession._device_key
    _improve_local_audio = VoiceSession._improve_local_audio
    _repair_local_audio = VoiceSession._repair_local_audio
    _claim_audio_epoch = VoiceSession._claim_audio_epoch
    _remote_slice = VoiceSession._remote_slice
    _publish_home = VoiceSession._publish_home
    _adopt_now = VoiceSession._adopt_now
    _wire_remote = VoiceSession._wire_remote
    # The recorded-explainer player (pages 3C) is not under test here.
    _wire_player = lambda self: None
    _wire_page_cues = lambda self: None
    _player_pause = lambda self, reason: None
    _log = lambda self, *a, **k: None          # the RenderQueue's log sink
    _remote_publish_link = VoiceSession._remote_publish_link
    _LINK_PUBLISH_S = VoiceSession._LINK_PUBLISH_S
    _on_remote_control = VoiceSession._on_remote_control
    _on_remote_text = VoiceSession._on_remote_text
    _local_audio_rebuild_deferred = VoiceSession._local_audio_rebuild_deferred

    def __init__(self) -> None:
        self.room = Room()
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
        self.mouth = RoomMouth(self.room)
        self.ears = RoomEars(self.room)
        self._utterance_in_flight = False
        self._pending_consent = None
        self._main_gate = None
        self._resume_timer = None
        self._pending_restart = None
        self.ui = FakeUI()
        self._typed_q: queue.Queue = queue.Queue()
        self._active_transport: Transport = LocalTransport(self)
        self.screen = FakeScreen()
        self.typed: list[str] = []
        self.panel_inputs: list[tuple[str, str]] = []
        self._remote = None
        self.reprobe_calls = 0
        self.refresh_portaudio_calls = 0
        # `come_home`/`_repair_local_audio` pause the real watchdog on a
        # successful homecoming; absent here exactly as it is on a real `Session` before
        # `_start_watchdog()` has run.
        self._watchdog = None

    # -- the two questions this file exists to ask -----------------------

    def heard(self, text: str) -> bool:
        """Did the Mac's speaker make the sound?"""
        self.mouth.speak(text)
        return _spoken(self.room.speaker, text)

    def said(self, text: str) -> bool:
        """Did the Mac's microphone reach the session?"""
        self.ears.mac_mic_says(text)
        # A phone that was attached fed real numpy frames down the same
        # path, so this looks for OUR phrase rather than asking `in` about a
        # list of arrays.
        return _spoken(self.room.heard_by_vori, text)

    def usable(self, tag: str) -> bool:
        """Both, with a fresh phrase each time so a stale one cannot pass."""
        return self.heard(f"out-{tag}") and self.said(f"in-{tag}")

    # -- the rest of what the real methods read --------------------------

    def _status(self) -> dict:
        return {"activity": "listening"}

    def _on_typed_line(self, text: str, preempt: bool = True) -> None:
        self.typed.append(text)

    def _on_panel_input(self, label: str, text: str) -> None:
        self.panel_inputs.append((label, text))

    def _log(self, line: str) -> None:
        pass

    def _reprobe_posture(self, force: bool = False,
                          device_changed: bool = False) -> None:
        self.reprobe_calls += 1

    def _refresh_portaudio(self) -> None:
        # The real one terminates and re-initialises PortAudio itself —
        # real hardware, not something a fake session touches. This file's
        # `room.devices_busy` already stands in for "will a device open",
        # so the fake here is only ever the COUNT: whether the narrow
        # repair called it before reopening (§A.3, `-9986`).
        self.refresh_portaudio_calls += 1


# The homecoming re-measures the room only when the hardware moved (§4.4),
# so these tests own the answer to "what devices are we on".
from vori import coupling as _coupling_mod  # noqa: E402

_ROOM_KEY = ["desk:the-same-earphones"]
_coupling_mod.device_key = lambda: _ROOM_KEY[0]


def phone_transport(session: Session) -> Transport:
    return Transport(source=RoomSource(), sink=RoomSink(session.room),
                     text=lambda t: None, display="remote")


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


class PhoneLoop:
    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever,
                         name="fake-phone", daemon=True).start()

    def run(self, coro, timeout: float = 25.0):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def stop(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)


def rig(base_url: str, secret_path: str, now=None):
    session = Session()
    lock = WakeLock(spawn=FakeProc)
    kwargs = dict(base_url=base_url, secret_path=secret_path,
                  offer_poll_s=0.2, wakelock=lock)
    if now is not None:
        kwargs["now"] = now
    controller = RemoteController(**kwargs)
    session._remote = controller
    session._wire_remote(controller)
    return session, controller, lock


# ---------------------------------------------------------------------------
# 1-5. the real endings, with a real controller and a real phone
# ---------------------------------------------------------------------------


def real_ending(base_url: str, secret_path: str, ending: str) -> None:
    """One phone, attached, then taken away the named way. The assertion is
    the same every time and it is not about a flag."""
    print(f"\n{BOLD}{ending}: the audio ends up on the Mac and the session "
          f"is usable{OFF}\n")
    clock = [1_000_000.0]
    before_done = len(rows("come_home_done"))
    session, controller, lock = rig(
        base_url, secret_path,
        now=(lambda: clock[0]) if ending == "duration_expired" else None)

    result = controller.open(2700)
    if not check(result.ok, "the session opens", f"open() failed: {result.message}"):
        return
    phone = PhoneLoop()
    fp = FakePhone(base_url)
    phone.run(fp.connect(token=result.pairing.token,
                         passcode=result.pairing.passcode, silence=True,
                         answer_poll_interval_s=0.2, answer_giveup_s=15.0))
    if not check(wait_for(lambda: not isinstance(session._active_transport,
                                                 LocalTransport)),
                 "the phone has the audio",
                 "the phone never got the audio, so there is nothing to bring "
                 "home"):
        controller.stop(); phone.stop(); return
    check(not session.heard("hello over there"),
          "...and the Mac's speaker is silent while it does",
          "the Mac spoke while the phone owned the audio")

    if ending == "takeover":
        controller.off()
    elif ending == "phone_disconnect":
        controller.phone_disconnect()
    elif ending == "duration_expired":
        clock[0] += 3000.0
    elif ending == "half_torn_down":
        # §3 path 10: the cleanup behind the homecoming raises. The audio
        # is not allowed to be stranded behind it.
        controller._client.end_session = lambda: (_ for _ in ()).throw(
            RuntimeError("the server never answered"))
        controller.off()

    check(wait_for(lambda: session.usable(ending), timeout=20.0),
          "the Mac speaks and hears again",
          f"after {ending} the Mac was still deaf or mute — spoken into "
          f"nowhere: {session.room.nowhere!r}")
    check(session._audio_is_local(),
          "...and the session agrees it is home, all three of the mouth, "
          "the ears and the owner",
          f"mouth.sink={session.mouth.sink!r} ears.source="
          f"{session.ears.source!r} owner={session._active_transport!r}")
    # The row that was missing. `come_home_start` with nothing
    # after it made a nineteen-minute outage invisible; the success case has
    # to be just as loud, or the absence of a row proves nothing.
    check(wait_for(lambda: len(rows("come_home_done")) > before_done,
                   timeout=5.0),
          "...and the homecoming wrote a terminal row saying it finished",
          f"come_home_start with no come_home_done after it, on the path "
          f"that worked: {rows('come_home_start')[-2:]!r}")
    check(any("audio is back on this Mac" in text
              for _, text in session.ui.events),
          "...and said so on screen, as text",
          f"the audio moved and nobody was told: {session.ui.events!r}")
    # And it stays usable — a second homecoming, or a late timer, must not
    # take it away again.
    time.sleep(1.5)
    check(session.usable(f"{ending}-later"),
          "...and it is still usable a moment later, with every timer fired",
          f"the audio went away again after {ending}")

    controller.stop()
    phone.stop()


def a_vanished_phone_keeps_the_audio(base_url: str, secret_path: str) -> None:
    """No goodbye, no lifecycle transition — the phone just vanishes. This used
    to be the case the 8 s drop window existed for; that window is gone. While
    a remote connection is open the audio stays remote, and bringing it home is
    the user's own action.

    So the assertion is now the inverse of what it was. The audio stays
    where the SESSION put it; a transport being unhealthy is not a reason
    to move it. What makes that safe is the keyboard at the desk and the
    Disconnect control, both of which work throughout — and the thing it
    costs, stated so nobody rediscovers it as a bug, is that vori is deaf
    at the Mac until the phone comes back or the session is disconnected.
    """
    print(f"\n{BOLD}vanished: the audio stays on the phone, and the session "
          f"is still the phone's{OFF}\n")
    session, controller, lock = rig(base_url, secret_path)
    result = controller.open(2700)
    if not check(result.ok, "the session opens", f"open() failed: {result.message}"):
        return
    phone = PhoneLoop()
    fp = FakePhone(base_url)
    phone.run(fp.connect(token=result.pairing.token,
                         passcode=result.pairing.passcode, silence=True,
                         answer_poll_interval_s=0.2, answer_giveup_s=15.0))
    if not check(wait_for(lambda: not isinstance(session._active_transport,
                                                 LocalTransport)),
                 "the phone has the audio",
                 "the phone never got the audio"):
        controller.stop(); phone.stop(); return

    before = len(rows("come_home_start"))
    phone.run(fp.close())
    # Long enough that the old 8 s window would have fired twice over.
    time.sleep(3.0)
    check(len(rows("come_home_start")) == before,
          "nothing tries to bring the audio home",
          f"a homecoming ran anyway: {rows('come_home_start')[-2:]!r}")
    check(not isinstance(session._active_transport, LocalTransport),
          "...and the transport is still the phone's",
          f"the audio came home by itself: {session._active_transport!r}")
    check(any("audio stays on the phone" in text
              for _, text in session.ui.events),
          "...and the user is told where it is and how to get it back",
          f"nobody was told: {session.ui.events!r}")

    # And the door that makes this safe: ending the session at the Mac
    # still brings everything home, synchronously, as it always did.
    controller.off()
    check(wait_for(lambda: session.usable("after-disconnect"), timeout=20.0),
          "...and disconnecting at the Mac is still the way back",
          f"Disconnect left the Mac deaf: {session.room.nowhere!r}")

    controller.stop()
    phone.stop()


# ---------------------------------------------------------------------------
# 6. the adopt that hangs part-way, path 11
# ---------------------------------------------------------------------------


def adopt_hangs_part_way() -> None:
    print(f"\n{BOLD}an adopt that stops half-way is recoverable — the "
          f"the bug{OFF}\n")
    session = Session()
    transport = phone_transport(session)

    # The exact shape of the failure. `adopt_transport` moved the mouth to
    # the phone's sink and then blocked in `ears.rebind_source` — three
    # `adopt_start` rows with no `adopt` row in ~/.vori/remote-log.jsonl:57,
    # and no `adopt_hook_failed` beside them, so it did not raise. It hung.
    session.ears.blocks.set()
    adopting = threading.Thread(target=session.adopt_transport,
                                args=(transport,), daemon=True)
    adopting.start()
    check(wait_for(lambda: session.mouth.sink is transport.sink, timeout=5.0),
          "the mouth has reached the phone",
          "the hand-off never got as far as the mouth")
    check(session.ears.source is None,
          "...and the ears have not, because the hand-off is stuck there",
          "the ears moved, so this is not the half-way state")

    # The phone now goes away. THIS is the moment the old code lost: it read
    # `_active_transport`, which had not been written yet, decided the audio
    # was already local and wrote `come_home_noop` — while the reply was
    # going into a phone that had gone.
    transport.sink.alive = False
    did_work = session.come_home("takeover")
    check(did_work is True,
          "the homecoming RUNS from the half-way state",
          "come_home refused — it read a flag rather than the audio path, "
          "which is the whole of the failure")
    check(session.heard("are you still there"),
          "the Mac's speaker makes the sound again",
          f"vori was still speaking into the dead phone: "
          f"{session.room.nowhere!r}")
    check(session.said("yes I am here"),
          "...and the Mac's microphone reaches the session",
          "the Mac stayed deaf after the homecoming")
    session.ears.blocks.clear()
    session.ears.release.set()


# ---------------------------------------------------------------------------
# 7. a reprobe that never returns — path 12
# ---------------------------------------------------------------------------


def reprobe_never_returns() -> None:
    print(f"\n{BOLD}a room re-measurement that never returns cannot take the "
          f"audio with it{OFF}\n")

    class Wedged(Session):
        def __init__(self) -> None:
            super().__init__()
            self.entered = threading.Event()
            self.release = threading.Event()

        def _reprobe_posture(self, force: bool = False,
                          device_changed: bool = False) -> None:
            self.reprobe_calls += 1
            self.entered.set()
            self.release.wait(30.0)

    session = Wedged()
    transport = phone_transport(session)
    session.adopt_transport(transport)
    _ROOM_KEY[0] = "sofa:different-hardware"     # so the reprobe is earned
    transport.sink.alive = False
    session.come_home("drop_no_repair")

    check(session.entered.wait(5.0) and not session._come_home_settled.is_set(),
          "the re-measurement is running and has not returned",
          "the wedged reprobe never started, so this proves nothing")
    check(session.heard("still here"),
          "the Mac is already speaking, with the re-measurement still stuck",
          f"the Mac was mute while the reprobe hung — spoken into nowhere: "
          f"{session.room.nowhere!r}")
    check(session.said("and hearing"),
          "...and already hearing",
          "the Mac was deaf while the reprobe hung")
    check(session._local_audio_rebuild_deferred("a device changed") is False,
          "...and every rescue path is un-deferred while it hangs",
          "the rescues still defer, which is the self-sealing state the "
          "whole design exists to end")
    session.release.set()
    session._come_home_settled.wait(5.0)
    _ROOM_KEY[0] = "desk:the-same-earphones"
    check(session.usable("after-wedge"),
          "and the session is still usable once it finally unsticks",
          "the reprobe took the audio when it returned")


# ---------------------------------------------------------------------------
# 8. a reprobe that finishes AFTER a phone connected — path 13
# ---------------------------------------------------------------------------


def late_reprobe_cannot_steal() -> None:
    print(f"\n{BOLD}a slow re-measurement cannot steal the audio back from a "
          f"phone that arrived while it ran{OFF}\n")

    session = Session()
    # The real `_rebuild_audio_path` tail: capture the epoch, spend seconds
    # on hardware, then install. We run its two halves around a connect.
    epoch = session._audio_epoch
    transport = phone_transport(session)
    session.adopt_transport(transport)
    check(session.mouth.sink is transport.sink,
          "the phone has the audio",
          "the phone never got the audio")

    installed = session._bind_audio(LocalTransport(session), reason="reprobe",
                                   epoch=epoch)
    check(installed is False,
          "the stale install is refused",
          "a re-measurement that started before the phone connected "
          "installed its answer anyway")
    check(session.mouth.sink is transport.sink
          and session.ears.source is transport.source,
          "...and the phone still has the mic and the speaker",
          "the audio was taken back to a room nobody is in, with the owner "
          "still reading remote — silence with every rescue deferred")
    check(any(r.get("reason") == "reprobe" for r in rows("bind_stale")),
          "...and the refusal is on disk, not inferred",
          f"no bind_stale row: {rows('bind_stale')!r}")


# ---------------------------------------------------------------------------
# 9. twice is harmless
# ---------------------------------------------------------------------------


def twice_is_harmless() -> None:
    print(f"\n{BOLD}coming home twice — and from a state that is already "
          f"home{OFF}\n")

    session = Session()
    transport = phone_transport(session)
    session.adopt_transport(transport)
    transport.sink.alive = False

    before = len(rows("adopt"))
    first = session.come_home("drop_no_repair")
    second = session.come_home("takeover")
    session._come_home_settled.wait(5.0)
    check(first is True and second is False,
          "exactly one of the two callers did the work",
          f"first={first!r} second={second!r} — a racing revert timer and "
          f"session end must produce one homecoming")
    check(len([r for r in rows("adopt")[before:] if r.get("to") == "local"]) == 1,
          "one `adopt to=local` row, not two",
          "the second call did the hand-off again")
    check(session.usable("twice"),
          "and the session is usable, which is what harmless means",
          "the second homecoming broke the audio the first one restored")

    # The no-op is recorded rather than silent — "it was already local" and
    # "nothing ran" are different facts.
    check(any(r.get("reason") == "takeover" for r in rows("come_home_noop")),
          "the second caller is recorded, not silent",
          f"no come_home_noop row: {rows('come_home_noop')!r}")


# ---------------------------------------------------------------------------
# 10. the local devices refuse to reopen
# ---------------------------------------------------------------------------


def devices_refuse_to_reopen() -> None:
    print(f"\n{BOLD}when the Mac's own devices will not open, it says so — "
          f"it does not report success{OFF}\n")

    session = Session()
    transport = phone_transport(session)
    session.adopt_transport(transport)
    transport.sink.alive = False
    # §2.2: on speakers the canceller still holds the device the homecoming
    # is about to ask PortAudio for. `_open_plain_stream` returns False and
    # says so at DEBUG — invisible.
    session.room.devices_busy = True
    session.come_home("takeover")
    session._come_home_settled.wait(5.0)

    check(any(r.get("step") in ("sink", "source")
              for r in rows("audio_step_failed")),
          "the failed step is on disk with its name",
          f"the hand-off reported success: {rows('audio_step_failed')!r}")
    check(any("did not come back" in text for _, text in session.ui.events),
          "...and it is said out loud, at normal volume",
          f"a Mac that cannot hear said nothing: {session.ui.events!r}")
    check(not session.room.nowhere,
          "nothing was spoken into the dead phone in the meantime",
          f"still speaking into the phone: {session.room.nowhere!r}")

    # And the recovery, without a restart: the devices come free and the
    # ordinary machinery brings it back.
    session.room.devices_busy = False
    session._repair_local_audio("retry")
    check(session.usable("recovered"),
          "and once the device frees up the session recovers — no restart",
          "the session stayed dead after the device came back, which is the "
          "acceptance criterion")


# ---------------------------------------------------------------------------
# 11. a sink that lands just after its own short deadline
# ---------------------------------------------------------------------------


def sink_settles_after_its_own_short_wait() -> None:
    print(f"\n{BOLD}a sink that lands just after adopt's short wait is not a "
          f"failure forever{OFF}\n")

    # A real phone connect: `audio_step_failed` for `sink`, then
    # `adopt to=remote ok=false`, then nothing — yet the phone's speaker
    # worked moments later. `_bind_audio` passes `switch_sink` a 0.3s wait
    # so a draining sentence can't hold up the ears' half of the hand-off
    # (`adopt_transport`'s docstring), and that short wait is all the old
    # code ever asked. This pins the actual claim: after the adopt, is the
    # mouth ACTUALLY on the phone's sink — not what `switch_sink` returned.
    session = Session()
    session._AUDIO_STEP_SETTLE_BUDGET_S = 0.9
    transport = phone_transport(session)
    session.mouth.late_delay = 0.45  # past the 0.3s wait, inside the 0.9s budget

    before_failed = len(rows("audio_step_failed"))
    session.adopt_transport(transport)

    check(any(r.get("step") == "sink"
              for r in rows("audio_step_failed")[before_failed:]),
          "the short wait still times out and says so immediately",
          "the initial deadline stopped firing at all")
    check(not session.mouth.sink_settled(transport.sink),
          "...and at that instant the sink genuinely hasn't landed yet",
          "the test fixture landed before the deadline, proving nothing")

    check(wait_for(lambda: session.mouth.sink_settled(transport.sink),
                   timeout=2.0),
          "and shortly after, the mouth IS actually bound to the phone's "
          "sink",
          "the sink never actually settled onto the phone")
    check(wait_for(lambda: any(r.get("step") == "sink"
                              for r in rows("audio_step_late_ok")),
                   timeout=2.0),
          "...and the durable record ends up saying so, not staying wrong "
          "forever",
          f"no audio_step_late_ok row turned up: {rows('audio_step_late_ok')!r}")
    check(not any(r.get("step") == "sink"
                 for r in rows("audio_step_still_failed")),
          "no retry was needed for a hand-off that only needed more time",
          f"a late success still triggered a retry: "
          f"{rows('audio_step_still_failed')!r}")


# ---------------------------------------------------------------------------
# 12. a sink that never lands
# ---------------------------------------------------------------------------


def sink_that_never_settles_retries_then_says_so() -> None:
    print(f"\n{BOLD}a sink that never lands gets a retry, then says so out "
          f"loud{OFF}\n")

    session = Session()
    session._AUDIO_STEP_SETTLE_BUDGET_S = 0.3
    transport = phone_transport(session)
    session.mouth.late_delay = 30.0  # past the settle budget too — a real failure

    session.adopt_transport(transport)

    check(wait_for(lambda: any(r.get("step") == "sink"
                              for r in rows("audio_step_still_failed")),
                   timeout=2.0),
          "a hand-off that genuinely never lands is eventually declared "
          "failed, not left ambiguous",
          f"no audio_step_still_failed row: {rows('audio_step_still_failed')!r}")
    check(len([c for c in session.mouth.switch_calls if c is transport.sink])
          >= 2,
          "...after at least one retry, not silence",
          f"only one attempt was made: {session.mouth.switch_calls!r}")
    check(any("did not complete" in text for _, text in session.ui.events),
          "...and it is said out loud, at normal volume — a real failure "
          "stays loud",
          f"a sink that never came up said nothing: {session.ui.events!r}")


# ---------------------------------------------------------------------------
# 13. a slow settle check must not fight a newer, real bind
# ---------------------------------------------------------------------------


def slow_settle_does_not_resurrect_a_superseded_sink() -> None:
    print(f"\n{BOLD}a slow sink's late recheck must not fight a bind that "
          f"has since replaced it{OFF}\n")

    # The adopt to the phone is still mid-flight (past its own short wait,
    # still inside its settle budget) when the phone leaves and `come_home`
    # runs a SECOND, real `_bind_audio`. The first one's background recheck
    # must not retry `switch_sink(phone)` once it wakes up and finds a newer
    # hand-off has already moved the mouth on (§4.5's epoch guard, reused).
    session = Session()
    session._AUDIO_STEP_SETTLE_BUDGET_S = 0.6
    transport = phone_transport(session)
    session.mouth.late_delay = 0.9  # outlives both the wait AND the settle budget

    # Baselines, since ~/.vori/remote-log.jsonl is one shared file across
    # every test in this run — an earlier test's rows for the same reason
    # string must not be mistaken for this one's.
    before_stale = len(rows("audio_step_settle_stale"))
    before_retry_ok = len(rows("audio_step_retry_ok"))
    before_still_failed = len(rows("audio_step_still_failed"))

    session.adopt_transport(transport)
    session.come_home("takeover")

    check(session.mouth.sink is None,
          "come_home's own bind is the one that stuck",
          f"the phone's sink is still installed: {session.mouth.sink!r}")

    check(wait_for(lambda: any(
              r.get("step") == "sink" and r.get("reason") == "adopt"
              for r in rows("audio_step_settle_stale")[before_stale:]),
                   timeout=2.0),
          "the superseded settle check recognises itself as stale",
          f"no audio_step_settle_stale row for the adopt: "
          f"{rows('audio_step_settle_stale')[before_stale:]!r}")
    check(session.mouth.sink is None,
          "...and never touched the mouth — the newer bind still stands",
          f"the stale recheck resurrected the phone's sink: "
          f"{session.mouth.sink!r}")
    check(not any(r.get("step") == "sink" and r.get("reason") == "adopt"
                 for r in rows("audio_step_retry_ok")[before_retry_ok:]
                 + rows("audio_step_still_failed")[before_still_failed:]),
          "and it never retried at all, being stale",
          "a stale settle check retried anyway")


# ---------------------------------------------------------------------------
# 14. a step that RAISES — named in the terminal row, not swallowed
# ---------------------------------------------------------------------------


def a_raising_step_is_named_and_survivable() -> None:
    print(f"\n{BOLD}a homecoming step that raises: the rest still runs, and "
          f"the log says which step and what it raised{OFF}\n")

    # `come_home_start reason=drop_no_repair`, and then the remote log simply
    # ENDS. No completing row, no failure row, nothing, while the user talked
    # to a machine that could not hear
    # them and finally gave up and typed. The statement that killed it is not
    # recoverable from the evidence — that IS the defect being fixed here.
    session = Session()
    transport = phone_transport(session)
    session.adopt_transport(transport)
    transport.sink.alive = False

    def boom(sink, wait: float = 2.0) -> bool:
        raise RuntimeError("CoreAudio refused the device")

    working_switch = session.mouth.switch_sink
    session.mouth.switch_sink = boom

    before_failed = len(rows("come_home_failed"))
    session.come_home("drop_no_repair")
    session._come_home_settled.wait(5.0)

    check(isinstance(session._active_transport, LocalTransport),
          "the owner is local — every rescue path is un-deferred",
          f"the owner is still {session._active_transport!r}, which is the "
          f"self-sealing state where nothing can bring the mic back")
    check(session.said("can you hear me"),
          "...and the steps AFTER the raise still ran, so the Mac hears",
          "the raise abandoned the sequence and the ears never came home")

    failed = rows("come_home_failed")[before_failed:]
    check(bool(failed),
          "there is a terminal row — the homecoming does not end in silence",
          "come_home_start with nothing after it, which is the "
          "nineteen-minute outage exactly")
    check(bool(failed) and failed[0].get("step") == "sink",
          "...naming the step that went wrong",
          f"the row does not name the step: {failed!r}")
    check(bool(failed) and "CoreAudio refused" in (failed[0].get("error") or ""),
          "...and carrying the exception it raised",
          f"the row does not carry the exception: {failed!r}")
    check(any("did NOT come back" in text for _, text in session.ui.events),
          "...and the user is told, on screen, that the mic is still pointed away",
          f"a Mac that could not get its audio back said nothing: "
          f"{session.ui.events!r}")

    # And the recovery is a repeat, not a restart (§4.7 guarantee 1).
    session.mouth.switch_sink = working_switch
    session.come_home("drop_no_repair")
    session._come_home_settled.wait(5.0)
    check(session.usable("after-raise"),
          "and once the device frees, coming home again fixes it — no restart",
          "the session stayed broken after the fault cleared")


# ---------------------------------------------------------------------------
# 15-16. a phone that is attached but never audible
# ---------------------------------------------------------------------------


class FakePeer:
    """A phone the session's hooks can be driven against by hand.

    Every attribute here is one a real `MacPeer` has, because the real
    controller's session loop reads them too: it goes on running while these
    tests drive the hooks, and a peer installed on `controller._peer` that
    lacks `state_mode` takes the whole loop down. Frame dialect, audio only —
    the same posture `CFG.REMOTE_STATE_CLIENT = False` at the top of this
    file sets for the tests that use a real phone.
    """

    def __init__(self) -> None:
        self.tracks: list = []
        self.on_track = None
        self.handlers: dict = {}
        self.connected = True
        self.state_mode = False
        self.idle_s = None
        # Read by `_adopt_offer`'s supersede path. Zero here:
        # these cases hand-drive a peer that is already connected.
        self.age_s = 0.0
        self.transport_state = "connected"
        self.channel_state = "open"
        self.capability: dict = {"display": False}
        self.columns = 40
        self.sent: list = []

    def add_track(self, track) -> None:
        self.tracks.append(track)

    def on(self, kind, fn) -> None:
        self.handlers[kind] = fn

    def send(self, message) -> None:
        self.sent.append(message)

    async def close(self) -> None:
        self.connected = False


def phone_mic(peer):
    """The `RemoteFrameSource` the session built for this peer, reached the
    way the peer itself holds it: `on_peer_built` sets `peer.on_track` to
    that source's own `start`."""
    return peer.on_track.__self__


def be_audible(peer) -> None:
    """One real inbound frame through the real `RemoteFrameSource._push`, so
    the freshness the peer tick reads is the one the phone actually writes."""
    import numpy as np
    from av import AudioFrame

    frame = AudioFrame(format="s16", layout="mono", samples=960)
    frame.planes[0].update(np.zeros(960, dtype=np.int16).tobytes())
    frame.sample_rate = 48_000
    phone_mic(peer)._push(frame)


def tick_peer(controller, peer) -> None:
    """One `on_peer_tick` against `peer`, with the controller's own session
    loop kept out of it.

    The loop ticks the attached peer too, and it also runs
    `_check_peer_idle`, which closes a peer that has gone quiet through the
    `closed()` hook `_wire_peer` installs. A `FakePeer` driven by hand was
    never wired for one, so leaving it attached lets the loop decide the
    result of a test about the tick — a race, with two different right
    answers. Handing the peer over for the length of one call and taking it
    straight back leaves exactly the code under test running.
    """
    controller._peer = peer
    try:
        controller._tick_peer()
    finally:
        controller._peer = None


def wired(base_url: str, secret_path: str):
    """A real controller with a real open session, driven by hand.

    The hooks under test are the session's own; what is faked is the peer
    and the loop that would call them, because the failures being pinned
    here — a phone that connects and is never audible, two dying peers in a
    row — are not things a phone can be asked to do on demand.
    """
    session, controller, _lock = rig(base_url, secret_path)
    result = controller.open(2700)
    if not result.ok:
        raise RuntimeError(f"open() failed: {result.message}")
    return session, controller


def attached_but_never_audible(base_url: str, secret_path: str) -> None:
    print(f"\n{BOLD}a phone that connects but never sends audio does not get "
          f"to keep the microphone{OFF}\n")

    # Eight `adopt_start` rows, each one taking the
    # mic out to a peer whose ICE then failed, every one of them ~45 s apart.
    # `on_peer_connected` fires when the DATA CHANNEL opens; the inbound
    # media track is a separate thing that may never arrive at all.
    session, controller = wired(base_url, secret_path)
    was_prove = CFG.REMOTE_AUDIO_PROVE_S
    was_stall = CFG.REMOTE_AUDIO_STALL_S
    CFG.REMOTE_AUDIO_PROVE_S = 0.4
    CFG.REMOTE_AUDIO_STALL_S = 0.4
    try:
        peer = FakePeer()
        controller.on_peer_built(peer)
        controller._peer = peer
        controller.on_peer_connected(peer)
        check(wait_for(lambda: not isinstance(session._active_transport,
                                             LocalTransport), timeout=5.0),
              "the phone is adopted on connect, as it always was",
              "the phone never got the audio, so there is nothing to take back")
        check(not session.heard("hello over there"),
              "...and the Mac is silent while it holds it",
              "the Mac spoke while the phone owned the audio")

        # No inbound frame has ever arrived. Tick past the deadline.
        before = len(rows("remote_audio_silent"))
        time.sleep(CFG.REMOTE_AUDIO_STALL_S + 0.1)
        controller._tick_peer()
        check(wait_for(lambda: session.usable("never-audible"), timeout=5.0),
              "the microphone comes back to the Mac, and the user can be heard",
              f"still deaf with a phone attached that never sent a frame — "
              f"spoken into nowhere: {session.room.nowhere!r}")
        check(len(rows("remote_audio_silent")) > before,
              "...with a row saying why, not a silent hand-off",
              f"no remote_audio_silent row: {rows('remote_audio_silent')!r}")
        check(any("nothing is coming from the phone" in text
                  for _, text in session.ui.events),
              "...and a line on screen saying it, per the announce rule",
              f"the audio moved and nobody was told: {session.ui.events!r}")
        check(controller.indicator() != "",
              "and the remote session is still open — only the audio moved",
              "taking the audio back ended the whole session")

        # THE OTHER DIRECTION. The phone becomes audible; the mic follows it
        # back without anyone typing anything, which is what stops this being
        # a one-way trapdoor that needs a reconnect to escape.
        controller._peer = peer
        be_audible(peer)
        controller._tick_peer()
        check(wait_for(lambda: not isinstance(session._active_transport,
                                             LocalTransport), timeout=5.0),
              "and when the phone does become audible the mic follows it "
              "back, on its own",
              "a phone that started working never got the audio back, which "
              "would need a reconnect to fix")
    finally:
        CFG.REMOTE_AUDIO_PROVE_S = was_prove
        CFG.REMOTE_AUDIO_STALL_S = was_stall
        controller.stop()


# ---------------------------------------------------------------------------
# 17. A SILENT USER IS NOT A DEPARTED PHONE
# ---------------------------------------------------------------------------


def a_quiet_person_is_not_a_dead_phone(base_url: str, secret_path: str) -> None:
    print(f"\n{BOLD}the user stops talking: the phone keeps the audio{OFF}\n")

    # `remote_audio_silent` fired repeatedly, and every drop began with one.
    # Each time the Mac ran `come_home` and the peer was superseded or dropped
    # within seconds. The phone's own `RTCIceCandidatePair.bytesSent` was still
    # a minute — am I still connected? It never reads a flag.
    session, controller = wired(base_url, secret_path)
    was_stall = CFG.REMOTE_AUDIO_STALL_S
    was_speak = CFG.REMOTE_AUDIO_SPEAK_GRACE_S
    was_idle = CFG.REMOTE_PEER_IDLE_S
    CFG.REMOTE_AUDIO_STALL_S = 0.4
    CFG.REMOTE_AUDIO_SPEAK_GRACE_S = 0.2
    CFG.REMOTE_PEER_IDLE_S = 5.0        # the phone pings well inside this
    try:
        peer = FakePeer()
        peer.state_mode = True          # vori-web's dialect: it pings
        controller.on_peer_built(peer)
        controller._peer = peer
        controller.on_peer_connected(peer)
        be_audible(peer)
        controller._tick_peer()
        check(wait_for(lambda: not isinstance(session._active_transport,
                                              LocalTransport), timeout=5.0),
              "the phone has the audio while the user is talking into it",
              "the phone never got the audio, so there is nothing to lose")

        # The user stops talking. The microphone sends nothing; the phone is
        # otherwise perfectly fine and keeps pinging down the data channel,
        # which is what `idle_s` measures.
        peer.idle_s = 0.5
        before_home = len(rows("come_home_start"))
        for _ in range(4):
            time.sleep(CFG.REMOTE_AUDIO_STALL_S + 0.1)
            peer.idle_s = 0.5           # the ping lands again
            controller._tick_peer()

        check(not isinstance(session._active_transport, LocalTransport),
              "...and after half a minute of the user saying nothing it still "
              "has it",
              "going quiet took the audio off the phone the user is holding")
        check(len(rows("come_home_start")) == before_home,
              "...with no homecoming at all, not even a quiet one",
              f"a silence hung up on the user: "
              f"{rows('come_home_start')[-2:]!r}")
        session.mouth.speak("are you still there")
        check(not session.room.speaker and not session.room.nowhere,
              "...and vori's reply still goes to the phone, not the desk",
              f"vori answered the empty desk: speaker={session.room.speaker!r} "
              f"nowhere={session.room.nowhere!r}")
        check(controller.indicator() != "",
              "...and the session is still open",
              "a quiet moment ended the remote session")

        # The stall IS noticed — the row is the difference between this and
        # doing nothing — it simply is not acted on.
        stalls = [r for r in rows("remote_audio_silent") if not r.get("acted")]
        check(bool(stalls),
              "the stall is still recorded, so a real one is diagnosable",
              "the Mac noticed nothing at all, which is how the next one "
              "gets re-derived from scratch")

        # AND THE PROTECTION IS NOT GONE. When the phone goes quiet in BOTH
        # directions it really has left, and the microphone comes back — the
        # failure this watchdog was written for. The controller's own loop
        # reaches the same verdict on the same evidence — `_check_peer_idle`
        # closes a peer that has said nothing for REMOTE_PEER_IDLE_S — and in
        # the real thing that is a second right answer arriving a beat sooner.
        # Here it is only noise: it closes the peer through the `closed()` hook
        # that `_wire_peer` installs, and this FakePeer is driven by hand and
        # was never wired for one, so whichever of the two won the race decided
        # the result. So the peer is handed to the tick under test and taken straight
        # back, and the loop never sees it.
        controller._peer = None
        peer.idle_s = CFG.REMOTE_PEER_IDLE_S + 1.0

        def tick_once() -> bool:
            controller._peer = peer
            try:
                controller._tick_peer()
            finally:
                controller._peer = None
            return session.usable("gone-both-ways")

        check(wait_for(tick_once, timeout=10.0, step=0.2),
              "but a phone that goes quiet in BOTH directions still loses "
              "the microphone",
              f"the Mac stayed deaf behind a phone that had gone — transport "
              f"{type(session._active_transport).__name__}, peer "
              f"{controller._peer!r}, indicator {controller.indicator()!r}, "
              f"stalls {rows('remote_audio_silent')[-2:]!r}, drops "
              f"{rows('peer_drop')[-2:]!r}, superseded "
              f"{rows('peer_superseded')[-2:]!r}, idle "
              f"{rows('peer_idle_timeout')[-2:]!r}, reverts "
              f"{rows('revert_timeout')[-2:]!r}, homecomings "
              f"{rows('come_home_start')[-2:]!r}")
    finally:
        CFG.REMOTE_AUDIO_STALL_S = was_stall
        CFG.REMOTE_AUDIO_SPEAK_GRACE_S = was_speak
        CFG.REMOTE_PEER_IDLE_S = was_idle
        controller.stop()


def the_clock_stops_while_vori_talks(base_url: str, secret_path: str) -> None:
    print(f"\n{BOLD}vori is talking, so of course the user is quiet{OFF}\n")

    # The other half of: three of the four firings landed within
    # two seconds of a `sink_play` row — vori was mid-sentence. Six seconds
    # of quiet in a voice assistant is not an outage, it is the assistant
    # having the floor.
    session, controller = wired(base_url, secret_path)
    was_stall = CFG.REMOTE_AUDIO_STALL_S
    was_speak = CFG.REMOTE_AUDIO_SPEAK_GRACE_S
    CFG.REMOTE_AUDIO_STALL_S = 0.4
    CFG.REMOTE_AUDIO_SPEAK_GRACE_S = 2.0
    try:
        peer = FakePeer()
        peer.state_mode = True
        peer.idle_s = CFG.REMOTE_PEER_IDLE_S + 1.0   # even a quiet channel
        controller.on_peer_built(peer)
        controller._peer = peer
        controller.on_peer_connected(peer)
        be_audible(peer)
        check(wait_for(lambda: not isinstance(session._active_transport,
                                              LocalTransport), timeout=5.0),
              "the phone has the audio",
              "the phone never got the audio")
        controller._peer = None

        # vori is saying something long. The user is silent because they are
        # listening to it — and the data channel is quiet too, so every
        # OTHER reason to hang up is present. The grace is the only thing
        # standing between the user and a dropped call.
        session.mouth.is_speaking = True
        before_home = len(rows("come_home_start"))
        for _ in range(3):
            time.sleep(CFG.REMOTE_AUDIO_STALL_S + 0.1)
            tick_peer(controller, peer)
        check(len(rows("come_home_start")) == before_home
              and not isinstance(session._active_transport, LocalTransport),
              "listening to a long answer never costs the user the connection",
              "vori hung up on the user for listening to vori")

        # And when the answer ends and the user still says nothing, the ordinary
        # rules resume — the grace is a pause on the clock, not a way to
        # switch it off.
        session.mouth.is_speaking = False
        session.mouth.quiet_for = CFG.REMOTE_AUDIO_SPEAK_GRACE_S + 1.0
        check(wait_for(lambda: (tick_peer(controller, peer)
                                or session.usable("after-the-answer")),
                       timeout=10.0, step=0.2),
              "...and once vori stops, a phone that is gone in every "
              "direction still loses the microphone",
              "the speaking grace turned into a permanent exemption")
    finally:
        session.mouth.is_speaking = False
        CFG.REMOTE_AUDIO_STALL_S = was_stall
        CFG.REMOTE_AUDIO_SPEAK_GRACE_S = was_speak
        controller.stop()


def drop_storm_keeps_the_audio_on_the_phone(base_url: str, secret_path: str) -> None:
    """Two peers dying in a row used to bring the audio home at once.

    state-sync T12 removes that: a transport's health does not move the audio,
    and "the connection keeps
    dropping" is a statement about transport health. So the storm rule
    keeps everything it was actually for — the counter, the row, the line
    on screen — and stops being a homecoming.

    The rule it DOES still have teeth in is the adopt withhold, and only
    where withholding is the better of two places: if the audio is at the
    Mac, a storm-era peer has to be audible before it gets the mic. If the
    audio is still pointed at a peer that just died, adopting the new one
    is unambiguously better than parking, and it happens at once.
    """
    print(f"\n{BOLD}two peers dying in a row: the audio stays where the "
          f"session put it{OFF}\n")

    session, controller = wired(base_url, secret_path)
    was_proven = CFG.REMOTE_PEER_PROVEN_S
    CFG.REMOTE_PEER_PROVEN_S = 30.0      # nothing here lives that long
    try:
        peer = FakePeer()
        controller.on_peer_built(peer)
        controller._peer = peer
        controller.on_peer_connected(peer)
        controller._peer = None
        controller.on_peer_closed(peer)
        time.sleep(0.4)
        check(not isinstance(session._active_transport, LocalTransport),
              "the first drop leaves the audio on the phone",
              "the very first blip took the audio home")

        before = len(rows("come_home_start"))
        peer2 = FakePeer()
        controller.on_peer_built(peer2)
        controller._peer = peer2
        controller.on_peer_connected(peer2)
        controller._peer = None
        controller.on_peer_closed(peer2)
        time.sleep(1.0)
        check(len(rows("come_home_start")) == before,
              "the second drop does not bring it home either",
              f"a homecoming ran on the storm path: "
              f"{rows('come_home_start')[-2:]!r}")
        check(not isinstance(session._active_transport, LocalTransport),
              "...the transport is still the phone's",
              f"the audio moved: {session._active_transport!r}")
        check(any("keeps dropping" in text for _, text in session.ui.events),
              "...and the user is told it keeps dropping, and what their two doors are",
              f"nobody was told: {session.ui.events!r}")
        check(any("disconnect the remote session" in text
                  for _, text in session.ui.events),
              "...naming Disconnect and the keyboard, not a countdown",
              f"the line did not say how to get the audio back: "
              f"{session.ui.events!r}")

        # A third peer takes the audio at once. Parking it would leave the
        # mic and speaker on the peer that just died, which is not the
        # cautious option — it is the only strictly worse one.
        peer3 = FakePeer()
        controller.on_peer_built(peer3)
        controller._peer = peer3
        controller.on_peer_connected(peer3)
        check(wait_for(lambda: session._active_transport.source
                       is phone_mic(peer3), timeout=5.0),
              "a peer arriving mid-storm is adopted rather than parked "
              "behind a dead one",
              f"the new peer was withheld while the audio pointed at a "
              f"corpse: {session._active_transport!r}")
    finally:
        CFG.REMOTE_PEER_PROVEN_S = was_proven
        controller.stop()


# ---------------------------------------------------------------------------


def every_step_writes_a_started_row() -> None:
    print(f"\n{BOLD}a hang is localised: every step writes a 'started' row "
          f"before it runs{OFF}\n")

    # A hang wrote `come_home_start` and then nothing — no
    # terminal row, no `adopt`, silence while the process
    # stayed alive. `_audio_step` only spoke on failure or raise, so a hang
    # wrote nothing and the wedge was invisible. A per-step "started" row
    # means the last line before the silence names the step that hung.
    session = Session()
    before = len(rows("audio_step_started"))
    session._bind_audio(LocalTransport(session), reason="wedge-probe")
    started = {r.get("step") for r in rows("audio_step_started")[before:]
               if r.get("reason") == "wedge-probe"}
    check(started == {"sink", "source", "coupled"},
          "sink, source and coupled each write a 'started' row",
          f"missing per-step 'started' rows: {sorted(started)!r} — a hang "
          f"in an un-started step is invisible")


def rebind_source_tail_is_bounded() -> None:
    print(f"\n{BOLD}rebind_source's device-touching tail fails loud, it does "
          f"not hang{OFF}\n")

    from types import SimpleNamespace

    from vori.ears import Ears

    ears = Ears(on_utterance=lambda u: None)
    fake = SimpleNamespace(on_audio=None)
    # A wedged helper leaves the ears' frame lock held. That lock is the one
    # thing in `rebind_source`'s tail that can block, and it is the hang:
    # `_bind_audio` set the owner and the mouth/ears pointers and then died
    # before this lock released, so nothing ever wrote a terminal row.
    ears._lock.acquire()
    try:
        result: list = []
        done = threading.Event()
        threading.Thread(
            target=lambda: (result.append(ears.rebind_source(fake)),
                            done.set()),
            daemon=True, name="wedge-rebind").start()
        done.wait(2.0)
        check(done.is_set(),
              "the call returned within the bound — it did not hang",
              "rebind_source hung forever on the ears' frame lock")
        check(done.is_set() and result == [False],
              "...and it reported failure, so the homecoming can reach a row",
              f"a wedged tail returned {result!r}, not [False]")
    finally:
        ears._lock.release()

    # The same call with the lock free completes and clears the frames.
    ears._frames.append(None)
    check(ears.rebind_source(fake) is True and len(ears._frames) == 0,
          "...and with the lock free the same tail completes and clears "
          "the frames",
          "rebind_source failed with the lock free, so the bound breaks "
          "the normal path")


def dead_helper_is_repaired_not_nooped() -> None:
    print(f"\n{BOLD}a dead AEC helper behind honest pointers is revived, not "
          f"no-opped past{OFF}\n")

    class FakeAEC:
        def __init__(self) -> None:
            self.alive = True
            self.restarted = 0

        def restart(self) -> None:
            self.restarted += 1
            self.alive = True

        # T2.9 gave every AEC these three members and `_bind_audio` reads all
        # of them on whatever is in `self.aec`, every time. This branch
        # predates that, so its fake had none of them. Kept identical to
        # test_device_switch_aec.py's fake so the two move together.
        id = "coreaudio_vpio"

        def note_sink_adopted(self, adopted: bool) -> None:
            pass

        def cancellation(self):
            from vori.platform.audio import Cancellation
            return Cancellation("active")

    session = Session()
    aec = FakeAEC()
    session.aec = aec
    # Bind local audio to the helper so the mouth, ears and owner all point
    # at it — then let the helper die, the self-sealing state the wedge
    # leaves behind (`_audio_is_local()` True, the device behind it gone).
    session._bind_audio(LocalTransport(session), reason="wedge-setup")
    check(session._audio_is_local(),
          "the pointers say local, mouth and ears on the helper",
          "the setup did not bind local audio, so this proves nothing")
    aec.alive = False

    before_repair = len(rows("come_home_repair"))
    before_noop = len(rows("come_home_noop"))
    did_work = session.come_home("drop_storm")

    check(wait_for(lambda: aec.restarted >= 1, timeout=5.0),
          "come_home revived the dead helper (aec.restart ran)",
          "a dead helper was left dead — come_home no-opped past it")
    check(wait_for(lambda: any(r.get("reason") == "drop_storm"
                               for r in rows("come_home_repair")[before_repair:]),
                   timeout=5.0),
          "...and wrote come_home_repair, the row that was missing",
          f"no come_home_repair row for drop_storm: "
          f"{rows('come_home_repair')[-3:]!r}")
    check(not any(r.get("reason") == "drop_storm"
                  for r in rows("come_home_noop")[before_noop:]),
          "...and did not also claim the no-op",
          "the repair ran but come_home_noop was written too, which would "
          "hide the rescue from the log")
    check(did_work is False,
          "...and the full hand-off did not run again (still 'already home')",
          "the homecoming re-ran, which the no-op exists to prevent")


def repair_refreshes_portaudio() -> None:
    print(f"\n{BOLD}the narrow repair refreshes PortAudio before reopening "
          f"— PaErrorCode -9986, not a bad device{OFF}\n")

    # The trace's two `output_open_failed` rows were both `PaErrorCode -9986`
    # (paInternalError, device: "") — a stale PortAudio instance, not a bad
    # device id. Nothing on the narrow repair path used to call
    # `_refresh_portaudio`, so `reopen_output` reproduced the identical
    # error and recovery only arrived through `_reprobe_posture`, the
    # expensive fallback. This rigs `reopen_output` to fail with exactly
    # that shape — broken until the refresh runs — and checks the cheap
    # repair now clears it on its own.
    session = Session()

    real_reopen_output = session.mouth.reopen_output
    stale = {"cleared": False}

    def flaky_reopen_output() -> bool:
        if not stale["cleared"]:
            return False        # the stale-PortAudio failure, every time
        return real_reopen_output()

    session.mouth.reopen_output = flaky_reopen_output

    real_refresh = session._refresh_portaudio

    def refresh_and_clear() -> None:
        real_refresh()
        stale["cleared"] = True

    session._refresh_portaudio = refresh_and_clear

    before_repair = len(rows("come_home_repair"))
    before_reprobe = len(rows("come_home_reprobe"))

    session._repair_local_audio("stale-portaudio", escalate=True)

    check(session.refresh_portaudio_calls == 1,
          "the narrow repair refreshed PortAudio once, before reopening",
          f"expected exactly one refresh, got "
          f"{session.refresh_portaudio_calls}")
    check(any(r.get("reason") == "stale-portaudio" and r.get("ok") is True
              for r in rows("come_home_repair")[before_repair:]),
          "...and the repair now reports ok=true — the refresh cleared the "
          "exact thing that was failing",
          f"no successful come_home_repair row: "
          f"{rows('come_home_repair')[before_repair:]!r}")
    check(not any(r.get("after") == "repair"
                  for r in rows("come_home_reprobe")[before_reprobe:]),
          "...and the full reprobe — six unbounded CoreAudio calls and a "
          "room re-measurement — was never needed",
          f"a come_home_reprobe after=repair row was still written: "
          f"{rows('come_home_reprobe')[before_reprobe:]!r}")


def owed_rebuild_survives_the_phone() -> None:
    print(f"\n{BOLD}a device change deferred under a phone is owed, and the "
          f"homecoming pays it — plan C3{OFF}\n")

    # Two ways the
    # homecoming used to open against a device table from before the change.

    # (a) A device change lands while the phone holds the path, and the key
    # reads as unmoved by the time it comes home (the AirPods left and came
    # back). RED-PROOF: drop the `owed` arm in `_improve_local_audio` and
    # the reprobe check goes red — this homecoming reads as same-room.
    session = Session()
    session._device_switch_owed = False
    session.adopt_transport(phone_transport(session))
    deferred = session._local_audio_rebuild_deferred("audio device changed")
    check(deferred and session._device_switch_owed is True,
          "a device change under the phone is deferred AND owed",
          f"deferred={deferred!r} owed={session._device_switch_owed!r}")
    before = len(rows("come_home_reprobe"))
    session.come_home("takeover")
    session._come_home_settled.wait(5.0)
    new = rows("come_home_reprobe")[before:]
    check(session.reprobe_calls == 1 and len(new) == 1
          and new[0].get("owed") is True and new[0].get("moved") is False,
          "the homecoming took the reprobe tier on the debt alone",
          f"reprobes={session.reprobe_calls} rows={new!r}")
    check(session.usable("owed"),
          "...and the session is usable afterwards",
          "the owed homecoming left the Mac deaf or mute")

    # Refused, not postponed: `/remeasure` under a phone owes nothing.
    session = Session()
    session._device_switch_owed = False
    session.adopt_transport(phone_transport(session))
    session._local_audio_rebuild_deferred("remeasure requested", owed=False)
    session.come_home("takeover")
    session._come_home_settled.wait(5.0)
    check(session.reprobe_calls == 0,
          "a refused /remeasure under the phone does not buy a reprobe later",
          f"reprobes={session.reprobe_calls}")

    # (b) The phone reconnects (a remote→remote re-adopt) after the hardware
    # moved. RED-PROOF: drop the `was_local` guard in `adopt_transport` and
    # the second adopt overwrites the key with the new room — the homecoming
    # then reads as same-room and skips the reprobe.
    session = Session()
    session._device_switch_owed = False
    _ROOM_KEY[0] = "desk:the-same-earphones"
    try:
        session.adopt_transport(phone_transport(session))
        _ROOM_KEY[0] = "sofa:airpods-moved-while-away"
        session.adopt_transport(phone_transport(session))
        check(session._audio_key_at_adopt == "desk:the-same-earphones",
              "a re-adopt keeps the key from the first adopt",
              f"key={session._audio_key_at_adopt!r}")
        before = len(rows("come_home_reprobe"))
        session.come_home("phone_disconnect")
        session._come_home_settled.wait(5.0)
        new = rows("come_home_reprobe")[before:]
        check(session.reprobe_calls == 1 and len(new) == 1
              and new[0].get("moved") is True,
              "...so the homecoming sees the move and reprobes",
              f"reprobes={session.reprobe_calls} rows={new!r}")
    finally:
        _ROOM_KEY[0] = "desk:the-same-earphones"


def main() -> int:
    owed_rebuild_survives_the_phone()
    adopt_hangs_part_way()
    reprobe_never_returns()
    late_reprobe_cannot_steal()
    twice_is_harmless()
    devices_refuse_to_reopen()
    sink_settles_after_its_own_short_wait()
    sink_that_never_settles_retries_then_says_so()
    slow_settle_does_not_resurrect_a_superseded_sink()
    a_raising_step_is_named_and_survivable()
    every_step_writes_a_started_row()
    rebind_source_tail_is_bounded()
    dead_helper_is_repaired_not_nooped()
    repair_refreshes_portaudio()

    SECRET = "homecoming-secret"
    with tempfile.TemporaryDirectory() as td:
        secret_path = _write_secret(td, SECRET)
        for ending in ("takeover", "phone_disconnect", "duration_expired",
                       "half_torn_down"):
            with FakeServer(secret=SECRET).start() as srv:
                real_ending(srv.base_url, secret_path, ending)
        with FakeServer(secret=SECRET).start() as srv:
            a_vanished_phone_keeps_the_audio(srv.base_url, secret_path)
        with FakeServer(secret=SECRET).start() as srv:
            attached_but_never_audible(srv.base_url, secret_path)
        with FakeServer(secret=SECRET).start() as srv:
            a_quiet_person_is_not_a_dead_phone(srv.base_url, secret_path)
        with FakeServer(secret=SECRET).start() as srv:
            the_clock_stops_while_vori_talks(srv.base_url, secret_path)
        with FakeServer(secret=SECRET).start() as srv:
            drop_storm_keeps_the_audio_on_the_phone(srv.base_url, secret_path)

    print(f"\n{BOLD}summary{OFF}")
    if _fails:
        print()
        for f in _fails:
            print(f"  {RED}✗{OFF} {f}")
        return 1
    print(f"  {BOLD}every ending, every wedge: the Mac speaks, the Mac "
          f"hears, and nothing needed a restart{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
