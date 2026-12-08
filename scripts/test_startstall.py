#!/usr/bin/env python3
"""The 124-second boot on AirPods.

Offline: no hardware, no Swift helper, no PortAudio. Each section is one fix
and names the edit that turns it red.

  §1  Looking up the coupling cache for a Bluetooth output (the device table
      says `None`, so the answer has to come from the cache) never builds
      the audio unit. Building it spawned the VPIO helper on the AirPods
      and played the canceller self-check chime there before any cached
      "earphones" verdict could be read.
      RED-PROOF: put `platform_select.use(AUDIO)` back into
      `coupling.device_key()`. §1 goes red.

  §2  A dead graph on a non-built-in output means that output is
      unavailable: the next launch binds the built-in output, the AirPods
      UID is not retried, and the next unit this boot builds skips it. The
      built-in pair keeps its retry loop; an explicitly named output is
      never swapped.
      RED-PROOF: make `coreaudio_vpio._output_unavailable()` return False.
      §2's fallback checks go red.

  §3  A helper that exits ends the wait at once.
      RED-PROOF: in `_wait_ready`, drop the `exited.is_set()` early return.
      §3 goes red (each dead launch waits its full timeout).

  §4  One deadline over the stage: every wait is cut to what is left, and
      a spent deadline refuses the next launch.
      RED-PROOF: make `_budget()` return `timeout` unconditionally. §4 goes
      red.

  §5  A boot builds the audio unit once: the key lookup builds nothing (§1),
      and the startup `_start_aec` adopts a unit the probe already built and
      left running instead of reselecting over it.
      RED-PROOF: pass `reuse_live=False` in `boot_stage` (or drop the reuse
      block from `_start_aec`). The adoption check goes red; the
      exactly-once check needs both this and §1's revert to go red, since
      either fix alone gets the built-in boot to one build.

Run:  python scripts/test_startstall.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_tmp = tempfile.mkdtemp(prefix="vori-startstall-")
# Before any `vori` import: the cache paths are computed at import time.
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")

from vori import coupling as coupling_mod                  # noqa: E402
from vori.capability import Absent                         # noqa: E402
from vori.platform import services                         # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


AIRPODS_OUT = services.DeviceRef(id="AA-BB-CC-DD-EE-01:output",
                                 name="Robin's AirPods Pro", loudspeaker=None)
AIRPODS_IN = services.DeviceRef(id="AA-BB-CC-DD-EE-01:input",
                                name="Robin's AirPods Pro")
AIRPODS = services.DevicePair(input=AIRPODS_IN, output=AIRPODS_OUT)


class FakeChanges:
    def __init__(self, pair: services.DevicePair) -> None:
        self.pair = pair

    def current(self) -> services.DevicePair:
        return self.pair


# ---------------------------------------------------------------------------
# §1 — a cache lookup on Bluetooth never builds the audio unit
# ---------------------------------------------------------------------------
print("\n  §1  the AirPods' stored verdict is read without building audio\n")

_builds: list[str] = []
_changes = FakeChanges(AIRPODS)


def _fake_use(service, **kw):
    if service == services.DEVICE_CHANGES:
        return _changes
    assert service == services.AUDIO
    # What the real call did: build, fail, memoise Absent.
    _builds.append("coreaudio_vpio")
    return Absent(service, "helper did not become ready: capture is silent")


_real_use = coupling_mod.platform_select.use
_real_current = coupling_mod.devices.current
coupling_mod.platform_select.use = _fake_use
coupling_mod.devices.current = _changes.current
try:
    cache = coupling_mod._load_cache()
    # The real entry, in the key form it was written under.
    cache["coreaudio_vpio|AA-BB-CC-DD-EE-01:output → AA-BB-CC-DD-EE-01:input"] = {
        "coupled": False, "ratio": 1.2, "room": 0.0096,
        "detail": "room 0.0096 → probe 0.0115 (1.2×) [coreaudio_vpio/plain]"}
    coupling_mod._save_cache(cache)

    check("the device table leaves Bluetooth undecided (premise)",
          coupling_mod.output_is_loudspeaker(), None)
    answer = coupling_mod.answer_without_measuring()
    check("the stored verdict answers: earphones, remembered",
          answer, (False, True))
    check("...and no audio unit was built to find it — no helper on the "
          "AirPods, no self-check chime", _builds, [])
finally:
    coupling_mod.platform_select.use = _real_use
    coupling_mod.devices.current = _real_current


# ---------------------------------------------------------------------------
# Fixtures for §2–§4: `coreaudio_vpio.start()` against a fake helper.
# ---------------------------------------------------------------------------

import threading                                            # noqa: E402
import time                                                 # noqa: E402
import types                                                # noqa: E402

from vori.platform import audio as platform_audio           # noqa: E402
from vori.platform.darwin import audio as darwin_audio      # noqa: E402

BUILTIN_UID = "BuiltInSpeakerDevice"
SILENT = b"[aec_io] FATAL: capture is silent (all zeros)\n"


class FakeHelper:
    """One `aec_io` launch. `script(output_uid)` decides its fate: "ready",
    "dead" (prints FATAL and exits, as the real helper does after its 5 s
    liveness check) or "hang" (says nothing until stopped)."""

    launched: list[str] = []
    script = staticmethod(lambda uid: "ready")

    def __init__(self, argv, **kw) -> None:
        self.output = argv[2]
        FakeHelper.launched.append(self.output)
        self.fate = FakeHelper.script(self.output)
        self._gone = threading.Event()
        self.stdin = types.SimpleNamespace(closed=False, close=self._gone.set,
                                           write=lambda b: None,
                                           flush=lambda: None)
        self.stdout = types.SimpleNamespace(read=self._read)
        self.stderr = self._lines()

    def _read(self, n):
        self._gone.wait()
        return b""

    def _lines(self):
        if self.fate == "ready":
            yield b"[aec_io] ready\n"
            self._gone.wait()
        elif self.fate == "dead":
            yield SILENT
            self._gone.set()
        else:
            self._gone.wait()

    def wait(self, timeout=None):
        self._gone.set()
        return 0

    def kill(self):
        self._gone.set()

    def poll(self):
        return 0 if self._gone.is_set() else None


class Unit(darwin_audio.coreaudio_vpio):
    """The real unit, with the default output pinned for the test."""

    default_out: services.DeviceRef | None = None

    def _default_ref(self, output: bool):
        return Unit.default_out if output else None


_real_subprocess = darwin_audio.subprocess
_real_ensure = darwin_audio.ensure_helper
_real_built_in = darwin_audio._is_built_in_output
_real_sleep = darwin_audio.time.sleep
darwin_audio.subprocess = types.SimpleNamespace(Popen=FakeHelper, PIPE=-1)
darwin_audio.ensure_helper = lambda: "/fake/aec_io"
darwin_audio._is_built_in_output = lambda uid: uid == BUILTIN_UID


def run_start(default_out, script, *, output=None, timeout=3.0,
              stage_seconds=None):
    """Start a unit; returns (error or None, launched outputs, seconds)."""
    FakeHelper.launched = []
    FakeHelper.script = staticmethod(script)
    Unit.default_out = default_out
    unit = Unit()
    began = time.monotonic()
    err = None
    try:
        if stage_seconds is None:
            unit.start(output=output, timeout=timeout)
        else:
            with platform_audio.deadline(stage_seconds):
                unit.start(output=output, timeout=timeout)
    except darwin_audio.AECUnavailable as e:
        err = e
    finally:
        unit.stop()
    return err, list(FakeHelper.launched), time.monotonic() - began


# Pauses between launches are real `time.sleep`s of 2 s and 4 s; shrink
# them so the timing checks below measure the waits, not the pauses.
darwin_audio.time.sleep = lambda s: _real_sleep(min(s, 0.01))

try:
    # -----------------------------------------------------------------------
    # §2 — a dead graph on Bluetooth falls back to built-in, once
    # -----------------------------------------------------------------------
    print("\n  §2  a dead AirPods graph means the AirPods are unavailable\n")

    err, launched, took = run_start(
        AIRPODS_OUT, lambda uid: "dead" if uid == AIRPODS_OUT.id else "ready")
    check("the unit comes up", err, None)
    check("the AirPods UID is tried once, then the built-in output "
          "(empty UID: the helper's prefer-built-in)",
          launched, [AIRPODS_OUT.id, ""])

    err, launched, _ = run_start(
        AIRPODS_OUT, lambda uid: "dead" if uid == AIRPODS_OUT.id else "ready")
    check("the next unit this boot builds (select's second attempt, "
          "_start_aec's reselect) goes straight to the built-in output",
          launched, [""])
    darwin_audio._unavailable_until.clear()

    err, launched, _ = run_start(AIRPODS_OUT, lambda uid: "dead")
    darwin_audio._unavailable_until.clear()
    check("if the built-in output is dead too, the built-in retry is what "
          "repeats — never the AirPods UID", launched, [AIRPODS_OUT.id, "", ""])
    check("...and it ends in AECUnavailable, which the session turns into "
          "its declared fallback", isinstance(err, darwin_audio.AECUnavailable),
          True)

    BUILTIN = services.DeviceRef(id=BUILTIN_UID, name="MacBook Speakers",
                                 loudspeaker=True)
    flaky = iter(["dead", "dead", "ready"])
    err, launched, _ = run_start(BUILTIN, lambda uid: next(flaky))
    check("the built-in pair keeps its retry loop (flaky coreaudiod)",
          (err, launched), (None, [BUILTIN_UID] * 3))

    err, launched, _ = run_start(
        AIRPODS_OUT, lambda uid: "dead" if uid == AIRPODS_OUT.id else "ready",
        output=AIRPODS_OUT.id)
    check("an output the caller named explicitly is never swapped for "
          "another (ADR 0035)", launched, [AIRPODS_OUT.id] * 3)
    darwin_audio._unavailable_until.clear()

    # -----------------------------------------------------------------------
    # §3 — a helper that exited ends the wait at once
    # -----------------------------------------------------------------------
    print("\n  §3  a dead helper costs its own exit, not the full timeout\n")

    err, launched, took = run_start(BUILTIN, lambda uid: "dead", timeout=3.0)
    check("three dead built-in launches with a 3 s timeout each finish in "
          "well under one timeout", took < 1.5, True)
    if took >= 1.5:
        print(f"        took {took:.2f}s")

    # -----------------------------------------------------------------------
    # §4 — one deadline over the stage
    # -----------------------------------------------------------------------
    print("\n  §4  the stage deadline bounds everything inside it\n")

    err, launched, took = run_start(BUILTIN, lambda uid: "hang", timeout=15.0,
                                    stage_seconds=0.5)
    check("a helper that never answers is given up on at the stage "
          "deadline, not after its 15 s timeout", took < 1.5, True)
    check("...as AECUnavailable, the declared fallback's trigger",
          isinstance(err, darwin_audio.AECUnavailable), True)
    with platform_audio.deadline(0.0):
        try:
            Unit().start(timeout=15.0)
            spent = None
        except darwin_audio.AECUnavailable as e:
            spent = str(e)
    check("a spent deadline refuses the next launch outright — a second "
          "select attempt cannot add another wait",
          spent is not None and "ran out of time" in spent, True)
    check("outside a stage there is no deadline",
          platform_audio.time_left(), None)

    # The wiring, read from source: driving `VoiceSession.start()` needs
    # the whole boot. The deadline must open in the same `with` as the
    # stage, so `_detect_coupling` and `_start_aec` both run inside it.
    import inspect
    from vori.session import VoiceSession
    src = inspect.getsource(VoiceSession.start)
    at = src.find('stage("testing the speakers")')
    stage_with = src[at:src.find(":\n", at)] if at >= 0 else ""
    check("the session opens the stage deadline with the speaker-test stage",
          "deadline(platform_audio.STARTUP_DEADLINE_S)" in stage_with, True)
finally:
    darwin_audio.subprocess = _real_subprocess
    darwin_audio.ensure_helper = _real_ensure
    darwin_audio._is_built_in_output = _real_built_in
    darwin_audio.time.sleep = _real_sleep


# ---------------------------------------------------------------------------
# §5 — one boot, one helper
# ---------------------------------------------------------------------------
print("\n  §5  a boot builds the audio unit once\n")

from vori.capability import Selection                      # noqa: E402
from vori.platform import select as platform_select        # noqa: E402
from vori.session import VoiceSession                       # noqa: E402

BUILT_IN_PAIR = services.DevicePair(
    input=services.DeviceRef(id="BuiltInMicrophoneDevice"),
    output=services.DeviceRef(id="BuiltInSpeakerDevice", loudspeaker=True))


class LiveUnit:
    id = "coreaudio_vpio"

    def __init__(self) -> None:
        self.alive = True

    def cancellation(self) -> str:
        return "active"


class FakeSelector:
    """`platform.select`'s memo, with every build counted."""

    def __init__(self) -> None:
        self.builds = 0
        self.memo: dict[str, Selection] = {}

    def _build(self, service):
        self.builds += 1
        sel = Selection(service, LiveUnit(), name="coreaudio_vpio",
                        id="coreaudio_vpio")
        self.memo[service] = sel
        return sel

    def use(self, service, **kw):
        if service == services.DEVICE_CHANGES:
            return FakeChanges(BUILT_IN_PAIR)
        hit = self.memo.get(service)
        return (hit or self._build(service)).slot

    def selections(self):
        return dict(self.memo)

    def reselect(self, service, **kw):
        self.memo.pop(service, None)
        return self._build(service)


