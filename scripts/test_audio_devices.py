#!/usr/bin/env python3
"""Settings › Voice › Audio devices — the backend half, over the caches that
already exist (`coupling.json`, `canceller_verify.json`). No hardware.

  §1  `coupling.detect()` keeps the reason a probe failed (`last_probe`), so a
      row can show it instead of the person reading the log.
      RED-PROOF: delete the `_note_probe(False, ...)` in the
      `RoomUnmeasurable` arm of `detect()` — the failure check goes red.
  §2  `coupling.forget_pair` clears BOTH caches for one pair — the plain key,
      its older `"<audio id>|"` twin, and every verify entry for it —
      and nothing belonging to another pair.
      RED-PROOF: drop the `_load_verify_cache` half of `forget_pair`; the
      "verify entry gone" check goes red (the chime would play again only
      sometimes, which is the bug this guards against).
  §3  `audio_devices.rows` — states, ordering, the pair in use, legacy dedupe,
      untrusted entries, who can be checked and why not.
      RED-PROOF: make `_stored` skip the `entry_is_measurement` test; the
      "untrusted entry is not a result" check goes red.
  §4  the session acts: `_remeasure_device` refuses every pair but the one in
      use and a device the OS already names, runs one check at a time off the
      caller's thread, and lands the failure reason on the row;
      `_forget_audio_device` refuses a key with nothing stored.
      RED-PROOF: remove the `key != self._device_key()` refusal; the
      "other pair is refused" check goes red.

Run:  uv run scripts/test_audio_devices.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_tmp = tempfile.mkdtemp(prefix="vori-audio-devices-")
# Before any `vori` import: both cache paths are module constants computed
# from `paths.home()` at import time (test_verify_cache.py's pattern).
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")

from vori import audio_devices, coupling                    # noqa: E402
from vori.config import CFG                                  # noqa: E402
from vori.platform import services                           # noqa: E402
from vori.session import VoiceSession                        # noqa: E402
from vori.state import machinepen                            # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def ref(id_: str, name: str = "", loudspeaker=None) -> services.DeviceRef:
    return services.DeviceRef(id=id_, name=name or id_, loudspeaker=loudspeaker)


def pair(out: services.DeviceRef, inp: services.DeviceRef) -> services.DevicePair:
    return services.DevicePair(input=inp, output=out)


SEP = " → "
DESK = f"desk-out{SEP}desk-in"
BUDS = f"buds-out{SEP}buds-in"
OLD = f"Old Speakers{SEP}Old Mic"

CFG.COUPLING_PROBE = True
_state = {"pair": pair(ref("desk-out", "Desk Speaker"), ref("desk-in", "Desk Mic"))}
coupling.devices.current = lambda: _state["pair"]
coupling._os_version = lambda: "TestOS-1.0"
_loud = {"v": None}
coupling.output_is_loudspeaker = lambda: _loud["v"]

GOOD = {"coupled": True, "ratio": 9.1, "room": 0.004,
        "detail": "room 0.0040 → probe 0.0364 (9.1×)"}


def reset(cache: dict | None = None, verify: dict | None = None) -> None:
    coupling._save_cache(cache or {})
    coupling._save_verify_cache(verify or {})
    audio_devices.reset_for_tests()
    coupling.clear_last_probe()


# ---------------------------------------------------------------------------
print("\n  §1  coupling.detect() keeps why a probe failed\n")

CFG.LOCAL_AUDIO = True
reset()


def _unmeasurable():
    raise coupling.RoomUnmeasurable("the room floor read 0.000000")


real_measure = coupling.measure
coupling.measure = _unmeasurable
check("an unmeasurable room returns None", coupling.detect(force=True), None)
lp = coupling.last_probe()
check("...and last_probe says it failed", lp is not None and lp["ok"], False)
check("...with the reason", "0.000000" in (lp or {}).get("why", ""), True)

coupling.measure = lambda: (True, 9.1, "room 0.0040 → probe 0.0364 (9.1×)", 0.004)
check("a good measurement returns coupled", coupling.detect(force=True), True)
check("...and last_probe says ok", (coupling.last_probe() or {}).get("ok"), True)

CFG.COUPLING_PROBE = False
check("probing off: detect returns None", coupling.detect(force=True), None)
check("...and last_probe stays empty (it never decided)",
      coupling.last_probe(), None)
CFG.COUPLING_PROBE = True
coupling.measure = real_measure


# ---------------------------------------------------------------------------
print("\n  §2  coupling.forget_pair clears both caches, one pair only\n")

vkey = lambda impl, p: f"{impl}|{p}|os=TestOS-1.0"          # noqa: E731
reset(
    cache={DESK: GOOD, f"coreaudio_vpio|{DESK}": GOOD, BUDS: GOOD,
           "unknown": GOOD},
    verify={vkey("coreaudio_vpio", DESK): {"ok": True, "detail": "x"},
            vkey("wasapi_apm", DESK): {"ok": True, "detail": "x"},
            vkey("coreaudio_vpio", BUDS): {"ok": True, "detail": "x"}})
check("forgetting a pair reports what it removed",
      coupling.forget_pair(DESK), 4)
c, v = coupling._load_cache(), coupling._load_verify_cache()
check("plain coupling entry gone", DESK in c, False)
check("legacy-prefixed twin gone", f"coreaudio_vpio|{DESK}" in c, False)
check("every verify entry for the pair gone (the chime's cache)",
      [k for k in v if coupling.verify_pair_of(k) == DESK], [])
check("another pair's coupling entry kept", BUDS in c, True)
check("another pair's verify entry kept",
      vkey("coreaudio_vpio", BUDS) in v, True)
check("forgetting something not stored removes nothing",
      coupling.forget_pair("nope → nope"), 0)


# ---------------------------------------------------------------------------
print("\n  §3  audio_devices.rows\n")

reset(cache={
    BUDS: {"coupled": False, "ratio": 0.9, "room": 0.003, "detail": "quiet"},
    f"coreaudio_vpio|{BUDS}": GOOD,         # legacy twin: plain key wins
    OLD: GOOD,
    f"BAD{SEP}BAD": {"coupled": True, "ratio": 20, "room": 0.0,
                     "detail": "silent capture"},
    f"default{SEP}default": GOOD,           # names no device
})
body = audio_devices.rows(_state["pair"])
by = {r["key"]: r for r in body["rows"]}
check("enabled", body["enabled"], True)
check("a pair in use with nothing stored is listed, not yet checked",
      by[DESK]["state"], "unchecked")
check("the pair in use is first", body["rows"][0]["key"], DESK)
check("the pair in use is flagged", by[DESK]["current"], True)
check("names come from the OS for devices it reports",
      by[DESK]["output"]["name"], "Desk Speaker")
check("a stored pair reads checked", by[OLD]["state"], "checked")
check("...with the result", by[OLD]["coupled"], True)
check("...and falls back to the id as the name",
      by[OLD]["output"]["name"], "Old Speakers")
check("the plain entry wins over its legacy twin",
      by[BUDS]["coupled"], False)
check("a legacy key does not make a second row",
      len([r for r in body["rows"] if "BUDS" in r["key"].upper()
           or r["key"] == BUDS]), 1)
check("an untrusted entry is not a result (and not listed)",
      f"BAD{SEP}BAD" in by, False)
check("a key that names no device is not listed",
      f"default{SEP}default" in by, False)
check("only the pair in use can be checked",
      [k for k, r in by.items() if r["can_check"]], [DESK])
check("...others say why not", by[OLD]["why_not"],
      "switch to this device to check it")
check("a stored row can be forgotten", by[OLD]["can_forget"], True)
check("an unchecked row has nothing to forget", by[DESK]["can_forget"], False)

blocked = audio_devices.rows(_state["pair"], blocked="speaker mode is off")
check("a blocked session offers no check, and says why",
      (blocked["rows"][0]["can_check"], blocked["rows"][0]["why_not"]),
      (False, "speaker mode is off"))

ear = pair(ref("jack-out", "Headphones", loudspeaker=False), ref("desk-in"))
eb = audio_devices.rows(ear)["rows"][0]
check("earphones are named by the OS: no check needed",
      (eb["state"], eb["coupled"], eb["can_check"], eb["why_not"]),
      ("earphones", False, False, "no check needed"))
spk = pair(ref("built-out", "Speakers", loudspeaker=True), ref("desk-in"))
sb = audio_devices.rows(spk)["rows"][0]
check("a loudspeaker is named by the OS: no check needed",
      (sb["state"], sb["can_check"]), ("speakers", False))

audio_devices.begin_check(DESK)
bb = {r["key"]: r for r in audio_devices.rows(_state["pair"])["rows"]}
check("a running check shows on its row", bb[DESK]["checking"], True)
check("...and nothing else can be checked or forgotten meanwhile",
      [r for r in bb.values() if r["can_check"] or r["can_forget"]], [])
audio_devices.end_check(DESK, "the probe heard nothing usable")
check("a failed check leaves its reason on the row",
      {r["key"]: r for r in audio_devices.rows(_state["pair"])["rows"]}
      [DESK]["error"], "the probe heard nothing usable")

CFG.COUPLING_PROBE = False
check("probing off: the section reports it is disabled",
      audio_devices.rows(_state["pair"]), {"enabled": False, "rows": []})
CFG.COUPLING_PROBE = True


# ---------------------------------------------------------------------------
print("\n  §4  the session acts\n")

published: list[dict] = []
machinepen.note_audio_devices = published.append


class Ui:
    def event(self, *a, **k):
        pass


def make_session() -> VoiceSession:
    s = VoiceSession.__new__(VoiceSession)
    s.no_ears = False
    s.ui = Ui()
    s._active_transport = __import__("vori.transport", fromlist=["x"]).LocalTransport(s)
    s._device_key = lambda: DESK
    return s


CFG.SPEAKER_MODE = True
reset(cache={OLD: GOOD})
_loud["v"] = None
s = make_session()

ok, why = s._remeasure_device(OLD)
check("a pair that is not in use is refused", ok, False)
check("...with a reason", "in use" in why, True)
check("an empty key is refused", s._remeasure_device("")[0], False)

s.no_ears = True
check("a text-only session refuses, naming why",
      s._remeasure_device(DESK), (False, "no microphone in this session"))
s.no_ears = False
CFG.SPEAKER_MODE = False
check("speaker mode off refuses",
      s._remeasure_device(DESK), (False, "speaker mode is off"))
CFG.SPEAKER_MODE = True
_loud["v"] = False
check("a device the OS names needs no check",
      s._remeasure_device(DESK), (False, "no check needed for this device"))
_loud["v"] = None

# a check that fails: the reprobe runs, `detect()` says why, the row shows it
gate, done = threading.Event(), threading.Event()


def failing_reprobe(force=False, device_changed=False):
    gate.wait(5)
    _unmeasurable_detect()


def _unmeasurable_detect():
    coupling.measure = _unmeasurable
    coupling.detect(force=True)


s._reprobe_posture = failing_reprobe
published.clear()
ok, why = s._remeasure_device(DESK)
check("the pair in use is accepted", ok, True)
check("...and returns before the check finishes (it is off-thread)",
      audio_devices.checking(), DESK)
check("a second check while one runs is refused",
      s._remeasure_device(DESK)[0], False)
check("the table was published with the row checking",
      any(r["checking"] for b in published for r in b["rows"]), True)
gate.set()
for t in threading.enumerate():
    if t.name == "audio-device-check":
        t.join(5)
check("the slot is released", audio_devices.checking(), None)
row = {r["key"]: r for r in published[-1]["rows"]}[DESK]
check("the failure reason is on the row", "heard nothing" in row["error"], True)
check("...and the row is no longer checking", row["checking"], False)

# a check that never reaches detect() (the audio path was busy)
s._reprobe_posture = lambda force=False, device_changed=False: None
s._remeasure_device(DESK)
for t in threading.enumerate():
    if t.name == "audio-device-check":
        t.join(5)
row = {r["key"]: r for r in published[-1]["rows"]}[DESK]
check("a check that did not run says so rather than passing",
      "did not run" in row["error"], True)

# a check that works clears the error
coupling.measure = lambda: (True, 9.1, "room 0.0040 → probe 0.0364 (9.1×)", 0.004)
s._reprobe_posture = lambda force=False, device_changed=False: coupling.detect(force=True)
s._remeasure_device(DESK)
for t in threading.enumerate():
    if t.name == "audio-device-check":
        t.join(5)
row = {r["key"]: r for r in published[-1]["rows"]}[DESK]
check("a successful check leaves no error", row["error"], "")
check("...and the row now shows a stored result",
      (row["state"], row["coupled"]), ("checked", True))

# forget
check("forget refuses a key with nothing stored",
      s._forget_audio_device("ghost → ghost"), (False, "nothing stored for that device"))
check("forget refuses an empty key", s._forget_audio_device("")[0], False)
published.clear()
check("forget clears a stored pair", s._forget_audio_device(OLD), (True, "forgotten"))
check("...it is gone from the cache", OLD in coupling._load_cache(), False)
check("...and the table was republished without it",
      OLD in {r["key"] for r in published[-1]["rows"]}, False)
audio_devices.begin_check(DESK)
check("forget refuses while a check runs",
      s._forget_audio_device(DESK)[0], False)
audio_devices.end_check(DESK, None)

coupling.measure = real_measure
print()
bad = _results.count(False)
print(f"{len(_results) - bad}/{len(_results)} passed")
sys.exit(1 if bad else 0)
