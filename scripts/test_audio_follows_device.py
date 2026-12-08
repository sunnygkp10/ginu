#!/usr/bin/env python3
"""Audio follows the device that was chosen, and a known pair is never re-probed.

vori kept speaking out of the built-in speakers after Bluetooth earbuds
connected, through three
defects in one chain. This file holds the six properties the fix rests on.
Offline, no hardware, no PortAudio, no Swift.

  §1  `is_loudspeaker` decides from `kAudioDevicePropertyTransportType` and
      the output data source — NEVER from a device name (ADR 0035). The two
      cases that must stay undecided are the interesting ones: Bluetooth,
      because AirPods and a desk speaker report the identical
      transport, and USB, because a USB desk speaker is as coupled as the
      built-in one. Collapsing "not built-in" into "isolated" would switch
      the canceller off on a loudspeaker.
      RED-PROOF: in `platform/darwin/devices.py:is_loudspeaker`, replace the
      final `return None` with `return False`. §1's Bluetooth, USB, virtual
      and aggregate checks go red; every other section stays green.

  §2  `detect()` answers from the device table ahead of the cache AND ahead
      of `force`, and when it does, no probe runs.
      RED-PROOF: delete the `known = answer_without_measuring(force)` block
      from `coupling.detect()`. §2 goes red — `measure()` gets called for a
      pair the OS had already settled.
  §3  `refresh_outcome`'s second arm needs a device change to have actually
      fired. Previously it fired on every wake and every reprobe.
      RED-PROOF: drop `device_changed and` from the condition in
      `coupling.refresh_outcome`. §3's wake-path check goes red.

  §4  `_rebuild_audio_path` hands `refresh_outcome` the key as of the LAST
      BIND, not a fresh read. A fresh read is a read of the post-change
      state, equal to `key_after` by construction — which is why that arm
      forced a measurement on 100% of device changes.
      RED-PROOF: in `session._rebuild_audio_path`, set
      `key_before = self._device_key()`. §4 goes red.

  §5  **The user-visible one.** A second connection of an already-calibrated
      device plays no tone at all. Asserted on the audio: no output device is
      opened and no samples are written. §5 measures a FIRST connection too,
      which does play a tone — a test that only ever asserts silence proves
      nothing about whether it could have heard a sound.

  §6  The helper's binding is reported, and `opened()` reports what was bound
      rather than the system default it was deliberately ignoring.
      RED-PROOF: in `coreaudio_vpio.opened()`, put the
      `DeviceChanges.current()` fallback back. §6 goes red.

Run:  .venv/bin/python scripts/test_audio_follows_device.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_tmp = tempfile.mkdtemp(prefix="vori-follows-")
# Before any `vori` import: `coupling._CACHE_PATH` is computed at import time
# from `paths.home()` (test_coupling.py's pattern, for its reason).
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")

from vori import coupling as coupling_mod              # noqa: E402
from vori import ui                                    # noqa: E402
from vori.config import CFG                            # noqa: E402
from vori.platform import services                     # noqa: E402
from vori.platform.darwin import audio as darwin_audio  # noqa: E402
from vori.platform.darwin import devices as darwin_devices  # noqa: E402

GREEN, RED, OFF = "\033[32m", "\033[31m", "\033[0m"
_fails: list[str] = []


def check(cond, good: str, wrong: str = "") -> bool:
    if cond:
        print(f"  {GREEN}✓{OFF} {good}")
    else:
        _fails.append(wrong or good)
        print(f"  {RED}✗{OFF} {wrong or good}")
    return bool(cond)


class Screen:
    """`ui`'s interface reduced to "what was said" — two of the six
    properties below are only observable as a line on the machine channel."""

    def __init__(self) -> None:
        self.events: list[tuple[str, str, int]] = []

    def event(self, kind: str, text: str, level: int = 1) -> None:
        self.events.append((kind, text, level))

    def said(self, needle: str) -> bool:
        return any(needle in text for _, text, _ in self.events)

    def said_at(self, needle: str, level: int) -> bool:
        return any(needle in text and lvl == level
                   for _, text, lvl in self.events)

    def clear(self) -> None:
        self.events.clear()


SCREEN = Screen()
ui.attach(SCREEN)


def fourcc(s: str) -> int:
    return int.from_bytes(s.encode("ascii"), "big")


# ===========================================================================
# §1  the discriminator is the transport type, not the name
# ===========================================================================

print("\n\033[1m§1  a loudspeaker is identified by transport, never by name\033[0m\n")

# Both property readers are faked; `is_loudspeaker` reads nothing else. The
# *name* reader is poisoned rather than faked: if `is_loudspeaker` ever
# reaches for a name, this file fails loudly instead of quietly passing on a
# name-based implementation that happens to agree.
_real_transport = darwin_devices.transport_type
_real_source = darwin_devices.output_data_source
_real_name = darwin_devices.device_name
_table: dict[int, tuple[int | None, int | None]] = {}


def _poisoned_name(device_id: int):
    raise AssertionError(
        "is_loudspeaker() read a device NAME — that is the mistake ADR 0035 "
        "and coupling.py's own docstring both forbid")


darwin_devices.transport_type = lambda d: _table[d][0]
darwin_devices.output_data_source = lambda d: _table[d][1]
darwin_devices.device_name = _poisoned_name

# (id, transport, data source, expected, what it is)
CASES = [
    (1, "bltn", "ispk", True,
     "built-in speakers — a loudspeaker, decided"),
    (2, "bltn", "hdpn", False,
     "the headphone jack — built-in transport, but in someone's ears"),
    (3, "bltn", "espk", True,
     "built-in transport driving an external speaker"),
    (4, "bltn", None, None,
     "built-in that will not name its transducer — genuinely ambiguous"),
    (5, "hdmi", None, True,
     "HDMI — a display or a TV, always a room"),
    (6, "airp", None, True,
     "AirPlay — another room's speaker, but a room's"),
    (7, "blue", None, None,
     "Bluetooth — AirPods and a desk speaker are the same transport"),
    (8, "blea", None, None,
     "Bluetooth LE — same problem"),
    (9, "usb ", None, None,
     "USB — a USB desk speaker is as coupled as the built-in one"),
    (10, "virt", None, None,
     "a virtual device — what comes out the far end is unknowable"),
    (11, "grup", None, None,
     "an aggregate — several devices, no single answer"),
]
for did, tran, src, want, what in CASES:
    _table[did] = (fourcc(tran), fourcc(src) if src else None)
    got = darwin_devices.is_loudspeaker(did)
    check(got is want, f"{what} → {want}",
          f"{what}: transport {tran!r} source {src!r} answered {got!r}, "
          f"wanted {want!r}")

# The transport property itself failing is not a licence to guess.
_table[12] = (None, None)
check(darwin_devices.is_loudspeaker(12) is None,
      "a device whose transport type CoreAudio will not report → None",
      "an unreadable transport type was resolved to a verdict")

# And the anti-name assertion made explicit: the case that most tempts a
# substring match is the one that has to stay undecided.
_table[13] = (fourcc("blue"), None)
check(darwin_devices.is_loudspeaker(13) is None,
      "a Bluetooth output stays undecided however it is named — the probe "
      "settles it once, and the cache keeps that answer",
      "a Bluetooth output was decided without measuring")

darwin_devices.transport_type = _real_transport
darwin_devices.output_data_source = _real_source
darwin_devices.device_name = _real_name

# `_ref` asks for it on the output and only on the output: the question is
# whether OUR sound enters the room, which nothing on the capture side
# decides.
_seen: list[tuple[int, bool]] = []
darwin_devices.is_loudspeaker = lambda d: _seen.append((d, True)) or True
darwin_devices.device_uid = lambda d: f"uid-{d}"
darwin_devices.device_name = lambda d: f"name-{d}"
out_ref = darwin_devices._ref(1, output=True)
in_ref = darwin_devices._ref(2)
check(out_ref.loudspeaker is True and in_ref.loudspeaker is None,
      "DeviceRef carries `loudspeaker` on the output and leaves it None on "
      "the input",
      f"output={out_ref!r} input={in_ref!r}")
check([d for d, _ in _seen] == [1],
      "...and the input device is never asked",
      f"is_loudspeaker was called for {[d for d, _ in _seen]}")
darwin_devices.is_loudspeaker = darwin_devices.is_loudspeaker
darwin_devices.device_uid, darwin_devices.device_name = None, None   # unused below


# ===========================================================================
# §2  the device table answers ahead of the cache and ahead of `force`
# ===========================================================================

print("\n\033[1m§2  a settled device is never probed, cache or no cache, "
      "force or no force\033[0m\n")


class FakeAudio:
    """Just enough of `AudioDevice` for `device_key()`: an id."""

    id = "coreaudio_vpio"


_pair = {"output": "uid-out", "input": "uid-in", "loudspeaker": None}
#: What `platform_select.use(AUDIO)` hands back — swapped in §5 for a unit
#: whose bypass cannot capture, which is `coreaudio_vpio`'s real shape.
_audio_unit: list = [FakeAudio()]


def _fake_current():
    return services.DevicePair(
        input=services.DeviceRef(id=_pair["input"], name="in"),
        output=services.DeviceRef(id=_pair["output"], name="out",
                                  loudspeaker=_pair["loudspeaker"]))


class FakeDeviceChanges:
    id = "coreaudio"

    def current(self):
        return _fake_current()


def _fake_use(service, **kw):
    """Dispatches on the service, because `coupling` now asks for two.

    Answering AUDIO for every service is how §2 first passed while proving
    nothing: `output_is_loudspeaker()` got an object with no `current()`,
    raised into its own guard, answered `None`, and the cache quietly took
    over — which is indistinguishable from the device table having no
    opinion, and is exactly the case §2 exists to tell apart.
    """
    if service == services.DEVICE_CHANGES:
        return FakeDeviceChanges()
    assert service == services.AUDIO, service
    return _audio_unit[0]


coupling_mod.platform_select.use = _fake_use
coupling_mod.devices.current = _fake_current

_measured: list[int] = []


def _counting_measure():
    _measured.append(1)
    return True, 99.0, "measured, which should not have happened", 0.01


_real_measure = coupling_mod.measure
coupling_mod.measure = _counting_measure

# A cache entry that says the OPPOSITE of what the device table will say, so
# a cache read is distinguishable from a device-table read.
key = coupling_mod.device_key()
coupling_mod._save_cache({key: {"coupled": True, "ratio": 20.0,
                                "detail": "seeded coupled", "room": 0.01}})

_pair["loudspeaker"] = False
_measured.clear()
verdict = coupling_mod.detect()
check(verdict is False,
      "an output that is not a loudspeaker answers uncoupled",
      f"detect() said {verdict!r} for an in-ear output, with a cache entry "
      f"saying coupled — so the cache won, which it must not")
check(not _measured,
      "...without measuring anything",
      "a probe ran for a device with no acoustic path at all")
check(coupling_mod.detect(force=True) is False and not _measured,
      "...and `force` does not override it — /remeasure cannot improve on a "
      "device-table reading",
      "force re-measured a device the OS had already settled")

_pair["loudspeaker"] = True
_measured.clear()
coupling_mod._save_cache({key: {"coupled": False, "ratio": 1.0,
                                "detail": "seeded uncoupled", "room": 0.01}})
verdict = coupling_mod.detect()
check(verdict is True,
      "a loudspeaker in the room answers coupled",
      f"detect() said {verdict!r} — it disagreed with the hardware")
check(not _measured,
      "...without measuring, and without reading the cache's opposite answer",
      "a probe ran for the built-in speakers — the one pair whose answer is "
      "certain and whose measurement is the noisiest")

# The undecidable case is the only one that reaches the cache or the probe.
_pair["loudspeaker"] = None
_measured.clear()
coupling_mod._save_cache({key: {"coupled": False, "ratio": 1.0,
                                "detail": "room 0.0100 → probe 0.0100 (1.0×)",
                                "room": 0.01}})
check(coupling_mod.detect() is False and not _measured,
      "an undecidable output falls through to the cache for this pair",
      "the cache did not answer for a pair the device table cannot settle")
check(coupling_mod.detect(force=True) is True and len(_measured) == 1,
      "...and `force` there does reach the probe, which is what /remeasure is",
      "force did not reach the probe on the one path where it should")

coupling_mod.measure = _real_measure


# ===========================================================================
# §3  refresh_outcome's second arm needs a change to have fired
# ===========================================================================

print("\n\033[1m§3  a key that did not move only means something if a device "
      "change claimed it did\033[0m\n")

force, warn = coupling_mod.refresh_outcome("k", "k", True, device_changed=True)
check(force and warn is not None,
      "a device change that left the key unmoved forces a fresh measurement",
      "the guard against a device list that failed to reconcile is gone")

force, warn = coupling_mod.refresh_outcome("k", "k", True, device_changed=False)
check(not force and warn is None,
      "waking from sleep with the same key does NOT force one — nothing "
      "claimed a device had moved",
      "the wake path still forces a chime and a fresh number on every lid "
      "open, which is the behaviour the user asked to stop")

force, warn = coupling_mod.refresh_outcome("a", "b", True, device_changed=True)
check(not force and warn is None,
      "a device change whose key DID move trusts the cache for the new pair",
      "a legitimate device change bypassed the cache")

force, warn = coupling_mod.refresh_outcome("a", "b", False, device_changed=False)
check(force and warn is not None,
      "a stream that had not closed forces one regardless — that arm is "
      "untouched",
      "the streams_closed arm was lost")


# ===========================================================================
# §4  key_before is the last bound key, not a fresh read
# ===========================================================================

print("\n\033[1m§4  the rebuild compares against the key it last bound\033[0m\n")

from vori.session import VoiceSession            # noqa: E402
from vori.transport import LocalTransport        # noqa: E402
import threading                                 # noqa: E402

OLD_KEY = "BuiltInSpeakerDevice → BuiltInMicrophoneDevice"
NEW_KEY = "AA-BB-CC-DD-EE-01:output → AA-BB-CC-DD-EE-01:input"

_handed: list[tuple[str, str, bool, bool]] = []
_real_refresh = coupling_mod.refresh_outcome


def _recording_refresh(before, after, closed, changed=True):
    _handed.append((before, after, closed, changed))
    return _real_refresh(before, after, closed, changed)


class Mouth:
    sink = None

    def stop(self, salvage: bool = False) -> None: pass
    def close_output(self, wait: float = 2.0) -> bool: return True
    def reopen_output(self, wait: float = 2.0) -> bool: return True
    def switch_sink(self, sink, wait: float = 2.0) -> bool:
        self.sink = sink
        return True
    def sink_settled(self, sink) -> bool: return self.sink is sink
    @property
    def output_held(self) -> bool: return False
    def unhold_output(self) -> bool: return False
    def say(self, text: str) -> None: pass


class Ears:
    source = None
    capturing = False
    last_frame_at = 0.0
    last_signal_at = 0.0

    def close_input(self) -> bool: return True
    def reopen_input(self) -> bool: return True
    def rebind_source(self, source) -> bool:
        self.source = source
        return True
    def set_coupled(self, coupled: bool) -> bool: return True
    def mark_alive(self) -> None: pass


class Rig:
    """`VoiceSession`'s own `_rebuild_audio_path` over stubs — the pattern
    `test_audio_rebuild_recovery.py` established."""

    _rebuild_audio_path = VoiceSession._rebuild_audio_path
    _unwedge_audio_path = VoiceSession._unwedge_audio_path
    _bind_audio = VoiceSession._bind_audio
    _local_path_torn = False
    _audio_step = VoiceSession._audio_step
    _settle_audio_step = VoiceSession._settle_audio_step
    _AUDIO_STEP_SETTLE_BUDGET_S = VoiceSession._AUDIO_STEP_SETTLE_BUDGET_S
    _local_binding = VoiceSession._local_binding
    _repair_local_audio = VoiceSession._repair_local_audio
    _claim_audio_epoch = VoiceSession._claim_audio_epoch
    _detect_coupling = VoiceSession._detect_coupling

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
        self._last_device_key = None
        self.no_ears = False
        self.logged: list[str] = []

    # The device moved before this rebuild was called — which is the whole
    # point: the watcher saw it first, so a fresh read here can only see the
    # new default.
    def _device_key(self) -> str:
        return NEW_KEY

    def _refresh_portaudio(self) -> None: pass
    def _pick_microphone(self, rebinding: bool = False) -> None: pass
    def _start_aec(self, stage=None): return None
    def _log(self, line: str) -> None: self.logged.append(line)
    def _on_typed_line(self, line: str) -> None: pass
    def _local_audio_rebuild_deferred(self, why: str) -> bool: return False


CFG.SPEAKER_MODE = True
coupling_mod.refresh_outcome = _recording_refresh
_pair["loudspeaker"] = None
coupling_mod._save_cache({NEW_KEY: {"coupled": False, "ratio": 1.0,
                                    "detail": "room 0.0100 → probe 0.0100",
                                    "room": 0.01}})

rig = Rig()
rig._last_device_key = OLD_KEY
_handed.clear()
SCREEN.clear()
rig._rebuild_audio_path(force=False, device_changed=True)

check(_handed and _handed[-1][0] == OLD_KEY,
      "the rebuild handed refresh_outcome the key it last bound, not a "
      "second read of the state the watcher already saw",
      f"key_before was {_handed[-1][0]!r} — the same value as key_after, "
      f"which is the structurally dead comparison" if _handed
      else "refresh_outcome was never reached")
check(_handed and _handed[-1][1] == NEW_KEY,
      "...and key_after is the device that arrived",
      f"key_after was {_handed[-1][1]!r}" if _handed else "not reached")
check(_handed and _real_refresh(*_handed[-1])[0] is False,
      "...so the cache is trusted for the new pair instead of being bypassed",
      "the rebuild still forces a fresh measurement on a device change")
check(not SCREEN.said("the coupling cache key is still"),
      "...and the warning that named the device that had just ARRIVED while "
      "claiming the key had not moved is gone",
      "the meaningless warning is still printed on a device change")
check(rig._last_device_key == NEW_KEY,
      "the rebuild records the key it settled on, for the next change to "
      "compare against",
      f"_last_device_key is {rig._last_device_key!r} after the rebuild")

coupling_mod.refresh_outcome = _real_refresh


# ===========================================================================
# §5  a second connection of a calibrated device plays NO TONE
# ===========================================================================

print("\n\033[1m§5  the second time a device connects, nothing makes a "
      "sound\033[0m\n")

# The real `coupling.detect` and the real `measure`, all the way down to the
# stream open. Only the two stream constructors are stubbed, and they are
# what "a tone played" is asserted on — not a flag, not a call count on
# something internal. The user asked for the user-visible behaviour; the
# user-visible behaviour is whether a speaker made a noise.
import contextlib                                # noqa: E402
import numpy as np                               # noqa: E402

from vori.platform import legacy_audio_index      # noqa: E402

_opened: list[str] = []
_written: list[int] = []
#: A room, as a capture stream sees it: a thermal-noise floor, and the
#: probe's return on top of it once something has been written to the
#: speaker. `_rms` of the floor has to clear `COUPLING_MIN_ROOM_RMS` or the
#: measurement is correctly refused as `RoomUnmeasurable` and never cached —
#: which is how §5 first "passed" its silence checks while proving nothing,
#: because the first connection had cached nothing for the second to reuse.
_ROOM_FLOOR = 3e-4
_PROBE_RETURN = 3e-2


#: What the microphone is hearing right now. `write()` raises it; that is
#: the room returning our own sound, which is the whole thing being measured.
_level = [_ROOM_FLOOR]


class FakeCapture:
    """An input stream that delivers frames, the way a live microphone does.

    On a thread, because `measure()` clears its buffer AFTER the settle and
    then sleeps for the baseline window — so frames delivered at `__enter__`
    are correctly discarded and a synchronous fake measures a room floor of
    exactly zero, which `RoomUnmeasurable` then refuses. (It did, the first
    time this was written, and the silence assertions below all "passed"
    because the first connection had cached nothing for the second to
    re-probe.) The windows are set wide enough below that the frame COUNT is
    never the marginal thing; the level is, and the level is deterministic.
    """

    def __init__(self, callback) -> None:
        self.callback = callback
        _opened.append("input")
        self.stop = threading.Event()

    def _run(self) -> None:
        rng = np.random.default_rng(0)
        while not self.stop.is_set():
            block = (rng.standard_normal((CFG.VAD_FRAME, 1)).astype(np.float32)
                     * _level[0])
            try:
                self.callback(block, CFG.VAD_FRAME, None, None)
            except Exception:
                return
            self.stop.wait(0.002)

    def __enter__(self):
        _level[0] = _ROOM_FLOOR
        threading.Thread(target=self._run, daemon=True).start()
        return self

    def __exit__(self, *a):
        self.stop.set()
        return False


class FakePlayback:
    def __init__(self) -> None:
        _opened.append("output")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def write(self, block) -> None:
        _written.append(len(block))
        # The probe coming back off the walls — a coupled room. The same
        # capture stream hears it, which is the physical claim being made:
        # both ends are in one room.
        _level[0] = _PROBE_RETURN


legacy_audio_index.open_input_stream = \
    lambda *, callback, **kw: FakeCapture(callback)
legacy_audio_index.open_output_stream = lambda **kw: FakePlayback()
legacy_audio_index.resolve_index = lambda spec, want_input, fallback=False: None


class BypassOnly:
    """An `AudioDevice` that can be bypassed and cannot capture while it is —
    `coreaudio_vpio`'s real shape, without the subprocess."""

    id = "coreaudio_vpio"

    def __init__(self) -> None:
        from vori.platform.audio import AudioCapabilities
        self.capabilities = AudioCapabilities(
            duplex=True, cancels=True, can_bypass=True,
            captures_while_bypassed=False, half_duplex_while_rendering=False)
        self.on_audio = lambda a: None

    @contextlib.contextmanager
    def bypassed(self):
        yield