def boot_stage(selector: FakeSelector):
    """The speaker-test stage's audio calls, in `VoiceSession.start()`'s
    order: the coupling answer, the key for `_last_device_key`, then
    `_start_aec` as the stage calls it."""
    names = ("use", "selections", "reselect")
    real = {n: getattr(platform_select, n) for n in names}
    real_current = coupling_mod.devices.current
    for n in names:
        setattr(platform_select, n, getattr(selector, n))
    coupling_mod.devices.current = lambda: BUILT_IN_PAIR
    try:
        coupled, _ = coupling_mod.answer_without_measuring()
        coupling_mod.device_key()
        unit = VoiceSession._start_aec(types.SimpleNamespace(), None,
                                       reuse_live=True) if coupled else None
    finally:
        for n in names:
            setattr(platform_select, n, real[n])
        coupling_mod.devices.current = real_current
    return unit


sel = FakeSelector()
unit = boot_stage(sel)
check("a built-in-speaker boot builds the audio unit exactly once "
      "(was twice: once to name the cache key, once in _start_aec)",
      sel.builds, 1)
check("...and that unit is the speaker-mode unit", unit is not None, True)

sel = FakeSelector()
probed = sel._build(services.AUDIO)        # what `coupling.measure()` leaves
unit = boot_stage(sel)
check("a unit the probe already built this boot, still running, is adopted "
      "rather than replaced — no second helper on the microphone",
      (sel.builds, unit is probed.slot), (1, True))

sel = FakeSelector()
stopped = sel._build(services.AUDIO)
stopped.slot.alive = False
unit = boot_stage(sel)
check("...a held unit that is no longer running is rebuilt, as before",
      (sel.builds, unit is not stopped.slot), (2, True))


# ---------------------------------------------------------------------------

print()
if all(_results):
    print(f"  {PASS} — {len(_results)} checks\n")
    sys.exit(0)
print(f"  {FAIL} — {_results.count(False)}/{len(_results)} failed\n")
sys.exit(1)
