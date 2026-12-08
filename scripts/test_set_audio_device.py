#!/usr/bin/env python3
"""C2 — the `set_audio_device` act: a pick is a device change.

The act stores the choice and, only if the pair in use moved, runs the
existing `_reprobe_posture(device_changed=True)` on a thread inside
`platform.audio.deadline(DEVICE_SWITCH_DEADLINE_S)` (plan §3.2, D2). These
checks drive the real handler and the real `_reprobe_posture` (its lock, its
watchdog pause and its publish-in-finally); only `_rebuild_audio_path` — the
part that touches hardware — is a recorder. No device is opened, no sound.

  §1  refusals: unknown kind, unknown id, the id in the other direction,
      an unsupported platform, `blocked` — each saves nothing, rebuilds nothing.
      RED-PROOF: drop the "id must be listed" check; the unknown-id case goes red.
  §2  a pick that does not move the pair saves and does not rebuild.
      RED-PROOF: drop the same-pair early return; "no rebuild" goes red.
  §3  a real pick: exactly one rebuild, through `_reprobe_posture` with
      device_changed=True, under a deadline, `switching` published true
      during and false after, the file holds the pick.
  §4  a rebuild that raises still clears `switching`.
      RED-PROOF: move the clear out of the `finally`; §4 goes red.
  §5  under a phone session the pick is saved and nothing is torn down (D6).

Run:  python scripts/test_set_audio_device.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
_TMP = tempfile.mkdtemp(prefix="vori-setdev-")
os.environ["VORI_HOME"] = os.path.join(_TMP, "home")

from vori import devices                                      # noqa: E402
from vori.audio_choice import AudioChoice                     # noqa: E402
from vori.config import CFG                                   # noqa: E402
from vori.platform import audio as platform_audio             # noqa: E402
from vori.platform.services import DeviceListing, DevicePair, DeviceRef  # noqa: E402
from vori.session import VoiceSession                         # noqa: E402
from vori.state import machinepen                             # noqa: E402
from vori.transport import LocalTransport                     # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name, ok, detail=""):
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
    return bool(cond())


SPK = DeviceRef("spk", "MacBook Pro Speakers", loudspeaker=True, transport="built-in")
MIC = DeviceRef("mic", "MacBook Pro Microphone", transport="built-in")
BT_OUT = DeviceRef("bt:out", "AirPods", transport="bluetooth")
BT_IN = DeviceRef("bt:in", "AirPods", transport="bluetooth")


class FakeService:
    """The device service: a default pair and a listing, both settable."""

    def __init__(self):
        self.default = DevicePair(input=MIC, output=SPK)
        self.listed = DeviceListing(inputs=(MIC, BT_IN), outputs=(SPK, BT_OUT))

    def current(self):
        return self.default

    def available(self):
        return self.listed


SERVICE = FakeService()
devices._service = lambda: SERVICE

published: list[dict] = []
machinepen.note_audio_choice = published.append
CFG.LOCAL_AUDIO = True


class UI:
    def event(self, *a, **k):
        pass


class Mouth:
    def unhold_output(self):
        return False


class Remote:
    pass


def fresh(path_name: str):
    path = os.path.join(_TMP, path_name)
    devices.set_choice_store(AudioChoice(path))
    return path


def make_session(rebuild=None):
    s = VoiceSession.__new__(VoiceSession)
    s.no_ears = False
    s.ears = None
    s._watchdog = None
    s.mouth = Mouth()
    s.ui = UI()
    s._transcript_path = os.path.join(_TMP, "transcript.md")
    s._reprobe_lock = threading.Lock()
    s._active_transport = LocalTransport(s)
    s._publish_audio_devices = lambda: None
    s.rebuilds = []

    def recorder(force, device_changed=False):
        s.rebuilds.append({"force": force, "device_changed": device_changed,
                           "time_left": platform_audio.time_left(),
                           "lock_held": s._reprobe_lock.locked(),
                           "in_use": devices.in_use().pair.output.id})
        if rebuild is not None:
            rebuild()
    s._rebuild_audio_path = recorder
    return s


def stored(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None


print("\n  §1  refusals save nothing and rebuild nothing\n")
for label, kind, ident, setup in [
        ("unknown kind", "both", "bt:out", None),
        ("unknown id", "output", "nope", None),
        ("an input's id picked as the output", "output", "bt:in", None),
        ("unsupported platform", "output", "bt:out", "unsupported"),
        ("text mode (blocked)", "output", "bt:out", "no_ears"),
        ("no local audio (blocked)", "output", "bt:out", "no_local")]:
    path = fresh(f"refuse-{label.replace(' ', '_')}.json")
    s = make_session()
    saved_listing = SERVICE.listed
    if setup == "unsupported":
        SERVICE.listed = DeviceListing(supported=False, why="not on this platform yet")
    elif setup == "no_ears":
        s.no_ears = True
    elif setup == "no_local":
        CFG.LOCAL_AUDIO = False
    try:
        ok, why = s._set_audio_device(kind, ident)
    finally:
        SERVICE.listed = saved_listing
        CFG.LOCAL_AUDIO = True
    time.sleep(0.05)
    check(f"{label}: refused with a sentence, nothing saved, no rebuild",
          ok is False and why and stored(path) is None and not s.rebuilds
          and devices.stored_choice() == (None, None), (ok, why, stored(path)))

print("\n  §2  a pick that does not move the pair\n")
path = fresh("same.json")
s = make_session()
n = len(published)
ok, why = s._set_audio_device("output", "spk")     # already the default
time.sleep(0.1)
check("picking the current default saves it",
      ok and (stored(path) or {}).get("output", {}).get("id") == "spk", stored(path))
check("...and runs no rebuild", s.rebuilds == [], s.rebuilds)
check("...and publishes the slice, not switching",
      len(published) > n and published[-1]["switching"] is False
      and published[-1]["selected"]["output"] == "spk")
ok, why = s._set_audio_device("output", None)       # back to follow-the-system
time.sleep(0.1)
check("follow-the-system from the same device: saved as null, no rebuild",
      ok and stored(path)["output"] is None and s.rebuilds == [])

print("\n  §3  a real pick switches exactly once, through the one path\n")
path = fresh("real.json")
gate = threading.Event()
s = make_session(rebuild=lambda: gate.wait(3))
real_reprobe = VoiceSession._reprobe_posture
calls = []
s._reprobe_posture = lambda **kw: (calls.append(kw), real_reprobe(s, **kw))[1]
ok, why = s._set_audio_device("output", "bt:out")
check("returns at once, saying it is switching", ok and why == "switching…", (ok, why))
check("switching is published true while the rebuild runs",
      wait_for(lambda: len(s.rebuilds) == 1) and s._audio_switching is True
      and any(p["switching"] for p in published))
check("the file holds the new pick before the rebuild finishes",
      (stored(path) or {}).get("output", {}).get("id") == "bt:out", stored(path))
gate.set()
check("switching clears and is published false when it ends",
      wait_for(lambda: not s._audio_switching and published[-1]["switching"] is False))
r = s.rebuilds[0] if s.rebuilds else {}
check("exactly one rebuild", len(s.rebuilds) == 1, s.rebuilds)
check("...through _reprobe_posture(device_changed=True)",
      calls == [{"device_changed": True}] and r.get("device_changed") is True
      and r.get("force") is False, (calls, r))
check("...holding the reprobe lock", r.get("lock_held") is True)
check("...inside the switch deadline",
      r.get("time_left") is not None
      and 0 < r["time_left"] <= CFG.DEVICE_SWITCH_DEADLINE_S, r.get("time_left"))
check("...with the pair in use already the picked device",
      r.get("in_use") == "bt:out" and published[-1]["in_use"]["output"] == "bt:out")
check("the deadline does not leak onto the caller's thread",
      platform_audio.time_left() is None)

print("\n  §4  a rebuild that raises still clears switching\n")
fresh("raise.json")


def boom():
    raise RuntimeError("helper died")


s = make_session(rebuild=boom)
ok, why = s._set_audio_device("input", "bt:in")
check("accepted", ok, why)
check("switching cleared after the raise, published false, lock released",
      wait_for(lambda: len(s.rebuilds) == 1 and not s._audio_switching
               and published[-1]["switching"] is False)
      and not s._reprobe_lock.locked(), (s.rebuilds, published[-1]))

print("\n  §5  under a phone session the pick waits\n")
path = fresh("remote.json")
s = make_session()
s._active_transport = Remote()
ok, why = s._set_audio_device("output", "bt:out")
time.sleep(0.1)
check("saved, no teardown, says when it applies",
      ok and stored(path)["output"]["id"] == "bt:out" and s.rebuilds == []
      and "Mac" in why and published[-1]["audio_home"] == "remote", (ok, why))

print("\n  §6  C3: a pick during a running rebuild is applied when it ends\n")
# RED-PROOF: make `_reprobe_posture` return after one pass (drop the re-run
# loop) and "the last pick is what the session ends on" goes red — the
# second pick finds the lock held and is skipped, as it was before C3.
path = fresh("during.json")
first_in = threading.Event()
release = threading.Event()


def hold_first():
    if len(s.rebuilds) == 1:
        first_in.set()
        release.wait(3)


s = make_session(rebuild=hold_first)
ok1, _ = s._set_audio_device("output", "bt:out")
check("first pick starts its rebuild", ok1 and first_in.wait(3))
ok2, _ = s._set_audio_device("output", "spk")       # lands mid-rebuild
time.sleep(0.1)
check("the second pick is saved and leaves a debt, not a second rebuild",
      ok2 and (stored(path) or {}).get("output", {}).get("id") == "spk"
      and len(s.rebuilds) == 1 and s._device_switch_owed is True,
      (s.rebuilds, stored(path)))
release.set()
check("when the first rebuild ends, exactly one more runs",
      wait_for(lambda: not s._audio_switching and len(s.rebuilds) == 2
               and not s._reprobe_lock.locked())
      and (time.sleep(0.1) or len(s.rebuilds) == 2), s.rebuilds)
check("...on the last pick: the session ends on spk, not bt:out",
      [r["in_use"] for r in s.rebuilds] == ["bt:out", "spk"]
      and devices.in_use().pair.output.id == "spk"
      and published[-1]["in_use"]["output"] == "spk", s.rebuilds)
check("...the debt is paid and the re-run does not force a re-measure",
      s._device_switch_owed is False
      and s.rebuilds[-1]["device_changed"] is False, s.rebuilds)

print("\n  §7  C3: the re-run is bounded\n")
# RED-PROOF: drop the `reruns >= _REPROBE_RERUNS` stop and this loops
# until the 3 s cap and the count check goes red.
fresh("flap.json")
s = make_session()


def keep_owing():
    s._device_switch_owed = True        # a change lands during every pass


s._rebuild_audio_path = lambda force, device_changed=False: (
    s.rebuilds.append(device_changed), keep_owing())
done = threading.Event()
threading.Thread(target=lambda: (s._reprobe_posture(device_changed=True),
                                 done.set()), daemon=True).start()
check("a device that changes during every pass stops after two extra passes",
      done.wait(3) and len(s.rebuilds) == 1 + VoiceSession._REPROBE_RERUNS == 3,
      s.rebuilds)
check("...and the unpaid debt is left set for the next event",
      s._device_switch_owed is True and not s._reprobe_lock.locked())

print("\n  §8  C3: a pick under a phone session is applied on come_home\n")
# RED-PROOF: drop `self._device_switch_owed = True` from
# `_local_audio_rebuild_deferred` and the come_home check goes red — the key
# below does not move, so only the debt can take the reprobe tier.
from vori import coupling as _coupling                        # noqa: E402
from vori.remote import log as _remote_log                    # noqa: E402

path = fresh("remote-home.json")
s = make_session()
s._active_transport = Remote()
s._device_switch_owed = False
s._audio_key_at_adopt = None            # a key that cannot prove a move
ok, why = s._set_audio_device("output", "bt:out")
time.sleep(0.1)
check("the pick under the phone causes no local teardown",
      ok and s.rebuilds == [] and stored(path)["output"]["id"] == "bt:out")
check("...and is owed", s._device_switch_owed is True)
s._active_transport = LocalTransport(s)
s._shutdown = threading.Event()
s._come_home_settled = threading.Event()
s._local_audio_live = lambda: True
saved_key, saved_event = _coupling.device_key, _remote_log.event
rows = []
_coupling.device_key = lambda: "same-room"
_remote_log.event = lambda name, **kw: rows.append((name, kw))
try:
    s._improve_local_audio("takeover")
finally:
    _coupling.device_key, _remote_log.event = saved_key, saved_event
check("come_home's improve step takes the reprobe tier",
      [n for n, _ in rows] == ["come_home_reprobe"]
      and rows[0][1].get("owed") is True, rows)
check("...one rebuild onto the picked device, debt paid",
      [r["in_use"] for r in s.rebuilds] == ["bt:out"]
      and s._device_switch_owed is False, s.rebuilds)

print("\n  §9  C4: a chosen output that will not open falls back once\n")
# RED-PROOF (a): drop the `mark_unavailable` call and the in-use output stays
# bt:out — the fall-back rebuild changes nothing. (b): drop the `return True`
# guard on one-per-switch by calling `_reprobe_posture` in a loop and the
# "exactly two rebuilds" count goes red. (c): clear the stored choice in the
# fall-back and the "choice file still names the device" check goes red.
devices.clear_unavailable()
path = fresh("fallback.json")
s = make_session()
s._LOCAL_AUDIO_BIND_WAIT_S = 0.2
s._local_audio_live = lambda: devices.in_use().pair.output.id != "bt:out"
s._log = lambda *a, **k: None
notices = []
s.ui = type("U", (), {"event": lambda self, kind, text="", *a, **k: notices.append(text)})()
saved_event = _remote_log.event
rows = []
_remote_log.event = lambda name, **kw: rows.append((name, kw))
try:
    ok, why = s._set_audio_device("output", "bt:out")
    check("the pick is accepted", ok, why)
    check("exactly two rebuilds: the pick, then the default",
          wait_for(lambda: len(s.rebuilds) == 2 and not s._audio_switching)
          and (time.sleep(0.2) or len(s.rebuilds) == 2), s.rebuilds)
finally:
    _remote_log.event = saved_event
check("the first rebuild was onto the device, the second onto the default",
      [r["in_use"] for r in s.rebuilds] == ["bt:out", "spk"], s.rebuilds)
check("the in-use output is the default and the slice says why",
      devices.in_use().pair.output.id == "spk"
      and "would not open" in published[-1]["fallback"].get("output", ""),
      published[-1])
check("the choice file still names the device",
      (stored(path) or {}).get("output", {}).get("id") == "bt:out", stored(path))
check("one device_choice_fallback row and one notice",
      [n for n, _ in rows] == ["device_choice_fallback"]
      and sum("system default" in t for t in notices) == 1, (rows, notices))
check("the session is still serving: lock free, not switching",
      not s._reprobe_lock.locked() and not s._audio_switching)
devices.mark_unavailable("bt:out", ttl=0.05)
time.sleep(0.1)
check("the mark expires, and the device is chosen again",
      devices.in_use().pair.output.id == "bt:out")
devices.clear_unavailable()

print("\n  §10  C4: a live chosen device does not fall back; never raises\n")
fresh("live.json")
s = make_session()
s._LOCAL_AUDIO_BIND_WAIT_S = 0.2
s._local_audio_live = lambda: True
ok, _ = s._set_audio_device("output", "bt:out")
check("a chosen device that opens: one rebuild, no fall-back",
      wait_for(lambda: len(s.rebuilds) == 1 and not s._audio_switching)
      and (time.sleep(0.2) or len(s.rebuilds) == 1)
      and devices.in_use().pair.output.id == "bt:out", s.rebuilds)
s._local_audio_live = lambda: (_ for _ in ()).throw(RuntimeError("probe"))
check("a probe that raises neither falls back nor raises",
      s._fall_back_if_chosen_dead() is False)
s._local_audio_live = lambda: False
s._active_transport = Remote()
check("under a phone session nothing is checked or torn down",
      s._fall_back_if_chosen_dead() is False and len(s.rebuilds) == 1)
devices.clear_unavailable()

print()
sys.exit(0 if all(_results) else 1)
