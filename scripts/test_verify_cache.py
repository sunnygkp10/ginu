#!/usr/bin/env python3
"""The canceller's own self-check is cached per device pair now.

`darwin/audio.py`, `windows/audio.py` and `linux/audio.py` each play an
audible probe inside `verify()` to prove the canceller is actually
cancelling — half a second of `coupling._probe_signal` — and until now it
played on every single process start, because `select._build` calls
`verify()` unconditionally and `coupling`'s own room-coupling cache stops a
*different* chime from repeating but never touched this one. This file is
the red-proof for the fix: a verdict is cached in `coupling.py`, alongside
the room-coupling cache, keyed by device pair + OS build + implementation,
and thrown away on a device or OS change (automatically, via the key) or
on the session hearing its own echo (`coupling.invalidate_verify`, called
from `session.py`'s `_note_echo_observed`).

  §1  coupling.py's cache primitives: a miss answers None; a written pass
      answers back; a hand-seeded failing entry is never read back as a
      pass — `cached_verify` only ever returns what `write_verify_pass`
      wrote, which never writes a failure in the first place.
  §2  the cache key moves with the device pair and with the OS build,
      exactly as `coupling.device_key()` already moves with the pair alone.
  §3  end to end through `coreaudio_vpio.verify()`: a second start on the
      same pair calls `self_check()` zero times; a device change calls it
      again; a failing `self_check()` is never cached, so the very next
      `verify()` measures again rather than trusting a pass that never
      happened.
  §4  the two Windows candidates keep separate verdicts on one physical
      pair — a cached pass for `wasapi_comms` never answers for
      `wasapi_apm`, which is what keeps the comms/apm selection honest.
  §5  `session._note_echo_observed` — what `_is_own_echo` calls when it
      genuinely (not glass-broken-overruled) believes the mic just heard
      our own speaker — throws the cached verdict away when our WORDS came
      back, and keeps it for an acoustic (pitch/timbre) conviction.
      RED-PROOF: delete the `instrument != "text"` early return in
      `_note_echo_observed`. The pitch check goes red.

Run:  uv run scripts/test_verify_cache.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_tmp = tempfile.mkdtemp(prefix="vori-verify-cache-")
# Before any `vori` import: `coupling._VERIFY_CACHE_PATH` (like
# `_CACHE_PATH`) is a module-level constant computed from `paths.home()`
# at import time (test_coupling.py's pattern, for the same reason).
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")

from vori import coupling as coupling_mod                  # noqa: E402
from vori.platform import services                          # noqa: E402
from vori.platform.darwin import audio as darwin_audio       # noqa: E402
from vori.platform.windows import audio_apm, audio_comms     # noqa: E402
from vori.session import VoiceSession                        # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def make_pair(output_id: str, input_id: str) -> services.DevicePair:
    return services.DevicePair(
        input=services.DeviceRef(id=input_id, name=input_id),
        output=services.DeviceRef(id=output_id, name=output_id))


def wipe(audio_id: str) -> None:
    """Forget whatever this test may have already written for `audio_id`
    at the current fake device pair, so a section starts from a real miss."""
    cache = coupling_mod._load_verify_cache()
    cache.pop(coupling_mod.verify_cache_key(audio_id), None)
    coupling_mod._save_verify_cache(cache)


# ---------------------------------------------------------------------------
# Fakes for `device_key_for()`'s one read, `devices.current()`, and for
# `_os_version()` — nothing here touches real hardware or the real OS build.
# ---------------------------------------------------------------------------

class FakeAudio:
    """Just enough of `AudioDevice` for `device_key()`'s fallback path (the
    one `invalidate_verify()` uses with no `audio_id` given) to read an id."""

    def __init__(self, id_: str) -> None:
        self.id = id_


_state = {"pair": make_pair("builtin-out", "builtin-in"), "audio_id": "coreaudio_vpio"}


def _fake_current():
    return _state["pair"]


def _fake_use(service, **kw):
    assert service == services.AUDIO
    return FakeAudio(_state["audio_id"])


_real_current = coupling_mod.devices.current
_real_os_version = coupling_mod._os_version
_real_use = coupling_mod.platform_select.use
coupling_mod.devices.current = _fake_current
coupling_mod._os_version = lambda: "TestOS-1.0"
coupling_mod.platform_select.use = _fake_use


# ---------------------------------------------------------------------------
# §1 — cache primitives
# ---------------------------------------------------------------------------
print("\n  §1  cached_verify / write_verify_pass / invalidate_verify\n")

wipe("coreaudio_vpio")
check("a never-measured pair answers None",
      coupling_mod.cached_verify("coreaudio_vpio"), None)

coupling_mod.write_verify_pass(
    "coreaudio_vpio", "capture live (probe 1.2x floor, +18 dB)", -18.0)
check("a written pass answers back",
      coupling_mod.cached_verify("coreaudio_vpio"),
      ("capture live (probe 1.2x floor, +18 dB)", -18.0))

# What would happen if some future caller forgot the "only ok=True" rule
# and wrote a failure anyway — hand-seeded, since `write_verify_pass` itself
# offers no way to do this.
key = coupling_mod.verify_cache_key("wasapi_comms")
cache = coupling_mod._load_verify_cache()
cache[key] = {"ok": False, "detail": "pass-through, 40x over floor"}
coupling_mod._save_verify_cache(cache)
check("a failing verdict is never read back as a pass",
      coupling_mod.cached_verify("wasapi_comms"), None)

coupling_mod.invalidate_verify("coreaudio_vpio")
check("invalidate_verify throws a passing entry away",
      coupling_mod.cached_verify("coreaudio_vpio"), None)


# ---------------------------------------------------------------------------
# §2 — the key moves with the device pair and with the OS build
# ---------------------------------------------------------------------------
print("\n  §2  the cache key moves with the device pair and the OS build\n")

_state["pair"] = make_pair("builtin-out", "builtin-in")
coupling_mod.write_verify_pass("coreaudio_vpio", "capture live", -10.0)
key_a = coupling_mod.verify_cache_key("coreaudio_vpio")

_state["pair"] = make_pair("airpods-out", "airpods-in")
key_b = coupling_mod.verify_cache_key("coreaudio_vpio")
check("a device change produces a different verify-cache key",
      key_a != key_b, True)
check("...so the new pair reads as never-measured",
      coupling_mod.cached_verify("coreaudio_vpio"), None)

_state["pair"] = make_pair("builtin-out", "builtin-in")
check("...while the original pair's pass still answers",
      coupling_mod.cached_verify("coreaudio_vpio") is not None, True)

coupling_mod._os_version = lambda: "TestOS-2.0"
check("an OS build change is also a cache miss, pair unchanged",
      coupling_mod.cached_verify("coreaudio_vpio"), None)
coupling_mod._os_version = lambda: "TestOS-1.0"
check("...and reverting the OS reading answers again",
      coupling_mod.cached_verify("coreaudio_vpio") is not None, True)


# ---------------------------------------------------------------------------
# §3 — end to end through coreaudio_vpio.verify()
# ---------------------------------------------------------------------------
print("\n  §3  coreaudio_vpio.verify() skips the probe on a cache hit\n")

_state["pair"] = make_pair("mbp-speaker", "mbp-mic")
wipe("coreaudio_vpio")
calls = {"n": 0}


def make_pass(dev, detail: str, erle: float):
    def _check(seconds: float = 1.2):
        calls["n"] += 1
        dev._erle_db = erle
        return True, detail
    return _check


def make_fail(detail: str):
    def _check(seconds: float = 1.2):
        calls["n"] += 1
        return False, detail
    return _check


dev1 = darwin_audio.coreaudio_vpio()
dev1.self_check = make_pass(dev1, "capture live (probe 0.1x floor, +20 dB)", -20.0)
verdict1 = dev1.verify()
check("first verify() on an unmeasured pair runs the probe", calls["n"], 1)
check("...and reports yes", bool(verdict1), True)

dev2 = darwin_audio.coreaudio_vpio()
dev2.self_check = make_pass(dev2, "should never run", -1.0)
verdict2 = dev2.verify()
check("a second start on the same pair plays no probe (cache hit)",
      calls["n"], 1)
check("...and still reports yes, from the cached verdict",
      bool(verdict2), True)
check("...with erle_db populated from the cache rather than left blank",
      dev2._erle_db, -20.0)

_state["pair"] = make_pair("mbp-speaker-2", "mbp-mic-2")
wipe("coreaudio_vpio")
dev3 = darwin_audio.coreaudio_vpio()
dev3.self_check = make_pass(dev3, "capture live, new pair", -15.0)
dev3.verify()
check("a device change re-probes", calls["n"], 2)

_state["pair"] = make_pair("mbp-speaker", "mbp-mic")   # back to the first pair
wipe("coreaudio_vpio")
dev4 = darwin_audio.coreaudio_vpio()
dev4.self_check = make_fail("echo canceller is not engaging — 40x over floor")
verdict4 = dev4.verify()
check("a failing self-check is reported as no", bool(verdict4), False)
check("...and is not cached",
      coupling_mod.cached_verify("coreaudio_vpio"), None)

before = calls["n"]
dev5 = darwin_audio.coreaudio_vpio()
dev5.self_check = make_pass(dev5, "capture live, second try", -22.0)
verdict5 = dev5.verify()
check("a failed verdict is not cached as pass — the very next verify() "
      "measures again rather than trusting a pass that never happened",
      calls["n"], before + 1)
check("...and this time it passes, for real", bool(verdict5), True)


# ---------------------------------------------------------------------------
# §4 — Windows: comms and apm keep separate verdicts on one physical pair
# ---------------------------------------------------------------------------
print("\n  §4  wasapi_comms and wasapi_apm cache separately on one pair\n")

_state["pair"] = make_pair("realtek-speaker", "realtek-mic")
wipe("wasapi_comms")
wipe("wasapi_apm")


class _FakeApi:
    def devices(self):
        return []

    def default_pair(self):
        return (None, None)

    def refresh(self):
        pass

    def stream_info(self, category, option):
        return None

    def open(self, **kw):
        raise RuntimeError("not used in this test")


comms = audio_comms.wasapi_comms(_FakeApi())
comms.self_check = lambda seconds=1.2: (True, "capture live (driver AEC)")
comms.verify()
check("a passing wasapi_comms verdict is keyed to wasapi_comms",
      coupling_mod.cached_verify("wasapi_comms") is not None, True)
check("...and does not answer for wasapi_apm on the identical pair",
      coupling_mod.cached_verify("wasapi_apm"), None)

apm_calls = {"n": 0}


def apm_check(seconds: float = 1.2):
    apm_calls["n"] += 1
    return True, "capture live (AEC3)"


apm = audio_apm.wasapi_apm(_FakeApi())
apm.self_check = apm_check
apm.verify()
check("wasapi_apm measures its own pass rather than reading comms' cache",
      apm_calls["n"], 1)
check("...and its pass is now cached under its own id",
      coupling_mod.cached_verify("wasapi_apm") is not None, True)
check("...while wasapi_comms' entry is untouched by it",
      coupling_mod.cached_verify("wasapi_comms") is not None, True)


# ---------------------------------------------------------------------------
# §5 — session._note_echo_observed invalidates the cache
# ---------------------------------------------------------------------------
print("\n  §5  hearing our own echo invalidates the cached verdict\n")

_state["pair"] = make_pair("mbp-speaker", "mbp-mic")
coupling_mod.write_verify_pass("coreaudio_vpio", "capture live", -12.0)
check("seeded pass answers before any echo is observed",
      coupling_mod.cached_verify("coreaudio_vpio") is not None, True)

# `_note_echo_observed` reads one attribute off `self` — the evidence
# `_is_own_echo` left behind — so the unbound method is driven with a stand-
# in carrying just that, without a whole `VoiceSession` and its mic/speaker.
# The two shapes mirror the drop log's rows.
import types                                                  # noqa: E402

# `_note_echo_observed` also counts the detection for the echo re-check offer
# (echo_recovery); that is its own test's concern, so here it records nothing.
def _ignore_detection(_source: str) -> None:
    pass


pitch = types.SimpleNamespace(_echo_detected=_ignore_detection, _echo_evidence={
    "instrument": "pitch", "whose": "mine", "second_kind": "device",
    "second": "the mic can hear our speaker", "text_score": 0.4})
VoiceSession._note_echo_observed(pitch, "our voice (the mic can hear our speaker)")
check("a pitch conviction vouched only by 'the mic can hear our speaker' "
      "keeps the cached verdict — it is the gate hearing the user, not a leak "
      "(most invalidations were this)",
      coupling_mod.cached_verify("coreaudio_vpio") is not None, True)

words = types.SimpleNamespace(_echo_detected=_ignore_detection,
                              _echo_evidence={"instrument": "text",
                                              "text_score": 0.745})
VoiceSession._note_echo_observed(words, "75% text match")
check("our own words coming back through the canceller throw the cached "
      "verdict away",
      coupling_mod.cached_verify("coreaudio_vpio"), None)


# ---------------------------------------------------------------------------
# §6 — and the earphones classification goes with it
# ---------------------------------------------------------------------------
print("\n  §6  our own words on a pair stored as earphones drop that verdict\n")

# The echoboot fix: `_note_echo_observed` also calls `coupling.invalidate_pair()`
# when the session believes it is uncoupled. Without it the stale "earphones"
# entry survives and every later start assumes no echo is possible on a pair
# that just proved otherwise. Only the verify cache was asserted before.
_state["pair"] = make_pair("mbp-speaker", "mbp-mic")
_key = coupling_mod.device_key()
_text = {"instrument": "text", "text_score": 0.745}

coupling_mod._save_cache({_key: {"coupled": False}})
VoiceSession._note_echo_observed(
    types.SimpleNamespace(_echo_detected=_ignore_detection, _echo_evidence=_text, coupled=False), "75% text match")
check("a text conviction on a session that believed earphones drops the "
      "stored uncoupled verdict", _key in coupling_mod._load_cache(), False)

coupling_mod._save_cache({_key: {"coupled": False}})
VoiceSession._note_echo_observed(
    types.SimpleNamespace(_echo_detected=_ignore_detection, _echo_evidence=pitch._echo_evidence, coupled=False),
    "pitch only")
check("...but a pitch-only conviction leaves it alone",
      _key in coupling_mod._load_cache(), True)

VoiceSession._note_echo_observed(
    types.SimpleNamespace(_echo_detected=_ignore_detection, _echo_evidence=_text, coupled=True), "75% text match")
check("...and a session that already knew it was coupled has nothing to drop",
      _key in coupling_mod._load_cache(), True)


# ---------------------------------------------------------------------------
coupling_mod.devices.current = _real_current
coupling_mod._os_version = _real_os_version
coupling_mod.platform_select.use = _real_use

print()
if all(_results):
    print(f"  {PASS} — {len(_results)} checks\n")
    sys.exit(0)
print(f"  {FAIL} — {_results.count(False)}/{len(_results)} failed\n")
sys.exit(1)
