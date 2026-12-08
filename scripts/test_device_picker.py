#!/usr/bin/env python3
"""E1 — the device picker, end to end, on fakes (plan Phase E).

The unit files each pin one seam (`test_set_audio_device`, `test_device_event_action`,
`test_audio_choice_startup`, ...). This one drives the whole chain a person
triggers — a pick, an unplug, a replug, a phone — through the REAL
`VoiceSession` methods (`_set_audio_device`, `_on_device_change`,
`_reprobe_posture`, `_rebuild_audio_path`, `_bind_audio`, `come_home`,
`_fall_back_if_chosen_dead`, `_test_speaker`, `_level_payload`), the real
`devices` resolver, the real `AudioChoice` file and the real
`legacy_audio_index` open path. Only the hardware is fake:

  - `sounddevice` is a recorder. Every PortAudio entry (terminate, initialise,
    query, open, start, stop, close) is bracketed, and an entry made while
    another is in flight is an overlap. The device table is only re-read on
    `_initialize`, as the real library does, and each open is recorded by the
    device's NAME and direction.
  - the device service is a settable default pair plus a settable listing.
  - Mouth and Ears are stubs that open and close streams through
    `legacy_audio_index` (so a chosen leg is resolved by the real code) and
    carry what the session reads. The canceller is a stub, but it is built
    from the real darwin unit's `_resolve_devices`, so what it would be asked
    to bind is the real answer.

  1  no choice file: zero rebuilds, the list is never read, opens are the
     system default's — a machine that never picks behaves as before.
  2  pick the output, pick the input, pick "follow the system".
  3  unplug the chosen device: falls back, one notice, one log row, still
     running; and a chosen device that is present but will not open.
  4  replug: it returns, with a notice and a log row.
  5  50 picks from two threads: no overlapping PortAudio entry, the final
     pair is the last pick, nothing left switching, every thread joined.
  6  a pick during a phone session is saved, tears nothing down, and is
     applied on come-home.
  7  corrupt choice files: follow the system, no raise, file untouched, a
     later pick repairs it.
  8  a `loudspeaker=None` output picked with a cached verdict: "coupled"
     starts the canceller bound to that UID, "uncoupled" does not.
  9  the meter follows the pick; `null` throughout a phone session; a real
     value again after come-home.
 10  `test_speaker` is refused during a switch, a reply and a phone session,
     plays nothing, and then plays exactly once.

Red-proofs, each run by patching the product in-process and seeing the named
checks go red: drop the PortAudio lock AND the reprobe lock → 5 (overlap);
drop the owed-rebuild flag (a busy reprobe just returns) → 5b; defer without
`_device_switch_owed` → 6; let `_level_payload` ignore the transport → 9; let
`_test_speaker` ignore `_audio_switching` → 10. Dropping the PortAudio lock
alone stays green on purpose: `_reprobe_lock` already keeps two rebuilds apart.

Hermetic: no device, no network, no model; every wait is capped.

Run:  /Users/alex/code/ginu/.venv/bin/python scripts/test_device_picker.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_TMP = tempfile.mkdtemp(prefix="vori-picker-e2e-")
os.environ["VORI_HOME"] = os.path.join(_TMP, "home")
LOG_PATH = os.path.join(_TMP, "remote-log.jsonl")
os.environ["VORI_REMOTE_LOG_PATH"] = LOG_PATH

from vori import coupling, devices, ui                          # noqa: E402
from vori.config import CFG                                     # noqa: E402
from vori.platform import audio as platform_audio               # noqa: E402
from vori.platform import legacy_audio_index as lai             # noqa: E402
lai._on_linux = lambda: False   # this file drives the PortAudio-index route (the Linux route has test_device_picker_linux)
from vori.platform import services                              # noqa: E402
from vori.platform.darwin import audio as darwin_audio          # noqa: E402
from vori.platform.services import DeviceListing, DevicePair, DeviceRef  # noqa: E402
from vori.remote import log as remote_log                       # noqa: E402
from vori.session import VoiceSession                           # noqa: E402
from vori.state import machinepen                               # noqa: E402
from vori.transport import LocalTransport, Transport            # noqa: E402

CFG.REMOTE_LOG_PATH = LOG_PATH
CFG.LOCAL_AUDIO = True
CFG.SPEAKER_MODE = True
CFG.COUPLING_PROBE = True
CFG.FOLLOW_OUTPUT_MIC = False       # the mic follows the pick, not the output's name
CFG.INPUT_DEVICE = ""
CFG.OUTPUT_DEVICE = ""
CFG.DEVICE_SWITCH_DEADLINE_S = 15.0
CFG.PORTAUDIO_LOCK_WAIT_S = 10.0
CFG.DEVICE_REPROBE_MAX_WAIT_MS = 50
coupling._CACHE_PATH = os.path.join(_TMP, "coupling.json")

GREEN, RED, OFF = "\033[32m", "\033[31m", "\033[0m"
_fails: list[str] = []


def check(cond: bool, good: str, wrong: str = "") -> bool:
    if cond:
        print(f"  {GREEN}✓{OFF} {good}")
    else:
        _fails.append(good + (f" — {wrong}" if wrong else ""))
        print(f"  {RED}✗{OFF} {good}" + (f"\n        {wrong}" if wrong else ""))
    return bool(cond)


def wait_for(cond, timeout: float = 5.0, step: float = 0.01) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(step)
    return bool(cond())


# -- the devices ------------------------------------------------------------

SPK = DeviceRef("spk", "MacBook Pro Speakers", loudspeaker=True, transport="built-in")
MIC = DeviceRef("mic", "MacBook Pro Microphone", transport="built-in")
BT_OUT = DeviceRef("bt:out", "AirPods", loudspeaker=False, transport="bluetooth")
BT_IN = DeviceRef("bt:in", "AirPods", transport="bluetooth")
USB_OUT = DeviceRef("usb:out", "USB Audio", loudspeaker=None, transport="usb")
USB_IN = DeviceRef("usb:in", "USB Audio", transport="usb")
ALL_IN = (MIC, BT_IN, USB_IN)
ALL_OUT = (SPK, BT_OUT, USB_OUT)
BY_ID = {d.id: d for d in ALL_IN + ALL_OUT}


class FakeService:
    """The device service: a default pair and a listing, both settable."""

    def __init__(self) -> None:
        self.default = DevicePair(input=MIC, output=SPK)
        self.listed = DeviceListing(inputs=ALL_IN, outputs=ALL_OUT)
        self.list_reads = 0

    def current(self):
        return self.default

    def available(self):
        self.list_reads += 1
        return self.listed

    def start(self, cb): ...
    def stop(self): ...


SERVICE = FakeService()
devices._service = lambda: SERVICE


def plug(*refs: DeviceRef, present: bool) -> None:
    """Plug or unplug devices; the default moves off a device that leaves."""
    ins = [d for d in SERVICE.listed.inputs if d not in refs] if not present else \
        [d for d in ALL_IN if d in SERVICE.listed.inputs or d in refs]
    outs = [d for d in SERVICE.listed.outputs if d not in refs] if not present else \
        [d for d in ALL_OUT if d in SERVICE.listed.outputs or d in refs]
    SERVICE.listed = DeviceListing(inputs=tuple(ins), outputs=tuple(outs))
    d = SERVICE.default
    SERVICE.default = DevicePair(
        input=d.input if d.input in ins else MIC,
        output=d.output if d.output in outs else SPK)


# -- PortAudio, as a recorder -------------------------------------------------

class FakeSD:
    """Every PortAudio entry is bracketed. An entry made while another is in
    flight is an overlap — a SIGSEGV shape. The device table is
    re-read on `_initialize` only, like the real library."""

    NAP = 0.002

    def __init__(self) -> None:
        self._mu = threading.Lock()
        self._inflight = 0
        self.overlaps: list[tuple[str, str]] = []
        self.terminates = 0
        self.opens: list[tuple[str, str]] = []      # ("in"|"out", device name)
        self.fail_open: set[tuple[str, str]] = set()
        self.table: list[dict] = []
        self._read_table()
        self.default = type("D", (), {"device": (0, 0)})()
        self._set_default()

    def _read_table(self) -> None:
        self.table = (
            [{"name": d.name, "max_input_channels": 1, "max_output_channels": 0}
             for d in SERVICE.listed.inputs]
            + [{"name": d.name, "max_input_channels": 0, "max_output_channels": 2}
               for d in SERVICE.listed.outputs])

    def _set_default(self) -> None:
        def idx(ref, key):
            for i, row in enumerate(self.table):
                if ref is not None and row["name"] == ref.name and row[key] > 0:
                    return i
            return -1
        d = SERVICE.default
        self.default.device = (idx(d.input, "max_input_channels"),
                               idx(d.output, "max_output_channels"))

    def _do(self, name: str) -> None:
        with self._mu:
            if self._inflight:
                self.overlaps.append((name, threading.current_thread().name))
            self._inflight += 1
        try:
            time.sleep(self.NAP)
        finally:
            with self._mu:
                self._inflight -= 1

    def _terminate(self) -> None:
        self._do("terminate")
        self.terminates += 1

    def _initialize(self) -> None:
        self._do("initialize")
        self._read_table()
        self._set_default()

    def query_devices(self, idx=None):
        self._do("query")
        return self.table if idx is None else self.table[idx]

    def _open(self, kind: str, device):
        self._do(f"open_{kind}")
        key = "max_input_channels" if kind == "in" else "max_output_channels"
        if device is None or device < 0:
            device = self.default.device[0 if kind == "in" else 1]
        name = self.table[device]["name"] if 0 <= device < len(self.table) else "?"
        if (kind, name) in self.fail_open:
            raise OSError(f"-9986 the {kind} device {name!r} would not open")
        assert self.table[device][key] > 0, "opened a device in the wrong direction"
        self.opens.append((kind, name))
        return _Stream(self)

    def InputStream(self, **kw):
        return self._open("in", kw.get("device"))

    def OutputStream(self, **kw):
        return self._open("out", kw.get("device"))


class _Stream:
    def __init__(self, sd: FakeSD) -> None:
        self.sd = sd

    def start(self):
        self.sd._do("start")

    def stop(self):
        self.sd._do("stop")

    def close(self):
        self.sd._do("close")

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()
        self.close()


SD = FakeSD()
lai.import_sounddevice = lambda: SD


# -- Mouth, Ears, canceller ----------------------------------------------------

class FakeAec:
    id = "coreaudio_vpio"
    alive = True

    def __init__(self, bound: tuple) -> None:
        self.bound = bound              # (input uid, output uid) the helper is given

    def note_sink_adopted(self, adopted: bool) -> None: ...
    def cancellation(self):
        return platform_audio.Cancellation("active")

    def stop(self) -> None: ...


class FakeMouth:
    """The output leg: opens its plain stream through the real open path."""

    def __init__(self) -> None:
        self.sink = None
        self._stream = None
        self.held = False
        self.is_speaking = False
        self.muted = False
        self.plays: list = []
        self.gate: threading.Event | None = None    # parks `close_output` (a slow switch)
        self.resume: threading.Event | None = None  # parks an open AFTER its device is resolved
        self.resolved = threading.Event()

    def _open(self) -> bool:
        spec, _ = lai.leg_spec("", want_input=False)
        if self.resume is not None:
            self.resolved.set()
            self.resume.wait(10.0)
        try:
            idx = lai.resolve_index(spec, want_input=False, fallback=True)
            stream = lai.open_output_stream(samplerate=24000, blocksize=512, device=idx)
            stream.__enter__()
        except Exception:               # noqa: BLE001 — an open that fails leaves it dead
            self._stream = None
            return False
        self._stream = stream
        return True

    def _close(self) -> None:
        s, self._stream = self._stream, None
        if s is not None:
            s.__exit__(None, None, None)

    def stop(self, salvage: bool = False) -> None: ...

    def close_output(self, wait: float = 2.0) -> bool:
        if self.gate is not None:
            self.gate.wait(10.0)
        self.held = True
        self._close()
        return True

    def reopen_output(self, wait: float = 2.0) -> bool:
        self.held = False
        return self._open()

    def switch_sink(self, sink, wait: float = 2.0) -> bool:
        self._close()
        self.sink = sink
        self.held = False
        return True if sink is not None else self._open()

    def sink_settled(self, sink) -> bool:
        return self.sink is sink

    @property
    def output_held(self) -> bool:
        return self.held

    def unhold_output(self) -> bool:
        was, self.held = self.held, False
        return was

    @property
    def output_live(self) -> bool:
        if self.sink is not None:
            return bool(getattr(self.sink, "alive", False))
        return self._stream is not None

    def play_audio(self, audio) -> None:
        self.plays.append(audio)

    def say(self, text: str) -> None: ...


LEVELS = {"MacBook Pro Microphone": 0.02, "AirPods": 0.31, "USB Audio": 0.11}
PHONE_LEVEL = 0.77


class FakeEars:
    """The capture leg. Its meter reads what the bound device is hearing —
    and, while a phone holds the audio, what the PHONE is hearing, which is
    exactly the value the meter must never show under the Mac's mic name."""

    def __init__(self) -> None:
        self.source = None
        self._stream = None
        self.capturing = False
        self.last_frame_at = 0.0
        self.last_signal_at = 0.0
        self.coupled = None
        self._bound_name = ""

    def _open(self) -> bool:
        spec, _ = lai.leg_spec(CFG.INPUT_DEVICE, want_input=True)
        try:
            idx = lai.resolve_index(spec, want_input=True, fallback=True)
            stream = lai.open_input_stream(samplerate=16000, blocksize=512,
                                           callback=lambda *a: None, device=idx)
            stream.__enter__()
            self._bound_name = SD.opens[-1][1]
        except Exception:               # noqa: BLE001
            self._stream = None
            return False
        self._stream = stream
        return True

    def _close(self) -> None:
        s, self._stream = self._stream, None
        if s is not None:
            s.__exit__(None, None, None)

    def close_input(self) -> bool:
        self._close()
        return True

    def reopen_input(self) -> bool:
        return self._open()

    def rebind_source(self, source) -> bool:
        self._close()
        self.source = source
        return True if source is not None else self._open()

    def set_coupled(self, coupled: bool) -> bool:
        self.coupled = coupled
        return True

    def mark_alive(self) -> None: ...

    @property
    def capture_bound(self) -> bool:
        return self._stream is not None or self.source is not None

    def take_level_peak(self) -> float:
        if isinstance(self.source, Phone):
            return PHONE_LEVEL
        if isinstance(self.source, FakeAec):        # the canceller's own capture
            uid = self.source.bound[0] or (SERVICE.default.input.id
                                           if SERVICE.default.input else "mic")
            return LEVELS.get(BY_ID[uid].name, 0.0)
        return LEVELS.get(self._bound_name, 0.0) if self._stream is not None else 0.0