_audio_unit[0] = BypassOnly()
# Short, but not so short that the number of frames in a window is the
# marginal thing — see `FakeCapture`. 60 ms at one frame per 2 ms is ~30
# frames of room and ~20 of probe, and the whole probe costs 0.1 s.
CFG.COUPLING_QUIET_MS = 60
CFG.COUPLING_PROBE_MS = 40
coupling_mod._PLAIN_SETTLE_S = 0.01
coupling_mod._NATIVE_SETTLE_S = 0.01

# The declaration that makes the route above the right one. Every
# `coreaudio_vpio` entry in `~/.vori/coupling.json` reads
# `room 0.0000 → probe 0.0000` because its bypass stops the process that is
# its only route in BOTH directions, and nothing in the capability vocabulary
# said so. Asserted on the real class, not on `BypassOnly`: the fake is only
# faithful for as long as this stays true.
check(darwin_audio.coreaudio_vpio(
        ).capabilities.captures_while_bypassed is False,
      "coreaudio_vpio declares that it cannot capture while bypassed — the "
      "fact that made every stored reading 0.0000",
      "coreaudio_vpio claims it can capture inside bypassed(), which sends "
      "the probe back through a stopped subprocess")

AIRPODS = "AA-BB-CC-DD-EE-01:output → AA-BB-CC-DD-EE-01:input"
_pair["output"] = "AA-BB-CC-DD-EE-01:output"
_pair["input"] = "AA-BB-CC-DD-EE-01:input"
_pair["loudspeaker"] = None          # Bluetooth: the undecidable case

