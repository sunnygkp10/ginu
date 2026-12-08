#!/usr/bin/env python3
"""A remote connect PREEMPTS — the transport swap never waits for a gap.

remote/2 gated `adopt_transport` on a gap predicate borrowed from the
CONTEXT swap, and that predicate has now starved adoption twice:
  `swap_gap()`'s room-has-settled condition. Steady running water
    kept the VAD firing, the phone stayed connected and never adopted.
    The fix was a NARROWER gap (`_transport_gap`), audio-in-flight only.
  The narrower gap starved too, and worse, because its
    remaining conditions are self-sustaining: the user cannot hear anything on
    the phone, so the user keeps talking, so a turn is always running, so the
    swap defers again. The log just repeated "transport swap deferred".

The answer is not a better gap predicate; it is NO gap predicate. A phone
is connected deliberately, and that is an instruction, not an event to be
scheduled around. This file holds the new contract:
  1. PREEMPTION. Mid-turn, mid-speech, mid-utterance and with a spoken yes
     armed — all four old blockers set at once — the adopt still fires.
  2. THE ORDER. Mouth sink first, then the capture source, then coupled;
     and the sink hand-off must not be allowed to BLOCK on the sentence
     currently draining, or the mic hand-off is late by exactly the thing
     we are fixing.
  3. THE CONSENT SURVIVES the rebind — still armed, still answerable.
  4. THE ROUND TRIP. Back to local moves the mouth and ears off the remote
     sink/source directly and unconditionally, THEN reprobes as an
     improvement on top — not the other way round (a disconnect leaves the
     mic and speaker pointing at a dead peer; waiting there is deafness,
     not courtesy).
  4b. THE REPROBE CAN FAIL. the remote-revert wedge: production
     had the LocalTransport branch as a bare `_reprobe_posture()` call, so
     the mouth/ears never came home unless a watchdog pause, a PortAudio
     terminate/re-init and a forced room measurement all completed. A wedge
     anywhere in that chain left a live session deaf and mute on a dead
     peer, permanently — nothing rescues it, because every rescue path
     defers while `_active_transport` still reads non-local. A
     `_reprobe_posture` that raises must not undo, or even delay, the
     direct hand-off.
  4c. THE REPROBE CAN WEDGE. 6: a
     raise is the easy half. Whether the chain raised or blocked
     was never proven, so a `_reprobe_posture` that NEVER RETURNS must
     leave the mouth, the ears and `_active_transport` home while it hangs.
  4d. IDEMPOTENCE. The revert timer and the session end can fire together.
     One homecoming, one extra recorded no-op, never a half hand-off.
  4e. COUPLING COMES BACK. Adoption hands echo to the phone's browser AEC;
     the homecoming restores this room's own verdict — in the hand-off,
     not in the re-measurement that is allowed to fail.
  5. THE GUARD. A device change under an adopted remote transport is still
     deferred, and applies again after the revert.
  6. SHUTDOWN is the one remaining refusal — a liveness check, not a gap.
  7. THE LATCH. `_turn_active` is cleared in a `finally`. A raise out of
     `bridge.send` used to leave it ON for the life of the process, which
     is the failure that made every "is a turn running" reader — including
     the transport gate above — silently wrong forever.

Run:  python scripts/test_transport_swap.py
"""
from __future__ import annotations

import os
import queue
import sys
import tempfile
import threading
from types import SimpleNamespace
from typing import Callable

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# `VoiceSession.__init__` reads real machine state under `paths.home()`
# (`~/.vori` unless overridden) — scratch it before any vori import can
# resolve a path off of it, same as every other script that builds one.
os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-transportswap-"), "home")

import numpy as np  # noqa: E402

from vori import ui  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.ears import Ears  # noqa: E402
from vori.remote import log as remote_log  # noqa: E402
from vori.session import VoiceSession  # noqa: E402
from vori.transport import LocalTransport, Transport  # noqa: E402

# The homecoming's durable rows are half of what it promises, so they are
# asserted here — into a temp file of this run's own. Naming the path
# explicitly is what `log._path` treats as deliberate, so nothing lands
# beside the user's real remote log.
LOG_PATH = os.path.join(tempfile.mkdtemp(prefix="vori-swap-log-"),
                        "remote-log.jsonl")
