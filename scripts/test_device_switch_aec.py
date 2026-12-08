#!/usr/bin/env python3
"""The device that left must not take echo cancellation with it.
Session `20260922-232018`. On AirPods, macOS moved the output to
the built-in speakers mid-session. `DeviceWatcher` fired, `_on_device_change`
ran, and four stages into `_rebuild_audio_path` `coupling.device_key()` called
`resolve_device` **without `fallback=True`** — the only mid-session caller that
still did. The AirPods were gone, so it raised `SystemExit`; the `except
Exception` around it is blind to a `BaseException`; the two `try/finally`s above
it have no `except`; and `threading` discards a `SystemExit` raised on a
non-main thread without printing anything at all.

So the rebuild died two stages before `start-aec`, on a device pair the coupling
cache already knew was coupled, and wrote one line saying where. From that
second on every reply came back through the microphone uncancelled — seven
echo-attributed drop rows in twenty-seven seconds, against three own-voice rows
in the preceding sixty-five minutes. The poller thread died with the same raise,
so no later device change was noticed either, and a restart was the only cure.

This file is the three assertions that hold the fix.
`test_audio_rebuild_recovery.py` injects a `RuntimeError` at every stage and
asserts the *teardown debt* is paid; all four of its properties can hold while
echo cancellation is still lost. Nothing there asks whether the canceller came
up, whether a non-`Exception` gets caught, or whether the watcher is still
watching.

  §1  `coupling.device_key()` does not raise out — and names the real pair.
  §2  A rebuild whose configured input device has left completes, and REACHES
      `start-aec`. This is the incident, end to end.
  §3  The watcher thread survives a callback that raises `SystemExit`, says so
      durably, and is still polling afterwards.
  §4  `CFG.INPUT_DEVICE` stops naming a device that has gone.

Run:  uv run scripts/test_device_switch_aec.py
"""
from __future__ import annotations

import sys
import threading
import time
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import coupling as coupling_mod      # noqa: E402
from vori import devices as devices_mod        # noqa: E402
from vori import ui                            # noqa: E402
from vori.config import CFG                    # noqa: E402
from vori.platform import services             # noqa: E402
from vori.session import VoiceSession          # noqa: E402
from vori.transport import LocalTransport      # noqa: E402

GREEN, RED, OFF = "\033[32m", "\033[31m", "\033[0m"
_fails: list[str] = []


def check(cond: bool, good: str, wrong: str = "") -> bool:
    if cond:
        print(f"  {GREEN}✓{OFF} {good}")
    else:
        _fails.append(wrong or good)
        print(f"  {RED}✗{OFF} {wrong or good}")
    return bool(cond)