# --- first connection: nothing is known, so a tone plays -------------------
coupling_mod._save_cache({})
_opened.clear()
_written.clear()
first = coupling_mod.detect()
check("output" in _opened and _written,
      "the FIRST time this device connects, a tone is played — so this "
      "section can tell a sound from silence",
      f"no tone on an uncalibrated pair: opened={_opened} written={_written}")
entry = coupling_mod.cached_for(coupling_mod.device_key())
check(entry is not None,
      "...and the verdict is written to the cache, keyed by the device pair",
      "the measurement was not persisted, so it can never be reused")
check(entry and "[coreaudio_vpio/plain]" in entry.get("detail", ""),
      "...recording that it was measured through plain streams, not through "
      "the unit whose bypass cannot hear",
      f"the route was not recorded: {entry.get('detail') if entry else None!r}")
check(entry and entry.get("room", 0) >= CFG.COUPLING_MIN_ROOM_RMS,
      "...off a room floor a microphone could have produced, which is the "
      "guard that refused every reading taken through the unit",
      f"the floor was {entry.get('room') if entry else None!r}")
check(coupling_mod.device_key() == AIRPODS,
      "...under the UID pair, not a name",
      f"the key was {coupling_mod.device_key()!r}")

# --- second connection: the answer is on disk, so nothing plays ------------
_opened.clear()
_written.clear()
second = coupling_mod.detect()
check(not _opened,
      "the SECOND time it connects, no audio device is opened at all",
      f"a device was opened for a pair already calibrated: {_opened}")