os.environ["VORI_REMOTE_LOG_PATH"] = LOG_PATH
CFG.REMOTE_LOG_PATH = LOG_PATH


def rows(event: str | None = None) -> list[dict]:
    out = remote_log.read(LOG_PATH)
    return [r for r in out if event is None or r.get("event") == event]

GREEN, RED, OFF = "\033[32m", "\033[31m", "\033[0m"
_fails: list[str] = []


def ok(msg: str) -> None:
    print(f"  {GREEN}ok{OFF}  {msg}")


def bad(msg: str) -> None:
    _fails.append(msg)
    print(f"  {RED}FAIL{OFF}  {msg}")


def check(cond: bool, good: str, wrong: str) -> None:
    (ok if cond else bad)(good if cond else wrong)


# -- fakes: exactly what the methods under test read or call ----------------


class FakeSource:
    def __init__(self) -> None:
        self.on_audio: Callable[[np.ndarray], None] = lambda a: None

    def stop(self) -> None:
        pass


class FakeSink:
    def play(self, block: np.ndarray) -> None:
        pass

    def flush(self) -> None:
        pass


class FakeUI:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, int]] = []

    def event(self, kind: str, text: str, level: int = 1) -> None:
        self.events.append((kind, text, level))


class FakeMouth:
    # `Mouth.output_live`: this fake's plain leg is always open, so the
    # liveness half of `_audio_is_local` never fires here.
    output_live = True

    def __init__(self, order: list[str]) -> None:
        self.is_speaking = False
        self.sink: object = None
        self.switch_calls: list[object] = []
        self.switch_waits: list[float] = []
        self._order = order

    def switch_sink(self, sink, wait: float = 2.0) -> bool:
        self.sink = sink
        self.switch_calls.append(sink)
        self.switch_waits.append(wait)
        self._order.append("sink")
        return True


class FakeEars:
    def __init__(self, order: list[str], quiet_for: float = 999.0) -> None:
        self.quiet_for = quiet_for
        self.source: object = None
        self.rebind_calls: list[object] = []
        self.coupled_calls: list[bool] = []
        self._order = order

    def rebind_source(self, source) -> bool:
        self.source = source
        self.rebind_calls.append(source)
        self._order.append("source")
        return True

    def set_coupled(self, coupled: bool) -> None:
        self.coupled_calls.append(coupled)
        self._order.append("coupled")


class FakeBridge:
    alive = True


class Stub:
    """A session as `adopt_transport`/`_on_device_change` see it, and
    nothing else — the real, unbound methods run against it directly."""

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
    _device_key = VoiceSession._device_key
    _remote_slice = VoiceSession._remote_slice
    _publish_home = VoiceSession._publish_home
    _adopt_now = VoiceSession._adopt_now
    _local_audio_rebuild_deferred = VoiceSession._local_audio_rebuild_deferred
    _on_device_change = VoiceSession._on_device_change
    _device_event_action = VoiceSession._device_event_action
    _note_chosen_device_events = VoiceSession._note_chosen_device_events
    _publish_audio_devices = VoiceSession._publish_audio_devices
    _publish_audio_choice = VoiceSession._publish_audio_choice
    _cmd_remeasure = VoiceSession._cmd_remeasure

    def __init__(self) -> None:
        self.order: list[str] = []
        self._shutdown = threading.Event()
        self._shutdown_reason = ""
        # What `come_home` reads: its own lock and settle flag, this room's
        # coupling verdict, and the two optional collaborators it publishes
        # through (both absent here — a session can run without either).
        self._come_home_lock = threading.Lock()
        self._come_home_settled = threading.Event()
        self._come_home_settled.set()
        # 1: the single-writer lock,
        # its epoch, and the device key the homecoming compares against.
        self._audio_lock = threading.Lock()
        self._audio_epoch = 0
        self._audio_key_at_adopt = None
        # Earphones mode, so `_local_binding()` is (None, None) — the plain
        # streams these fakes stand in for.
        self.aec = None
        # No browser backend here (browser-audio Step 2) — native only.
        self.coupled = False
        self._remote = None
        self._state_session = None
        self.bridge = FakeBridge()
        self._turn_active = threading.Event()
        self._warming = False
        self.mouth = FakeMouth(self.order)
        self._utterance_in_flight = False
        self._pending_consent = None
        self._main_gate = None
        self._resume_timer = None
        self._pending_restart = None
        self.ears = FakeEars(self.order)
        self.ui = FakeUI()
        self._typed_q: queue.Queue = queue.Queue()
        self._active_transport: Transport = LocalTransport(self)
        # LocalTransport binds the typed-line DOOR (echo + preempt + enqueue),
        # not the bare queue — see transport.Transport.
        self.reprobe_calls = 0
        self._log_calls: list[str] = []
        # `come_home`/`_repair_local_audio` pause the real watchdog on a
        # successful homecoming; absent here exactly as it is on a real `Session` before
        # `_start_watchdog()` has run.
        self._watchdog = None
        self.no_ears = False

    def _reprobe_posture(self, force: bool = False,
                          device_changed: bool = False) -> None:
        self.reprobe_calls += 1
        self.order.append("reprobe")

    def _log(self, line: str) -> None:
        self._log_calls.append(line)

    def _on_typed_line(self, text: str, preempt: bool = True) -> None:
        self._typed_q.put(text)


