#!/usr/bin/env python3
"""vori/eagerness.py's phrase parser — the mapping voice actually has to go
through, since the user will say "more patient", never "zero point six two".

The direction is the whole risk here: SMART_TURN_EAGERNESS reads backwards
from its name (config.py's own note on the field says so, and it has
already misled two diagnoses) — HIGHER waits longer / more patient, LOWER
commits sooner / more eager. Getting "less patient" or "less eager" wrong by
one sign is the bug this file exists to catch before it reaches a real
conversation.

Run:  .venv/bin/python scripts/test_eagerness.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import eagerness as eag  # noqa: E402

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    base = 0.8

    print("explicit numbers")
    check("a plain float", eag.parse("0.85", base) == 0.85)
    check("a bare percentage-ish number", eag.parse("85", base) == 0.85)
    check("an explicit percent sign", eag.parse("85%", base) == 0.85)
    check("clamps above MAX", eag.parse("0.99", base) == eag.MAX)
    check("clamps below MIN", eag.parse("0.1", base) == eag.MIN)
    check("a percent over 100 still clamps to MAX", eag.parse("150", base) == eag.MAX)

    print("\n  direction: 'more patient' must RAISE the value, not lower it")
    check("'more patient' raises",
          eag.parse("be more patient", base) > base,
          str(eag.parse("be more patient", base)))
    check("'patient' alone raises",
          eag.parse("patient", base) > base)
    check("'wait longer' raises", eag.parse("wait longer", base) > base)
    check("'stop cutting me off' raises",
          eag.parse("you keep cutting me off", base) > base)
    check("'stop interrupting' raises",
          eag.parse("stop interrupting me", base) > base)

    print("\n  direction: 'more eager' must LOWER the value")
    check("'more eager' lowers", eag.parse("be more eager", base) < base)
    check("'eager' alone lowers", eag.parse("eager", base) < base)
    check("'faster' lowers", eag.parse("respond faster", base) < base)
    check("'jump in sooner' lowers", eag.parse("jump in sooner", base) < base)

    print("\n  the inversion trap: 'less X' must flip X's own direction")
    check("'less patient' LOWERS (same direction as 'more eager')",
          eag.parse("less patient", base) < base,
          str(eag.parse("less patient", base)))
    check("'less eager' RAISES (same direction as 'more patient')",
          eag.parse("less eager", base) > base,
          str(eag.parse("less eager", base)))
    check("'less patient' and 'more eager' land on the same value",
          eag.parse("less patient", base) == eag.parse("more eager", base))
    check("'less eager' and 'more patient' land on the same value",
          eag.parse("less eager", base) == eag.parse("more patient", base))

    print("\n  intensity words scale the step")
    small = eag.parse("more patient", base) - base
    big = eag.parse("much more patient", base) - base
    tiny = eag.parse("slightly more patient", base) - base
    check("'much more' moves further than plain 'more'", big > small, f"{big} vs {small}")
    check("'slightly' moves less than plain", tiny < small, f"{tiny} vs {small}")

    print("\n  absolute anchors")
    check("'most patient' hits the ceiling", eag.parse("most patient", base) == eag.MAX)
    check("'most eager' hits the floor", eag.parse("most eager", base) == eag.MIN)
    check("'normal' returns the default", eag.parse("normal", base) == eag.DEFAULT)
    check("'reset' returns the default", eag.parse("reset", base) == eag.DEFAULT)

    print("\n  nonsense is refused, not guessed")
    try:
        eag.parse("purple elephant", base)
        check("an unrecognisable phrase raises", False)
    except ValueError as e:
        check("an unrecognisable phrase raises", True)
        check("...with a spoken-safe message naming both directions",
              "patient" in str(e) and "eager" in str(e), str(e))
    try:
        eag.parse("", base)
        check("empty text raises", False)
    except ValueError:
        check("empty text raises", True)

    print("\n  describe() round-trips sensibly")
    check("MAX describes as patient", "patient" in eag.describe(eag.MAX))
    check("MIN describes as eager", "eager" in eag.describe(eag.MIN))

    print(f"\n  {'all passed' if not FAILED else f'{FAILED} failed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