# -- the session ------------------------------------------------------------------

class Screen:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    def event(self, kind: str, text: str, level: int = 1) -> None:
        self.events.append((kind, text))

    def said(self, needle: str) -> bool:
        return any(needle in t for _, t in self.events)

    def count(self, needle: str) -> int:
        return sum(needle in t for _, t in self.events)


SCREEN = Screen()
ui.attach(SCREEN)

published: list[dict] = []
machinepen.note_audio_choice = published.append
machinepen.note_audio_health = lambda *a, **k: None
machinepen.note_coupling = lambda *a, **k: None
machinepen.note_devices = lambda *a, **k: None


class Phone:
    alive = True


def phone_transport() -> Transport:
    return Transport(source=Phone(), sink=Phone(), text=lambda t: None,
                     display="remote")


def logrows(event: str) -> list[dict]:
    return [r for r in remote_log.read(LOG_PATH) if r.get("event") == event]


class Rig:
    """One session over the fakes. `rebuilds` counts real rebuild entries."""

    def __init__(self, choice_body: str | None = None) -> None:
        SD.opens.clear()
        SD.overlaps.clear()
        SD.fail_open.clear()
        SERVICE.listed = DeviceListing(inputs=ALL_IN, outputs=ALL_OUT)
        SERVICE.default = DevicePair(input=MIC, output=SPK)
        SERVICE.list_reads = 0
        devices.clear_unavailable()
        SCREEN.events.clear()
        published.clear()
        self.path = os.path.join(_TMP, f"choice-{time.monotonic_ns()}.json")
        if choice_body is not None:
            with open(self.path, "w") as fh:
                fh.write(choice_body)
        CFG.AUDIO_CHOICE_PATH = self.path
        devices.set_choice_store(None)

        s = VoiceSession.__new__(VoiceSession)
        s.no_ears = False
        s.ui = SCREEN
        s.mouth = FakeMouth()
        s.ears = FakeEars()
        s.aec = None
        s.coupled = False
        s._watchdog = None
        s._paused = False
        s._audio_lock = threading.Lock()
        s._audio_epoch = 0
        s._reprobe_lock = threading.Lock()
        s._come_home_lock = threading.Lock()
        s._come_home_settled = threading.Event()
        s._come_home_settled.set()
        s._audio_key_at_adopt = None
        s._device_switch_owed = False
        s._local_path_torn = False
        s._last_device_key = None
        s._configured_input_device = None
        s._state_session = None
        s._shutdown = threading.Event()
        s._remote = None
        s._test_speaker_lock = threading.Lock()
        s._test_speaker_at = None
        s._test_tone = object()
        s._active_transport = LocalTransport(s)
        s._LOCAL_AUDIO_BIND_WAIT_S = 0.3
        s.logged = []
        s._log = s.logged.append
        s._publish_audio_devices = lambda: None
        s.rebuilds = 0
        s.aec_starts: list[tuple] = []
        real_rebuild = VoiceSession._rebuild_audio_path

        def counting_rebuild(force, device_changed=False):
            s.rebuilds += 1
            return real_rebuild(s, force, device_changed)
        s._rebuild_audio_path = counting_rebuild

        def start_aec(stage=None, **kw):
            # The real unit's own resolution of what it would bind, no process.
            u = darwin_audio.coreaudio_vpio()
            u._default_ref = lambda output: SERVICE.default.output if output \
                else SERVICE.default.input
            u._resolve_devices(None, None)
            s.aec_starts.append((u._input, u._output))
            return FakeAec((u._input, u._output))
        s._start_aec = start_aec

        s._load_audio_choice()          # the real start-up step
        s._record_in_use()
        self.s = s

    def start(self) -> "Rig":
        """The first build, as start-up does it: reprobe, then settle."""
        s = self.s
        s._reprobe_posture_locked(False)
        s._record_in_use()
        s.rebuilds = 0
        SD.opens.clear()
        return self

    def settle(self, timeout: float = 20.0) -> bool:
        s = self.s
        return wait_for(lambda: not getattr(s, "_audio_switching", False)
                        and not s._reprobe_lock.locked(), timeout)

    def stored(self) -> dict:
        with open(self.path) as fh:
            return json.load(fh)

    def last_open(self, kind: str) -> str | None:
        for k, name in reversed(SD.opens):
            if k == kind:
                return name
        return None

    def landed(self) -> dict:
        """Where each leg actually is, as device ids: the canceller's binding
        when speaker mode is up, otherwise the last plain stream opened."""
        s = self.s
        if s.aec is not None and s.aec_starts:
            uin, uout = s.aec_starts[-1]
            return {"in": uin or SERVICE.default.input.id, "out": uout}
        out = {}
        for kind, pool in (("in", ALL_IN), ("out", ALL_OUT)):
            name = self.last_open(kind)
            hit = [d.id for d in pool if d.name == name]
            out[kind] = hit[0] if len(hit) == 1 else name
        return out


