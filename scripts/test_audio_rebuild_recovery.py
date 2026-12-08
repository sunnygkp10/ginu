#!/usr/bin/env python3
"""A rebuild that dies half-way must not take the speaker with it.
Session `20260914-003205`. A py-spy dump of the live wedged
process proved the shape exactly: the mouth's plain output leg was parked at
`mouth.py`'s hold-wait loop, `_hold` had been set by
`Session._rebuild_audio_path`'s `close_output()`, and the only two calls in
the whole codebase that clear it — `reopen_output()` and `switch_sink()` —
live PAST the point the rebuild stopped at. Nothing was blocked. The rebuild
had simply exited, somewhere in the six unbounded calls between the teardown
and the install, and taken both keys with it. Five attempts (one device
change, four `/remeasure`) each re-ran the same teardown and re-parked the
same hold. Twenty-five replies queued behind a speaker that could not report
its own death.

Four properties, and they are the whole file:
  1. **The key exists and it turns** — against the real `Mouth` and the real
     `_plain_play_loop`, on a fake device. §1.
  2. **Every exit path pays the debt** — a raise at each stage of the rebuild,
     and the stale-epoch `return`, all end with the mouth unheld, the input
     reopened, an error on the screen and (when the speaker really did come
     back) a sentence the user can hear. §2–§4.
  3. **The watchdog cannot be killed by what it is watching** — the only
     component that notices audio is dead survives a `restart()` that raises
     and a `report()` that raises. §5.
  4. **A step that reports False gets its recheck** — the settle machinery
     `_audio_step` dispatches, pinned on both sides: a hand-off that lands
     late is recorded as landed, and one that never lands stays loud. §4b.

Run:  uv run scripts/test_audio_rebuild_recovery.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import types
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import clock  # noqa: E402
from vori import mouth as mouth_mod  # noqa: E402
from vori import ui  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.mouth import Mouth  # noqa: E402
from vori.remote import log as remote_log  # noqa: E402
from vori.session import VoiceSession  # noqa: E402
from vori.transport import LocalTransport, Transport  # noqa: E402
from vori.watchdog import AudioWatchdog  # noqa: E402

# The rig drives the real rebuild, so it writes real `rebuild_failed` rows —
# and those rows are the evidence §4 below reads. Left in the shared log they
# are indistinguishable from the user's session's: one of them was
# read as a device dying on a live machine when it was this file's fixture
# missing a method. Same isolation test_audio_homecoming.py uses.
LOG_PATH = os.path.join(tempfile.mkdtemp(prefix="vori-rebuild-log-"),
                        "remote-log.jsonl")
os.environ["VORI_REMOTE_LOG_PATH"] = LOG_PATH
CFG.REMOTE_LOG_PATH = LOG_PATH

GREEN, RED, OFF = "\033[32m", "\033[31m", "\033[0m"
_fails: list[str] = []


def check(cond: bool, good: str, wrong: str = "") -> bool:
    if cond:
        print(f"  {GREEN}✓{OFF} {good}")
    else:
        _fails.append(wrong or good)
        print(f"  {RED}✗{OFF} {wrong or good}")
    return bool(cond)


def wait_for(cond, timeout: float = 5.0, step: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(step)
    return bool(cond())


def rows(event: str, **match) -> list[dict]:
    """The durable rows this file produced, for the checks that have to be
    about the recorded outcome rather than about a return value."""
    return [r for r in remote_log.read(LOG_PATH)
            if r.get("event") == event
            and all(r.get(k) == v for k, v in match.items())]


# ---------------------------------------------------------------------------
# §1 — the real Mouth, the real play loop, a fake device.
#
# Everything below this section uses a stub mouth, and a stub is only worth
# trusting if something pins it to the real object. This is that pin: the
# hold semantics the rest of the file assumes, exercised against
# `Mouth._plain_play_loop` itself, with sounddevice replaced by a class that
# records openings. No audio, no PortAudio, no model load.
# ---------------------------------------------------------------------------

print("\n  §1  the hold, and the key, on the real Mouth\n")


class FakeStream:
    def __init__(self, opened: list) -> None:
        self.opened = opened

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def write(self, block) -> None:
        pass


class FakeSD:
    """`sounddevice`, reduced to "a device you can open"."""

    def __init__(self) -> None:
        self.opens: list[dict] = []
        # `legacy_audio_index.has_output_device` asks for a default output
        # device and its channel count before the leg will open anything.
        self.default = types.SimpleNamespace(device=(0, 1))

    def query_devices(self, idx=None):
        return {"max_input_channels": 0, "max_output_channels": 2}

    def OutputStream(self, **kw):        # noqa: N802 — mirrors sounddevice
        self.opens.append(kw)
        return FakeStream(self.opens)


_real_resolve = mouth_mod.resolve_device
mouth_mod.resolve_device = lambda *a, **k: None

m = Mouth()
sd = FakeSD()
_prev_sd = sys.modules.get("sounddevice")
sys.modules["sounddevice"] = sd
leg = threading.Thread(target=m._plain_play_loop, daemon=True)
leg.start()

check(wait_for(lambda: m._stream_open.is_set()),
      "the plain leg opens an output stream",
      "the plain leg never opened a stream — the rest of §1 proves nothing")
check(m.output_held is False, "a running leg is not held")

closed = m.close_output(wait=2.0)
check(closed, "close_output() reports the stream actually closed")
check(m.output_held is True, "...and leaves the leg held")
check(wait_for(lambda: not m._stream_open.is_set()),
      "...with no stream open under it")
opens_at_hold = len(sd.opens)

# The state: held, with the rebuild that set it gone. Nothing in
# the process reopens this on its own — that is the bug, restated as a test.
time.sleep(0.3)
check(len(sd.opens) == opens_at_hold and not m._stream_open.is_set(),
      "a held leg stays down on its own — nothing reopens it",
      "a held leg reopened by itself; this test can no longer see the bug")

check(m.unhold_output() is True, "unhold_output() reports there was a hold")
check(wait_for(lambda: m._stream_open.is_set()),
      "...and the leg comes back up on a fresh stream",
      "unhold_output() did not bring the output leg back")
check(len(sd.opens) > opens_at_hold, "...which is a genuinely new stream")
check(m.output_held is False, "...and nothing is held afterwards")
check(m.unhold_output() is False,
      "unhold_output() on a healthy leg reports nothing to do")

m._closed = True
leg.join(timeout=3.0)
mouth_mod.resolve_device = _real_resolve
if _prev_sd is None:
    del sys.modules["sounddevice"]
else:
    sys.modules["sounddevice"] = _prev_sd


# ---------------------------------------------------------------------------
# The rig for §2–§4: the real rebuild against stubs that carry exactly what
# it reads. Same pattern as test_audio_homecoming.py — the code under test is
# `VoiceSession`'s own, unbound.
# ---------------------------------------------------------------------------


class HoldMouth:
    """`Mouth`'s output leg, reduced to the one state this file is about.

    The hold semantics mirror `vori/mouth.py` and §1 pins them against the
    real object, which is what lets this stay this small: `close_output`
    parks, `switch_sink` and `reopen_output` unpark, `unhold_output` is the
    key, and `output_held` is the question.
    """

    def __init__(self) -> None:
        self.held = False
        self.sink = None
        self.spoken: list[str] = []
        self.switch_calls: list[object] = []
        self.stops = 0
        self.open_fails = False      # the device refuses to come back
        self.late_settle_s = 0.0     # the leg comes up after the wait expires
        self._settled = False

    def stop(self, salvage: bool = False) -> None:
        self.stops += 1

    def close_output(self, wait: float = 2.0) -> bool:
        if self.sink is not None:
            return False
        self.held = True
        return True

    def reopen_output(self, wait: float = 2.0) -> bool:
        if self.sink is not None:
            return False
        self.held = False
        return not self.open_fails

    def switch_sink(self, sink, wait: float = 2.0) -> bool:
        self.switch_calls.append(sink)
        self.sink = sink
        self.held = False
        if sink is None and self.open_fails:
            # The device refuses. The leg named `sink` is never the one
            # running, so `sink_settled` stays false — and the settle
            # recheck's own retry fails too. That pair is §4.
            self._settled = False
            return False
        if self.late_settle_s:
            # The hand-off is signalled from the leg's own thread
            # (`Mouth.sink_settled`), so a `wait` that expires proves only
            # that it had not landed YET — the sink comes up anyway. This is
            # the case `_settle_audio_step` exists for, and the one no rig
            # in this file could reach while it had no such method.
            self._settled = False
            threading.Timer(self.late_settle_s, self._arm,
                            args=(sink,)).start()
            return False
        self._settled = True
        return True

    def _arm(self, sink) -> None:
        self._settled = self.sink is sink

    def sink_settled(self, sink) -> bool:
        """`Mouth.sink_settled`, reduced the same way the rest of this stub
        is: is `sink` the leg actually running right now."""
        return self._settled and self.sink is sink

    @property
    def output_held(self) -> bool:
        return self.held

    def unhold_output(self) -> bool:
        was, self.held = self.held, False
        return was

    def say(self, text: str) -> None:
        self.spoken.append(text)


class HoldEars:
    def __init__(self) -> None:
        self.source = None
        self.open = True
        self.capturing = False
        self.coupled: object = None
        self.rebinds: list[object] = []
        self.last_frame_at = 0.0
        self.last_signal_at = 0.0

    def close_input(self) -> bool:
        self.open = False
        return True

    def reopen_input(self) -> bool:
        self.open = True
        return True

    def rebind_source(self, source) -> bool:
        self.rebinds.append(source)
        self.source = source
        self.open = True
        return True

    def set_coupled(self, coupled: bool) -> bool:
        self.coupled = coupled
        return True

    def mark_alive(self) -> None:
        pass


class RecordingUI:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    def event(self, kind: str, text: str, level: int = 1) -> None:
        self.events.append((kind, text))

    def said(self, needle: str) -> bool:
        return any(needle in text for _, text in self.events)


class PhoneTransport(Transport):
    def __init__(self) -> None:
        super().__init__(source=object(), sink=object(), text=lambda s: None,
                         display="phone")


class Rig:
    """The real methods, unbound, over stubs that carry what they read."""

    _rebuild_audio_path = VoiceSession._rebuild_audio_path
    _unwedge_audio_path = VoiceSession._unwedge_audio_path
    _reprobe_posture = VoiceSession._reprobe_posture
    _reprobe_posture_locked = VoiceSession._reprobe_posture_locked
    _bind_audio = VoiceSession._bind_audio
    _claim_audio_epoch = VoiceSession._claim_audio_epoch
    # The debt latch: set when a rebuild leaves the local
    # path torn down, cleared by the next local `_bind_audio` that
    # lands. Nothing here tears a path down except where it says so.
    _local_path_torn = False
    _audio_step = VoiceSession._audio_step
    # `_audio_step` hands a step that reported False to `_settle_audio_step`
    # on a thread, and that attribute lookup happens on the CALLER's thread —
    # so a rig without it does not merely skip the recheck, it raises out of
    # `_audio_step` and takes `_bind_audio`'s verdict with it. That is the
    # AttributeError, and it is why this must be the real method rather than
    # a stub here: production runs exactly `self._settle_audio_step`.
    _settle_audio_step = VoiceSession._settle_audio_step
    _AUDIO_STEP_SETTLE_BUDGET_S = VoiceSession._AUDIO_STEP_SETTLE_BUDGET_S
    _local_binding = VoiceSession._local_binding
    _repair_local_audio = VoiceSession._repair_local_audio

    def __init__(self) -> None:
        self.mouth = HoldMouth()
        self.ears = HoldEars()
        self.ui = RecordingUI()
        self.aec = None
        self.coupled = False
        self._paused = False
        self._watchdog = None
        self._audio_lock = threading.Lock()
        self._reprobe_lock = threading.Lock()
        self._audio_epoch = 0
        self._active_transport = LocalTransport(self)
        self.logged: list[str] = []
        # stage name -> the exception to raise when that stage runs
        self.fail: dict[str, BaseException] = {}
        self._key_calls = 0
        self.picks = 0
        self._configured_input_device = None
        # The genuine "before" for `coupling.refresh_outcome` —
        # `session.py`'s `_last_device_key`. None until the first bind.
        self._last_device_key = None
        # A phone that connects mid-measurement, armed against a stage name.
        self.phone_at = ""

    # -- the bits the rebuild calls out to, stubbed --------------------------

    def _trip(self, stage: str) -> None:
        if self.phone_at == stage:
            # A phone adopted the path while we were measuring: its own
            # `_bind_audio` bumped the epoch, which is what makes ours stale.
            self._active_transport = PhoneTransport()
            self._audio_epoch += 1
        boom = self.fail.get(stage)
        if boom is not None:
            raise boom

    def _device_key(self) -> str:
        # A key that MOVES across the refresh, which is the healthy case —
        # an unmoved one is the signature and makes
        # `refresh_outcome` emit a warning, which has its own coverage in
        # test_device_reprobe.py and only adds noise here.
        self._key_calls += 1
        self._trip("device-key-before" if self._key_calls == 1
                   else "device-key-after")
        return f"Speakers → Microphone {self._key_calls}"

    def _refresh_portaudio(self) -> None:
        self._trip("refresh-portaudio")

    def _pick_microphone(self, rebinding: bool = False) -> None:
        # Real in scripts/test_device_switch_aec.py §4, which is what it is
        # about. Here it is only a stage between the teardown and the install,
        # and every one of those has to pay the debt when it raises.
        self.picks += 1
        self._trip("pick-microphone")

    def _detect_coupling(self, force: bool = False) -> tuple[bool, bool]:
        self._trip("measure-room")
        return self.coupled, True

    def _start_aec(self, stage=None):
        self._trip("start-aec")
        return None

    def _log(self, line: str) -> None:
        self.logged.append(line)

    def _on_typed_line(self, line: str) -> None:
        pass


SPOKEN = "Something went wrong rebuilding the audio path."

# `_rebuild_audio_path`'s SPEAKER_MODE branch is the one with the teardown in
# it; the plain branch closes and reopens in four consecutive lines.
_real_speaker_mode = CFG.SPEAKER_MODE
CFG.SPEAKER_MODE = True


def run_rebuild(rig: Rig) -> BaseException | None:
    try:
        rig._rebuild_audio_path(force=True)
    except BaseException as e:          # noqa: BLE001 — that's the point
        return e
    return None


# ---------------------------------------------------------------------------
# §2 — a raise at every stage between the teardown and the install.
# ---------------------------------------------------------------------------

print("\n  §2  a rebuild that dies mid-teardown leaves nothing held\n")

STAGES = ["close-streams", "refresh-portaudio", "pick-microphone",
          "device-key-after", "refresh-outcome", "measure-room",
          "note-coupling", "start-aec"]

for stage in STAGES:
    rig = Rig()
    boom = RuntimeError(f"CoreAudio went away during {stage}")
    if stage == "close-streams":
        # Nothing in the real close path raises, so this one is injected on
        # the stub itself — the stage still has to be covered, because it is
        # the first line after which the debt exists at all.
        def _explode(wait: float = 2.0, _rig=rig, _boom=boom) -> bool:
            _rig.mouth.held = True
            raise _boom
        rig.mouth.close_output = _explode
    elif stage == "refresh-outcome":
        # The one pure call in the span. Patched at the module it is read
        # from, not on the rig, because the rebuild imports it locally.
        from vori import coupling as _coupling
        _saved = _coupling.refresh_outcome

        def _blow(*a, _boom=boom, **kw):
            raise _boom
        _coupling.refresh_outcome = _blow
    elif stage == "note-coupling":
        from vori.state import machinepen as _mp
        _saved_note = _mp.note_coupling

        def _blow_note(*a, _boom=boom, **kw):
            raise _boom
        _mp.note_coupling = _blow_note
    elif stage == "start-aec":
        rig.coupled = True              # only a coupled room starts the AEC
        rig.fail[stage] = boom
    else:
        rig.fail[stage] = boom

    raised = run_rebuild(rig)

    if stage == "refresh-outcome":
        _coupling.refresh_outcome = _saved
    if stage == "note-coupling":
        _mp.note_coupling = _saved_note

    ok = check(raised is boom,
               f"{stage}: the original cause still reaches the caller",
               f"{stage}: the caller got {raised!r}, not the real cause")
    check(rig.mouth.output_held is False,
          f"{stage}: the speaker is not left held",
          f"{stage}: THE SPEAKER WAS LEFT HELD — this is the wedge")
    check(rig.ears.open,
          f"{stage}: the microphone is reopened")
    check(rig.ui.said("did not finish rebuilding") and rig.ui.said(stage),
          f"{stage}: the failure is on screen, naming the stage",
          f"{stage}: nothing on screen named the stage that failed")
    check(any(SPOKEN in line for line in rig.mouth.spoken),
          f"{stage}: and the user can hear that it happened",
          f"{stage}: the speaker came back and said nothing about it")


# ---------------------------------------------------------------------------
# §3 — the two exits that are not a raise.
# ---------------------------------------------------------------------------

print("\n  §3  the exits that are not a raise\n")

# A phone connected during the measurement. `_bind_audio` refuses on the
# stale epoch and returns False BEFORE reaching `switch_sink` — the one call
# on that path that would have cleared our hold. That `return` owes the same
# debt as a raise.
rig = Rig()
rig.phone_at = "measure-room"
raised = run_rebuild(rig)
check(raised is None, "a stale epoch returns rather than raising")
check(rig.mouth.output_held is False,
      "a phone taking the path mid-rebuild still leaves the speaker unheld",
      "THE SPEAKER WAS LEFT HELD by the stale-epoch return")
check(rig.ears.rebinds == [] and rig.mouth.switch_calls == [],
      "...and local audio is NOT forced back over the phone's binding",
      "the recovery stole the mic and speaker back from the phone")
check(rig.ui.said("did not finish rebuilding"),
      "...and it says so on screen")

# The happy path still has to be silent about all of this.
rig = Rig()
raised = run_rebuild(rig)
check(raised is None, "a clean rebuild does not raise")
check(rig.mouth.output_held is False, "a clean rebuild leaves nothing held")
check(rig.ui.said("reconnected"), "...and reports the posture as it always did")
check(not rig.ui.said("did not finish rebuilding") and rig.mouth.spoken == [],
      "...and says nothing about a failure that did not happen",
      "a successful rebuild reported itself as broken")


# ---------------------------------------------------------------------------
# §4 — when the recovery itself cannot bring the speaker back.
# ---------------------------------------------------------------------------

print("\n  §4  a recovery that fails says the one thing still true\n")

rig = Rig()
rig.mouth.open_fails = True             # the device will not reopen
rig.fail["measure-room"] = RuntimeError("the probe blew up")
raised = run_rebuild(rig)
check(isinstance(raised, RuntimeError), "the original cause still propagates")
check(rig.mouth.output_held is False,
      "the hold is released even when the device refuses to reopen",
      "a device that would not reopen left the hold in place too")
check(rig.ui.said("the speaker did not come back"),
      "...and the screen says the speaker is still down",
      "a dead speaker was not reported as dead")
check(rig.mouth.spoken == [],
      "...and nothing is queued for a speaker that cannot play it",
      "queued a spoken line into a speaker known to be dead")

# The three checks above are all satisfied by a recovery that never ran: the
# hold is released by the outer net, and `bound` starts True, so the "speaker
# did not come back" line prints for a recovery that raised on its way
# through exactly as it does for one the device turned down. `restored` is
# the field that tells them apart, and it is the one the row is read for —
# so it is the one that has to be asserted, not inferred from the screen.
refused = rows("rebuild_failed", stage="measure-room", reason="reprobe")[-1]
check(refused.get("restored") is False,
      "the row records the recovery failing to land",
      f"the row says restored={refused.get('restored')!r}")
check("recovery also failed" not in str(refused.get("error")),
      "...because the device refused, not because the recovery blew up",
      "the recovery raised on its way through — a `restored: false` here "
      f"is the fixture's, not the device's: {refused.get('error')!r}")

# And the same failure with a device that CAN come back, so the pair means
# something: `restored` tracks the device rather than the fixture, and the
# sentence goes out only when the speaker is genuinely behind it.
rig = Rig()
rig.fail["measure-room"] = RuntimeError("the probe blew up")
raised = run_rebuild(rig)
recovered = rows("rebuild_failed", stage="measure-room", reason="reprobe")[-1]
check(recovered.get("restored") is True,
      "a device that can come back is recorded as recovered",
      f"the recovery ran and the row still says "
      f"restored={recovered.get('restored')!r}")
check(rig.mouth.spoken and not rig.mouth.output_held,
      "...and the recovery really did land it: unheld, and heard",
      "the row claims a recovery the mouth does not show")

# A raise inside a `finally` replaces the exception being unwound. If the
# screen is what broke, the cause of the wedge must still be the thing the
# caller — and the next investigation — gets handed.
rig = Rig()
boom = RuntimeError("CoreAudio went away")
rig.fail["measure-room"] = boom


def _no_screen(kind, text, level=1):
    raise OSError("the terminal went away")


rig.ui.event = _no_screen
raised = run_rebuild(rig)
check(raised is boom,
      "a recovery that cannot even report keeps the original cause",
      f"the caller got {raised!r} instead of the real cause")
check(rig.mouth.output_held is False,
      "...and still releases the hold",
      "a broken screen cost the speaker its release")

# The outer net in `_reprobe_posture_locked`: if the repair above ever grows
# a hole, this is what stops it reaching the user as silence.
rig = Rig()
rig._rebuild_audio_path = \
    lambda force, device_changed=False: rig.mouth.close_output()   # a hole
try:
    rig._reprobe_posture_locked(force=False)
except Exception:
    pass
check(rig.mouth.output_held is False,
      "the outer net releases a hold the rebuild left behind",
      "_reprobe_posture_locked let a held speaker through")
check(rig.ui.said("was left held after a rebuild"),
      "...loudly, because reaching it at all is a bug",
      "the outer net repaired a held speaker silently")


# ---------------------------------------------------------------------------
# §4b — the settle recheck, the half of `_audio_step` that had never run here.
# `_audio_step`'s second half is the promise that a step reporting False on a
# short wait is not the last word: `_settle_audio_step` spends the reasoned
# budget asking `settled` instead. It is dispatched as
# `self._settle_audio_step`, and previously this rig had no such
# attribute — so nothing in this file ever took that branch. §4 reads the row
# for the consequence; these are the direct pin on the method, both sides.
# ---------------------------------------------------------------------------

print("\n  §4b  the settle recheck actually runs\n")


def _sink_step(rig: Rig, reason: str) -> bool:
    """One `_audio_step` shaped like the one `_bind_audio` aims at the sink:
    a short wait, with `settled` as the second, waitless way to ask.

    `reason` is the row namespace — the log is one file across every case
    here, so a shared one would let an earlier case's row answer a later
    case's question. That is not hypothetical: the control below was reading
    the case above it the first time this was written.
    """
    return rig._audio_step(
        "sink", reason,
        lambda: rig.mouth.switch_sink(None, wait=0.3),
        settled=lambda: rig.mouth.sink_settled(None))


rig = Rig()
rig.mouth.late_settle_s = 0.3
check(_sink_step(rig, "settleprobe-late") is False,
      "a sink that misses its short wait reports False on the way in")
check(wait_for(lambda: rows("audio_step_late_ok", reason="settleprobe-late")),
      "...and the recheck lands it late, in the durable record",
      "the settle recheck never ran — this is the path that was dead")
check(rig.mouth.sink_settled(None),
      "...with the mouth holding the leg it now says it holds")


class RigWithoutSettle(Rig):
    """The rig as it stood before this change: no `_settle_audio_step`.

    The control. `target=None` is the quietest version of this defect, which
    is exactly why it went unnoticed for so long — nothing raises, the
    recheck simply never happens, and the row that results reads like a
    device that failed.
    """

    _settle_audio_step = None


rig = RigWithoutSettle()
rig.mouth.late_settle_s = 0.3
check(_sink_step(rig, "settleprobe-absent") is False,
      "the control rig also reports False on the way in")
check(not wait_for(
        lambda: rows("audio_step_late_ok", reason="settleprobe-absent"),
        timeout=1.0),
      "...and with no recheck it never lands late",
      "a late sink settled itself with the recheck absent — the check "
      "above is not reading the recheck")

# The refusal side, directly: a step that will never settle has to stay loud,
# and has to be tellable from one that was never rechecked at all.
rig = Rig()
rig.mouth.open_fails = True
check(_sink_step(rig, "settleprobe-dead") is False,
      "a refusing device reports False")
check(wait_for(
        lambda: rows("audio_step_still_failed", reason="settleprobe-dead"),
        timeout=6.0),
      "...the recheck spends its budget, retries, and records the refusal",
      "the settle recheck neither landed nor reported — it is not running")
check(rig.ui.said("the sink hand-off did not complete"),
      "...and says so out loud, rather than leaving it reading as a slow one",
      "a sink that never came up was left looking merely late")

CFG.SPEAKER_MODE = _real_speaker_mode


# ---------------------------------------------------------------------------
# §5 — the watchdog loop.
#
# It is the only thing in the process that notices audio is dead, and on the
# earphones path its `restart()` opens a PortAudio stream on the watchdog's
# own thread. One raise from there must cost a line and a cooldown, never the
# observation.
# ---------------------------------------------------------------------------

print("\n  §5  the watchdog survives what it is watching\n")


class WatchRig:
    _start_watchdog = VoiceSession._start_watchdog

    def __init__(self) -> None:
        self.ears = HoldEars()
        self.aec = None
        self._watchdog: AudioWatchdog | None = None
        self._watchdog_stop: threading.Event | None = None
        self._active_transport = LocalTransport(self)
        self.ui = RecordingUI()
        self.ui_raises = False
        self.restarts = 0
        # A microphone that stopped delivering frames a long time ago.
        self.ears.last_frame_at = clock.now() - 1000.0
        self.ears.last_signal_at = clock.now()
        self.ears.reopen_input = self._explode

    def _explode(self) -> bool:
        self.restarts += 1
        raise OSError("PortAudio: device unavailable")

    def _on_typed_line(self, line: str) -> None:
        pass


rigw = WatchRig()
_real_event = RecordingUI.event


def _maybe_raise(self, kind, text, level=1):
    if getattr(rigw, "ui_raises", False):
        raise RuntimeError("the screen is gone too")
    _real_event(self, kind, text, level)


RecordingUI.event = _maybe_raise
rigw._start_watchdog()
rigw._watchdog.cooldown = 0.0           # judge every tick, not every 10s
thread = next((t for t in threading.enumerate() if t.name == "audio-watchdog"),
              None)
check(thread is not None, "the watchdog thread is named and running",
      "no thread named audio-watchdog — nothing to test")

check(wait_for(lambda: rigw.restarts >= 2, timeout=8.0),
      "a restart() that raises is retried, not fatal",
      "the watchdog stopped restarting after the first raise")
check(thread is not None and thread.is_alive(),
      "...and the loop is still alive after both raises",
      "THE WATCHDOG THREAD DIED on a restart() that raised")
check(rigw.ui.said("restart failed"),
      "...and each failure was reported",
      "a restart that raised was never reported")
check(wait_for(lambda: rigw._watchdog._dead, timeout=8.0),
      "...and it reaches its give-up message rather than dying quietly",
      "the watchdog never gave up out loud")

# Now the reporter itself fails. `pause()` gives the two attempts back.
rigw.ui_raises = True
rigw._watchdog.pause(clock.now(), 0.0)
rigw.ears.last_frame_at = clock.now() - 1000.0
before = rigw.restarts
check(wait_for(lambda: rigw.restarts > before, timeout=8.0),
      "a report() that raises does not stop the restarting",
      "the watchdog stopped working when its reporter broke")
check(thread is not None and thread.is_alive(),
      "...and the loop is still alive",
      "THE WATCHDOG THREAD DIED on a report() that raised")

rigw.ui_raises = False
RecordingUI.event = _real_event
if rigw._watchdog_stop is not None:
    rigw._watchdog_stop.set()

# `_start_watchdog` twice must retire the first loop, not leave two running
# against one stop event.
rigw2 = WatchRig()
rigw2.ears.last_frame_at = clock.now()          # healthy: no restarts at all
rigw2._start_watchdog()
first_stop = rigw2._watchdog_stop
rigw2._start_watchdog()
check(first_stop is not None and first_stop.is_set(),
      "starting the watchdog twice retires the first loop",
      "a second _start_watchdog left the first thread running forever")
if rigw2._watchdog_stop is not None:
    rigw2._watchdog_stop.set()


# ---------------------------------------------------------------------------
# §6 — a rebuild owns the binding epoch from its first close.
# The SIGSEGV shape: an
# `audio-settle-sink` thread from the previous hand-off woke up while a
# repair held the device table, retried `switch_sink` — which CLEARS the
# mouth's `_hold` — and the mouth re-opened a stream under a PortAudio
# refresh. The retry's only defence is the epoch, and the rebuild never moved
# it. Here the settle thread's 2 s budget runs out in the middle of a rebuild
# that is stuck in `_refresh_portaudio`.
# ---------------------------------------------------------------------------

print("\n  §6  a rebuild claims the epoch before its first close\n")

CFG.SPEAKER_MODE = True
rig = Rig()
rig.mouth.open_fails = True
# The earlier hand-off: a sink step that failed and handed itself to a settle
# thread carrying the epoch it was started under.
check(rig._audio_step("sink", "a2-probe",
                      lambda: rig.mouth.switch_sink(None, wait=0.3),
                      settled=lambda: rig.mouth.sink_settled(None),
                      epoch=rig._audio_epoch) is False,
      "setup: a sink step failed and left a settle thread running")
calls_before = len(rig.mouth.switch_calls)
epoch_before = rig._audio_epoch
snap: dict = {}


def _slow_refresh() -> None:
    # Stuck here past the settle budget (2.0 s), as the repair was on the
    # day. Capped: 2.4 s, then it lets go so the rebuild can finish.
    time.sleep(rig._AUDIO_STEP_SETTLE_BUDGET_S + 0.4)
    snap["held"] = rig.mouth.held
    snap["calls"] = len(rig.mouth.switch_calls)
    rig.mouth.open_fails = False


rig._refresh_portaudio = _slow_refresh
err = run_rebuild(rig)
check(err is None, "the rebuild itself finished", f"rebuild raised {err!r}")
check(rig._audio_epoch > epoch_before,
      "the rebuild moved the epoch past the earlier hand-off's",
      "the epoch never moved — the settle thread cannot tell it lost")
check(snap.get("held") is True,
      "the mouth's hold was still set after the settle budget expired",
      "the hold was cleared mid-rebuild by the settle retry")
check(snap.get("calls") == calls_before,
      "the settle thread did not call switch_sink during the rebuild",
      f"switch_sink ran {snap.get('calls')} times, expected {calls_before}")
check(wait_for(lambda: rows("audio_step_settle_stale", reason="a2-probe")),
      "the settle thread recorded audio_step_settle_stale and exited",
      "the settle thread never reported stale")
check(not rows("audio_step_still_failed", reason="a2-probe"),
      "it did not run its retry and report a second failure")

# The repair path claims it too.
rig = Rig()
rig._local_audio_live = lambda: True
before = rig._audio_epoch
rig._repair_local_audio("a2-repair")
check(rig._audio_epoch > before,
      "_repair_local_audio claims the epoch as well",
      "_repair_local_audio left the epoch alone")
CFG.SPEAKER_MODE = _real_speaker_mode


# ---------------------------------------------------------------------------
# §7 — slow is not stale.
#
# A combined switch to AirPods: the sink missed its 0.3 s wait and landed
# late, the AirPods mic (A2DP→HFP) missed its own. `_bind_audio` returned
# False for an install that had RUN, the rebuild read that as a stale epoch,
# and recovery installed the path twice more — a PortAudio re-init included —
# then reported a dead speaker that was playing.
# ---------------------------------------------------------------------------

print("\n  §7  a slow hand-off is not a stale epoch\n")

CFG.SPEAKER_MODE = True
rig = Rig()
rig.mouth.late_settle_s = 0.2               # the sink lands after its wait
_first = [True]
_mic_up = [False]


def _slow_rebind(source, _rig=rig):
    _rig.ears.rebinds.append(source)
    _rig.ears.source = source
    if _first[0]:
        _first[0] = False
        # The mic is still negotiating HFP; it comes up a moment later.
        threading.Timer(0.3, lambda: _mic_up.__setitem__(0, True)).start()
        return False
    return True


rig.ears.rebind_source = _slow_rebind
rig.ears.source_settled = lambda source: _mic_up[0]
late_source_before = len(rows("audio_step_late_ok", step="source",
                              reason="reprobe"))
raised = run_rebuild(rig)
check(raised is None, "a slow bind returns rather than raising",
      f"a slow bind raised {raised!r}")
check(not rig.ui.said("did not finish rebuilding"),
      "a slow AirPods hand-off is not reported as a failed rebuild",
      "slow steps were misread as a stale epoch")
check(len(rig.ears.rebinds) == 1 and len(rig.mouth.switch_calls) == 1,
      "the path is installed once, not re-installed by recovery",
      f"installed {len(rig.ears.rebinds)} sources and "
      f"{len(rig.mouth.switch_calls)} sinks")
check(rig.ui.said("reconnected"), "...and it reports reconnected",
      "a rebuild whose install ran never said reconnected")
check(wait_for(lambda: len(rows("audio_step_late_ok", step="source",
                                reason="reprobe")) > late_source_before),
      "the slow microphone gets the sink's settle recheck and lands late",
      "the source step has no recheck — a slow mic stays recorded as failed")

# The other half of fix 3: when the recovery bind fails but the repair behind
# it brings the legs back, the screen must not say the speaker is dead.
rig = Rig()
rig.fail["measure-room"] = RuntimeError("the probe blew up")
rig.ears.rebind_source = lambda source, _r=rig: (
    _r.ears.rebinds.append(source), False)[1]      # every bind refuses
rig._local_audio_live = lambda: True                # ...the repair works
raised = run_rebuild(rig)
check(isinstance(raised, RuntimeError), "the original cause still propagates")
check(rows("come_home_repair", reason="reprobe-recovery")[-1].get("ok"),
      "setup: the recovery bind failed and the repair behind it worked")
check(not rig.ui.said("the speaker did not come back"),
      "a repair that worked is not reported as a dead speaker",
      "the repair's success never reached `bound` — a false dead speaker")
check(rows("rebuild_failed", stage="measure-room")[-1].get("restored") is True,
      "...and the row records it restored",
      "the row says restored=false after a repair that worked")
CFG.SPEAKER_MODE = _real_speaker_mode


# ---------------------------------------------------------------------------
# §8 — the real `Ears`: a late opener never installs over a newer binding.
#
# `rebind_source(None)` opens on a thread it waits 0.3 s for. The opener used
# to keep running and write `self._stream` whenever it landed — over a newer
# stream (orphaned, still feeding `_feed`), or after `close_input` had
# promised the caller nothing was open for a PortAudio refresh.
# ---------------------------------------------------------------------------

print("\n  §8  a late microphone opener cannot orphan or outlive a close\n")

from vori import ears as ears_mod  # noqa: E402
from vori.platform import legacy_audio_index as _lai  # noqa: E402


class FakeInStream:
    in_flight = 0                           # opens still inside PortAudio

    def __init__(self, delay: float, created: list) -> None:
        FakeInStream.in_flight += 1
        time.sleep(delay)                   # CoreAudio, negotiating HFP
        FakeInStream.in_flight -= 1
        self.started = self.closed = False
        created.append(self)

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


_created: list[FakeInStream] = []
_delays: list[float] = []
_saved_lai = (_lai.open_input_stream, _lai.leg_spec)
_saved_resolve = ears_mod.resolve_device
_saved_local = CFG.LOCAL_AUDIO
_lai.open_input_stream = lambda **kw: FakeInStream(_delays.pop(0), _created)
_lai.leg_spec = lambda spec, want_input: (spec, "fake mic")
ears_mod.resolve_device = lambda *a, **k: None
CFG.LOCAL_AUDIO = True


def _live() -> list[FakeInStream]:
    return [s for s in _created if not s.closed]


try:
    e = ears_mod.Ears(on_utterance=lambda *a, **k: None)
    _delays[:] = [0.5, 0.0]                 # opener A slow, opener B instant
    check(e.rebind_source(None) is False,
          "setup: the first open misses its 0.3 s wait")
    check(e.rebind_source(None) is True, "setup: the second open lands")
    stream_b = e._stream
    time.sleep(0.5)                         # A lands
    check(len(_live()) == 1,
          "only one input stream is open after the late opener lands",
          f"{len(_live())} input streams open — the late opener orphaned one")
    check(e._stream is stream_b and not stream_b.closed,
          "...and it is the newer one",
          "the late opener overwrote the newer stream")
    check(e.source_settled(None), "source_settled reads the landed stream")

    _created.clear()
    e2 = ears_mod.Ears(on_utterance=lambda *a, **k: None)
    _delays[:] = [0.5]
    check(e2.rebind_source(None) is False,
          "setup: an open misses its wait and keeps running")
    check(e2.source_settled(None) is False,
          "source_settled does not count an opener that has not landed")
    closed = e2.close_input()
    check(closed and FakeInStream.in_flight == 0,
          "close_input waits out an open still inside PortAudio",
          f"close_input returned {closed} with {FakeInStream.in_flight} open "
          "in flight — the caller's PortAudio refresh would run under it")
    check(not _live() and e2._stream is None,
          "close_input leaves no input stream open, even mid-open",
          f"after close_input: {len(_live())} open, _stream={e2._stream!r} "
          "— a PortAudio refresh would run under it")
    time.sleep(0.3)
    check(not _live() and e2._stream is None,
          "...and nothing lands after it",
          "the opener installed a stream after close_input returned")

    # An open that outlasts the drain: close_input must not claim it closed.
    e3 = ears_mod.Ears(on_utterance=lambda *a, **k: None)
    _delays[:] = [e3._OPENER_DRAIN_S + 0.5]
    e3.rebind_source(None)
    check(e3.close_input() is False,
          "close_input reports False while an open is still stuck",
          "close_input said closed with an open still inside PortAudio")
    wait_for(lambda: FakeInStream.in_flight == 0)
    check(not _live() and e3._stream is None,
          "...and the stuck opener closes its own stream when it lands",
          "a stuck opener installed its stream after close_input gave up")
finally:
    _lai.open_input_stream, _lai.leg_spec = _saved_lai
    ears_mod.resolve_device = _saved_resolve
    CFG.LOCAL_AUDIO = _saved_local


# ---------------------------------------------------------------------------

print()
if _fails:
    print(f"  {RED}{len(_fails)} failed{OFF}")
    for f in _fails:
        print(f"    · {f}")
    print()
    sys.exit(1)
print(f"  {GREEN}all passed{OFF}\n")
sys.exit(0)