def remote_transport() -> Transport:
    return Transport(source=FakeSource(), sink=FakeSink(),
                     text=lambda t: None, display="frame")


# 4: a homecoming re-measures the room
# only when the hardware moved while the user was away, so these tests have to be
# able to say whether it did. Patched at module level rather than per-Stub
# because `_improve_local_audio` imports `vori.coupling` directly — which is
# itself the honest shape: there is one answer to "what devices are we on",
# and it does not belong to the session.
from vori import coupling as _coupling_mod  # noqa: E402

_ROOM = ["desk:built-in-mic+built-in-speakers"]
_coupling_mod.device_key = lambda: _ROOM[0]


def moved_room() -> None:
    """The user walked back to a different set of hardware."""
    _ROOM[0] = f"elsewhere:{len(_ROOM)}"
    _ROOM.append("")


# ---------------------------------------------------------------------------
print("\n\033[1m1. preemption — a connect lands mid-everything and still fires\033[0m")

s1 = Stub()
remote1 = remote_transport()
# Every one of the old gap conditions at once. Each of these on its own used
# to defer the swap forever; the middle two are the pair that fed each other
# in the live hit.
s1._turn_active.set()
s1.mouth.is_speaking = True
s1._utterance_in_flight = True
s1._pending_consent = ("", "push to origin main")
s1.ears.quiet_for = 0.0        # and a loud room, the starver

fired = s1.adopt_transport(remote1)
check(fired is True,
      "adopts mid-turn, mid-speech, mid-utterance, mid-consent, in a loud room",
      "adopt_transport still deferred with the old blockers set")
check(s1.mouth.switch_calls == [remote1.sink],
      "the mouth moved to the remote sink",
      f"got {s1.mouth.switch_calls!r}")
check(s1.ears.rebind_calls == [remote1.source],
      "the ears moved to the remote source",
      f"got {s1.ears.rebind_calls!r}")
check(s1.ears.coupled_calls == [False],
      "coupled set False for a non-local transport",
      f"got {s1.ears.coupled_calls!r}")
check(s1._active_transport is remote1,
      "the active transport is the remote one",
      "active transport was not updated")
check(not any("deferred" in text for _, text, _ in s1.ui.events),
      "nothing was said about deferring, because nothing deferred",
      f"a deferral line was still printed: {s1.ui.events!r}")

# ---------------------------------------------------------------------------
print("\n\033[1m2. the order — mouth, then source, then coupled; and never blocking\033[0m")

check(s1.order == ["sink", "source", "coupled"],
      "sink → source → coupled, in that order",
      f"hand-off ran out of order: {s1.order!r}")
# The sink hand-off is synchronous in `Mouth.switch_sink` (it assigns
# `self.sink` before it waits), so a SHORT wait still moves playback — it
# only declines to sit out the sentence currently draining into PortAudio.
# `switch_sink`'s 2 s default here would delay the MIC hand-off by seconds
# on exactly the long replies the user is walking away from.
check(s1.mouth.switch_waits and s1.mouth.switch_waits[0] <= 0.5,
      f"the sink hand-off does not wait out the sentence in flight "
      f"(wait={s1.mouth.switch_waits[0]}s)",
      f"switch_sink was given wait={s1.mouth.switch_waits!r} — long enough "
      f"to hold up the mic behind a draining sentence")

