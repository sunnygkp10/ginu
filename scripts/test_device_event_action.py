#!/usr/bin/env python3
"""C5 — plug and unplug are noticed; a default move on a pinned leg is not a rebuild.

  §1  `devices.device_event_action` is pure: a table of before/after pairs.
  §2  The darwin poller fires once, after the settle window, when the set of
      devices changes with the defaults untouched — and still fires for a
      default move. A fake `_CA`/`_CF` stands in for CoreAudio.
  §3  The session's handler: a hot-plug refreshes the list and tears nothing
      down; the chosen device leaving rebuilds with the §3.6 notice.

Run:  python scripts/test_device_event_action.py
"""
from __future__ import annotations

import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import devices  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.platform import services  # noqa: E402
from vori.platform.darwin import devices as d  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


R = services.DeviceRef
BI = R(id="builtin", name="MacBook Mic")
AIR = R(id="air", name="AirPods")
SPK = R(id="spk", name="Speakers")
AIRO = R(id="airo", name="AirPods")


def use(inp, out, isrc=devices.SYSTEM, osrc=devices.SYSTEM, iwhy="", owhy=""):
    return devices.InUse(pair=services.DevicePair(input=inp, output=out),
                         input_source=isrc, output_source=osrc,
                         input_why=iwhy, output_why=owhy)


# ---------------------------------------------------------------------------
print("\n  §1  device_event_action — the pure table\n")

act = devices.device_event_action
pinned = use(AIR, AIRO, devices.CHOSEN, devices.CHOSEN)
gone = use(BI, SPK, devices.FALLBACK, devices.FALLBACK,
           "AirPods was disconnected", "AirPods was disconnected")
unavail = use(BI, SPK, devices.FALLBACK, devices.FALLBACK,
              "AirPods would not open", "AirPods would not open")
TABLE = [
    ("no pick, nothing moved", use(BI, SPK), use(BI, SPK), "none"),
    ("no pick, default moved", use(BI, SPK), use(AIR, AIRO), "rebuild"),
    ("no pick, pair same, text differs", use(BI, SPK),
     devices.InUse(pair=services.DevicePair(input=BI, output=SPK, why="x")),
     "republish"),
    ("pinned, nothing moved", pinned, pinned, "none"),
    ("pinned leg present, default moved under it", pinned,
     use(AIR, AIRO, devices.CHOSEN, devices.CHOSEN, "", ""), "none"),
    ("pinned input, output follows default and moves",
     use(AIR, SPK, devices.CHOSEN, devices.SYSTEM),
     use(AIR, AIRO, devices.CHOSEN, devices.SYSTEM), "rebuild"),
    ("chosen device gone", pinned, gone, "rebuild"),
    ("chosen device back", gone, pinned, "rebuild"),
    ("back but marked unavailable stays a fall-back", gone, unavail,
     "republish"),
    ("unavailable expires and device is chosen again", unavail, pinned,
     "rebuild"),
    ("fall-back reason changes only", gone, unavail, "republish"),
]
for name, a, b, want in TABLE:
    got = act(a, b)
    check(f"{name} → {want}", got == want, f"got {got}")

# ---------------------------------------------------------------------------
print("\n  §2  the darwin poller fires on a list change\n")

fc = d._fourcc


class FakeCA:
    def __init__(self):
        self.devs = {1: "uid-1", 2: "uid-2"}     # id -> uid
        self.default = {d._DEFAULT_IN: 1, d._DEFAULT_OUT: 2}

    def AudioObjectGetPropertyDataSize(self, obj, addr, _q, _qd, size):
        a = addr._obj
        if obj.value == d._SYSTEM_OBJECT and a.mSelector == d._DEVICES:
            size._obj.value = 4 * len(self.devs)
            return 0
        return -1

    def AudioObjectGetPropertyData(self, obj, addr, _q, _qd, size, out):
        a = addr._obj
        if obj.value == d._SYSTEM_OBJECT and a.mSelector == d._DEVICES:
            for i, k in enumerate(self.devs):
                out[i] = k
            return 0
        if obj.value == d._SYSTEM_OBJECT and a.mSelector in self.default:
            out._obj.value = self.default[a.mSelector]
            return 0
        if a.mSelector == d._DEVICE_UID and obj.value in self.devs:
            self.text = self.devs[obj.value]
            out._obj.value = 0x1000
            return 0
        return -1