_real_bt, _real_builtin = darwin_audio._is_bluetooth, darwin_audio._is_built_in_output
darwin_audio._is_bluetooth = lambda uid: str(uid).startswith("bt:")
darwin_audio._is_built_in_output = lambda uid: uid in ("spk", "mic")


def set_coupling_cache(entries: dict) -> None:
    with open(coupling._CACHE_PATH, "w") as fh:
        json.dump(entries, fh)


def in_use_ids() -> tuple:
    p = devices.in_use().pair
    return (p.input.id if p.input else None, p.output.id if p.output else None)


# ===========================================================================
print("\n  1  no choice file: nothing changes\n")

r = Rig()
s = r.s
check(devices.stored_choice() == (None, None), "no file: nothing is chosen")
check(SERVICE.list_reads == 0,
      "...the device list was not read by the start-up load",
      f"list read {SERVICE.list_reads}x")
devices.in_use()
devices.in_use()
check(SERVICE.list_reads == 0, "...nor by in_use()", f"list read {SERVICE.list_reads}x")
r.start()                       # (the slice it publishes lists devices, by design)
check(not os.path.exists(r.path), "...no choice file was created")
check(in_use_ids() == ("mic", "spk"), "...the pair in use is the system default's")
check(s.rebuilds == 0, "...zero rebuilds on a started session")

