#!/usr/bin/env python3
"""B3 — the stored microphone/speaker choice, on a temp path.

Run:  python scripts/test_audio_choice.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import ui  # noqa: E402
from vori.audio_choice import AudioChoice  # noqa: E402
from vori.platform.services import DeviceRef  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


events: list[tuple] = []
ui.event = lambda kind, text, level=1: events.append((kind, text, level))

AIRPODS = DeviceRef(id="AA-BB:output", name="Robin's AirPods Pro",
                    loudspeaker=None, transport="bluetooth")
MIC = DeviceRef(id="BuiltInMicDevice", name="MacBook Pro Microphone")

with tempfile.TemporaryDirectory() as tmp:
    path = os.path.join(tmp, "audio-choice.json")

    check("no file: both legs follow the system",
          AudioChoice(path).get() == (None, None))
    check("reading a missing file writes nothing", not os.path.exists(path))

    c = AudioChoice(path)
    c.set("output", AIRPODS)
    on_disk = json.load(open(path))
    check("set writes the documented shape, id and name only",
          on_disk == {"version": 1, "input": None,
                      "output": {"id": "AA-BB:output",
                                 "name": "Robin's AirPods Pro"}}, str(on_disk))
    c.set("input", MIC)
    back = AudioChoice(path).get()
    check("round trip: a fresh instance sees both picks (id and name)",
          back == (DeviceRef(id=MIC.id, name=MIC.name),
                   DeviceRef(id=AIRPODS.id, name=AIRPODS.name)), str(back))
    check("the live instance reports what was set", c.get()[1].id == AIRPODS.id)

    c.set("output", None)
    on_disk = json.load(open(path))
    check("set(kind, None) writes null and keeps the other leg",
          on_disk["output"] is None and on_disk["input"]["id"] == MIC.id,
          str(on_disk))
    check("...and a fresh instance follows the system on that leg",
          AudioChoice(path).get()[1] is None)

    try:
        c.set("speaker", AIRPODS)
        refused = False
    except ValueError:
        refused = True
    check("set with an unknown kind raises ValueError", refused)

    # -- tolerant load ---------------------------------------------------
    events.clear()
    open(path, "w").write("{not json")
    check("a corrupt file follows the system",
          AudioChoice(path).get() == (None, None))
    check("...with exactly one QUIET log line",
          len(events) == 1 and events[0][2] == ui.QUIET, str(events))

    events.clear()
    json.dump({"version": 2, "output": {"id": "x", "name": "y"}},
              open(path, "w"))
    check("an unknown version follows the system, silently",
          AudioChoice(path).get() == (None, None) and events == [])

    json.dump({"version": 1, "input": {"name": "no id"},
               "output": "AA-BB:output"}, open(path, "w"))
    check("a leg without a usable id is treated as unset",
          AudioChoice(path).get() == (None, None))

    json.dump([1, 2], open(path, "w"))
    check("a non-object file follows the system",
          AudioChoice(path).get() == (None, None))

    # a failed save never raises
    c2 = AudioChoice(os.path.join(tmp, "nodir", "x", "audio-choice.json"))
    c2.set("output", AIRPODS)
    check("saving works through a missing directory",
          os.path.exists(os.path.join(tmp, "nodir", "x", "audio-choice.json")))
    blocker = os.path.join(tmp, "file")
    open(blocker, "w").write("x")
    c3 = AudioChoice(os.path.join(blocker, "audio-choice.json"))
    try:
        c3.set("output", AIRPODS)
        ok = True
    except Exception:       # noqa: BLE001
        ok = False
    check("an unwritable path does not raise; the session keeps its pick",
          ok and c3.get()[1].id == AIRPODS.id)

failed = _results.count(False)
print(f"\n{len(_results) - failed}/{len(_results)} checks passed")
sys.exit(1 if failed else 0)
