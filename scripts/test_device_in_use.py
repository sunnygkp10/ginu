#!/usr/bin/env python3
"""B4 — resolving the pair in use from the stored choice, the listing and the
system default. Pure data throughout; the live service is faked.

Run:  python scripts/test_device_in_use.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import devices  # noqa: E402
from vori.audio_choice import AudioChoice  # noqa: E402
from vori.platform import select  # noqa: E402
from vori.platform import services as S  # noqa: E402
from vori.platform.services import DeviceListing, DevicePair, DeviceRef  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


SPK = DeviceRef("spk", "MacBook Pro Speakers", loudspeaker=True,
                transport="built-in")
MIC = DeviceRef("mic", "MacBook Pro Microphone", transport="built-in")
BT_OUT = DeviceRef("bt:out", "AirPods", loudspeaker=None, transport="bluetooth")
BT_IN = DeviceRef("bt:in", "AirPods", transport="bluetooth")
USB_IN = DeviceRef("usb:in", "USB Mic", transport="usb")
DEFAULT = DevicePair(input=MIC, output=SPK)
LISTING = DeviceListing(inputs=(MIC, BT_IN, USB_IN), outputs=(SPK, BT_OUT))

R = devices.resolve_choice

# -- the no-choice guarantee ------------------------------------------------
r = R((None, None), LISTING, DEFAULT)
check("nothing chosen: the pair is the default pair itself, both legs system",
      r.pair is DEFAULT and r.input_source == r.output_source == "system")
check("...even when the listing is unsupported",
      R((None, None), DeviceListing(supported=False), DEFAULT).pair is DEFAULT)

# -- chosen and present -----------------------------------------------------
r = R((None, DeviceRef("bt:out", "stale stored name")), LISTING, DEFAULT)
check("chosen output present: that ref (the listing's, not the stored one)",
      r.pair.output is BT_OUT and r.output_source == "chosen"
      and r.output_why == "")
check("...the other leg stays on the system default",
      r.pair.input is MIC and r.input_source == "system")
r = R((USB_IN, BT_OUT), LISTING, DEFAULT)
check("both legs chosen", (r.pair.input, r.pair.output) == (USB_IN, BT_OUT)
      and r.input_source == r.output_source == "chosen")

# -- chosen but unusable ----------------------------------------------------
r = R((None, DeviceRef("gone", "Robin's AirPods Pro")), LISTING, DEFAULT)
check("chosen id absent: fall back to the default, saying why and naming it",
      r.pair.output is SPK and r.output_source == "fallback"
      and "Robin's AirPods Pro was disconnected" in r.output_why
      and "MacBook Pro Speakers" in r.output_why, r.output_why)
check("a fallback on one leg leaves the other untouched",
      r.input_source == "system" and r.input_why == "")

r = R((None, BT_OUT), LISTING, DEFAULT, unavailable={"bt:out"})
check("present but listed unavailable (failed to open): fallback, says so",
      r.pair.output is SPK and r.output_source == "fallback"
      and "would not open" in r.output_why, r.output_why)

r = R((BT_IN, BT_OUT), DeviceListing(supported=False, why="not here"),
      DEFAULT)
check("unsupported listing: both chosen legs fall back with the reason",
      r.pair is not DEFAULT and r.pair.input is MIC and r.pair.output is SPK
      and r.input_source == r.output_source == "fallback"
      and "not here" in r.output_why, r.output_why)

# direction: an id that only exists in the other direction is no match
only_out = DeviceListing(inputs=(MIC,), outputs=(SPK, BT_OUT))
r = R((DeviceRef("bt:out", "AirPods"), None), only_out, DEFAULT)
check("an input choice whose id is only in the OUTPUT list is not a match",
      r.input_source == "fallback" and r.pair.input is MIC, r.input_why)

# no name matching, ever
r = R((None, DeviceRef("different-uid", "AirPods")), LISTING, DEFAULT)
check("same name, different id: never matched by name",
      r.output_source == "fallback" and r.pair.output is SPK)

# default leg missing too
r = R((None, DeviceRef("gone", "X")), LISTING, DevicePair(input=MIC, why="why"))
check("fallback with no system default either: leg is None, reason given",
      r.pair.output is None and r.output_source == "fallback"
      and "no system default" in r.output_why and r.pair.why == "why")

# -- in_use() wired to a fake service and a real AudioChoice ------------------
class FakeService:
    id = "fake"

    def __init__(self):
        self.listed = 0
        self.default = DEFAULT
        self.listing = LISTING

    def current(self):
        return self.default

    def available(self):
        self.listed += 1
        return self.listing

    def start(self, cb): ...
    def stop(self): ...


svc = FakeService()
orig_use = select.use
select.use = lambda service, **kw: svc if service == S.DEVICE_CHANGES \
    else orig_use(service, **kw)
try:
    with tempfile.TemporaryDirectory() as tmp:
        store = AudioChoice(os.path.join(tmp, "c.json"))
        devices.set_choice_store(store)

        check("in_use() with no choice equals current() exactly, and never "
              "reads the device list",
              devices.in_use().pair == devices.current() and svc.listed == 0)

        store.set("output", BT_OUT)
        r = devices.in_use()
        check("in_use() with a stored, present choice returns it",
              r.pair.output == BT_OUT and r.output_source == "chosen")
        r = devices.in_use(unavailable={"bt:out"})
        check("in_use(unavailable=...) is passed through",
              r.output_source == "fallback")

        svc.listing = DeviceListing(inputs=(MIC,), outputs=(SPK,))
        check("device unplugged: in_use() falls back, choice still stored",
              devices.in_use().output_source == "fallback"
              and store.get()[1].id == "bt:out")

        def boom():
            raise OSError("hal")
        svc.available = boom
        r = devices.in_use()
        check("a raising service never propagates: default pair returned",
              r.pair == DEFAULT and r.output_source == "system")
finally:
    select.use = orig_use
    devices.set_choice_store(None)

# -- B5: coupling asks about the pair in use ------------------------------------
from vori import coupling  # noqa: E402
from vori.config import CFG  # noqa: E402

with tempfile.TemporaryDirectory() as tmp:
    svc2 = FakeService()
    orig_use = select.use
    select.use = lambda service, **kw: svc2 if service == S.DEVICE_CHANGES \
        else orig_use(service, **kw)
    store = AudioChoice(os.path.join(tmp, "c.json"))
    devices.set_choice_store(store)
    orig_cache, orig_probe = coupling._load_cache, CFG.COUPLING_PROBE
    try:
        CFG.COUPLING_PROBE = True
        check("no choice: key and loudspeaker answer for the system default "
              "(built-in speakers)",
              coupling.device_key().startswith("spk")
              and coupling.output_is_loudspeaker() is True,
              coupling.device_key())

        store.set("output", BT_OUT)
        key = coupling.device_key()
        check("chosen Bluetooth output: the key names the chosen pair",
              key.startswith("bt:out") and "spk" not in key, key)
        check("...and output_is_loudspeaker() is None, not the built-in verdict",
              coupling.output_is_loudspeaker() is None)

        coupling._load_cache = lambda: {key: {
            "coupled": False, "ratio": 0.1, "detail": "measured",
            "room": 0.01}}
        known = coupling.answer_without_measuring(False)
        check("detect's pre-measurement answer comes from the cache entry for "
              "the chosen pair, not the built-in speakers' verdict",
              known is not None and known[0] is False, str(known))
        coupling._load_cache = lambda: {}
        check("...and with no entry for the chosen pair nothing is assumed",
              coupling.answer_without_measuring(False) is None)

        from vori import audio_devices
        cur = [r for r in audio_devices.rows()["rows"] if r["current"]]
        check("the Settings rows' current row describes the chosen pair",
              len(cur) == 1 and cur[0]["output"]["id"] == "bt:out"
              and cur[0]["output"]["name"] == "AirPods", str(cur))
    finally:
        select.use = orig_use
        coupling._load_cache = orig_cache
        CFG.COUPLING_PROBE = orig_probe
        devices.set_choice_store(None)

failed = _results.count(False)
print(f"\n{len(_results) - failed}/{len(_results)} checks passed")
sys.exit(1 if failed else 0)
