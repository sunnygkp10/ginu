#!/usr/bin/env python3
"""A failed turn used to end in `is_error=True` and nothing else — no
result text, no subtype, no stderr — on every path that can set it: a
`result` event the CLI itself marks `is_error`, and the process dying mid-
turn with no `result` at all (a crash, an OOM kill, a kill from outside).
On Windows ARM64 neither the machine feed, the session log nor
`machine-*.jsonl` carried a single word of why, for either shape.

This checks that `Turn.error_detail` — and the `kind:"error"` row logged
alongside it — actually carries the CLI's own words (from the `result`
event's `subtype`/`terminal_reason`/`result` fields, or the exit code) plus
its recent stderr, with anything token-shaped in that stderr redacted
before it reaches a log.

Run: python scripts/test_cli_error_detail.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, got, want=True) -> None:
    global FAILED
    ok = got == want
    print(f"  {'ok' if ok else 'FAIL'}  {name}")
    if not ok:
        FAILED += 1
        print(f"        got {got!r}, want {want!r}")


_real_event = None


def _capture_events() -> list[tuple[str, str, int]]:
    global _real_event
    from vori import ui

    rows: list[tuple[str, str, int]] = []
    _real_event = ui.event
    ui.event = lambda kind, text, level=ui.NORMAL, **k: rows.append(
        (kind, text, level))
    return rows


def _restore_events() -> None:
    from vori import ui
    if _real_event is not None:
        ui.event = _real_event


def _bridge():
    from vori.cli_bridge import ClaudeBridge, Turn

    bridge = ClaudeBridge(on_text=lambda t: None)
    bridge._current = Turn(text_blocks=[], tool_calls=[], seq=7)
    bridge._turn_done.clear()
    return bridge


_FAKE_STDERR = [
    "Invalid API key: sk-ant-api03-not1234a5real6789key0123456789 "
    "· Please run /login",
    "retrying in 2s...",
]


def result_event_side() -> None:
    from vori import ui

    print("\n\033[1ma `result` event carrying is_error is not the whole "
          "story anymore\033[0m")
    bridge = _bridge()
    for line in _FAKE_STDERR:
        bridge._stderr_tail.put(line)
    rows = _capture_events()
    bridge._handle({
        "type": "result", "subtype": "success", "is_error": True,
        "terminal_reason": "api_error",
        "result": "API Error: 500 {\"type\":\"overloaded_error\"}",
        "usage": {},
    })
    _restore_events()

    turn = bridge._current
    check("the turn is marked failed", turn.is_error, True)
    detail = turn.error_detail
    check("...carrying the result event's own subtype",
          "terminal_reason=api_error" in detail, True)
    check("...and its result text", "overloaded_error" in detail, True)
    check("...and the CLI's own recent stderr",
          "Please run /login" in detail, True)
    check("...with anything token-shaped in that stderr redacted",
          "[redacted]" in detail and "not1234a5real6789key0123456789"
          not in detail, True)

    error_rows = [r for r in rows if r[0] == "error"]
    check("a kind:error row was logged", len(error_rows) >= 1, True)
    logged = error_rows[0]
    check("...naming the platform and turn", "claude turn 7" in logged[1], True)
    check("...on the MACHINE channel", ui.channel_of(logged[0]), ui.MACHINE)
    check("...at QUIET, so it survives whatever verbosity is set",
          logged[2], ui.QUIET)


def interrupted_is_not_an_error() -> None:
    print("\n\033[1man interrupt is not relabelled as a failure\033[0m")
    bridge = _bridge()
    bridge._handle({"type": "result", "subtype": "error_during_execution",
                    "is_error": True, "usage": {}})
    turn = bridge._current
    check("was_interrupted, not is_error", turn.was_interrupted, True)
    check("...and no error_detail was fabricated for it",
          turn.error_detail, "")


class _FakeProc:
    def __init__(self, code: int | None) -> None:
        self.stdout = iter([])   # immediate EOF
        self._code = code

    def poll(self):
        return self._code


def process_death_side() -> None:
    from vori import ui

    print("\n\033[1mthe process dying mid-turn, with no `result` at all"
          "\033[0m")
    bridge = _bridge()
    bridge.proc = _FakeProc(code=1)
    for line in _FAKE_STDERR:
        bridge._stderr_tail.put(line)
    rows = _capture_events()
    bridge._read_stdout()
    _restore_events()

    turn = bridge._current
    check("the in-flight turn is marked failed", turn.is_error, True)
    check("...naming the exit code", "code 1" in turn.error_detail, True)
    check("...and still carrying the stderr, redacted",
          "Please run /login" in turn.error_detail
          and "not1234a5real6789key0123456789" not in turn.error_detail,
          True)
    check("...and the bridge is idle again, so no waiter is stuck",
          bridge._turn_done.is_set(), True)
    error_rows = [r for r in rows if r[0] == "error"]
    check("a kind:error row was logged for the death too",
          any("died" in r[1] for r in error_rows), True)

    print("\n\033[1m...but a DELIBERATE stop() is not mistaken for a "
          "crash\033[0m")
    bridge = _bridge()
    bridge.proc = _FakeProc(code=0)
    bridge._stopping = True
    bridge._read_stdout()
    check("stop()-initiated shutdown never sets is_error",
          bridge._current.is_error, False)

    print("\n\033[1m...and a turn that already resulted is left alone\033["
          "0m")
    bridge = _bridge()
    bridge._current.resulted = True
    bridge._current.is_error = False
    bridge.proc = _FakeProc(code=1)
    bridge._read_stdout()
    check("a clean finish followed by EOF is not retroactively an error",
          bridge._current.is_error, False)


def main() -> int:
    result_event_side()
    interrupted_is_not_an_error()
    process_death_side()
    print(f"\n  {FAILED} failures" if FAILED else "\n  ALL PASS")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
