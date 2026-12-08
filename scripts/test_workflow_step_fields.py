#!/usr/bin/env python3
"""The step fields the workflow redesign adds to the common envelope
(plan E2): `phase` is optional text, and `fail` is reserved as a boolean.

Run:  python scripts/test_workflow_step_fields.py
"""
from __future__ import annotations

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

FAILED = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def env(**step) -> dict:
    return {"slug": "w", "start": "a",
            "steps": [{"id": "a", "kind": "notify", "message": "hi", **step}]}


def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ["VORI_HOME"] = tmp
        from vori.extensions import workflow_validate as v

        print("\nphase")
        check("a step with no phase is clean", v.validate(env()).clean,
              v.validate(env()).all_messages())
        r = v.validate(env(phase="Phase 2"))
        check("a text phase is accepted", r.clean, r.all_messages())
        r = v.validate(env(phase=None))
        check("a null phase reads as no phase", r.clean, r.all_messages())
        r = v.validate(env(phase=2))
        check("a non-text phase is refused, naming the step",
              r.problems == ["step `a`.phase: must be text — a label such as `Phase 2`"],
              r.problems)

        print("\nfail")
        r = v.validate(env(fail=True))
        check("fail: true passes the type check (where it may go is the fan-out check's)",
              not any("must be true or false" in p for p in r.problems), r.problems)
        r = v.validate(env(fail="yes"))
        check("a non-boolean fail is refused, naming the step",
              r.problems == ["step `a`.fail: must be true or false"], r.problems)

    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