# ---------------------------------------------------------------------------
print("\n\033[1m3. a pending consent survives the rebind\033[0m")

# The rebind drops the ears' unendpointed frame buffer, so a half-said "yes"
# is lost — accepted. What must NOT happen is the QUESTION going with it:
# `_pending_consent` is session state, and it has to still be armed and
# answerable on the phone.
check(s1._pending_consent == ("", "push to origin main"),
      "the armed spoken-yes is still armed after the swap",
      f"_pending_consent became {s1._pending_consent!r} — the question was "
      f"silently dropped by the rebind")

# ---------------------------------------------------------------------------
print("\n\033[1m4. the round trip — the hand-off runs directly, then _reprobe_posture\033[0m")

s2 = Stub()
remote2 = remote_transport()
check(s2.adopt_transport(remote2) is True, "adopted the remote transport",
      "adopt_transport refused with nothing blocking it")
check(s2.reprobe_calls == 0, "adopting remote never reprobes the local room",
      "adopting a remote transport called _reprobe_posture")

# A disconnect is not an instruction to move — but by the time it runs the
# peer is gone, so "waiting for a gap" means the mic hears nothing and the
# speech goes nowhere for the whole wait. Immediate is strictly better.
s2._turn_active.set()
s2.mouth.is_speaking = True
check(s2.adopt_transport(LocalTransport(s2)) is True,
      "reverting to local fires mid-turn too",
      "revert to LocalTransport was refused while a turn ran")
# The hand-off is synchronous and already done; the room re-measurement that
# follows it runs on its own thread, so the improvements are what we wait
# for here — never the audio (that is the point of the whole ordering).
s2._come_home_settled.wait(5.0)
check(s2.mouth.switch_calls == [remote2.sink, None],
      "the mouth came off the remote sink directly and unconditionally — "
      "not only as a side effect of _reprobe_posture returning",
      f"got {s2.mouth.switch_calls!r}")
check(s2.ears.rebind_calls == [remote2.source, None],
      "the ears came off the remote source directly and unconditionally",
      f"got {s2.ears.rebind_calls!r}")
# §4.4, and this is a CHANGE of contract from the version that shipped. The
# homecoming used to reprobe unconditionally, and the reprobe begins by closing
# both streams — so the "improvement" was the thing that could leave the Mac
# mute. Same room, same hardware: nothing is torn down, and the coupling
# verdict restored in the hand-off is the answer.
check(s2.reprobe_calls == 0,
      "a phone leaving the same room does NOT tear the local audio path "
      "down to re-measure it",
      f"the homecoming reprobed anyway ({s2.reprobe_calls} times) — that is "
      f"the unbounded teardown that left the user mute on 2026-09-06")
check(s2.order[-3:] == ["sink", "source", "coupled"],
      "the hand-off is the whole of the homecoming",
      f"order was {s2.order!r}")
check(isinstance(s2._active_transport, LocalTransport),
      "active transport is local again",
      "active transport was not restored to LocalTransport")

# ...and the other half of the same rule: hardware that genuinely moved
# while the user was away still earns a re-measurement.
s2m = Stub()
remote2m = remote_transport()
s2m.adopt_transport(remote2m)
moved_room()
s2m.come_home("takeover")
s2m._come_home_settled.wait(5.0)
check(s2m.reprobe_calls == 1,
      "a homecoming into DIFFERENT hardware does re-measure the room",
      f"expected exactly one reprobe after the devices changed, got "
      f"{s2m.reprobe_calls}")
check(s2m.order[-4:] == ["sink", "source", "coupled", "reprobe"],
      "and it runs after the hand-off, never as the thing that performs it",
      f"order was {s2m.order!r}")

# ---------------------------------------------------------------------------
print("\n\033[1m4b. the reprobe can fail — the mic/speaker must already be home\033[0m")