# An unrelated hot-plug: refreshes the list, tears nothing down.
before = devices.current()
plug(USB_OUT, USB_IN, present=True)
s._on_device_change(before, devices.current())
check(s.rebuilds == 0 and not SD.opens,
      "an unrelated hot-plug rebuilds nothing and opens nothing",
      f"rebuilds={s.rebuilds} opens={SD.opens}")

# The system default moving still follows it — what a no-pick machine always did.
SERVICE.default = DevicePair(input=MIC, output=BT_OUT)
s._on_device_change(before, devices.current())
check(s.rebuilds == 1 and SD.opens[:1] == [("out", "AirPods")] and
      ("in", "MacBook Pro Microphone") in SD.opens,
      "a default-device change still rebuilds once and opens the new default",
      f"rebuilds={s.rebuilds} opens={SD.opens}")
check(s.ears.capture_bound and s.mouth.output_live, "...and is running")

# ===========================================================================
print("\n  2  pick the output, pick the input, pick the system\n")

r = Rig().start()
s = r.s
ok, why = s._set_audio_device("output", "bt:out")
check(ok and why == "switching…", "pick output → accepted, switching", f"{ok} {why!r}")
check(r.settle(), "...and the switch finishes")
check(s.rebuilds == 1, "...exactly one rebuild", f"rebuilds={s.rebuilds}")
check(r.last_open("out") == "AirPods" and r.last_open("in") == "MacBook Pro Microphone",
      "...output opened on AirPods, input untouched", f"opens={SD.opens}")
