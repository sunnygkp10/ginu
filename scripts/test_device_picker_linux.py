#!/usr/bin/env python3
"""L21 — the device picker, end to end, on Linux fakes.

The Mac script (`test_device_picker.py`) drives the real `VoiceSession`
methods over fake hardware; this is its Linux sibling and drives the same
methods over the Linux service. What is real: `LinuxDeviceChanges` (the
listing, `_PICKER_READY` patched true), `devices.in_use`/`resolve_choice`,
the `AudioChoice` file, `legacy_audio_index` (the bridge open and the route
environment), and `VoiceSession._set_audio_device`, `_on_device_change`,
`_reprobe_posture`, `_fall_back_if_chosen_dead`, `_test_speaker`. What is
fake: `pactl` (a settable world of nodes) and `sounddevice`, which here is a
recorder that resolves each open the way a sound-server ALSA plugin does --
the bridge PCM lands on `PULSE_SINK`/`PULSE_SOURCE` if set, else the default.

  1  nothing chosen: zero rebuilds, no file, and the opens are exactly the
     recording the same sequence makes on `main` (C5).
  2  pick the output, the input, "follow the system"; an unlisted id and a
     wrong-direction id are refused.
  3  unplug the chosen device and replug it; a device that will not open.
  4  the test sound; a pick during a phone session waits for come-home.
  5  no sound server: the picker is off, the session still runs (C6).

What this cannot prove: that a real ALSA plugin honours the variables
(A10), real node names, real hot-plug event counts. Those are L22 and L37.

Run:  python3 scripts/test_device_picker_linux.py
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

_TMP = tempfile.mkdtemp(prefix="vori-picker-linux-")
os.environ["VORI_HOME"] = os.path.join(_TMP, "home")
LOG_PATH = os.path.join(_TMP, "remote-log.jsonl")
os.environ["VORI_REMOTE_LOG_PATH"] = LOG_PATH

from vori import coupling, devices, ui                              # noqa: E402
from vori.config import CFG                                         # noqa: E402
from vori.platform import legacy_audio_index as lai                 # noqa: E402
from vori.platform.linux import devices as linux_devices            # noqa: E402
from vori.remote import log as remote_log                           # noqa: E402
from vori.session import VoiceSession                               # noqa: E402
from vori.state import machinepen                                   # noqa: E402
from vori.transport import LocalTransport, Transport                # noqa: E402

CFG.REMOTE_LOG_PATH = LOG_PATH
CFG.LOCAL_AUDIO = True
CFG.SPEAKER_MODE = False        # plain legs: where a Linux pick is read today
CFG.COUPLING_PROBE = False
CFG.FOLLOW_OUTPUT_MIC = False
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


# -- the sound server -------------------------------------------------------

def node(name, desc, props, port=""):
    return {"name": name, "description": desc, "owner_module": "", "properties": props,
            "active_port": port, "ports": ()}


BI_OUT = node("alsa_output.pci.analog-stereo", "Built-in Speakers",
              {"device.bus": "pci", "device.form_factor": "internal"}, "analog-output-speaker")
BI_IN = node("alsa_input.pci.analog-stereo", "Built-in Microphone",
             {"device.bus": "pci"}, "analog-input-mic")
USB_OUT = node("alsa_output.usb-Jabra.analog-stereo", "Jabra Evolve",
               {"device.bus": "usb", "device.form_factor": "headset"}, "analog-output-headphones")
USB_IN = node("alsa_input.usb-Jabra.mono-fallback", "Jabra Evolve",
              {"device.bus": "usb", "device.form_factor": "headset"}, "analog-input-mic")
DAC_OUT = node("alsa_output.usb-Desk_DAC.analog-stereo", "Desk DAC",
               {"device.bus": "usb"}, "")
ALL_OUT = (BI_OUT, USB_OUT, DAC_OUT)
ALL_IN = (BI_IN, USB_IN)
NAME = {n["name"]: n["description"] for n in ALL_OUT + ALL_IN}


def _snapshot(*a, **kw):
    """`linux_devices.Snapshot` where it exists; on `main`, which predates it,
    the same fields (used to record section 1 against the unchanged code)."""
    cls = getattr(linux_devices, "Snapshot", None)
    if cls is None:
        from types import SimpleNamespace
        names = ("default_sink", "default_source", "sinks", "sources", "why")
        vals = dict(zip(names, a), **kw)
        return SimpleNamespace(**{n: vals.get(n, "" if n == "why" else ()) for n in names})
    return cls(*a, **kw)


class World:
    """A settable `pactl`: which nodes exist and which are the defaults."""

    def __init__(self) -> None:
        self.present = {n["name"] for n in (BI_OUT, BI_IN)}
        self.default_out, self.default_in = BI_OUT["name"], BI_IN["name"]
        self.reads = 0
        self.dead = False

    def plug(self, *nodes, present: bool) -> None:
        for n in nodes:
            (self.present.add if present else self.present.discard)(n["name"])
        if self.default_out not in self.present:
            self.default_out = BI_OUT["name"]
        if self.default_in not in self.present:
            self.default_in = BI_IN["name"]

    # -- `_Pactl` --
    def snapshot(self):
        self.reads += 1
        if self.dead:
            return _snapshot(why="pactl not found")
        return _snapshot(
            self.default_out, self.default_in,
            tuple(n for n in ALL_OUT if n["name"] in self.present),
            tuple(n for n in ALL_IN if n["name"] in self.present))

    def default_sink(self):
        return self.snapshot().default_sink

    def default_source(self):
        return self.snapshot().default_source

    def description(self, kind, name):
        return NAME.get(name, name)

    def health(self):
        return "pactl not found" if self.dead else ""

    def subscribe(self, cb):
        return object()

    def unsubscribe(self, handle):
        pass


WORLD = World()
linux_devices._PICKER_READY = True
try:
    SERVICE = linux_devices.LinuxDeviceChanges(WORLD, settle_s=0.0)
except TypeError:           # `main` has no settle_s
    SERVICE = linux_devices.LinuxDeviceChanges(WORLD)
devices._service = lambda: SERVICE


# -- PortAudio: ALSA-only, with the bridge PCMs -----------------------------

class FakeSD:
    """Bridge PCMs resolve to the node named in `PULSE_SINK`/`PULSE_SOURCE`
    at open time, else to the current default -- the sound-server plugin's
    behaviour. A raw card ignores the environment."""

    def __init__(self) -> None:
        self.table = [
            {"name": "HDA Intel PCH: ALC (hw:0,0)", "max_input_channels": 2, "max_output_channels": 2},
            {"name": "pipewire", "max_input_channels": 64, "max_output_channels": 64},
            {"name": "pulse", "max_input_channels": 32, "max_output_channels": 32},
            {"name": "default", "max_input_channels": 64, "max_output_channels": 64}]
        self.opens: list[tuple[str, str]] = []      # ("in"|"out", node id)
        self.envs: list[dict] = []
        self.fail_open: set[str] = set()
        self.terminates = 0
        self.default = type("D", (), {"device": (3, 3)})()

    def _terminate(self):
        self.terminates += 1

    def _initialize(self):
        pass

    def query_devices(self, idx=None):
        return self.table if idx is None else self.table[idx]

    def _open(self, kind, device):
        var = "PULSE_SOURCE" if kind == "in" else "PULSE_SINK"
        if device is None:
            device = self.default.device[0 if kind == "in" else 1]
        env = {k: os.environ.get(k) for k in ("PULSE_SOURCE", "PULSE_SINK", "PIPEWIRE_NODE")}
        if self.table[device]["name"] in ("pipewire", "pulse", "default"):
            node_id = os.environ.get(var) or (WORLD.default_in if kind == "in" else WORLD.default_out)
        else:
            node_id = "raw:" + self.table[device]["name"]
        if node_id in self.fail_open:
            raise OSError(f"-9986 {node_id!r} would not open")
        self.opens.append((kind, node_id))
        self.envs.append(env)
        return _Stream()

    def InputStream(self, **kw):
        return self._open("in", kw.get("device"))

    def OutputStream(self, **kw):
        return self._open("out", kw.get("device"))


class _Stream:
    def start(self): ...
    def stop(self): ...
    def close(self): ...

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


SD = FakeSD()
lai.import_sounddevice = lambda: SD


class FakeMouth:
    def __init__(self) -> None:
        self.sink = None
        self._stream = None
        self.held = False
        self.is_speaking = False
        self.muted = False
        self.plays: list = []

    def _open(self) -> bool:
        spec, _ = lai.leg_spec("", want_input=False)
        try:
            idx = lai.resolve_index(spec, want_input=False, fallback=True)
            self._stream = lai.open_output_stream(samplerate=24000, blocksize=512, device=idx)
        except Exception:               # noqa: BLE001
            self._stream = None
            return False
        return True

    def _close(self) -> None:
        self._stream = None

    def stop(self, salvage: bool = False) -> None: ...

    def close_output(self, wait: float = 2.0) -> bool:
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


class FakeEars:
    def __init__(self) -> None:
        self.source = None
        self._stream = None
        self.coupled = None

    def _open(self) -> bool:
        spec, _ = lai.leg_spec(CFG.INPUT_DEVICE, want_input=True)
        try:
            idx = lai.resolve_index(spec, want_input=True, fallback=True)
            self._stream = lai.open_input_stream(samplerate=16000, blocksize=512,
                                                 callback=lambda *a: None, device=idx)
        except Exception:               # noqa: BLE001
            self._stream = None
            return False
        return True

    def close_input(self) -> bool:
        self._stream = None
        return True

    def reopen_input(self) -> bool:
        return self._open()

    def rebind_source(self, source) -> bool:
        self._stream = None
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
        return 0.0


class Screen:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    def event(self, kind: str, text: str, level: int = 1) -> None:
        self.events.append((kind, text))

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
    return Transport(source=Phone(), sink=Phone(), text=lambda t: None, display="remote")


def logrows(event: str) -> list[dict]:
    return [r for r in remote_log.read(LOG_PATH) if r.get("event") == event]


class Rig:
    def __init__(self, choice_body: str | None = None) -> None:
        SD.opens.clear()
        SD.envs.clear()
        SD.fail_open.clear()
        WORLD.__init__()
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
        real_rebuild = VoiceSession._rebuild_audio_path

        def counting_rebuild(force, device_changed=False):
            s.rebuilds += 1
            return real_rebuild(s, force, device_changed)
        s._rebuild_audio_path = counting_rebuild
        s._start_aec = lambda stage=None, **kw: None
        s._load_audio_choice()
        s._record_in_use()
        self.s = s

    def start(self) -> "Rig":
        s = self.s
        s._reprobe_posture_locked(False)
        s._record_in_use()
        s.rebuilds = 0
        SD.opens.clear()
        SD.envs.clear()
        return self

    def settle(self, timeout: float = 20.0) -> bool:
        s = self.s
        return wait_for(lambda: not getattr(s, "_audio_switching", False)
                        and not s._reprobe_lock.locked(), timeout)

    def stored(self) -> dict:
        with open(self.path) as fh:
            return json.load(fh)

    def last_open(self, kind: str) -> str | None:
        for k, n in reversed(SD.opens):
            if k == kind:
                return n
        return None


def in_use_ids() -> tuple:
    p = devices.in_use().pair
    return (p.input.id if p.input else None, p.output.id if p.output else None)


def event(s) -> None:
    """What the device watcher does on a server event."""
    before = devices.current()
    return before


sys_platform_real = sys.platform
sys.platform = "linux"          # the bridge open is the Linux path


try:
    # =======================================================================
    print("\n  1  nothing chosen: nothing changes\n")

    r = Rig()
    s = r.s
    check(devices.stored_choice() == (None, None), "no file: nothing is chosen")
    r.start()
    check(not os.path.exists(r.path), "...no choice file was created")
    check(in_use_ids() == (BI_IN["name"], BI_OUT["name"]),
          "...the pair in use is the system default's")
    check(s.rebuilds == 0, "...zero rebuilds on a started session")

    SEQUENCE: list[tuple[str, str]] = []
    before = devices.current()
    WORLD.plug(USB_OUT, USB_IN, present=True)
    s._on_device_change(before, devices.current())
    check(s.rebuilds == 0 and not SD.opens,
          "an unrelated hot-plug rebuilds nothing and opens nothing",
          f"rebuilds={s.rebuilds} opens={SD.opens}")
    before = devices.current()
    WORLD.default_out = USB_OUT["name"]
    s._on_device_change(before, devices.current())
    SEQUENCE += SD.opens
    check(s.rebuilds == 1 and SD.opens[:1] == [("out", USB_OUT["name"])]
          and ("in", BI_IN["name"]) in SD.opens,
          "the system default moving still rebuilds once and opens the new default",
          f"rebuilds={s.rebuilds} opens={SD.opens}")
    check(all(v is None for e in SD.envs for v in e.values()),
          "...with no route environment on any open (identical to before L19)",
          str(SD.envs))
    check(s.ears.capture_bound and s.mouth.output_live, "...and is running")
    # The same sequence on `main` (git archive of e563e6d5) recorded exactly this.
    check(SEQUENCE == [("out", "alsa_output.usb-Jabra.analog-stereo"),
                       ("in", "alsa_input.pci.analog-stereo")],
          "...and the opens equal the recording the unchanged path makes", str(SEQUENCE))

    if os.environ.get("PICKER_SECTION1_ONLY"):
        print(f"\n  recorded: {SEQUENCE}")
        raise SystemExit(0 if not _fails else 1)

    # =======================================================================
    print("\n  2  pick the output, pick the input, pick the system\n")

    r = Rig().start()
    s = r.s
    WORLD.plug(USB_OUT, USB_IN, DAC_OUT, present=True)
    ok, why = s._set_audio_device("output", USB_OUT["name"])
    check(ok and why == "switching…", "pick output → accepted, switching", f"{ok} {why!r}")
    check(r.settle(), "...and the switch finishes")
    check(s.rebuilds == 1, "...exactly one rebuild", f"rebuilds={s.rebuilds}")
    check(r.last_open("out") == USB_OUT["name"] and r.last_open("in") == BI_IN["name"],
          "...the output opened on the headset node, the input untouched", f"opens={SD.opens}")
    out_env = SD.envs[SD.opens.index(("out", USB_OUT["name"]))]
    check(out_env["PULSE_SINK"] == USB_OUT["name"] and out_env["PIPEWIRE_NODE"] == USB_OUT["name"],
          "...by routing the bridge, with both variable families set", str(out_env))
    check(all(k not in os.environ for k in ("PULSE_SINK", "PULSE_SOURCE", "PIPEWIRE_NODE")),
          "...and the environment is clean again afterwards")
    check(r.stored()["output"]["id"] == USB_OUT["name"] and r.stored()["input"] is None,
          "...the file holds the pick")
    check(published[-1]["in_use"]["output"] == USB_OUT["name"]
          and published[-1]["selected"]["output"] == USB_OUT["name"],
          "...the slice names the device in use and the one chosen")

    SD.opens.clear()
    ok, _ = s._set_audio_device("input", USB_IN["name"])
    check(ok and r.settle() and s.rebuilds == 2, "pick input → one more rebuild")
    check(r.last_open("in") == USB_IN["name"] and r.last_open("out") == USB_OUT["name"],
          "...input on the headset mic, output kept", f"opens={SD.opens}")

    SD.opens.clear()
    ok, _ = s._set_audio_device("output", None)
    check(ok and r.settle(), "pick 'follow the system' for the output")
    check(r.last_open("out") == BI_OUT["name"] and r.stored()["output"] is None,
          "...the output is back on the system default and the file says so",
          f"opens={SD.opens}")
    ok, why = s._set_audio_device("output", "no-such-node")
    check(not ok, "an id that is not listed is refused", f"{ok} {why!r}")
    ok, why = s._set_audio_device("output", USB_IN["name"])
    check(not ok, "...and so is an input's id offered as an output", f"{ok} {why!r}")
    WORLD.plug(DAC_OUT, present=True)
    ok, _ = s._set_audio_device("output", DAC_OUT["name"])
    check(ok and r.settle() and r.last_open("out") == DAC_OUT["name"],
          "a node that is neither the default nor the headset opens by name too")

    # =======================================================================
    print("\n  3  unplug the chosen device, replug it, and one that will not open\n")

    r = Rig(json.dumps({"version": 1, "input": None,
                        "output": {"id": USB_OUT["name"], "name": "Jabra Evolve"}}))
    WORLD.plug(USB_OUT, USB_IN, present=True)
    r.start()
    s = r.s
    check(in_use_ids() == (BI_IN["name"], USB_OUT["name"]),
          "a stored pick is the pair in use after start-up")
    s._reprobe_posture(device_changed=True)
    check(r.last_open("out") == USB_OUT["name"], "...and the output opens on it", str(SD.opens))
    s.rebuilds = 0
    SD.opens.clear()
    SCREEN.events.clear()
    before = devices.current()
    WORLD.plug(USB_OUT, USB_IN, present=False)
    s._on_device_change(before, devices.current())
    check(s.rebuilds == 1 and r.last_open("out") == BI_OUT["name"],
          "the headset leaves: one rebuild, the output falls back to the speakers",
          f"rebuilds={s.rebuilds} opens={SD.opens}")
    check(s.mouth.output_live and s.ears.capture_bound, "...and vori is still running")
    check(SCREEN.count("Jabra Evolve was disconnected") == 1, "...with one notice",
          str(SCREEN.events))
    check(r.stored()["output"]["id"] == USB_OUT["name"], "...the choice itself is kept")
    before = devices.current()
    s._on_device_change(before, devices.current())
    check(s.rebuilds == 1, "a second event for the same unplug does not rebuild again")

    s.rebuilds = 0
    SD.opens.clear()
    SCREEN.events.clear()
    before = devices.current()
    WORLD.plug(USB_OUT, USB_IN, present=True)
    s._on_device_change(before, devices.current())
    check(s.rebuilds == 1 and r.last_open("out") == USB_OUT["name"],
          "the headset returns: one rebuild, the output is back on it",
          f"rebuilds={s.rebuilds} opens={SD.opens}")
    check(SCREEN.count("Jabra Evolve is back") == 1, "...with one notice", str(SCREEN.events))

    r = Rig(json.dumps({"version": 1, "input": None,
                        "output": {"id": USB_OUT["name"], "name": "Jabra Evolve"}}))
    WORLD.plug(USB_OUT, USB_IN, present=True)
    r.start()
    s = r.s
    SD.fail_open.add(USB_OUT["name"])
    n_rows = len(logrows("device_choice_fallback"))
    s._reprobe_posture(device_changed=True)
    check(s._fall_back_if_chosen_dead(), "a chosen output that will not open is detected")
    rows = logrows("device_choice_fallback")
    check(len(rows) == n_rows + 1, "...one device_choice_fallback row", f"{n_rows} -> {rows[-2:]}")
    check(r.last_open("out") == BI_OUT["name"] and s.mouth.output_live,
          "...the rebuild lands on the system default and is live", str(SD.opens))
    check(r.stored()["output"]["id"] == USB_OUT["name"]
          and USB_OUT["name"] in devices.unavailable_ids(),
          "...the choice is kept, the id is held unavailable for a while")
    devices.clear_unavailable()

    # =======================================================================
    print("\n  4  the test sound, and a pick during a phone session\n")

    r = Rig().start()
    s = r.s
    check(len(s.mouth.plays) == 0, "nothing has played")
    s.mouth.is_speaking = True
    ok, why = s._test_speaker()
    check(not ok and "speaking" in why and not s.mouth.plays, "during a reply: refused, plays nothing")
    s.mouth.is_speaking = False
    s._bind_audio(phone_transport(), reason="test-adopt")
    ok, why = s._test_speaker()
    check(not ok and "phone" in why and not s.mouth.plays, "during a phone session: refused")
    WORLD.plug(USB_OUT, USB_IN, present=True)
    n_before, opens_before = s.rebuilds, list(SD.opens)
    ok, why = s._set_audio_device("output", USB_OUT["name"])
    check(ok and "applies when audio is back" in why, "a pick during the phone session says it waits",
          f"{ok} {why!r}")
    check(s.rebuilds == n_before and SD.opens == opens_before,
          "...nothing is torn down and nothing is opened")
    s.come_home("phone_disconnect")
    check(s._come_home_settled.wait(15.0), "come-home settles")
    check(s.rebuilds == n_before + 1 and r.last_open("out") == USB_OUT["name"],
          "...and the owed rebuild lands on the picked node, once",
          f"rebuilds={s.rebuilds} opens={SD.opens}")
    ok, why = s._test_speaker()
    check(ok and len(s.mouth.plays) == 1, "afterwards one press plays exactly once",
          f"{ok} {why!r}")
    ok, why = s._test_speaker()
    check(not ok and len(s.mouth.plays) == 1, "...and an immediate second press does not play again")

    # =======================================================================
    print("\n  5  no sound server: the picker is off and the session still runs\n")

    r = Rig()
    WORLD.dead = True
    r.start()
    s = r.s
    check(s.mouth.output_live and s.ears.capture_bound,
          "a dead pactl: the session starts and its legs open on the default")
    ok, why = s._set_audio_device("output", USB_OUT["name"])
    check(not ok and "pactl" in why, "...a pick is refused with the reason", f"{ok} {why!r}")
    check(not os.path.exists(r.path), "...and nothing is saved")
    WORLD.dead = False
finally:
    sys.platform = sys_platform_real
    linux_devices._PICKER_READY = False
    devices.set_choice_store(None)

print()
if _fails:
    print(f"{RED}FAILED{OFF}: {len(_fails)}")
    for f in _fails:
        print(f"   - {f}")
    sys.exit(1)
print(f"{GREEN}all passed{OFF}")