# the remote-revert wedge: production had this exact bug.
# `adopt_transport`'s LocalTransport branch was a bare `_reprobe_posture()`
# call, so the mouth and ears never came off the dead remote sink/source
# unless the room remeasurement returned — a watchdog pause, a PortAudio
# terminate/re-init and a forced room measurement all sat between
# "disconnect" and "mic works again". A session where that chain wedged
# was left deaf and mute on a dead peer for the rest of its life: every
# rescue mechanism (the watchdog restart, a device-change rebuild, a wake
# rebuild) stands down while `_active_transport` still reads non-local,
# and it never stopped reading non-local because the assignment sits on
# the far side of the same wedged call. This must fail against the old
# "bare _reprobe_posture()" branch and pass once the hand-off runs first.


class RaisingStub(Stub):
    def _reprobe_posture(self, force: bool = False,
                          device_changed: bool = False) -> None:
        self.reprobe_calls += 1
        raise RuntimeError("wedged: PortAudio refused to come back")


s2b = RaisingStub()
remote2b = remote_transport()
s2b.adopt_transport(remote2b)
moved_room()          # so the reprobe this test is about actually runs
result = s2b.adopt_transport(LocalTransport(s2b))
s2b._come_home_settled.wait(5.0)
check(result is True,
      "adopt_transport still reports success even though the reprobe raised",
      f"adopt_transport returned {result!r} when _reprobe_posture raised")
check(s2b.mouth.switch_calls == [remote2b.sink, None],
      "the mouth still came off the remote sink even though the reprobe "
      "raised",
      f"got {s2b.mouth.switch_calls!r} — the sink hand-off depended on the "
      f"reprobe returning")
check(s2b.ears.rebind_calls == [remote2b.source, None],
      "the ears still came off the remote source even though the reprobe "
      "raised",
      f"got {s2b.ears.rebind_calls!r} — the source hand-off depended on the "
      f"reprobe returning")
check(isinstance(s2b._active_transport, LocalTransport),
      "the active transport still flips to local even though the reprobe "
      "raised — every rescue path gates on this flag, so a wrong answer "
      "here is permanent, not transient",
      f"active transport is {s2b._active_transport!r} after a raising "
      f"reprobe")
check(any("did not come back cleanly" in text for _, text, _ in s2b.ui.events),
      "the raise is reported, not swallowed silently",
      f"no error was surfaced: {s2b.ui.events!r}")
check(any(r.get("reason") == "adopt_transport" for r in rows("come_home_degraded")),
      "...and durably, as a come_home_degraded row — the screen line is "
      "gone by morning and this is not",
      f"no come_home_degraded row in {rows('come_home_degraded')!r}")
# §2.4's answer to "what if the local device is unavailable": the state
# must still read local, because that is exactly what makes the ordinary
# rescue machinery start working again. Being locally deaf and saying so
# beats being remotely deaf in silence.
check(s2b._local_audio_rebuild_deferred("a device changed") is False,
      "a degraded homecoming still un-defers the rescue paths — the "
      "watchdog restart and the device/wake rebuilds are free to run",
      "the rebuild is still deferred after a failed reprobe, which is the "
      "self-sealing state the whole design exists to end")

# ---------------------------------------------------------------------------
print("\n\033[1m4c. the reprobe can WEDGE — and the audio is home before it "
      "even starts\033[0m")

# The case a raising reprobe cannot cover, and the one that actually
# happened: `_reprobe_posture` that never returns. A watchdog pause, a
# bounded wait on `ears.capturing`, an AEC teardown, two sounddevice
# enumerations, a PortAudio terminate/re-init, a forced room measurement
# that plays a chime and records it, and an AEC helper relaunch all sat
# between "the phone went away" and "the mic works again". Whether that
# chain raised or blocked was never proven and does not
# matter — both must be survivable. So this asserts the hand-off WHILE the
# improvement is still stuck.


class WedgedStub(Stub):
    def __init__(self) -> None:
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()

    def _reprobe_posture(self, force: bool = False,
                          device_changed: bool = False) -> None:
        self.reprobe_calls += 1
        self.entered.set()
        self.release.wait(30.0)      # never set until the checks are done


s2c = WedgedStub()
remote2c = remote_transport()
s2c.adopt_transport(remote2c)
moved_room()          # so the reprobe this test is about actually runs
s2c.come_home("wedge")
check(s2c.entered.wait(5.0) and not s2c._come_home_settled.is_set(),
      "the room re-measurement is running and has not returned",
      "the wedged reprobe never started, so this proves nothing")
check(s2c.mouth.switch_calls[-1] is None,
      "the mouth is already off the remote sink while the reprobe hangs",
      f"mouth.switch_calls = {s2c.mouth.switch_calls!r}")