class FakeCF:
    def __init__(self, ca):
        self.ca = ca

    def CFStringGetCString(self, ref, buf, size, enc):
        buf.value = self.ca.text.encode()
        return True

    def CFRelease(self, ref):
        pass


real = (d._CA, d._CF)
ca = FakeCA()
d._CA, d._CF = ca, FakeCF(ca)
poll, settle = CFG.DEVICE_POLL_MS, CFG.DEVICE_SETTLE_MS
CFG.DEVICE_POLL_MS, CFG.DEVICE_SETTLE_MS = 10, 1
fired: list = []
w = d.DeviceWatcher(lambda b, n: fired.append((b, n)))
try:
    w.start()
    time.sleep(0.15)
    check("an idle poller fires nothing", fired == [])

    ca.devs[3] = "uid-3"                          # hot-plug, defaults unchanged
    check("a device appearing fires the callback",
          wait_for(lambda: len(fired) == 1))
    time.sleep(0.15)
    check("...exactly once", len(fired) == 1, f"fired {len(fired)}")
    check("...with the defaults unchanged",
          fired and fired[0][0] == fired[0][1] == (1, 2))

    del ca.devs[3]                                # and unplugged
    check("a device leaving fires the callback",
          wait_for(lambda: len(fired) == 2))

    ca.default[d._DEFAULT_OUT] = 1                # a default move still fires
    check("a default move still fires",
          wait_for(lambda: len(fired) == 3) and fired[2][1] == (1, 1))
    time.sleep(0.15)
    check("...once", len(fired) == 3)
finally:
    w.stop()
    time.sleep(0.05)
    d._CA, d._CF = real
    CFG.DEVICE_POLL_MS, CFG.DEVICE_SETTLE_MS = poll, settle

# ---------------------------------------------------------------------------
print("\n  §3  the session handler\n")

from vori.session import VoiceSession as Session  # noqa: E402

events: list = []


class Rig:
    _device_in_use = None
    _local_audio_rebuild_deferred = lambda self, why: False   # noqa: E731

    def __init__(self):
        self.rebuilt = 0
        self.published = 0
        self.notices: list[str] = []

        class _UI:
            def event(_s, kind, text, *a):
                self.notices.append(text)
        self.ui = _UI()

    _device_event_action = Session._device_event_action
    _note_chosen_device_events = Session._note_chosen_device_events
    _on_device_change = Session._on_device_change

    def _reprobe_posture(self, **kw):
        self.rebuilt += 1

    def _publish_audio_devices(self):
        self.published += 1

    def _publish_audio_choice(self):
        self.published += 1

    def _log(self, *a):
        pass


import vori.state.machinepen as mp  # noqa: E402
mp_real = getattr(mp, "note_devices", None)
mp.note_devices = lambda **kw: None
state = {"in_use": pinned}
real_in_use = devices.in_use
devices.in_use = lambda unavailable=(): state["in_use"]
try:
    rig = Rig()
    rig._device_in_use = pinned
    rig._on_device_change(pinned.pair, pinned.pair)
    check("an unrelated hot-plug republishes and does not rebuild",
          rig.rebuilt == 0 and rig.published >= 2)
    state["in_use"] = gone
    rig._on_device_change(pinned.pair, gone.pair)
    check("the chosen device leaving rebuilds", rig.rebuilt == 1)
    check("...with the §3.6 notice",
          any("AirPods was disconnected" in n for n in rig.notices),
          str(rig.notices))
    rig._device_in_use = gone
    state["in_use"] = pinned
    rig._on_device_change(gone.pair, pinned.pair)
    check("the chosen device coming back rebuilds", rig.rebuilt == 2)
    # No pick: identical to today.
    rig2 = Rig()
    state["in_use"] = use(AIR, AIRO)
    rig2._on_device_change(services.DevicePair(input=BI, output=SPK),
                           services.DevicePair(input=AIR, output=AIRO))
    check("no pick: a default move rebuilds, as before", rig2.rebuilt == 1)
finally:
    devices.in_use = real_in_use
    if mp_real:
        mp.note_devices = mp_real

bad = _results.count(False)
print(f"\n{len(_results) - bad}/{len(_results)} passed")
sys.exit(1 if bad else 0)
