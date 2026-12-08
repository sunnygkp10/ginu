#!/usr/bin/env python3
"""C1 — `machine.audio_choice`: the picker's slice, built from fakes.

  §1  `audio_choice.slice_body` — rows, the absent-but-chosen row, the
      unsupported platform, ids in `selected` / `in_use`, fallback sentences.
      RED-PROOF: drop the "append the chosen-but-absent row" branch in
      `_rows`; the unavailable-and-selected check goes red.
  §2  `VoiceSession._publish_audio_choice` — `audio_home` under a fake remote
      transport, `blocked` in text mode, and it never raises.
      RED-PROOF: hard-code `home = "local"`; the remote check goes red.

Run:  python scripts/test_audio_choice_slice.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["VORI_HOME"] = os.path.join(tempfile.mkdtemp(prefix="vori-choice-"), "home")

from vori import audio_choice, devices                       # noqa: E402
from vori.config import CFG                                   # noqa: E402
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


SPK = DeviceRef("spk", "MacBook Pro Speakers", transport="built-in")
MIC = DeviceRef("mic", "MacBook Pro Microphone", transport="built-in")
BT = DeviceRef("bt:out", "AirPods", transport="bluetooth")
DEFAULT = DevicePair(input=MIC, output=SPK)
LISTING = DeviceListing(inputs=(MIC,), outputs=(SPK,))


def body(choice=(None, None), listing=LISTING, **kw):
    inuse = devices.resolve_choice(choice, listing, DEFAULT)
    return audio_choice.slice_body(choice, listing, DEFAULT, inuse, **kw)


print("\n  §1  slice_body\n")
b = body()
check("nothing chosen: rows, defaults flagged, nothing selected, no fallback",
      [r["id"] for r in b["outputs"]] == ["spk"] and b["outputs"][0]["is_default"]
      and b["selected"] == {"input": None, "output": None}
      and b["in_use"] == {"input": "mic", "output": "spk"} and b["fallback"] == {}
      and b["supported"] and b["why"] == "" and b["audio_home"] == "local"
      and b["switching"] is False and b["blocked"] is None, b)
check("a row carries id, name, transport, is_default, available",
      set(b["outputs"][0]) == {"id", "name", "transport", "is_default", "available"}
      and b["outputs"][0]["transport"] == "built-in")

b = body((None, DeviceRef("bt:out", "Robin's AirPods")))
bt = [r for r in b["outputs"] if r["id"] == "bt:out"]
check("absent chosen device is a row: unavailable, stored name, still selected",
      len(bt) == 1 and bt[0]["available"] is False
      and bt[0]["name"] == "Robin's AirPods" and b["selected"]["output"] == "bt:out",
      b["outputs"])
check("...and the leg fell back, with a sentence, in_use is the default",
      "disconnected" in b["fallback"].get("output", "")
      and b["in_use"]["output"] == "spk" and "input" not in b["fallback"])
check("...the other direction gets no phantom row", len(b["inputs"]) == 1)

b = body((None, BT), DeviceListing(inputs=(MIC,), outputs=(SPK, BT)))
check("present chosen device: available, selected, in use, no fallback",
      all(r["available"] for r in b["outputs"]) and b["in_use"]["output"] == "bt:out"
      and b["fallback"] == {})

b = body((None, BT), DeviceListing(supported=False, why="no enumerator"))
check("unsupported platform: empty lists, supported false, the reason",
      b["supported"] is False and b["inputs"] == [] and b["outputs"] == []
      and b["why"] == "no enumerator", b)
b = body((None, None), DeviceListing(supported=False))
check("unsupported with no reason still gives a sentence", b["why"] != "")

b = body(switching=True, blocked="no microphone in this session",
         audio_home="remote")
check("switching, blocked and audio_home pass through",
      b["switching"] is True and b["blocked"] == "no microphone in this session"
      and b["audio_home"] == "remote")

print("\n  §2  the session publisher\n")
published: list[dict] = []
machinepen.note_audio_choice = published.append
devices.listing = lambda: LISTING
devices.current = lambda: DEFAULT
devices.stored_choice = lambda: (None, None)
devices.in_use = lambda unavailable=(): devices.resolve_choice(
    (None, None), LISTING, DEFAULT)


class Remote:
    pass


def make_session():
    s = VoiceSession.__new__(VoiceSession)
    s.no_ears = False
    s._active_transport = LocalTransport(s)
    return s


CFG.LOCAL_AUDIO = True
s = make_session()
s._publish_audio_choice()
check("local transport publishes audio_home local", published[-1]["audio_home"] == "local")
s._active_transport = Remote()
s._publish_audio_choice()
check("a fake remote transport publishes audio_home remote",
      published[-1]["audio_home"] == "remote")
s = make_session()
s.no_ears = True
s._publish_audio_choice()
check("text mode is blocked, with a sentence",
      published[-1]["blocked"] == "no microphone in this session")
n = len(published)
devices.listing = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
try:
    make_session()._publish_audio_choice()
    check("a raising device read never propagates, nothing half-published",
          len(published) == n)
except Exception as e:       # noqa: BLE001
    check("a raising device read never propagates", False, repr(e))

print()
sys.exit(0 if all(_results) else 1)