check(not _written,
      "...and not one sample is written to a speaker",
      f"{sum(_written)} samples were played at an already-known device")
check(second == first,
      "...and the stored verdict is the one that answers",
      f"the cached verdict {second!r} disagreed with the measured {first!r}")

# --- and again after a device change, which is where this used to break ----
# `should_force` was True on every device change, so this is the case that
# actually regressed in the field: the cache existed, was correct, and was
# bypassed anyway.
_opened.clear()
_written.clear()
should_force, _ = coupling_mod.refresh_outcome(
    OLD_KEY, AIRPODS, streams_closed=True, device_changed=True)
third = coupling_mod.detect(force=should_force)
check(not _opened and not _written,
      "...and a device change onto that pair still plays nothing, because "
      "the key moved and so the cache is trusted",
      f"a device change re-probed a calibrated pair: opened={_opened}")
check(third == first,
      "...with the same verdict as the day it was measured",
      f"{third!r} != {first!r}")


# --- and an ambiguous reading is never the thing that gets kept ------------
# `measure()`'s absolute condition (`during >= BARGE_IN_MIN_RMS`) is a
# statement about LOUDNESS, which depends on the system volume and the
# distance as much as on whether there is a room. So the band where the ratio
# clears comfortably and the absolute level does not is not a verdict. It used
# to resolve to `uncoupled` — the dangerous direction — and under "calibrate
# once and keep it forever" that stops being one bad session and becomes
# permanent.
print()
check(coupling_mod.verdict_is_ambiguous(7.8, 0.0000) is True,
      "SoundCore 2 → SoundCore 2 at 7.8× and 0.0000 absolute is refused — a "
      "speaker and a microphone in the same enclosure, which was on disk "
      "filed as UNCOUPLED",
      "the most coupled pair physically possible is still filed as earphones")
