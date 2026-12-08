#!/usr/bin/env python3
"""Interrupting a Codex turn that already ended must be a no-op.

Beta report: speaking while no turn was running raised
`RuntimeError: Codex turn/interrupt: no active turn` out of the utterance
path. The turn can end between the bridge's check and Codex reading the
request, so the server's "no active turn" reply is the goal state, not an
error. Any other failure must still raise.

Run: python scripts/test_codex_interrupt_race.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def check(name: str, got, want=True) -> int:
    ok = got == want
    print(f"  {'ok' if ok else 'FAIL'}  {name}")
    if not ok:
        print(f"        got {got!r}, want {want!r}")
    return 0 if ok else 1


def bridge_replying(message):
    """A live-looking bridge mid-turn whose server answers with `message`."""
    from vori.codex_bridge import CodexBridge

    b = CodexBridge(on_text=lambda _t: None)
    b.session_id = "thr"
    b._turn_id = "turn-1"
    b._turn_done.clear()
    b.proc = type("P", (), {"poll": lambda self: None, "stdin": object()})()
    calls = []

    def request(method, params, timeout=30):
        calls.append(method)
        raise RuntimeError(f"Codex {method}: {message}")

    b._request = request
    return b, calls


def main() -> int:
    failed = 0
    b, calls = bridge_replying("no active turn")
    try:
        b.interrupt()
        raised = False
    except Exception:
        raised = True
    failed += check("interrupt sent to the server", calls, ["turn/interrupt"])
    failed += check("'no active turn' does not raise", raised, False)

    b, _ = bridge_replying("internal error")
    try:
        b.interrupt()
        raised = False
    except RuntimeError:
        raised = True
    failed += check("any other interrupt failure still raises", raised, True)

    b, calls = bridge_replying("no active turn")
    b._turn_done.set()
    b.interrupt()
    failed += check("a finished turn is not interrupted at all", calls, [])
    return failed


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="vori-codex-interrupt-") as tmp:
        os.environ["VORI_HOME"] = tmp
        raise SystemExit(main())