check(s2c.ears.rebind_calls[-1] is None,
      "the ears are already off the remote source while it hangs",
      f"ears.rebind_calls = {s2c.ears.rebind_calls!r}")
check(isinstance(s2c._active_transport, LocalTransport),
      "the active transport already reads local while it hangs — every "
      "rescue path is unblocked with the reprobe still stuck",
      f"active transport is {s2c._active_transport!r} during the wedge")
check(s2c._local_audio_rebuild_deferred("a device changed") is False,
      "...proven the way the session proves it: a device change is no "
      "longer deferred",
      "a device-change rebuild still defers while the reprobe hangs")
s2c.release.set()
s2c._come_home_settled.wait(5.0)

# ---------------------------------------------------------------------------
print("\n\033[1m4d. idempotence — the end and the revert timer racing\033[0m")

# §2.4: the 20-second revert timer and `on_session_end` can fire together,
# and the end path cancelled the timer and then wedged. One
# homecoming, one extra no-op row, never a half hand-off — and the lock is
# BLOCKING, because a skipped homecoming is the bug.

s2d = Stub()
s2d.adopt_transport(remote_transport())
before_rows = len(rows("come_home_start"))
results: list[bool] = []
barrier = threading.Barrier(2)


def _race(reason: str) -> None:
    barrier.wait(5.0)
    results.append(s2d.come_home(reason))


racers = [threading.Thread(target=_race, args=(r,), daemon=True)
          for r in ("duration_expired", "drop_no_repair")]
for t in racers:
    t.start()
for t in racers:
    t.join(10.0)
s2d._come_home_settled.wait(5.0)
check(sorted(results) == [False, True],
      "exactly one of the two racing calls did the work",
      f"come_home returned {results!r} — either both handed off or neither did")
check(s2d.mouth.switch_calls.count(None) == 1
      and s2d.ears.rebind_calls.count(None) == 1,
      "one hand-off, not two",
      f"sink={s2d.mouth.switch_calls!r} source={s2d.ears.rebind_calls!r}")
check(len(rows("come_home_start")) == before_rows + 1
      and any(r.get("reason") in ("duration_expired", "drop_no_repair")
              for r in rows("come_home_noop")),
      "one come_home_start and one come_home_noop — the second caller is "
      "recorded, not silent",
      f"start rows: {len(rows('come_home_start')) - before_rows}, "
      f"noop rows: {rows('come_home_noop')!r}")
check(isinstance(s2d._active_transport, LocalTransport),
      "and the session is home",
      "the race left the session on the remote transport")

# ---------------------------------------------------------------------------
print("\n\033[1m4e. coming home restores THIS room's coupling\033[0m")

# Adoption sets coupled False because a phone's own source and sink are not
# this room's mic and speaker, so there is nothing here for the Mac's
# canceller to cancel. Coming home has to put that back — and it has to put
# it back in the hand-off, not in the reprobe, because the reprobe is the
# part that is allowed to fail.

s2e = Stub()
s2e.coupled = True                  # a coupled room: speakers, not earphones
s2e.adopt_transport(remote_transport())
check(s2e.ears.coupled_calls == [False],
      "adoption still hands echo to the phone's browser AEC",
      f"coupled_calls = {s2e.ears.coupled_calls!r}")
s2e.come_home("takeover")
check(s2e.ears.coupled_calls == [False, True],
      "the homecoming restores the room's own coupling verdict, before "
      "any re-measurement gets a chance to fail",
      f"coupled_calls = {s2e.ears.coupled_calls!r}")
s2e._come_home_settled.wait(5.0)

# ---------------------------------------------------------------------------
print("\n\033[1m5. the guard — a device change defers under remote, applies after revert\033[0m")

s3 = Stub()
remote3 = remote_transport()
s3.adopt_transport(remote3)

s3._on_device_change("speakers", "AirPods")
check(s3.reprobe_calls == 0,
      "device change deferred while a remote transport is adopted",
      "device change reprobed the room while remote was live")
check(any("deferred" in text for _, text, _ in s3.ui.events),
      "a line says the device change was deferred",
      "no deferral line was recorded")