check(coupling_mod.verdict_is_ambiguous(3.6, 0.0001) is True,
      "...and so is AirPods → MacBook mic at 3.6×, the other real entry that "
      "was reached this way",
      "an ambiguous reading is still cached as a verdict")
check(coupling_mod.verdict_is_ambiguous(1.0, 0.0001) is False,
      "genuine earphones — nothing comes back, so the ratio does not clear — "
      "are still answered, not refused",
      "the guard swallowed the earphones case it must leave alone")
check(coupling_mod.verdict_is_ambiguous(14.3, 0.0934) is False,
      "...and the one real coupled measurement on disk (14.3×, 0.0934) is "
      "still a verdict",
      "the guard refused a measurement that was never ambiguous")

_opened.clear()
_written.clear()
coupling_mod._save_cache({})
_quiet = _PROBE_RETURN
globals()["_PROBE_RETURN"] = 0.004      # heard clearly, but far too quiet
_level[0] = _ROOM_FLOOR


class QuietPlayback(FakePlayback):
    def write(self, block) -> None:
        _written.append(len(block))
        _level[0] = 0.004


legacy_audio_index.open_output_stream = lambda **kw: QuietPlayback()
ambiguous = coupling_mod.detect()
check(ambiguous is None,
      "an ambiguous probe answers `unknown`, so the caller assumes coupled — "
      "the safe direction",
      f"an ambiguous probe answered {ambiguous!r}")
