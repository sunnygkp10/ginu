#!/usr/bin/env python3
"""Boot posture when the transport is unknown — Surface.

The Surface's built-in speakers were filed as earphones from a probe whose
"quiet room" baseline was 0.058 RMS (a driver transient), under the key
`default → default` because Windows had no device-change service. Every boot
after answered from that entry and never started echo protection. Hermetic:
no audio, no devices; `devices.current` and the loudspeaker read are faked.

  §1  a baseline louder than speech is not a measurement (read and write)
  §2  an 'earphones' verdict under an unidentified pair is not trusted:
      boot is protected, and a probe saying earphones is not stored
  §3  a resolved pair with a good earphones verdict still answers earphones
  §4  `invalidate_pair` drops only an uncoupled entry, and never raises

Red-proof: revert `entry_is_measurement`'s `room_too_loud` clause and §1's
cache check goes red; remove the `pair_is_resolved` guard in
`answer_without_measuring` and §2 goes red.

Run:  uv run scripts/test_coupling_boot_default.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["VORI_HOME"] = os.path.join(tempfile.mkdtemp(prefix="vori-cbd-"), "home")

from vori import coupling as C                      # noqa: E402
from vori.config import CFG                         # noqa: E402
from vori.platform import services                  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name, got, want=True):
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def pair(out, inp):
    return services.DevicePair(
        input=None if inp is None else services.DeviceRef(id=inp, name=inp),
        output=None if out is None else services.DeviceRef(id=out, name=out))


_state = {"pair": pair(None, None), "loud": None}
C.devices.current = lambda: _state["pair"]
C.output_is_loudspeaker = lambda: _state["loud"]
CFG.COUPLING_PROBE = True

# The entry the Surface's coupling.json actually held.
SURFACE = {"coupled": False, "ratio": 2.1, "room": 0.058439,
           "detail": "room 0.0584 → probe 0.1225 (2.1×), quiet 4000 samples "
                     "[wasapi_comms]"}


def store(entry):
    C._save_cache({C.device_key(): dict(entry)} if entry else {})


print("\n  §1  a baseline louder than speech is not a baseline\n")
check("0.058 is above BARGE_IN_MIN_RMS", C.room_too_loud(0.058439))
check("a quiet room is not too loud", C.room_too_loud(0.004), False)
check("the Surface entry is not a measurement",
      C.entry_is_measurement(SURFACE), False)
_state["pair"] = pair("spk-endpoint", "mic-endpoint")
store(SURFACE)
check("...so even a resolved pair ignores it on read", C.cached(), None)
check("...and the file is left alone (read does not edit)",
      C._load_cache()[C.device_key()]["coupled"], False)

print("\n  §2  unknown transport + unidentified pair boots protected\n")
_state["pair"] = pair(None, None)
check("key is the shared 'default → default'",
      C.device_key(), "default → default")
check("pair_is_resolved is False for it", C.pair_is_resolved(), False)
store({**SURFACE, "room": 0.004})       # even a plausible-looking earphones entry
check("cached 'earphones' under it answers coupled, not from cache",
      C.answer_without_measuring(), (True, False))
store(None)
C.measure = lambda: (False, 3.0, "room 0.004 → probe 0.012 (3.0×)", 0.004)
check("a probe saying earphones is refused (None → caller assumes speakers)",
      C.detect(), None)
check("...and is not written to the cache", C._load_cache(), {})
C.measure = lambda: (True, 9.0, "room 0.004 → probe 0.036 (9.0×)", 0.004)
check("a probe saying speakers is still taken", C.detect(), True)
_state["pair"] = pair("spk", None)
check("a half-named pair counts as unresolved", C.pair_is_resolved(), False)

print("\n  §3  an identified pair keeps its earphones verdict\n")
_state["pair"] = pair("jack-out", "jack-in")
store({"coupled": False, "ratio": 1.0, "room": 0.004, "detail": "room 0.0040"})
check("resolved pair, good floor: remembered earphones",
      C.answer_without_measuring(), (False, True))
_state["loud"] = True
check("the OS saying loudspeaker still wins over the cache",
      C.answer_without_measuring(), (True, False))
_state["loud"] = None

print("\n  §4  a wrong verdict self-corrects\n")
_state["pair"] = pair("jack-out", "jack-in")
store({"coupled": False, "ratio": 1.0, "room": 0.004, "detail": "x"})
check("invalidate_pair drops an uncoupled entry", C.invalidate_pair(), True)
check("...and the next boot has no stored answer", C.cached(), None)
store({"coupled": True, "ratio": 9.0, "room": 0.004, "detail": "x"})
check("a coupled entry is left alone", C.invalidate_pair(), False)
check("...still there", C.cached() is not None)
C._load_cache = lambda: (_ for _ in ()).throw(RuntimeError("disk"))
check("a failing cache never raises", C.invalidate_pair(), False)

print()
if all(_results):
    print(f"  {PASS} — {len(_results)} checks\n")
    sys.exit(0)
print(f"  {FAIL} — {_results.count(False)}/{len(_results)} failed\n")
sys.exit(1)