def wait_for(cond, timeout: float = 5.0, step: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(step)
    return bool(cond())


# ---------------------------------------------------------------------------
# The device table, as `sounddevice` — installed into `sys.modules` so the
# lazy `import sounddevice as sd` inside `resolve_device`, `device_name`,
# `output_owned_input` and `coupling.device_key` all pick it up. No PortAudio,
# no CoreAudio, no hardware: the whole incident is about what the table says.
# ---------------------------------------------------------------------------

AIRPODS = [
    {"name": "MacBook Microphone", "max_input_channels": 1,
     "max_output_channels": 0},
    {"name": "MacBook Speakers", "max_input_channels": 0,
     "max_output_channels": 2},
    {"name": "Robin's AirPods Pro", "max_input_channels": 1,
     "max_output_channels": 0},
    {"name": "Robin's AirPods Pro", "max_input_channels": 0,
     "max_output_channels": 2},
]
# The same table after the AirPods leave and PortAudio re-enumerates. This is
# the whole of the hardware event: two rows disappear.
BUILTIN_ONLY = AIRPODS[:2]


class FakeDefault:
    def __init__(self, sd: "FakeSD") -> None:
        self._sd = sd

    @property
    def device(self):
        table = self._sd.table
        ins = [i for i, d in enumerate(table) if d["max_input_channels"] > 0]
        outs = [i for i, d in enumerate(table) if d["max_output_channels"] > 0]
        return (ins[0] if ins else -1, outs[0] if outs else -1)


class FakeSD(types.ModuleType):
    def __init__(self) -> None:
        super().__init__("sounddevice")
        self.table: list[dict] = list(AIRPODS)
        self.default = FakeDefault(self)

    def query_devices(self, idx=None):
        return self.table if idx is None else self.table[idx]


_FAKE = FakeSD()
sys.modules["sounddevice"] = _FAKE


# ---------------------------------------------------------------------------
# T2.8: `coupling.device_key()` no longer reads `sounddevice` (or
# `CFG.INPUT_DEVICE`/`OUTPUT_DEVICE`) at all — it reads
# `platform_select.use(AUDIO)` for the canceller's id and `devices.current()`
# for the live pair's ids (§2.11.7, ADR 0035). `_fake_pair()` derives that
# pair from the exact same `_FAKE.table` the rest of this file already
# swaps between AIRPODS/BUILTIN_ONLY, so the two fakes move together.
# ---------------------------------------------------------------------------

class FakeAudioDevice:
    id = "coreaudio_vpio"

    def note_sink_adopted(self, adopted: bool) -> None:
        # T2.9: `_bind_audio` tells whatever is in `self.aec` this, every
        # time — this fixture's only job here is not to raise.
        pass

    def cancellation(self):
        from vori.platform.audio import Cancellation
        return Cancellation("active")


def _fake_pair() -> services.DevicePair:
    table = _FAKE.table

    def pick(channel_key: str):
        for i, d in enumerate(table):
            if d[channel_key] > 0:
                return services.DeviceRef(id=f"uid:{i}:{d['name']}", name=d["name"])
        return None

    return services.DevicePair(
        input=pick("max_input_channels"), output=pick("max_output_channels"))


def expected_device_key() -> str:
    """What `coupling.device_key()` should answer for the current
    `_FAKE.table`, computed the same way `device_key()` itself does — so a
    test that asserts against this is asserting the *shape* of the key
    (the live pair's ids, no canceller id) rather than hard-coding indices that
    would silently drift the moment `_fake_pair()`'s numbering changes."""
    pair = _fake_pair()
    out = pair.output.id if pair.output is not None else "default"
    in_ = pair.input.id if pair.input is not None else "default"
    return f"{out} → {in_}"


_real_platform_use = coupling_mod.platform_select.use
_real_devices_current = coupling_mod.devices.current


def _fake_platform_use(service, **kw):
    if service == services.AUDIO:
        return FakeAudioDevice()
    return _real_platform_use(service, **kw)


coupling_mod.platform_select.use = _fake_platform_use
coupling_mod.devices.current = _fake_pair


class Screen:
    """`ui`'s interface, reduced to "what was said". Attached for the whole
    file, because two of the three fixes are only observable as a line that
    reached the machine channel rather than as a return value."""

    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    def event(self, kind: str, text: str, level: int = 1) -> None:
        self.events.append((kind, text))

    def said(self, needle: str) -> bool:
        return any(needle in text for _, text in self.events)

    def clear(self) -> None:
        self.events.clear()


SCREEN = Screen()
ui.attach(SCREEN)

_real_in, _real_out = CFG.INPUT_DEVICE, CFG.OUTPUT_DEVICE
_real_follow = CFG.FOLLOW_OUTPUT_MIC
_real_speaker_mode = CFG.SPEAKER_MODE
CFG.FOLLOW_OUTPUT_MIC = True


# ---------------------------------------------------------------------------
# §1 — naming the pair is never worth a raise.
#
# T2.8 changed what `device_key()` reads (`platform_select`/`devices`, never
# `sounddevice` or `CFG.INPUT_DEVICE`/`OUTPUT_DEVICE`), so it no longer has a
# "configured device that has gone" case of its own to fall back from — it
# just reports whatever `devices.current()` says is live *now*, which is a
# stronger version of the same property: a stale `CFG.INPUT_DEVICE` cannot
# even reach it. What carries over unchanged is the guard itself.
# ---------------------------------------------------------------------------

print("\n  §1  coupling.device_key() when the configured device has gone\n")

_FAKE.table = list(BUILTIN_ONLY)
CFG.INPUT_DEVICE = "Robin's AirPods Pro"        # pinned, now gone
CFG.OUTPUT_DEVICE = ""

raised: BaseException | None = None
key = ""
try:
    key = coupling_mod.device_key()
except BaseException as e:                      # noqa: BLE001 — that's the point
    raised = e

check(raised is None,
      "device_key() with a departed input device does not raise",
      f"device_key() raised {raised!r} — this is the SystemExit, "
      "out of a thread that will discard it without a traceback")
check(key == expected_device_key(),
      "...and names the pair that is actually live, ignoring the stale "
      "CFG.INPUT_DEVICE entirely",
      f"device_key() answered {key!r} — a key that is not the live pair is a "
      "coupling-cache entry filed under the wrong room")

# The guard, pinned on its own. Injected from `devices.current()` now — the
# read that replaced `resolve_device` as `device_key()`'s one call that can
# throw. Without an independent injection, a passing check above would prove
# only that the ordinary path works, and the guard would be untested.
raised = None
coupling_mod.devices.current = lambda: (_ for _ in ()).throw(
    SystemExit("no input device matching 'Robin's AirPods Pro'"))
try:
    key = coupling_mod.device_key()
except BaseException as e:                      # noqa: BLE001
    raised = e
coupling_mod.devices.current = _fake_pair

check(raised is None and key == "unknown",
      "a SystemExit from inside is caught and answered 'unknown'",
      f"the guard let {raised!r} out — `except Exception` cannot see a "
      "BaseException, and that is the whole bug")

# And the one that must still travel. A guard wide enough to eat Ctrl-C is a
# guard that makes the process unkillable from the keyboard.
coupling_mod.devices.current = lambda: (_ for _ in ()).throw(KeyboardInterrupt())
caught = False
try:
    coupling_mod.device_key()
except KeyboardInterrupt:
    caught = True
coupling_mod.devices.current = _fake_pair

check(caught,
      "...but KeyboardInterrupt still travels — that is a person, not a fault",
      "device_key() swallowed a Ctrl-C")


# ---------------------------------------------------------------------------
# §2 — the incident, end to end: the rebuild must reach `start-aec`.
#
# The real `_rebuild_audio_path`, the real `coupling.device_key`, the real
# `coupling.refresh_outcome`, the real `_pick_microphone`. Only the hardware
# is fake: `_refresh_portaudio` re-enumerates the table the way PortAudio's
# terminate/re-init does, which is exactly what made `device-key-before`
# succeed and `device-key-after` raise.
# ---------------------------------------------------------------------------

print("\n  §2  a rebuild whose input device has left still starts the canceller\n")

CFG.SPEAKER_MODE = True


class Mouth:
    def __init__(self) -> None:
        self.held = False
        self.sink = None
        self.spoken: list[str] = []

    def stop(self, salvage: bool = False) -> None:
        pass

    def close_output(self, wait: float = 2.0) -> bool:
        self.held = True
        return True

    def reopen_output(self, wait: float = 2.0) -> bool:
        self.held = False
        return True

    def switch_sink(self, sink, wait: float = 2.0) -> bool:
        self.sink = sink
        self.held = False
        return True

    def sink_settled(self, sink) -> bool:
        return self.sink is sink

    @property
    def output_held(self) -> bool:
        return self.held

    def unhold_output(self) -> bool:
        was, self.held = self.held, False
        return was

    def say(self, text: str) -> None:
        self.spoken.append(text)


class Ears:
    def __init__(self) -> None:
        self.source = None
        self.open = True
        self.capturing = False
        self.coupled: object = None
        self.last_frame_at = 0.0
        self.last_signal_at = 0.0

    def close_input(self) -> bool:
        self.open = False
        return True

    def reopen_input(self) -> bool:
        self.open = True
        return True

    def rebind_source(self, source) -> bool:
        self.source = source
        self.open = True
        return True

    def set_coupled(self, coupled: bool) -> bool:
        self.coupled = coupled
        return True

    def mark_alive(self) -> None:
        pass


class Rig:
    """`VoiceSession`'s own methods, unbound, over stubs that carry what they
    read — the pattern `test_audio_rebuild_recovery.py` established. The two
    methods that file stubs, `_device_key` and `_pick_microphone`, are REAL
    here: they are the ones the incident is about."""

    _rebuild_audio_path = VoiceSession._rebuild_audio_path
    _unwedge_audio_path = VoiceSession._unwedge_audio_path
    _bind_audio = VoiceSession._bind_audio
    # The debt latch: set when a rebuild leaves the local
    # path torn down, cleared by the next local `_bind_audio` that
    # lands. Nothing here tears a path down except where it says so.
    _local_path_torn = False
    _audio_step = VoiceSession._audio_step
    _settle_audio_step = VoiceSession._settle_audio_step
    _AUDIO_STEP_SETTLE_BUDGET_S = VoiceSession._AUDIO_STEP_SETTLE_BUDGET_S
    _local_binding = VoiceSession._local_binding
    _repair_local_audio = VoiceSession._repair_local_audio
    _claim_audio_epoch = VoiceSession._claim_audio_epoch
    _device_key = VoiceSession._device_key
    _pick_microphone = VoiceSession._pick_microphone

    def __init__(self) -> None:
        self.mouth = Mouth()
        self.ears = Ears()
        self.ui = SCREEN
        self.aec = None
        self.coupled = False
        self._paused = False
        self._watchdog = None
        self._audio_lock = threading.Lock()
        self._reprobe_lock = threading.Lock()
        self._audio_epoch = 0
        self._active_transport = LocalTransport(self)
        self._configured_input_device = None
        self.logged: list[str] = []
        # The genuine "before" for `coupling.refresh_outcome` —
        # `session.py`'s `_last_device_key`. None until the first bind.
        self._last_device_key = None
        self.aec_started = False
        self.keys: list[str] = []

    def _refresh_portaudio(self) -> None:
        # What PortAudio's terminate/re-init does, and the reason the incident
        # survived `device-key-before` and died at `device-key-after`: the
        # cached table still listed the AirPods until this ran.
        _FAKE.table = list(BUILTIN_ONLY)

    def _detect_coupling(self, force: bool = False) -> tuple[bool, bool]:
        # `~/.vori/coupling.json` really does hold `coupled: true` for
        # `MacBook Speakers → MacBook Microphone`. Had the rebuild
        # reached this stage it would have answered True from cache, instantly
        # and with no chime.
        return True, True

    def _start_aec(self, stage=None):
        self.aec_started = True
        return FakeAudioDevice()

    def _log(self, line: str) -> None:
        self.logged.append(line)

    def _on_typed_line(self, line: str) -> None:
        pass


def run_rebuild(rig: Rig) -> BaseException | None:
    try:
        rig._rebuild_audio_path(force=False)
    except BaseException as e:                  # noqa: BLE001 — that's the point
        return e
    return None


def switch_to_speakers() -> Rig:
    """Set the session up exactly as the failure found it: started on AirPods,
    `CFG.INPUT_DEVICE` pinned to their name, and the table about to lose
    them under the refresh."""
    _FAKE.table = list(AIRPODS)
    CFG.INPUT_DEVICE = "Robin's AirPods Pro"
    CFG.OUTPUT_DEVICE = ""
    SCREEN.clear()
    rig = Rig()
    # Startup's `_pick_microphone` already ran and pinned the name, so the
    # configured wish underneath it was "system default".
    rig._configured_input_device = ""
    return rig


_real_note = None
from vori.state import machinepen as _mp        # noqa: E402

_real_note = _mp.note_coupling
_noted: list[tuple[str, bool]] = []
_mp.note_coupling = lambda key, coupled: _noted.append((key, coupled))

rig = switch_to_speakers()
raised = run_rebuild(rig)

check(raised is None,
      "the rebuild completes rather than raising",
      f"the rebuild raised {raised!r} — this is 00:25:03, reproduced")
check(rig.aec_started is True,
      "start-aec is REACHED — the echo canceller comes up on the new device",
      "start-aec was never reached: the session is on speakers with no "
      "cancellation, which is the user-visible bug in one line")
check(rig.aec is not None and rig.coupled is True,
      "...and the posture that reaches the binding is the speakers one",
      "the rebuild finished believing it was still on earphones")
check(not SCREEN.said("did not finish rebuilding"),
      "...with nothing on screen about a failed rebuild",
      "the rebuild still reported itself broken")
check(rig.mouth.output_held is False,
      "...and the speaker is not left held")
check(_noted and _noted[-1][0] == expected_device_key(),
      "...filed under the pair that is actually live",
      f"the coupling verdict was filed under {_noted[-1][0]!r} — the cache "
      "entry for the room it is about is the one thing this key is for")
check(_noted and _noted[-1][1] is True,
      "...as coupled")

# The same rebuild with `FOLLOW_OUTPUT_MIC` off — an input device the user
# configured by name, which then left.
#
# This case is here because the one above does NOT isolate the fix in
# `coupling.device_key`. `_pick_microphone(rebinding=True)` runs between the
# PortAudio refresh and `device-key-after`, and it clears the stale name, so
# on the followed-mic path `key_after` resolves without needing a fallback at
# all. That is the fix working, and it is also exactly how a test can end up
# proving the wrong thing. With the follow off there is nothing to re-derive:
# the configured name is the user's, it stays, and the rebuild's survival
# rests entirely on `device_key()` not raising out of it.
CFG.FOLLOW_OUTPUT_MIC = False
_mp.note_coupling = lambda key, coupled: _noted.append((key, coupled))
rig2 = switch_to_speakers()
rig2._configured_input_device = "Robin's AirPods Pro"
raised = run_rebuild(rig2)
CFG.FOLLOW_OUTPUT_MIC = True

check(raised is None,
      "a configured input device that leaves does not raise the rebuild out",
      f"the rebuild raised {raised!r} — with no mic to re-derive, this is "
      "device_key() on its own, and it is the SystemExit")
check(rig2.aec_started is True,
      "...and start-aec is reached on that path too",
      "start-aec was never reached: no cancellation on the speakers")
check(_noted[-1][0] == expected_device_key(),
      "...on the pair the fallback resolved to",
      f"the verdict was filed under {_noted[-1][0]!r} rather than the live pair")

_mp.note_coupling = _real_note


# ---------------------------------------------------------------------------
# §3 — the watcher must still be watching.
#
# The inferred half of the diagnosis and the one that explains why a restart
# was the only cure: a rebuild that raises must not be able to kill the only
# thing in the process that notices a device moving.
# ---------------------------------------------------------------------------

print("\n  §3  the watcher thread survives a callback that raises\n")

# (a) The portable seam. Every platform's poller calls through here, so this
# is where a handler that throws has to stop — CoreAudio's loop, Windows'
# `IMMNotificationClient`, PipeWire's. Only one of them can be read for
# whether it remembered a guard of its own.

class FakeService:
    id = "fake"

    def __init__(self) -> None:
        self.pair = services.DevicePair(
            input=services.DeviceRef(id="uid-air", name="Robin's AirPods Pro"),
            output=services.DeviceRef(id="uid-air", name="Robin's AirPods Pro"))
        self.started = None

    def current(self):
        return self.pair

    def start(self, on_change) -> None:
        self.started = on_change

    def stop(self) -> None:
        self.started = None


svc = FakeService()
calls: list[tuple] = []


def _raises_systemexit(before, after):
    calls.append((before, after))
    raise SystemExit("no input device matching 'Robin's AirPods Pro'")


watcher = devices_mod.DeviceWatcher(_raises_systemexit)
watcher._service = svc
SCREEN.clear()

raised = None
try:
    watcher._changed()
except BaseException as e:                      # noqa: BLE001
    raised = e

check(raised is None,
      "a handler raising SystemExit does not escape the seam",
      f"the seam let {raised!r} through to the platform's thread, where "
      "`threading` will discard it without a traceback")
check(len(calls) == 1, "...the handler did run")
check(SCREEN.said("the device-change handler failed"),
      "...and the failure is on the machine channel",
      "the handler died and wrote nothing — which is the whole reason the "
      "thread's death was INFERRED rather than proven")
check(SCREEN.said("SystemExit"),
      "...naming the exception",
      "the durable line does not name what was raised")

# The change must be consumed, not left pending: a handler that raises on a
# change still in `_seen` re-fires on the next poll, and a failure becomes a
# loop that fills the log at the poll rate.
svc.pair = services.DevicePair(
    input=services.DeviceRef(id="uid-builtin-in", name="MacBook Microphone"),
    output=services.DeviceRef(id="uid-builtin-out", name="MacBook Speakers"))
try:
    watcher._changed()
except BaseException:                           # noqa: BLE001
    pass
check(len(calls) == 2 and calls[1][0].input is not None
      and "AirPods" in calls[1][0].input.name,
      "...and the next change reports the pair that actually preceded it",
      "the watcher re-reported the failed change instead of the new one")

# (b) The CoreAudio poller's own last net, on its own thread — the thread the
# diagnosis says died. `available` is False without a real `_CA` handle, so
# the loop is driven directly; everything it reads is patched.
from vori.platform.darwin import devices as darwin  # noqa: E402

_real_current = darwin.current_devices
_state = {"pair": (84, 89)}
darwin.current_devices = lambda: _state["pair"]
_real_poll, _real_settle = CFG.DEVICE_POLL_MS, CFG.DEVICE_SETTLE_MS
CFG.DEVICE_POLL_MS, CFG.DEVICE_SETTLE_MS = 10, 1

fired: list[tuple] = []


def _poller_handler(before, now):
    fired.append((before, now))
    raise SystemExit("no input device matching 'Robin's AirPods Pro'")


poller = darwin.DeviceWatcher(_poller_handler)
poller._seen = _state["pair"]
loop = threading.Thread(target=poller._loop, name="test-poller", daemon=True)
loop.start()

_state["pair"] = (102, 96)                      # AirPods → speakers
check(wait_for(lambda: len(fired) >= 1, timeout=3.0),
      "the poller delivers the first device change",
      "the poller never fired — the rest of §3b proves nothing")
check(loop.is_alive(),
      "...and the thread is STILL ALIVE after the handler raised SystemExit",
      "THE POLLER THREAD DIED — from here on no device change is noticed for "
      "the life of the session, and a restart is the only cure")

_state["pair"] = (84, 89)                       # and back again
check(wait_for(lambda: len(fired) >= 2, timeout=3.0),
      "...and it is STILL POLLING: the next change is delivered too",
      "the thread is alive but delivered nothing — alive is not the same as "
      "watching, and only the second change can tell them apart")
check(loop.is_alive(), "...and alive after the second raise as well")

poller.stop()
loop.join(timeout=2.0)
darwin.current_devices = _real_current
CFG.DEVICE_POLL_MS, CFG.DEVICE_SETTLE_MS = _real_poll, _real_settle


# ---------------------------------------------------------------------------
# §4 — the pin that made it permanent.
# ---------------------------------------------------------------------------

print("\n  §4  CFG.INPUT_DEVICE stops naming a device that has gone\n")

_FAKE.table = list(AIRPODS)
CFG.INPUT_DEVICE = ""                           # the configured wish: default
CFG.OUTPUT_DEVICE = "Robin's AirPods Pro"
rig = Rig()
SCREEN.clear()

rig._pick_microphone()
check(CFG.INPUT_DEVICE == "Robin's AirPods Pro",
      "on AirPods the mic follows the output, as it always did",
      f"the mic did not follow the output: {CFG.INPUT_DEVICE!r}")
check(rig._configured_input_device == "",
      "...and the configured wish underneath it is kept",
      "the derived answer overwrote the only record of what was configured")

# The switch. The AirPods leave and the default output becomes the speakers.
_FAKE.table = list(BUILTIN_ONLY)
CFG.OUTPUT_DEVICE = ""
rig._pick_microphone(rebinding=True)

check(CFG.INPUT_DEVICE == "",
      "after the switch the config no longer names the departed device",
      f"CFG.INPUT_DEVICE is still {CFG.INPUT_DEVICE!r} — a name that resolves "
      "to nothing, for the rest of the process")
check(coupling_mod.device_key() == expected_device_key(),
      "...so the pair resolves cleanly, with no fallback needed at all",
      "the pair still does not resolve on its own terms")

# And back: re-running it is idempotent, not one-way. A session that goes
# speakers → AirPods → speakers must not accumulate.
_FAKE.table = list(AIRPODS)
CFG.OUTPUT_DEVICE = "Robin's AirPods Pro"
rig._pick_microphone(rebinding=True)
check(CFG.INPUT_DEVICE == "Robin's AirPods Pro",
      "...and it follows the output back when the headset returns",
      "the re-derivation only works in one direction")

_FAKE.table = list(BUILTIN_ONLY)
CFG.OUTPUT_DEVICE = ""
rig._pick_microphone(rebinding=True)
check(CFG.INPUT_DEVICE == "",
      "...repeatably",
      "a second round trip left the pin behind")


# ---------------------------------------------------------------------------

CFG.INPUT_DEVICE, CFG.OUTPUT_DEVICE = _real_in, _real_out
CFG.FOLLOW_OUTPUT_MIC = _real_follow
CFG.SPEAKER_MODE = _real_speaker_mode
ui.attach(None)
coupling_mod.platform_select.use = _real_platform_use
coupling_mod.devices.current = _real_devices_current

print()
if _fails:
    print(f"  {RED}{len(_fails)} failed{OFF}")
    for f in _fails:
        print(f"    · {f}")
    print()
    sys.exit(1)
print(f"  {GREEN}all passed{OFF}\n")
sys.exit(0)