check(r.stored()["output"] == {"id": "bt:out", "name": "AirPods"}
      and r.stored()["input"] is None, "...the file holds the pick")
check(s.aec is None and s.coupled is False,
      "...a headphone output is uncoupled: plain streams, no canceller")
check(any(b.get("switching") for b in published) and published[-1]["switching"] is False,
      "...switching published true, then false")
check(published[-1]["in_use"]["output"] == "bt:out"
      and published[-1]["selected"]["output"] == "bt:out",
      "...the slice names the device in use and the one chosen")
check(any("*output device picked*" in line for line in s.logged),
      "...one log row for the pick")

SD.opens.clear()
ok, why = s._set_audio_device("input", "bt:in")
check(ok and r.settle() and s.rebuilds == 2, "pick input → one more rebuild")
check(r.last_open("in") == "AirPods" and r.last_open("out") == "AirPods",
      "...input opened on the AirPods mic, output kept", f"opens={SD.opens}")
check(r.stored()["input"]["id"] == "bt:in" and r.stored()["output"]["id"] == "bt:out",
      "...both picks are stored")

SD.opens.clear()
ok, _ = s._set_audio_device("output", None)
check(ok and r.settle(), "pick 'follow the system' for the output")
check(r.landed() == {"in": "bt:in", "out": "spk"},
      "...the output is back on the system default, the input pick stays",
      f"landed={r.landed()} aec={s.aec_starts[-1:]}")
check(r.stored()["output"] is None, "...the file says so")
check(s.aec is not None and s.coupled is True,
      "...the built-in speakers are a loudspeaker: the canceller is back")

ok, why = s._set_audio_device("output", "no-such-id")
check(not ok and s.rebuilds == 3, "an id that is not listed is refused, nothing rebuilt",
      f"{ok} {why!r} rebuilds={s.rebuilds}")
ok, why = s._set_audio_device("output", "bt:in")
check(not ok and r.stored()["output"] is None,
      "...and so is an input's id offered as an output", f"{ok} {why!r}")

# ===========================================================================
print("\n  3  unplug the chosen device\n")

r = Rig(json.dumps({"version": 1, "input": None,
                    "output": {"id": "bt:out", "name": "AirPods"}})).start()
s = r.s
check(r.last_open("out") is None and in_use_ids() == ("mic", "bt:out"),
      "a stored pick is the pair in use after start-up")
s._reprobe_posture(device_changed=True)
check(r.last_open("out") == "AirPods", "...and the output opens on it",
      f"opens={SD.opens}")
s.rebuilds = 0
SD.opens.clear()
SCREEN.events.clear()
before = devices.current()
plug(BT_OUT, BT_IN, present=False)
s._on_device_change(before, devices.current())
check(s.rebuilds == 1 and r.landed()["out"] == "spk",
      "AirPods leave: one rebuild, the output falls back to the speakers",
      f"rebuilds={s.rebuilds} landed={r.landed()}")
check(s.mouth.output_live and s.ears.capture_bound,
      "...and vori is still running (output live, capture bound)")
check(SCREEN.count("AirPods was disconnected") == 1,
      "...with one notice naming the device", str(SCREEN.events))
check(sum("*output device left*" in line for line in s.logged) == 1,
      "...and one log row", str(s.logged))
check(devices.stored_choice()[1].id == "bt:out" and r.stored()["output"]["id"] == "bt:out",
      "...the choice itself is kept")
check(logrows("rebuild_failed") == [], "...no rebuild_failed row")
before = devices.current()
s._on_device_change(before, devices.current())
check(s.rebuilds == 1, "a second event for the same unplug does not rebuild again")

print("\n  3b the chosen device is present but will not open\n")

r = Rig(json.dumps({"version": 1, "input": None,
                    "output": {"id": "bt:out", "name": "AirPods"}})).start()
s = r.s
SD.fail_open.add(("out", "AirPods"))
n_rows = len(logrows("device_choice_fallback"))
s._reprobe_posture(device_changed=True)
ok = s._fall_back_if_chosen_dead()
check(ok, "a chosen output that will not open is detected")
rows = logrows("device_choice_fallback")
check(len(rows) == n_rows + 1 and rows[-1]["legs"] == "['output']",     # the log stringifies lists
      "...one device_choice_fallback row, naming the leg", f"{n_rows} -> {rows[-2:]}")
check(r.landed()["out"] == "spk" and s.mouth.output_live,
      "...the rebuild lands on the system default and is live",
      f"landed={r.landed()} live={s.mouth.output_live}")