s3.adopt_transport(LocalTransport(s3))
s3._come_home_settled.wait(5.0)
before = s3.reprobe_calls
s3._on_device_change("AirPods", "speakers")
check(s3.reprobe_calls == before + 1,
      "device change applies again once local is restored",
      f"reprobe_calls stayed at {s3.reprobe_calls} after revert")

# ---------------------------------------------------------------------------
print("\n\033[1m5b. /remeasure refuses under remote instead of reaching for "
      "local hardware\033[0m")

# `/remeasure` while adopted to a phone fell through to
# `_reprobe_posture` unconditionally — it had never learned the same lesson
# `_on_device_change` and the wake path already had — and tore down the
# Mac's own audio for a session that wasn't listening through it, taking a
# live phone connection down with it. It must refuse the same way those two
# already do, not reach for local hardware.

s4 = Stub()
remote4 = remote_transport()
s4.adopt_transport(remote4)

s4._cmd_remeasure()
check(s4.reprobe_calls == 0,
      "/remeasure does not touch local hardware while a remote transport "
      "is adopted",
      "remeasure reprobed the local room while remote was live")
check(any("deferred" in text for _, text, _ in s4.ui.events),
      "a line says the remeasure was deferred",
      "no deferral line was recorded")

s4.adopt_transport(LocalTransport(s4))
s4._come_home_settled.wait(5.0)
before = s4.reprobe_calls
s4._cmd_remeasure()
check(s4.reprobe_calls == before + 1,
      "/remeasure works again once local is restored",
      f"reprobe_calls stayed at {s4.reprobe_calls} after revert")

# ---------------------------------------------------------------------------
print("\n\033[1m6. shutdown — the one refusal left, and it is liveness, not a gap\033[0m")

s4 = Stub()
s4._shutdown.set()
check(s4.adopt_transport(remote_transport()) is False,
      "a shutting-down session refuses the swap",
      "adopt_transport moved the audio path during shutdown")
check(s4.mouth.switch_calls == [] and s4.ears.rebind_calls == [],
      "...and touched neither the mouth nor the ears",
      f"sink={s4.mouth.switch_calls!r} source={s4.ears.rebind_calls!r}")

# `_adopt_now` fires once, off the caller's thread, and asks `still_wanted`
# before it commits — a connection that dropped in between must not get its
# stale transport adopted after the fact.
s5 = Stub()
stale = remote_transport()
s5._adopt_now(stale, lambda: False)
threading.Event().wait(0.2)
check(isinstance(s5._active_transport, LocalTransport),
      "_adopt_now drops a transport that stopped being wanted",
      "a stale transport was adopted anyway")

s6 = Stub()
live = remote_transport()
s6._turn_active.set()
s6._adopt_now(live, lambda: True)
threading.Event().wait(0.3)
check(s6._active_transport is live,
      "_adopt_now adopts immediately — no poll loop, no gap wait",
      f"active transport is {s6._active_transport!r} after _adopt_now")

# ---------------------------------------------------------------------------
print("\n\033[1m7. the latch — _turn_active clears even when the bridge raises\033[0m")

# The separate, proven bug. `_turn_active.set()` and `.clear()` sat either
# side of `bridge.send`/`wait_for_turn` with no `try`. A raise out of either
# — a dead subprocess, a broken pipe — left the flag ON for the life of the
# process, and every reader of "is a turn running" then quietly went wrong:
# the barge-in gate, keep-warm, the context swap, and the transport gate this
# file exists for. Nothing crashes; the session simply stops working.


class _BridgeDied(Exception):
    pass


def _latch_session() -> VoiceSession:
    sess = VoiceSession(no_ears=True)
    sess._set_mic_mute(False)      # `no_ears` closes the mic, not the speaker
    sess._log = lambda line: None
    sess.ears = SimpleNamespace(
        resolve_chunks=lambda futs: ("", 0.0, 0),
        transcribe=lambda audio: ("", 0.0),
        input_level=0.0, echo_floor=0.0, coupled=False, quiet_for=99.0,
        rhythm=None,
        turn_model=SimpleNamespace(log=lambda *a, **k: None),
        submit_owner_embed=lambda voice: None,
    )
    return sess


def _raise(_payload: str) -> None:
    raise _BridgeDied


sess = _latch_session()
sess.bridge = SimpleNamespace(alive=True, send=_raise)
try:
    sess._send_turn("what happened to the deploy")