check(coupling_mod.cached_for(coupling_mod.device_key()) is None,
      "...and nothing is written to the cache, so the pair is asked again "
      "rather than answered wrongly for good",
      "an ambiguous reading was persisted as this pair's permanent verdict")
legacy_audio_index.open_output_stream = lambda **kw: FakePlayback()
globals()["_PROBE_RETURN"] = _quiet


# ===========================================================================
# §6  the helper's binding is reported, and reported honestly
# ===========================================================================

print("\n\033[1m§6  what the unit bound is said out loud, and is what "
      "opened() reports\033[0m\n")

unit = darwin_audio.coreaudio_vpio()
unit._input, unit._output = "asked-in", "asked-out"
unit._default_at_spawn = {
    "input": services.DeviceRef(id="BuiltInMicrophoneDevice",
                               name="MacBook Microphone"),
    "output": services.DeviceRef(id="AA-BB-CC-DD-EE-01",
                                name="Robin’s AirPods Pro"),
}

SCREEN.clear()
unit._note_bound("[aec_io] bound: stage=pre-vp output=BuiltInSpeakerDevice "
                 "name=MacBook Speakers")
check(unit._bound_output == "BuiltInSpeakerDevice",
      "a pre-vp binding is recorded",
      "the pre-vp line was dropped")
