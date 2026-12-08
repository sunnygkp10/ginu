#!/usr/bin/env python3
"""L24 — per-microphone voiceprints keyed on Linux node names.

`owner.mic_key` keys a print on `DeviceRef.id`, which on Linux is the sound
server's source name. The Mac suites prove the rule with CoreAudio uids; this
proves it with the names PipeWire gives, and the two Linux-shaped risks:

  §1  `mic_key`: a real source's name is the key; a `.monitor` source and the
      canceller's virtual source are not microphones and get no key.
  §2  A print stored under `...analog-stereo` still accepts its owner when the
      same card comes back as `...mono-fallback` (a profile change): judged on
      the fallback line, `mode=fallback`, and Settings offers to record for
      this mic. Nobody is locked out by a profile change.
  §3  A second microphone is listed as connected; an unplugged one is not.
  §4  With the device service dead, owner detection still works on the
      `unknown` key.

Not claimed: real scores on a real mic, or whether a Bluetooth headset's
narrowband profile needs its own print (L37).

Run:  python3 scripts/test_owner_linux_mics.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _owner_fakes as F  # noqa: E402

import numpy as np  # noqa: E402

from vori import owner  # noqa: E402
from vori.config import CFG  # noqa: E402

check = F.check
tmp = F.scratch_dir()
CFG.DROP_LOG = True
CFG.DROP_LOG_PATH = os.path.join(tmp, "drop-log.jsonl")
os.environ["VORI_DROP_LOG_PATH"] = CFG.DROP_LOG_PATH
CFG.OWNER_PRINT_PATH = os.path.join(tmp, "owner.json")
CFG.OWNER_PREF_PATH = os.path.join(tmp, "owner-detection.json")
CFG.OWNER_VERIFY = None
CFG.OWNER_SHADOW = False

STEREO = "alsa_input.usb-Jabra_Evolve_65-00.analog-stereo"
MONO = "alsa_input.usb-Jabra_Evolve_65-00.mono-fallback"
PCI = "alsa_input.pci-0000_00_1f.3.analog-stereo"
BT = "bluez_input.AA_BB_CC_DD_EE_FF.0"

print("\n\033[1m1. mic_key on Linux names\033[0m")
for name in (STEREO, MONO, PCI, BT):
    check(f"{name}: the node name is the key", owner.mic_key(F.ref(name)), name)
for name in (PCI.replace("input", "output") + ".monitor", "alsa_output.pci.analog-stereo.monitor",
             "bluez_output.AA_BB.1.monitor", "echo-cancel-source", "ginu_mic_feed.MONITOR"):
    check(f"{name}: no key (not a microphone)", owner.mic_key(F.ref(name)), None)
check("a source merely containing 'monitor' in its description is still a key",
      owner.mic_key(F.ref("alsa_input.usb-Baby_Monitor_Cam.mono-fallback")),
      "alsa_input.usb-Baby_Monitor_Cam.mono-fallback")
check("key_id never exposes the node name",
      "Jabra" in (owner.key_id(STEREO) or ""), False)

from vori.session import VoiceSession  # noqa: E402

built = F.ref(PCI, "Built-in Audio Analog Stereo")
usb_stereo = F.ref(STEREO, "Jabra Evolve 65")
usb_mono = F.ref(MONO, "Jabra Evolve 65")
A = F.unit(1)
fake = F.FakeDevices(usb_stereo)
fake.listed = [usb_stereo, built]
saved_embed = owner.embed
heard = {"vec": A}
owner.embed = lambda audio, sr: heard["vec"]
voice = np.zeros(3 * CFG.SAMPLE_RATE, dtype=np.float32)


def last(kind: str) -> dict:
    import json
    try:
        with open(os.path.join(tmp, "drop-log.trace.jsonl")) as fh:
            rows = [r for r in (json.loads(x) for x in fh if x.strip()) if r.get("kind") == kind]
    except FileNotFoundError:
        rows = []
    return rows[-1] if rows else {}


try:
    sess = VoiceSession(no_ears=True)
    sess._owner.install(A, n=5, loo_median=0.95, key=STEREO, label="Jabra Evolve 65")
    owner.set_preference(owner.PREF_ON)

    print("\n\033[1m2. the profile changes under the same card\033[0m")
    heard["vec"] = F.vec_at(A, 0.94, 1)
    check("owner on the stereo profile: accepted, own print", sess._check_owner(voice)[0])
    check("...mode=own", last("owner_accept").get("mode"), "own")
    fake.switch_to(usb_mono)
    fake.listed = [usb_mono, built]
    heard["vec"] = F.vec_at(A, 0.62, 2)
    check("the card comes back as mono-fallback: the owner at 0.62 is still accepted",
          sess._check_owner(voice)[0])
    row = last("owner_accept")
    check("...judged on the fallback line, not locked out",
          (row.get("mode"), row.get("threshold")), ("fallback", 0.55))
    heard["vec"] = F.vec_at(A, 0.40, 3)
    check("...and a stranger on it is still refused", sess._check_owner(voice)[0], False)
    mic, prints = sess._owner_mic_view()
    check("Settings: this mic has no print yet, so it can offer 'record for this mic'",
          (mic["key_id"], mic["has_print"]), (owner.key_id(MONO), False))
    old = next(p for p in prints if p["key_id"] == owner.key_id(STEREO))
    check("...and the old profile's print is kept, listed as not connected",
          (old["connected"], old["in_use"]), (False, False))

    print("\n\033[1m3. a second microphone\033[0m")
    sess._owner.install(F.unit(2), n=5, loo_median=0.95, key=PCI, label="Built-in")
    fake.listed = [usb_mono, built]
    fake.switch_to(built)
    mic, prints = sess._owner_mic_view()
    by_key = {p["key_id"]: p for p in prints}
    check("the built-in mic's print is connected and in use",
          (by_key[owner.key_id(PCI)]["connected"], by_key[owner.key_id(PCI)]["in_use"]),
          (True, True))
    check("the USB headset's old print is not connected",
          by_key[owner.key_id(STEREO)]["connected"], False)
    fake.listed = [built]
    _, prints = sess._owner_mic_view()
    check("unplug the headset entirely: still listed, not connected",
          next(p for p in prints if p["key_id"] == owner.key_id(STEREO))["connected"], False)

    print("\n\033[1m4. the device service is dead\033[0m")
    from vori.devices import DevicePair, InUse
    fake.current = None
    fake.listed = []
    check("no input reported: no key", owner.mic_key(None), None)
    sess2 = VoiceSession(no_ears=True)
    sess2._owner.install(A, n=5, loo_median=0.95, key=owner.UNKNOWN_KEY, label="")
    heard["vec"] = F.vec_at(A, 0.94, 4)
    check("owner detection still works on the unknown key", sess2._check_owner(voice)[0])
    heard["vec"] = F.vec_at(A, 0.30, 5)
    check("...and still refuses a stranger", sess2._check_owner(voice)[0], False)
finally:
    owner.embed = saved_embed
    fake.restore()

sys.exit(F.finish("owner on Linux mic names"))
