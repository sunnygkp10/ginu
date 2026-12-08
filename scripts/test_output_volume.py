#!/usr/bin/env python3
"""Output volume: clamping, relative-to-absolute arithmetic, reset, persistence.

volume.py is rate.py's shape exactly (docs: the instructable-rate ADR
applies here too) — no learning, no history read back into a decision,
nothing but clamp/step/save. Tested the same way: pure logic against a real
`OutputVolume` and a real temp file, reading back the real CFG.OUTPUT_VOLUME
it mutated.

Not tested here, because it can't be from this harness: whether a given
number actually sounds right on real hardware, or whether it survives
CoreAudio's voice-processing unit downstream. See
scripts/measure_output_gain.py for what CAN be measured without a human ear,
and its own docstring for what still can't.

    .venv/bin/python scripts/test_output_volume.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402
from vori.volume import OutputVolume  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"      {detail}")


def close(a: float, b: float, eps: float = 1e-9) -> bool:
    return abs(a - b) < eps


def fresh_path(tmp: str, name: str) -> str:
    return os.path.join(tmp, name)


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="vori-volume-test-")
    saved_default = CFG.OUTPUT_VOLUME
    saved_min, saved_max, saved_step = (
        CFG.OUTPUT_VOLUME_MIN, CFG.OUTPUT_VOLUME_MAX, CFG.OUTPUT_VOLUME_STEP)
    try:
        # Fixed, readable bounds and step — see test_speech_rate.py's own
        # note on why: exact expected numbers instead of a tolerance on
        # 2.0-0.1*N.
        CFG.OUTPUT_VOLUME_MIN, CFG.OUTPUT_VOLUME_MAX, CFG.OUTPUT_VOLUME_STEP = (
            0.5, 1.5, 0.1)

        # -- clamp() is pure and has no memory --------------------------------
        vol = OutputVolume(path=fresh_path(tmp, "unused.json"), default=1.0)
        check("clamp lets an in-range value through unchanged",
              close(vol.clamp(1.2), 1.2))
        check("clamp ceils above the max",
              close(vol.clamp(99.0), 1.5))
        check("clamp floors below the min",
              close(vol.clamp(-3.0), 0.5))
        check("clamp holds exactly at the max",
              close(vol.clamp(1.5), 1.5))
        check("clamp holds exactly at the min",
              close(vol.clamp(0.5), 0.5))

        # -- a session with nothing persisted starts at the shipped default ---
        p1 = fresh_path(tmp, "first-run.json")
        check("no file on disk yet", not os.path.exists(p1))
        r1 = OutputVolume(path=p1, default=1.0)
        check("cold start lands on the default", close(r1.current, 1.0))
        check("is_default is true before anything is asked for", r1.is_default)

        # -- relative adjustment: arithmetic, not guessing ---------------------
        r1.adjust(louder=True)
        check("one 'louder' step is exactly one STEP up",
              close(r1.current, 1.1), f"got {r1.current}")
        r1.adjust(louder=True)
        r1.adjust(louder=True)
        check("three 'louder' steps compose additively",
              close(r1.current, 1.3), f"got {r1.current}")
        r1.adjust(louder=False)
        check("'quieter' subtracts the same step",
              close(r1.current, 1.2), f"got {r1.current}")

        # -- bounds hold under repetition ---------------------------------------
        for _ in range(50):
            r1.adjust(louder=True)
        check("fifty 'louder' requests still land exactly on the ceiling",
              close(r1.current, 1.5), f"got {r1.current}")
        for _ in range(50):
            r1.adjust(louder=False)
        check("fifty 'quieter' requests from the ceiling still land exactly "
              "on the floor",
              close(r1.current, 0.5), f"got {r1.current}")

        # -- reset is absolute, not "undo the history" -------------------------
        r1.adjust(louder=True)
        r1.adjust(louder=True)
        value = r1.reset()
        check("reset returns exactly the shipped default",
              close(value, 1.0) and close(r1.current, 1.0),
              f"got {value}")
        check("is_default is true again after reset", r1.is_default)

        # -- absolute and relative both funnel through the same clamp ---------
        r2 = OutputVolume(path=fresh_path(tmp, "converge.json"), default=1.0)
        r2.set_absolute(99.0)
        check("an absolute value past the ceiling clamps the same as a "
              "relative one would", close(r2.current, 1.5))
        r2.set_absolute(1.5)
        for _ in range(3):
            r2.adjust(louder=True)     # already at the ceiling; must not overshoot
        check("nudging past an already-clamped ceiling doesn't move it",
              close(r2.current, 1.5))

        # -- persistence round-trip --------------------------------------------
        p3 = fresh_path(tmp, "roundtrip.json")
        r3 = OutputVolume(path=p3, default=1.0)
        r3.adjust(louder=True)
        r3.adjust(louder=True)
        written = r3.current
        check("a change is written to disk immediately, not on close",
              os.path.exists(p3))
        with open(p3) as fh:
            on_disk = json.load(fh)
        check("the persisted value matches what was set",
              close(float(on_disk["volume"]), written), f"{on_disk!r}")

        # A NEW instance against the same path is the actual test: this is
        # the "survives a restart" claim, not just "wrote a file".
        r3b = OutputVolume(path=p3, default=1.0)
        check("a fresh instance against the same path loads the persisted "
              "value, not the default",
              close(r3b.current, written), f"got {r3b.current}")

        # -- reset also persists — "normal" has to survive a restart too ------
        r3b.reset()
        r3c = OutputVolume(path=p3, default=1.0)
        check("reset is itself persisted",
              close(r3c.current, 1.0), f"got {r3c.current}")

        # -- degraded paths never crash and never wedge a session -------------
        p4 = fresh_path(tmp, "corrupt.json")
        with open(p4, "w") as fh:
            fh.write("{not json")
        r4 = OutputVolume(path=p4, default=1.0)
        check("a corrupt file falls back to the default rather than raising",
              close(r4.current, 1.0))

        missing = os.path.join(tmp, "does", "not", "exist.json")
        r5 = OutputVolume(path=missing, default=1.0)
        check("a missing parent directory falls back to the default on load",
              close(r5.current, 1.0))
        r5.adjust(louder=True)
        check("...and the write that follows creates the directory rather "
              "than raising",
              os.path.exists(missing))

        # -- an empty path means 'don't persist', not 'crash' ------------------
        r6 = OutputVolume(path="", default=1.0)
        r6.adjust(louder=True)
        check("an empty path is a valid no-op sink for persistence",
              close(r6.current, 1.1))

    finally:
        CFG.OUTPUT_VOLUME = saved_default
        CFG.OUTPUT_VOLUME_MIN, CFG.OUTPUT_VOLUME_MAX, CFG.OUTPUT_VOLUME_STEP = (
            saved_min, saved_max, saved_step)

    print()
    if all(_results):
        print(f"  \033[1moutput volume: {len(_results)} checks\033[0m")
        return 0
    print(f"  \033[31m{_results.count(False)} of {len(_results)} checks failed\033[0m")
    return 1


if __name__ == "__main__":
    sys.exit(main())