check(not SCREEN.said("[aec] output bound to"),
      "...but not announced — setVoiceProcessingEnabled tears it down again, "
      "so announcing it would name a device that is not the one in use",
      "the pre-vp binding was announced as if it were final")

SCREEN.clear()
unit._note_bound("[aec_io] bound: stage=post-vp output=BuiltInSpeakerDevice "
                 "name=MacBook Speakers")
line = next((t for _, t, _ in SCREEN.events if "[aec] output bound to" in t), "")
check(line.startswith("[aec] output bound to 'MacBook Speakers' "
                      "(BuiltInSpeakerDevice)"),
      "the post-vp binding names the device AND its id",
      f"the line read {line!r}")
check("system default is 'Robin’s AirPods Pro' (AA-BB-CC-DD-EE-01)" in line,
      "...and names the default it is being overridden with — the half the "
      "helper cannot know, and the half that makes the line diagnostic",
      f"the line read {line!r}")
check(SCREEN.said_at("[aec] output bound to", ui.QUIET),
      "...at a level that survives outside DEBUG, which the helper's own "
      "version never did",
      "the line is gated behind CFG.DEBUG again, which defaults False — it "
      "had never once appeared in a normal session")

# A device name holds spaces and an apostrophe. It is the one field on that
# line nobody controls, so it is read as "the rest of the line".
SCREEN.clear()
unit._note_bound("[aec_io] bound: stage=post-vp input=AA-BB-CC-DD-EE-01:input "
                 "name=Robin’s AirPods Pro")
check(unit._bound_input == "AA-BB-CC-DD-EE-01:input",
      "a name with spaces and an apostrophe does not break the parse",
      f"_bound_input became {unit._bound_input!r}")

# When the bound device and the default agree there is nothing to warn about,
# and a line that says the same thing twice trains people to stop reading it.
SCREEN.clear()
unit._default_at_spawn["output"] = services.DeviceRef(
    id="BuiltInSpeakerDevice", name="MacBook Speakers")
unit._note_bound("[aec_io] bound: stage=post-vp output=BuiltInSpeakerDevice "
                 "name=MacBook Speakers")
line = next((t for _, t, _ in SCREEN.events if "[aec] output bound to" in t), "")
check("system default" not in line,
      "the default clause is omitted when the two agree",
      f"the line read {line!r}")

check(unit.opened() == ("AA-BB-CC-DD-EE-01:input", "BuiltInSpeakerDevice"),
      "opened() reports what the helper said it bound",
      f"opened() answered {unit.opened()!r}")

# The defect this replaces: with no explicit pair, `opened()` fell back to
# `DeviceChanges.current()` and named the system default — so vori's own
# audio report said the output was the AirPods while the unit was rendering
# to the built-in speakers.
fresh = darwin_audio.coreaudio_vpio()
check(fresh.opened() == ("", ""),
      "a unit that has bound nothing reports nothing, rather than reporting "
      "the system default it would be ignoring",
      f"a never-started unit claimed {fresh.opened()!r}")