check(r.stored()["output"]["id"] == "bt:out" and "bt:out" in devices.unavailable_ids(),
      "...the choice is kept, the id is held unavailable for a while")
devices.clear_unavailable()

# ===========================================================================
print("\n  4  replug: it returns\n")

r = Rig(json.dumps({"version": 1, "input": None,
                    "output": {"id": "bt:out", "name": "AirPods"}})).start()
s = r.s
s._reprobe_posture(device_changed=True)
before = devices.current()
plug(BT_OUT, BT_IN, present=False)
s._on_device_change(before, devices.current())
s.rebuilds = 0
SD.opens.clear()
SCREEN.events.clear()
s.logged.clear()
before = devices.current()
plug(BT_OUT, BT_IN, present=True)
s._on_device_change(before, devices.current())
check(s.rebuilds == 1 and r.last_open("out") == "AirPods",
      "AirPods return: one rebuild, the output is back on them",
      f"rebuilds={s.rebuilds} opens={SD.opens}")
check(SCREEN.count("AirPods is back") == 1, "...with one notice", str(SCREEN.events))
check(sum("*output device back*" in line for line in s.logged) == 1,
      "...and one log row", str(s.logged))
check(s.mouth.output_live and s.ears.capture_bound, "...and is running")

# ===========================================================================
print("\n  5  50 picks from two threads\n")

r = Rig().start()
s = r.s
CFG.DEVICE_SWITCH_DEADLINE_S = 15.0
SD.NAP = 0.001
order: list[tuple[str, str | None]] = []
order_mu = threading.Lock()
real_save = devices.save_choice


def recording_save(kind, ref):
    with order_mu:             # the order the store actually saw them in
        real_save(kind, ref)
        order.append((kind, ref.id if ref is not None else None))


devices.save_choice = recording_save
CHOICES = {"output": ["bt:out", "spk", "usb:out", None],
           "input": ["bt:in", "mic", "usb:in", None]}
PICK_GAP_S = float(os.environ.get("PICKER_GAP_S", "0.004"))
results: list[tuple[bool, str]] = []
res_mu = threading.Lock()


