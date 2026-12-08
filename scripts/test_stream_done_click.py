#!/usr/bin/env python3
"""A click on the Work register's remove control closes the one row it names,
attributed to the user — never the session's judgement, never "the active
stream" when the name is blank.

Run:  python scripts/test_stream_done_click.py
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

FAILED = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    from vori import work as work_mod
    from vori.state.registry import HandlerError, Registry

    calls: list[tuple] = []

    def stream_done(name, why="", judgement=False, actor="vori"):
        calls.append((name, judgement, actor))
        return {"ok": True, "slug": name, "judgement": judgement, "actor": actor}

    reg = Registry()
    work_mod.register(reg, work=None, stream_done=stream_done)  # type: ignore[arg-type]

    reg.run_command("stream_done", {"name": " beach "})
    check("the click closes exactly the named row", len(calls) == 1 and calls[0][0] == "beach", calls)
    check("…as the user, not the session's judgement",
          calls[0][1] is False and calls[0][2] == "user", calls)
    for blank in ("", "   "):
        before = len(calls)
        try:
            reg.run_command("stream_done", {"name": blank})
            refused = False
        except HandlerError:
            refused = True
        check(f"a blank name ({blank!r}) refuses and closes nothing", refused and len(calls) == before)
    return FAILED


def test_stream_done_click() -> None:
    assert main() == 0


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