# The output follows the default, and so does the input — by UID — except a
# Bluetooth mic nobody chose, which refuses the unit. The input
# used to be left empty, which the helper reads as "prefer built-in": that ran
# the canceller on AirPods out and the MacBook mic, with the AirPods mic never
# opened. A Bluetooth mic opening is the -10875 renegotiation, so it is refused
# before anything spawns rather than sent. `_resolve_devices` is the whole of
# it, and is separate from `start()` precisely so this can be asked without
# spawning a subprocess.
argv_probe = darwin_audio.coreaudio_vpio()
argv_probe._default_ref = lambda output: services.DeviceRef(
    id="AA-BB-CC-DD-EE-01:output" if output else "AA-BB-CC-DD-EE-01:input",
    name="Robin’s AirPods Pro")
_real_bt_probe = darwin_audio._is_bluetooth
darwin_audio._is_bluetooth = lambda uid: uid.startswith("AA-BB-CC-DD-EE-01")
try:
    argv_probe._resolve_devices(None, None)
    _refused = None
except darwin_audio.AECUnavailable as _e:
    _refused = str(_e)
finally:
    darwin_audio._is_bluetooth = _real_bt_probe
check(argv_probe._output == "AA-BB-CC-DD-EE-01:output",
      "start() resolves the output to the current default, so the canceller "
      "renders where the person is listening",
      f"the output resolved to {argv_probe._output!r}")
check(_refused is not None,
      "...and refuses a followed Bluetooth microphone rather than handing it "
      "to the voice-processing unit (-10875) or swapping in the built-in mic",
      f"the input resolved to {argv_probe._input!r}")


# --- B8: the canceller binds the pair in use ------------------------------
from vori import devices as pair_devices  # noqa: E402

_real_in_use = pair_devices.in_use
_real_bt = darwin_audio._is_bluetooth
_real_builtin = darwin_audio._is_built_in_output


def _ref(uid, name="x"):
    return services.DeviceRef(id=uid, name=name)


def _resolved(using, builtin=False, bluetooth=False):
    pair_devices.in_use = lambda unavailable=(): using
    darwin_audio._is_bluetooth = lambda uid: bluetooth
    darwin_audio._is_built_in_output = lambda uid: builtin
    u = darwin_audio.coreaudio_vpio()
    u._default_ref = lambda output: _ref("sys-out" if output else "sys-in")
    u._resolve_devices(None, None)
    return u


try:
    sysonly = _resolved(pair_devices.InUse(
        pair=services.DevicePair(input=_ref("sys-in"), output=_ref("sys-out"))))
    check(sysonly._output == "sys-out" and sysonly._input == "sys-in"
          and sysonly._requested_output is None
          and sysonly._requested_input is None
          and sysonly._output_unavailable() is True,
          "B8: nothing chosen: output follows, the default input is bound "
          "by UID, dead graph may swap to built-in",
          f"in={sysonly._input!r} out={sysonly._output!r}")

    chosen = _resolved(pair_devices.InUse(
        pair=services.DevicePair(input=_ref("sys-in"), output=_ref("pods-out")),
        output_source=pair_devices.CHOSEN))
    check(chosen._output == "pods-out" and chosen._requested_output == "pods-out"
          and chosen._output_unavailable() is False,
          "B8: a chosen output is passed as that UID and counts as requested, "
          "so the dead-graph path never swaps it",
          f"out={chosen._output!r} requested={chosen._requested_output!r}")

    cin = _resolved(pair_devices.InUse(
        pair=services.DevicePair(input=_ref("usb-in"), output=_ref("sys-out")),
        input_source=pair_devices.CHOSEN))
    check(cin._input == "usb-in" and cin._requested_input == "usb-in"
          and not cin._input_is_chosen_bluetooth,
          "B8: a chosen input is passed to the helper (retries unchanged)",
          f"in={cin._input!r}")

    cbt = _resolved(pair_devices.InUse(
        pair=services.DevicePair(input=_ref("bt-in"), output=_ref("sys-out")),
        input_source=pair_devices.CHOSEN), bluetooth=True)
    check(cbt._input == "bt-in" and cbt._input_is_chosen_bluetooth,
          "B8: a chosen Bluetooth input is flagged for a single attempt",
          f"flag={cbt._input_is_chosen_bluetooth!r}")

    cbt._bound_input, cbt._bound_output = None, None
    check(chosen.opened() == ("sys-in", "pods-out"),
          "B8: opened() reports the bound pair (the chosen output)",
          f"opened={chosen.opened()!r}")
finally:
    pair_devices.in_use = _real_in_use
    darwin_audio._is_bluetooth = _real_bt
    darwin_audio._is_built_in_output = _real_builtin


# ===========================================================================

print()
if _fails:
    print(f"  {RED}{len(_fails)} failed{OFF}")
    for f in _fails:
        print(f"    · {f}")
    sys.exit(1)
print(f"  {GREEN}all passed{OFF}")