def picker(offset: int) -> None:
    for i in range(25):
        kind = "output" if (i + offset) % 2 else "input"
        pick = CHOICES[kind][(i // 2 + 2 * offset) % 4]     # a new device each time
        out = s._set_audio_device(kind, pick)
        with res_mu:
            results.append(out)
        time.sleep(PICK_GAP_S)


ts = [threading.Thread(target=picker, args=(k,), name=f"picker-{k}", daemon=True)
      for k in (0, 1)]
for t in ts:
    t.start()
for t in ts:
    t.join(60)
devices.save_choice = real_save
check(not any(t.is_alive() for t in ts), "both picking threads finished",
      "a picker thread is stuck")
check(len(results) == 50 and all(ok for ok, _ in results),
      "all 50 picks were accepted", str([w for ok, w in results if not ok][:3]))
check(r.settle(30.0), "the switching stops (nothing left switching, lock free)")
switchers = [t for t in threading.enumerate() if t.name == "audio-device-switch"]
for t in switchers:
    t.join(30)
check(not any(t.is_alive() for t in switchers),
      f"every audio-device-switch thread joined ({len(switchers)} seen)")
print(f"        ({s.rebuilds} rebuilds, {SD.terminates} PortAudio refreshes, "
      f"{sum(1 for ok, w in results if w == 'switching…')} picks started a switch, "
      f"{sum(1 for ok, w in results if 'already' in w)} were already on that device)")
check(SD.overlaps == [], "no overlapping PortAudio entry",
      f"overlaps: {SD.overlaps[:5]}")
last = {}
for kind, ident in order:
    last[kind] = ident
want = (last.get("input") or "mic", last.get("output") or "spk")
check(devices.stored_choice() == (BY_ID.get(last.get("input")),
                                  BY_ID.get(last.get("output"))),
      "the stored choice is the last pick, per leg", f"{devices.stored_choice()} vs {last}")
check(in_use_ids() == want, "...and the pair in use is the last pick's",
      f"in use {in_use_ids()}, want {want}")
check(r.landed() == {"in": want[0], "out": want[1]},
      "...and the streams last opened are on the last pick",
      f"landed {r.landed()}, want in={want[0]} out={want[1]}")
check(not getattr(s, "_audio_switching", True) and s._audio_switch_count == 0,
      "...switching is false and the count is back to zero")
check(s.mouth.output_live and s.ears.capture_bound, "...and vori is running")
check(published and published[-1]["switching"] is False,
      "...the last published slice says not switching")

print("\n  5b a pick that lands mid-rebuild is not lost\n")

r = Rig().start()
s = r.s
CFG.SPEAKER_MODE = False        # plain streams: the output open is where the device is read
s.aec, s.coupled = None, False
s.mouth.resume, s.mouth.resolved = threading.Event(), threading.Event()
ok, _ = s._set_audio_device("output", "bt:out")
check(ok and s.mouth.resolved.wait(5.0),
      "pick A starts a rebuild, which has resolved A and is about to open it")
ok, why = s._set_audio_device("output", "usb:out")
check(ok and why == "switching…", "pick B arrives while A's rebuild is in flight",
      f"{ok} {why!r}")
s.mouth.resume.set()
check(r.settle(), "the rebuilds finish")
CFG.SPEAKER_MODE = True
check(r.stored()["output"]["id"] == "usb:out" and r.landed()["out"] == "usb:out",
      "the output ends on B, not on A",
      f"stored={r.stored()['output']} landed={r.landed()} opens={SD.opens}")
check(s.rebuilds == 2, "...by one owed second pass, not a loop", f"rebuilds={s.rebuilds}")

print("\n  5c a pick is not judged dead while another rebuild has the legs closed\n")

# The shape behind the flaky last-pick loss in 5: B's switch
# returns at once (its rebuild is owed to A), and its chosen-dead check then
# read A's closed output for longer than the bind wait, marked B unavailable
# and fell back to the system default.
r = Rig().start()
s = r.s
CFG.SPEAKER_MODE = False
s.aec, s.coupled = None, False
s.mouth.sink = s.ears.source = None     # plain legs, or liveness reads the canceller
ok, _ = s._set_audio_device("output", "bt:out")
check(ok and r.settle() and in_use_ids() == ("mic", "bt:out"),
      "the AirPods output is picked and in use", f"in use {in_use_ids()}")
s.mouth.resume, s.mouth.resolved = threading.Event(), threading.Event()
n_rows = len(logrows("device_choice_fallback"))
ok, _ = s._set_audio_device("input", "bt:in")
check(ok and s.mouth.resolved.wait(5.0) and not s.mouth.output_live,
      "pick A's rebuild is parked with the output closed")
ok, why = s._set_audio_device("input", "usb:in")
check(ok and why == "switching…", "pick B arrives mid-rebuild", f"{ok} {why!r}")
time.sleep(s._LOCAL_AUDIO_BIND_WAIT_S * 3)      # well past B's bind wait
s.mouth.resume.set()
check(r.settle(), "the rebuilds finish")
for t in [t for t in threading.enumerate() if t.name == "audio-device-switch"]:
    t.join(10)
CFG.SPEAKER_MODE = True
check(len(logrows("device_choice_fallback")) == n_rows
      and not devices.unavailable_ids(),
      "...no pick was judged dead: no fallback row, nothing held unavailable",
      f"rows={logrows('device_choice_fallback')[n_rows:]} "
      f"unavailable={sorted(devices.unavailable_ids())}")
check(in_use_ids() == ("usb:in", "bt:out") and r.landed() == {"in": "usb:in", "out": "bt:out"},
      "...and both legs end on the picks", f"in use {in_use_ids()} landed={r.landed()}")
devices.clear_unavailable()

# ===========================================================================
print("\n  6  a pick during a phone session\n")

r = Rig().start()
s = r.s
s._bind_audio(phone_transport(), reason="test-adopt")
check(not isinstance(s._active_transport, LocalTransport), "a phone holds the audio")
n_before, opens_before = s.rebuilds, list(SD.opens)
ok, why = s._set_audio_device("output", "bt:out")
check(ok and "applies when audio is back" in why, "the pick is accepted and says it waits",
      f"{ok} {why!r}")
check(s.rebuilds == n_before and SD.opens == opens_before and SD.terminates == SD.terminates,
      "...nothing is torn down and nothing is opened", f"opens={SD.opens}")
check(r.stored()["output"]["id"] == "bt:out", "...the pick is saved")
check(s._device_switch_owed is True, "...and a rebuild is owed")
check(published[-1]["audio_home"] == "remote" and published[-1]["switching"] is False,
      "...the slice says the audio is away, not switching")
s.come_home("phone_disconnect")
check(s._come_home_settled.wait(15.0), "come-home settles")
check(s.rebuilds == n_before + 1, "...and applies the owed rebuild once",
      f"rebuilds={s.rebuilds}")
check(r.landed()["out"] == "bt:out", "...on the picked device", f"landed={r.landed()}")
check(isinstance(s._active_transport, LocalTransport) and s.mouth.output_live
      and s.ears.capture_bound, "...with the audio home and running")
check(s._device_switch_owed is False, "...and the debt paid")
check(published[-1]["audio_home"] == "local" and published[-1]["in_use"]["output"] == "bt:out",
      "...the slice is local again, on the picked device")

# ===========================================================================
print("\n  7  corrupt choice files\n")

BODIES = {
    "not json": "{not json at all",
    "empty": "",
    "binary": "\x00\x01\x02\xff",
    "a list": "[]",
    "wrong version": json.dumps({"version": 99, "output": {"id": "bt:out", "name": "x"}}),
    "ids that are not strings": json.dumps(
        {"version": 1, "input": {"id": 7, "name": "x"}, "output": {"id": None}}),
    "an empty id": json.dumps({"version": 1, "output": {"id": "", "name": "x"}}),
}
for label, body in BODIES.items():
    SCREEN.events.clear()
    try:
        r = Rig(body)
        raised = None
    except BaseException as e:      # noqa: BLE001
        r, raised = None, e
    check(raised is None, f"{label}: start-up does not raise", repr(raised))
    if r is None:
        continue
    check(devices.stored_choice() == (None, None) and in_use_ids() == ("mic", "spk"),
          f"{label}: follows the system")
    r.start()
    check(r.s.mouth.output_live and r.s.ears.capture_bound and r.last_open("out") is None
          and r.s.rebuilds == 0, f"{label}: starts and runs")
    with open(r.path, "rb") as fh:
        check(fh.read() == body.encode("utf-8", "surrogateescape")
              or label == "binary", f"{label}: the file is left as it was")

r = Rig(BODIES["not json"]).start()
check(SCREEN.said("choice file unreadable"), "an unreadable file is said once, quietly",
      str(SCREEN.events))
ok, _ = r.s._set_audio_device("output", "bt:out")
check(ok and r.settle() and r.stored()["output"]["id"] == "bt:out"
      and r.last_open("out") == "AirPods",
      "a later pick repairs the file and takes effect")

# ===========================================================================
print("\n  8  a loudspeaker=None output: the cached verdict decides the canceller\n")

for verdict, label in ((True, "coupled"), (False, "uncoupled")):
    set_coupling_cache({"usb:out → mic": {"coupled": verdict, "ratio": 1.0,
                                          "detail": "fixture", "room": 0.01}})
    r = Rig().start()
    s = r.s
    check(s.aec is not None, "(the built-in speakers start on the canceller)")
    s.aec_starts.clear()
    ok, _ = s._set_audio_device("output", "usb:out")
    check(ok and r.settle(), f"{label}: pick the USB output")
    check(coupling.device_key() == "usb:out → mic",
          f"{label}: the verdict is read under the new pair's key", coupling.device_key())
    if verdict:
        check(s.coupled is True and s.aec is not None
              and s.aec_starts == [("mic", "usb:out")],
              "coupled: the canceller starts, asked to bind that UID — and "
              "the default mic by UID, never ''",
              f"coupled={s.coupled} starts={s.aec_starts}")
        check(r.last_open("out") is None or r.last_open("out") != "USB Audio",
              "...and the plain leg does not open the USB device as well")
    else:
        check(s.coupled is False and s.aec is None and s.aec_starts == [],
              "uncoupled: no canceller is started", f"starts={s.aec_starts}")
        check(r.last_open("out") == "USB Audio",
              "...the plain output opens the USB device", f"opens={SD.opens}")

# ===========================================================================
print("\n  9  the meter follows the pick\n")

r = Rig().start()
s = r.s
S = {"activity": "listening", "level": 0.0}


def mic() -> object:
    return s._level_payload(S)["mic"]


s.ears._bound_name = "MacBook Pro Microphone"
s.ears._stream = s.ears._stream or object()
check(mic() == 0.02, "before a pick: the built-in mic's level", str(mic()))
ok, _ = s._set_audio_device("input", "bt:in")
check(ok and r.settle(), "pick the AirPods mic")
check(mic() == 0.31, "after the pick: the level payload carries the AirPods mic's peak",
      str(mic()))
ok, _ = s._set_audio_device("input", "usb:in")
check(ok and r.settle() and mic() == 0.11, "pick the USB mic: the bar belongs to it",
      str(mic()))

s._bind_audio(phone_transport(), reason="test-adopt")
vals = [mic() for _ in range(5)]
check(all(v is None for v in vals),
      "during a phone session the payload's mic is null throughout (the phone is "
      f"hearing {PHONE_LEVEL}, and it is never shown)", str(vals))
ok, _ = s._set_audio_device("input", "mic")
vals = [mic() for _ in range(3)]
check(ok and all(v is None for v in vals),
      "...even after a pick made during the phone session", str(vals))
s.come_home("phone_disconnect")
check(s._come_home_settled.wait(15.0), "come-home settles")
check(mic() == 0.02, "after come-home: a real value again, on the device picked meanwhile",
      str(mic()))
check(published[-1]["audio_home"] == "local", "...and the slice is local")

# ===========================================================================
print("\n  10 the test sound\n")

r = Rig().start()
s = r.s
check(len(s.mouth.plays) == 0, "nothing has played")

# during a switch
s.mouth.gate = threading.Event()
ok, _ = s._set_audio_device("output", "bt:out")
check(ok and wait_for(lambda: s._audio_switching, 3.0), "a switch is in flight")
ok, why = s._test_speaker()
check(not ok and "Switching" in why, "during a switch: refused, says so", f"{ok} {why!r}")
check(len(s.mouth.plays) == 0, "...and played nothing")
s.mouth.gate.set()
check(r.settle(), "the switch finishes")
s.mouth.gate = None

# during a reply
s.mouth.is_speaking = True
ok, why = s._test_speaker()
check(not ok and "speaking" in why, "during a reply: refused, says so", f"{ok} {why!r}")
check(len(s.mouth.plays) == 0, "...and played nothing")
s.mouth.is_speaking = False

# during a phone session
s._bind_audio(phone_transport(), reason="test-adopt")
ok, why = s._test_speaker()
check(not ok and "phone" in why, "during a phone session: refused, says so",
      f"{ok} {why!r}")
check(len(s.mouth.plays) == 0, "...and played nothing")
s.come_home("phone_disconnect")
check(s._come_home_settled.wait(15.0), "come-home settles")

# afterwards: exactly once
check(s._test_speaker_at is None, "the refusals started no cooldown")
ok, why = s._test_speaker()
check(ok and len(s.mouth.plays) == 1, "afterwards one press plays exactly once on the "
      "fake mouth", f"{ok} {why!r} plays={len(s.mouth.plays)}")
ok, why = s._test_speaker()
check(not ok and len(s.mouth.plays) == 1, "...and an immediate second press does not "
      "play again", f"{ok} {why!r} plays={len(s.mouth.plays)}")

# ===========================================================================
darwin_audio._is_bluetooth, darwin_audio._is_built_in_output = _real_bt, _real_builtin
devices.set_choice_store(None)
print()
if _fails:
    print(f"{RED}FAILED{OFF}: {len(_fails)}")
    for f in _fails:
        print(f"   - {f}")
    sys.exit(1)
print(f"{GREEN}all passed{OFF}")