except _BridgeDied:
    pass
check(not sess._turn_active.is_set(),
      "a raise out of bridge.send leaves _turn_active CLEAR",
      "_turn_active latched on — every 'is a turn running' reader is now "
      "permanently wrong")
check(sess._turn_started == 0.0,
      "...and _turn_started is reset with it",
      f"_turn_started stuck at {sess._turn_started!r}")

# The same for a raise out of wait_for_turn — the second of the two calls,
# and the one that spans the whole model call, so the likelier of the pair.
sess = _latch_session()
sess.bridge = SimpleNamespace(
    alive=True, send=lambda payload: None,
    wait_for_turn=lambda timeout=600.0, turn=None: (_ for _ in ()).throw(_BridgeDied()))
try:
    sess._send_turn("and now")
except _BridgeDied:
    pass
check(not sess._turn_active.is_set(),
      "a raise out of bridge.wait_for_turn leaves _turn_active CLEAR",
      "_turn_active latched on after wait_for_turn raised")

# The point of all of it, joined up: a session whose bridge just died still
# hands the mic to the phone.
sess._shutdown.set()          # stop the watchdog threads the two turns started
s7 = Stub()
s7._turn_active.set()         # what the latch used to leave behind forever
check(s7.adopt_transport(remote_transport()) is True,
      "and even a latched turn flag could no longer starve the swap",
      "a latched _turn_active still blocks adoption")

# ---------------------------------------------------------------------------
print("\n\033[1m8. rebind_source's wedge does not wedge the homecoming\033[0m")


def rebind_source_does_not_wedge_the_homecoming() -> None:
    # 2: `_open_plain_stream` makes
    # three unbounded CoreAudio calls, and until now `rebind_source` ran it
    # straight on the caller's thread — the homecoming, holding
    # `_come_home_lock` and `_audio_lock`. A block there used to wedge that
    # thread forever, and with it every LATER homecoming queued behind the
    # same lock (signature: `come_home_start` with no
    # terminal row, ever). Real `Ears`, not `FakeEars`, because the fake
    # never calls `_open_plain_stream` at all — this has to exercise the
    # actual bind.
    s8 = Stub()
    s8.ears = Ears(on_utterance=lambda u: None)

    block_open = threading.Event()   # never set — the wedge itself

    def _wedged_open(*_) -> bool:
        block_open.wait()
        return True

    s8.ears._open_plain_stream = _wedged_open

    remote8 = remote_transport()
    s8.adopt_transport(remote8)      # moves ears.source to remote8.source —
                                      # does not touch _open_plain_stream

    before_done = len(rows("come_home_done"))
    before_failed = len(rows("come_home_failed"))

    result1: list = []
    t1 = threading.Thread(
        target=lambda: result1.append(s8.come_home("takeover")),
        daemon=True, name="come-home-1")
    t1.start()
    t1.join(5.0)
    check(not t1.is_alive(),
          "come_home('takeover') returned even though _open_plain_stream "
          "is wedged forever on its own thread",
          "come_home is still blocked — the wedge reached the caller's "
          "thread exactly as it did before the fix")

    terminal = (rows("come_home_done")[before_done:]
                + rows("come_home_failed")[before_failed:])
    check(bool(terminal),
          "a terminal row (come_home_done or come_home_failed) landed "
          "within the bound",
          "no terminal row appeared — the homecoming ended in silence, "
          "today's first assertion that used to hang")

    # The point of bounding it: `_come_home_lock` is free again, so a
    # SECOND homecoming is not stuck behind the wedged first one.
    result2: list = []
    t2 = threading.Thread(
        target=lambda: result2.append(s8.come_home("duration_expired")),
        daemon=True, name="come-home-2")
    t2.start()
    t2.join(5.0)
    check(not t2.is_alive(),
          "a second come_home call is not blocked behind the wedged first "
          "one",
          "_come_home_lock is still held by the wedged first call — the "
          "wedge propagated to every later homecoming")


rebind_source_does_not_wedge_the_homecoming()

print()
if not _fails:
    print("  \033[1ma remote connect preempts — the swap never waits\033[0m\n")
    sys.exit(0)
print(f"  \033[31m{len(_fails)} check(s) failed\033[0m\n")
sys.exit(1)
