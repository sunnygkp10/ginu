#!/usr/bin/env python3
"""`coupling.device_key()` keys by id, never by name — T2.8.

§2.11.7/§2.11.8, FR-28, FR-32, FR-35. Two things this pins down, offline and
without a real `AudioDevice` or real hardware — `platform_select.use` and
`devices.current` are swapped for fakes for the duration of this file:
  §1  The key is device identity
      only. Naming it must not ask `platform_select` for the audio unit —
      that call BUILDS the unit, spawning the VPIO helper and playing its
      self-check chime on the default output — and a failed build (`Absent`)
      must not change the key, or the boots where the device misbehaves are
      exactly the ones that miss. Entries stored under the old
      `"<audio id>|<pair>"` form are still read.
      Red-proof: restore `device_key()`'s `platform_select.use(AUDIO)` /
      `audio.id` prefix — every "never asks" and "same key" check goes red.
  §2  The regression (`coupling.py`'s `device_key()` docstring
      and `refresh_outcome`'s): a device change must never read back as a
      cache hit for the room that just left. `device_key()` reading
      `DeviceChanges.current()`'s ids rather than resolving names through
      PortAudio is the fix — reverting it to build the key from `.name`
      instead of `.id` on the fakes below reproduces the regression and
      turns §2's assertions red, which is this file's own red-proof.
  §3  A stored verdict reached from a room floor no microphone
      could have produced is not read back — the live cache held two
      verdicts for the same device pair and the empty one was winning.
      Red-proof: run with `VORI_COUPLING_MIN_ROOM_RMS=0`, which disarms the
      floor and turns every §3 check red while §1 and §2 stay green.

Run:  uv run scripts/test_coupling.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_tmp = tempfile.mkdtemp(prefix="vori-coupling-")
# Set before any `vori` import: `coupling._CACHE_PATH` is a module-level
# constant computed from `paths.home()` at import time
# (test_coupling_browser.py's pattern, for the same reason).
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")

from vori import coupling as coupling_mod          # noqa: E402
from vori.config import CFG                        # noqa: E402
from vori.platform import services                 # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


class FakeAudio:
    """Just enough of `AudioDevice` for `device_key()` to read: an id."""

    def __init__(self, id_: str) -> None:
        self.id = id_


def make_pair(output_id: str, input_id: str) -> services.DevicePair:
    return services.DevicePair(
        input=services.DeviceRef(id=input_id, name=input_id),
        output=services.DeviceRef(id=output_id, name=output_id))


# ---------------------------------------------------------------------------
# Fakes for `device_key()`'s two reads: `platform_select.use(AUDIO)` and
# `devices.current()`. `_state` drives both; nothing here touches real
# hardware or `platform_select`'s own memoisation.
# ---------------------------------------------------------------------------

_state = {"audio_id": "coreaudio_vpio",
          "pair": make_pair("builtin-out", "builtin-in")}


_audio_asks: list[str] = []


def _fake_use(service, **kw):
    assert service == services.AUDIO
    _audio_asks.append(service)
    if _state["audio_id"] is None:
        from vori.capability import Absent
        return Absent(service, "helper did not become ready")
    return FakeAudio(_state["audio_id"])


def _fake_current():
    return _state["pair"]


_real_use = coupling_mod.platform_select.use
_real_current = coupling_mod.devices.current
coupling_mod.platform_select.use = _fake_use
coupling_mod.devices.current = _fake_current


# ---------------------------------------------------------------------------
# §1 — the key is device identity; naming it never builds the audio unit.
# ---------------------------------------------------------------------------

print("\n  §1  the key names the devices, never the audio implementation\n")

_state["audio_id"] = "coreaudio_vpio"
_state["pair"] = make_pair("AA-BB-CC-DD-EE-01:output", "AA-BB-CC-DD-EE-01:input")
_audio_asks.clear()
key_live = coupling_mod.device_key()
check("naming the key never asks platform_select for the audio unit "
      "(that call builds it and plays its self-check chime)",
      _audio_asks, [])

_state["audio_id"] = None                 # the boot: build failed
key_failed = coupling_mod.device_key()
check("a failed audio build does not change the key — the boot where the "
      "device misbehaves still finds its stored verdict",
      key_failed, key_live)
_state["audio_id"] = "wasapi_apm"
check("...nor does a different implementation of the same pair",
      coupling_mod.device_key(), key_live)
_state["audio_id"] = "coreaudio_vpio"
check("the key is the two device ids",
      key_live, "AA-BB-CC-DD-EE-01:output → AA-BB-CC-DD-EE-01:input")

# The entry `~/.vori/coupling.json` actually held, under the
# old key form — the one the failed boot could not reach.
AIRPODS = {"coupled": False, "ratio": 1.2,
           "detail": "room 0.0096 → probe 0.0115 (1.2×) [coreaudio_vpio/plain]",
           "room": 0.0096}
cache = coupling_mod._load_cache()
cache[f"coreaudio_vpio|{key_live}"] = dict(AIRPODS)
cache[f"none|{key_live}"] = {"coupled": True, "ratio": 9.0, "detail": "junk"}
coupling_mod._save_cache(cache)
_audio_asks.clear()
check("an entry stored under the old '<audio id>|pair' form still answers",
      coupling_mod.cached(), AIRPODS)
check("...and reading it never asked for the audio unit either", _audio_asks, [])
check("...and a 'none|' entry (a failed build's key) is never read as one",
      coupling_mod._legacy_entry("x → y"), None)

cache = coupling_mod._load_cache()
cache.pop(f"coreaudio_vpio|{key_live}"); cache.pop(f"none|{key_live}")
coupling_mod._save_cache(cache)


# ---------------------------------------------------------------------------
# §2 — the regression: a device change is never a stale hit.
# ---------------------------------------------------------------------------

print("\n  §2  a device change is never a stale cache hit\n")

# The shape exactly: PortAudio's *name* resolution for the two
# pairs collided ("Built-in Speakers"/"Built-in Microphone" both times) even
# though the physical device — and therefore its id — genuinely changed.
# A name-keyed `device_key()` cannot tell these two pairs apart; an
# id-keyed one always can, which is the entire fix.
def named_pair(output_id: str, input_id: str) -> services.DevicePair:
    return services.DevicePair(
        input=services.DeviceRef(id=input_id, name="Built-in Microphone"),
        output=services.DeviceRef(id=output_id, name="Built-in Speakers"))


_state["pair"] = named_pair("uid-airpods-out", "uid-airpods-in")
key_before = coupling_mod.device_key()
cache = coupling_mod._load_cache()
cache[key_before] = {"coupled": False, "ratio": 1.0, "detail": "earphones, seeded"}
coupling_mod._save_cache(cache)

check("the seeded verdict answers for the pair it was measured on",
      coupling_mod.cached(),
      {"coupled": False, "ratio": 1.0, "detail": "earphones, seeded"})

# The AirPods leave; a speaker is now live where earphones were. Same
# reported names, different ids — PortAudio's own reconciliation failure,
# reproduced.
_state["pair"] = named_pair("uid-builtin-out", "uid-builtin-in")
key_after = coupling_mod.device_key()

check("the departed pair's key and the new pair's key differ",
      key_before != key_after, True)
check("...so the new pair reads as never-measured, not as the old "
      "'earphones' verdict — the regression, reversed",
      coupling_mod.cached(), None)

should_force, warning = coupling_mod.refresh_outcome(
    key_before, key_after, streams_closed=True)
check("refresh_outcome agrees: the key already moved, nothing extra to force",
      (should_force, warning), (False, None))

# The regression itself, for the record: if `key_before == key_after` despite
# a real device change (the exact signature, the source that was
# supposed to notice didn't), refresh_outcome's own net still catches it.
should_force, warning = coupling_mod.refresh_outcome(
    key_before, key_before, streams_closed=True)
check("...and if a key ever fails to move, refresh_outcome forces a re-measure "
      "rather than trusting the stale hit",
      should_force, True)
check("...with a warning that survives outside DEBUG",
      warning is not None, True)


# ---------------------------------------------------------------------------
# §3 — a verdict reached from an impossible room floor answers for nobody.
# ---------------------------------------------------------------------------

print("\n  §3  a stored verdict that measured nothing is not read back\n")

# The two entries `~/.vori/coupling.json` actually held,
# verbatim, for the same physical MacBook: the `sounddevice`-era one that
# heard the room, and the one written through the `AudioDevice` seam whose
# capture was dead for the whole probe. They disagree, and the second one
# was the one answering.
HEARD = {"coupled": True, "ratio": 14.28,
         "detail": "room 0.0065 → probe 0.0934 (14.3×), quiet 4000 samples"}
DEAF = {"coupled": False, "ratio": 0.0,
        "detail": "room 0.0000 → probe 0.0000 (0.0×), quiet 4000 samples "
                  "[coreaudio_vpio]"}

check("a real room's floor is a measurement",
      coupling_mod.room_was_measurable(0.0065), True)
check("...an in-ear mic in a quiet room still is (the AirPods entries)",
      coupling_mod.room_was_measurable(1e-4), True)
check("...digital silence is not", coupling_mod.room_was_measurable(0.0), False)
check("...and neither is the near-silence a trickling stream leaves "
      "(the SoundCore entry: a speaker and a mic in one box, filed uncoupled)",
      coupling_mod.room_was_measurable(7.8e-6), False)

check("the 14.3× verdict is evidence and is kept",
      coupling_mod.entry_is_measurement(HEARD), True)
check("...the 0.0× verdict written through a dead capture is not",
      coupling_mod.entry_is_measurement(DEAF), False)
check("...a new-format entry is judged on the floor it recorded, exactly",
      coupling_mod.entry_is_measurement(
          {"coupled": False, "ratio": 0.0, "room": 0.0}), False)
check("...and one with no floor to read is kept, not guessed at",
      coupling_mod.entry_is_measurement(
          {"coupled": False, "ratio": 1.0, "detail": "earphones, seeded"}), True)

_state["audio_id"] = "coreaudio_vpio"
_state["pair"] = make_pair("BuiltInSpeakerDevice", "BuiltInMicrophoneDevice")
key_live = coupling_mod.device_key()

cache = coupling_mod._load_cache()
cache[key_live] = dict(DEAF)
coupling_mod._save_cache(cache)
check("the cached 'uncoupled' reached from room 0.0000 does not answer — "
      "so startup re-probes instead of skipping the canceller for good",
      coupling_mod.cached(), None)
check("...and it is ignored on read, not deleted: reading is not a licence "
      "to edit a file two sessions share, and this is the only record of "
      "what the room ever measured as",
      coupling_mod._load_cache().get(key_live), DEAF)

cache = coupling_mod._load_cache()
cache[key_live] = dict(HEARD)
coupling_mod._save_cache(cache)
check("...while the verdict that did hear the room answers as it always did",
      coupling_mod.cached(), HEARD)

check("and the floor it is judged against is a stated constant, not a "
      "number buried in a comparison",
      CFG.COUPLING_MIN_ROOM_RMS > 0.0, True)


# ---------------------------------------------------------------------------

coupling_mod.platform_select.use = _real_use
coupling_mod.devices.current = _real_current

print()
if all(_results):
    print(f"  {PASS} — {len(_results)} checks\n")
    sys.exit(0)
print(f"  {FAIL} — {_results.count(False)}/{len(_results)} failed\n")
sys.exit(1)
