#!/usr/bin/env python3
"""B2 — the Mac lists every device, in the right direction, with the right facts.

No CoreAudio is touched: `devices._CA` and `devices._CF` are replaced with
fakes that answer `AudioObjectGetPropertyData[Size]` and the two CFString
calls from a table of devices. The fake follows the real calling convention
(ctypes `byref` out-parameters), so the production code runs unchanged.

Fixture machine: built-in speakers + mic (ids 10, 11), AirPods in + out
(20, 21 — a Bluetooth pair that reports `loudspeaker=None`), an HDMI output
(30), a virtual device with both directions (40) and an unnameable device
(50) that must be dropped.

Run:  python scripts/test_device_listing.py
"""
from __future__ import annotations

import ctypes
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.platform import services  # noqa: E402
from vori.platform.darwin import devices as d  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


fc = d._fourcc
IN, OUT = d._IN_SCOPE, d._OUT_SCOPE

# id -> uid, name, transport, in-streams, out-streams, output data source
TABLE = {
    10: dict(uid="BuiltInSpeakerDevice", name="MacBook Pro Speakers",
             tran="bltn", ins=0, outs=2, ssrc="ispk"),
    11: dict(uid="BuiltInMicDevice", name="MacBook Pro Microphone",
             tran="bltn", ins=1, outs=0),
    20: dict(uid="AA-BB:input", name="Robin's AirPods Pro",
             tran="blue", ins=1, outs=0),
    21: dict(uid="AA-BB:output", name="Robin's AirPods Pro",
             tran="blue", ins=0, outs=2),
    30: dict(uid="HDMI-1", name="LG TV", tran="hdmi", ins=0, outs=2),
    40: dict(uid="BlackHole2ch", name="BlackHole 2ch", tran="virt",
             ins=2, outs=2),
    50: dict(uid=None, name=None, tran="usb ", ins=1, outs=1),
}


class FakeCA:
    """`AudioObjectGetPropertyData[Size]` over TABLE. `fail` makes every
    call return an error code."""

    def __init__(self, table, fail=False):
        self.t, self.fail = table, fail
        self.strings: dict[int, str] = {}      # fake CFStringRef -> text
        self._next = 0x1000

    def _row(self, dev):
        return self.t.get(dev)

    def AudioObjectGetPropertyDataSize(self, obj, addr, _q, _qd, size):
        if self.fail:
            return -1
        a = addr._obj
        if obj.value == d._SYSTEM_OBJECT and a.mSelector == d._DEVICES:
            size._obj.value = 4 * len(self.t)
            return 0
        row = self._row(obj.value)
        if row and a.mSelector == d._STREAMS:
            n = row["ins"] if a.mScope == IN else row["outs"]
            size._obj.value = 4 * n
            return 0
        return -1

    def AudioObjectGetPropertyData(self, obj, addr, _q, _qd, size, out):
        if self.fail:
            return -1
        a = addr._obj
        if obj.value == d._SYSTEM_OBJECT and a.mSelector == d._DEVICES:
            for i, k in enumerate(self.t):
                out[i] = k
            return 0
        row = self._row(obj.value)
        if row is None:
            return -1
        target = out._obj
        if a.mSelector in (d._DEVICE_UID, d._DEVICE_NAME):
            text = row["uid"] if a.mSelector == d._DEVICE_UID else row["name"]
            if text is None:
                return -1
            self._next += 8
            self.strings[self._next] = text
            target.value = self._next
            return 0
        if a.mSelector == d._TRANSPORT_TYPE:
            target.value = fc(row["tran"])
            return 0
        if a.mSelector == d._DATA_SOURCE and a.mScope == OUT and row.get("ssrc"):
            target.value = fc(row["ssrc"])
            return 0
        return -1


class FakeCF:
    def __init__(self, ca):
        self.ca = ca

    def CFStringGetCString(self, ref, buf, size, enc):
        text = self.ca.strings[ref.value if hasattr(ref, "value") else ref]
        buf.value = text.encode("utf-8")
        return True

    def CFRelease(self, ref):
        pass


def install(table=TABLE, fail=False):
    ca = FakeCA(table, fail)
    d._CA, d._CF = ca, FakeCF(ca)
    return ca


def names(refs):
    return [r.name for r in refs]


real = (d._CA, d._CF)
try:
    install()
    listing = d.CoreAudioDevices().available()

    check("returns a supported DeviceListing",
          isinstance(listing, services.DeviceListing) and listing.supported
          and listing.why == "", repr(listing))
    ins = {r.id for r in listing.inputs}
    outs = {r.id for r in listing.outputs}
    check("inputs hold exactly the devices with input streams",
          ins == {"BuiltInMicDevice", "AA-BB:input", "BlackHole2ch"}, str(ins))
    check("outputs hold exactly the devices with output streams",
          outs == {"BuiltInSpeakerDevice", "AA-BB:output", "HDMI-1",
                   "BlackHole2ch"}, str(outs))
    check("a device with both directions is in both lists",
          "BlackHole2ch" in ins and "BlackHole2ch" in outs)
    check("a device with neither a UID nor a name is dropped",
          not any("50" in r.id for r in (*listing.inputs, *listing.outputs))
          and len(listing.inputs) == 3 and len(listing.outputs) == 4)
    by_out = {r.id: r for r in listing.outputs}
    by_in = {r.id: r for r in listing.inputs}
    check("transport labels map from the four-char code",
          [by_out["BuiltInSpeakerDevice"].transport,
           by_out["AA-BB:output"].transport, by_out["HDMI-1"].transport,
           by_out["BlackHole2ch"].transport]
          == ["built-in", "bluetooth", "hdmi", "virtual"],
          str([r.transport for r in listing.outputs]))
    check("loudspeaker is tri-state on outputs: speakers True, "
          "Bluetooth None, HDMI True, virtual None",
          [by_out["BuiltInSpeakerDevice"].loudspeaker,
           by_out["AA-BB:output"].loudspeaker, by_out["HDMI-1"].loudspeaker,
           by_out["BlackHole2ch"].loudspeaker] == [True, None, True, None])
    check("inputs never carry a loudspeaker verdict",
          all(r.loudspeaker is None for r in listing.inputs))
    check("AirPods appear once per direction, with their own UIDs",
          by_in["AA-BB:input"].name == by_out["AA-BB:output"].name
          and by_in["AA-BB:input"].id != by_out["AA-BB:output"].id)

    check("id_for_uid finds the live device", d.id_for_uid("HDMI-1") == 30)
    check("id_for_uid refuses an unknown UID (no fuzzy match)",
          d.id_for_uid("HDMI") is None and d.id_for_uid("") is None)

    # -- failure: never a raise, always an empty listing with a reason --
    install(fail=True)
    bad = d.CoreAudioDevices().available()
    check("a failing CoreAudio read is an empty listing with a reason",
          bad.inputs == () and bad.outputs == () and bad.why != "", repr(bad))

    ca = install()

    def boom(*a, **k):
        raise OSError("hal gone")
    ca.AudioObjectGetPropertyDataSize = boom
    bad = d.CoreAudioDevices().available()
    check("an exception inside CoreAudio is caught too",
          bad.outputs == () and "hal gone" in bad.why, repr(bad))

    d._CA = None
    none = d.CoreAudioDevices().available()
    check("no CoreAudio handle at all is an empty listing",
          none.inputs == () and none.why != "", repr(none))
finally:
    d._CA, d._CF = real

failed = _results.count(False)
print(f"\n{len(_results) - failed}/{len(_results)} checks passed")
sys.exit(1 if failed else 0)
