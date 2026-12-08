#!/usr/bin/env python3
"""C6 — startup with a stored audio choice, hermetically (fake device
service, temp choice file, `ui.event` recorded).

  - a choice naming an absent device: start goes on, the system default is
    in use, one notice, the file is byte-for-byte unchanged, no SystemExit
  - no choice file: no notice, the device list is never read, the pair is the
    system default's
  - the load runs before `_pick_microphone` in the start sequence

Run:  python scripts/test_audio_choice_startup.py
"""
from __future__ import annotations

import inspect
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import devices, ui  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.platform import select  # noqa: E402
from vori.platform import services as S  # noqa: E402
from vori.platform.services import DeviceListing, DevicePair, DeviceRef  # noqa: E402
from vori.session import VoiceSession  # noqa: E402

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


SPK = DeviceRef("spk", "MacBook Pro Speakers", loudspeaker=True, transport="built-in")
MIC = DeviceRef("mic", "MacBook Pro Microphone", transport="built-in")
DEFAULT = DevicePair(input=MIC, output=SPK)


class FakeService:
    def __init__(self):
        self.listed = 0

    def current(self):
        return DEFAULT

    def available(self):
        self.listed += 1
        return DeviceListing(inputs=(MIC,), outputs=(SPK,))

    def start(self, cb): ...
    def stop(self): ...


def start_choice(path: str):
    """What the start sequence does with the choice, on a bare session."""
    CFG.AUDIO_CHOICE_PATH = path
    devices.set_choice_store(None)
    s = VoiceSession.__new__(VoiceSession)
    s._load_audio_choice()
    return devices.in_use()


svc = FakeService()
orig_use, orig_event = select.use, ui.event
select.use = lambda service, **kw: svc if service == S.DEVICE_CHANGES \
    else orig_use(service, **kw)
events: list[tuple] = []
ui.event = lambda kind, text, level=1, **kw: events.append((kind, text))
try:
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "audio-choice.json")
        body = ('{"version": 1, "input": null, '
                '"output": {"id": "gone", "name": "Robin\'s AirPods Pro"}}')
        with open(path, "w") as fh:
            fh.write(body)

        try:
            use = start_choice(path)
            raised = None
        except SystemExit as e:     # the env-knob contract this must not reach
            use, raised = None, e
        check("absent chosen device: start continues, no SystemExit", raised is None)
        check("...and the system default is in use",
              use is not None and use.pair == DEFAULT
              and use.output_source == "fallback")
        notices = [t for k, t in events if k == ui.KIND_DEVICE]
        check("...with one notice naming the device and the default",
              len(notices) == 1 and "Robin's AirPods Pro" in notices[0]
              and "MacBook Pro Speakers" in notices[0], str(events))
        with open(path) as fh:
            check("...and the stored choice file is unchanged", fh.read() == body)

        events.clear()
        svc.listed = 0
        use = start_choice(os.path.join(tmp, "absent.json"))
        check("no choice file: no notice", events == [], str(events))
        check("...the device list is never read", svc.listed == 0)
        check("...the pair is the system default's, both legs system",
              use.pair == DEFAULT and use.input_source == use.output_source == "system")

        events.clear()
        with open(path, "w") as fh:
            fh.write('{"version": 1, "input": null, '
                     '"output": {"id": "spk", "name": "old name"}}')
        use = start_choice(path)
        check("present chosen device: used, no notice",
              use.output_source == "chosen" and events == [], str(events))
finally:
    select.use, ui.event = orig_use, orig_event
    devices.set_choice_store(None)

src = inspect.getsource(VoiceSession.start) if hasattr(VoiceSession, "start") else ""
m = re.search(r"self\._load_audio_choice\(\)\s+self\._pick_microphone\(\)", src)
check("start loads the choice immediately before _pick_microphone", bool(m))

print("FAILED" if FAILED else "all ok")
sys.exit(1 if FAILED else 0)
