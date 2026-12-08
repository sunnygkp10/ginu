#!/usr/bin/env python3
"""`threadguard.guarded` and its four call sites (graceful-failure audit G7,
§1 #8): background threads whose only exit used to be "silently stop
existing" — `_outbound_loop` (session.py), `mouth._synth_loop`,
`state/relay.Relay._loop`, and `janitor.Janitor._loop`. Plus two other G7
fixes that are not about threads dying quietly at all:

  - `workers.Worker._await_turn` used to leave `_watching` stuck `True` on
    any exception, so `_send`'s "the standing waiter follows the new turn"
    branch never started a fresh one and the task stayed RUNNING forever
    with nobody watching it.
  - `permissions.PermissionGate.handle` used to leave a tool call parked
    forever if anything inside it raised — nobody ever called `_respond`.
  - `cli_bridge.ClaudeBridge.start()`'s `Popen` used to decode the CLI's
    stdout/stderr with the locale's default encoding, which on a non-UTF-8
    Windows locale could raise `UnicodeDecodeError` mid-turn and leave a
    turn "thinking" for the full timeout.

Run:  python scripts/test_threadguard.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-threadguard-"), "home")

from vori import threadguard                       # noqa: E402
from vori import ui                                 # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def part_threadguard_core() -> None:
    print("\n\033[1mthreadguard.guarded\033[0m")
    logged: list[str] = []
    orig_event = ui.event
    ui.event = lambda kind, text, level=None: logged.append(text)
    try:
        def boom() -> None:
            raise RuntimeError("the loop fell over")

        threadguard.guarded(boom, label="the test loop")
        check("a raising fn does not propagate", True)
        check("the failure is logged, naming the loop and the exception",
              any("the test loop" in t and "RuntimeError" in t
                  and "the loop fell over" in t for t in logged), logged)

        logged.clear()
        called: list[BaseException] = []
        threadguard.guarded(boom, label="the test loop",
                            on_error=called.append)
        check("on_error is called with the exception",
              len(called) == 1 and isinstance(called[0], RuntimeError))

        logged.clear()

        def boom2() -> None:
            raise RuntimeError("boom")

        def bad_handler(exc):
            raise ValueError("handler itself is broken")

        threadguard.guarded(boom2, label="loop", on_error=bad_handler)
        check("a broken on_error is itself swallowed, logged, never raised",
              any("own error handler failed" in t for t in logged), logged)

        logged.clear()
        ran = []
        threadguard.guarded(lambda: ran.append(1), label="clean loop")
        check("a clean fn runs normally and logs nothing",
              ran == [1] and not logged)

        raised = False
        try:
            threadguard.guarded(lambda: (_ for _ in ()).throw(SystemExit(0)),
                                label="x")
        except SystemExit:
            raised = True
        check("SystemExit is never swallowed", raised)
    finally:
        ui.event = orig_event


def part_outbound_loop_guarded() -> None:
    print("\n\033[1msession._outbound_loop is started through the guard\033[0m")
    from vori.config import CFG
    from vori.session import VoiceSession

    CFG.INCOGNITO = True
    CFG.WORKERS = False
    CFG.REMOTE = False
    CFG.STATE_STORE = False
    sess = VoiceSession(no_ears=True)

    def boom() -> None:
        raise RuntimeError("outbound loop bug")

    sess._outbound_loop = boom
    # The exact wiring `start()` uses (session.py's own
    # `threading.Thread(target=lambda: threadguard.guarded(...))` call),
    # driven directly rather than through the whole of `start()`, which
    # would also pull in the model loads.
    logged: list[str] = []
    orig_event = ui.event
    ui.event = lambda kind, text, level=None: logged.append(text)
    try:
        t = threading.Thread(
            target=lambda: threadguard.guarded(
                sess._outbound_loop, label="the outbound loop"),
            daemon=True, name="outbound")
        t.start()
        t.join(5)
        check("the thread ends instead of hanging", not t.is_alive())
        check("the death is named and logged",
              any("the outbound loop" in x and "outbound loop bug" in x
                  for x in logged), logged)
    finally:
        ui.event = orig_event


def part_wiring_present() -> None:
    """`part_outbound_loop_guarded` above proves `threadguard.guarded`
    behaves correctly when wired the way `session.py` wires it — but it
    reconstructs that wiring inline, so it would keep passing even if the
    real call site in `session.py` (or `mouth.py`, `state/relay.py`,
    `janitor.py`) were ever reverted to a bare `threading.Thread(target=
    self._loop, ...)`. Checked here directly, by source, the same way
    `scripts/test_commands.py` and others already check wiring that's
    impractical to drive end to end.
    """
    print("\n\033[1mthe four call sites actually use the guard\033[0m")
    import inspect
    from vori.janitor import Janitor
    from vori.mouth import Mouth
    from vori.session import VoiceSession
    from vori.state.relay import Relay

    checks = [
        ("session.VoiceSession.start", VoiceSession.start, "_outbound_loop"),
        ("mouth.Mouth.start", Mouth.start, "_synth_loop"),
        ("state.relay.Relay.__init__", Relay.__init__, "_loop"),
        ("janitor.Janitor.start", Janitor.start, "_loop"),
    ]
    for label, fn, target in checks:
        src = inspect.getsource(fn)
        check(f"{label} wires {target} through threadguard.guarded",
              "threadguard.guarded" in src and target in src)


def part_worker_watching_reset() -> None:
    print("\n\033[1mworkers.Worker._await_turn resets _watching on a "
          "crash\033[0m")
    from vori import workers

    w = workers.Worker.__new__(workers.Worker)
    w._turn_lock = threading.Lock()
    w._turn = object()
    w._watching = True
    w.rec = SimpleNamespace(label="w1")

    def boom() -> None:
        raise RuntimeError("judge_turn exploded")

    w._await_turn_loop = boom
    logged: list[str] = []
    orig_event = ui.event
    ui.event = lambda kind, text, level=None: logged.append(text)
    try:
        w._await_turn()      # must not raise
    finally:
        ui.event = orig_event
    check("_await_turn itself does not raise", True)
    check("_watching is reset to False so a new send spawns a waiter",
          w._watching is False)
    check("the crash is logged, naming the worker",
          any("w1" in t and "judge_turn exploded" in t for t in logged),
          logged)


def part_permission_gate_denies_on_crash() -> None:
    print("\n\033[1mpermissions.PermissionGate.handle denies instead of "
          "hanging when it raises\033[0m")
    from vori import permissions

    responses: list[tuple] = []
    gate = permissions.PermissionGate(
        respond=lambda rid, allow, msg, inp: responses.append(
            (rid, allow, msg)),
        workspace=os.getcwd())

    def boom(*a, **k):
        raise RuntimeError("classify blew up")

    gate._allowed_tool = boom
    gate.handle("req-1", "Bash", {"command": "echo hi"})
    check("handle() itself does not raise", True)
    check("exactly one response was sent for the request", len(responses) == 1)
    if responses:
        rid, allow, msg = responses[0]
        check("the request id matches", rid == "req-1")
        check("it is denied, not left open", allow is False)
        check("the reason names what happened",
              "classify blew up" in msg, msg)


def part_cli_bridge_encoding() -> None:
    print("\n\033[1mcli_bridge.ClaudeBridge.start() decodes as UTF-8, "
          "replacing bad bytes\033[0m")
    from vori import cli_bridge
    from vori.config import CFG

    captured_kwargs: dict = {}

    class FakeProc:
        stdin = None
        stdout = None
        stderr = None

        def poll(self):
            return None

    def fake_popen(argv, **kwargs):
        captured_kwargs.update(kwargs)
        return FakeProc()

    old_bin = CFG.CLAUDE_BIN
    CFG.CLAUDE_BIN = "/bin/echo"     # resolves; never actually run
    try:
        bridge = cli_bridge.ClaudeBridge(on_text=lambda t: None)
        with mock.patch("vori.cli_bridge.subprocess.Popen", fake_popen), \
             mock.patch.object(threading, "Thread") as thread_cls:
            thread_cls.return_value = SimpleNamespace(start=lambda: None)
            bridge.start()
    finally:
        CFG.CLAUDE_BIN = old_bin

    check("Popen is called with encoding='utf-8'",
          captured_kwargs.get("encoding") == "utf-8",
          repr(captured_kwargs.get("encoding")))
    check("...and errors='replace', not a strict decode that can raise "
          "mid-turn",
          captured_kwargs.get("errors") == "replace",
          repr(captured_kwargs.get("errors")))


def main() -> int:
    part_threadguard_core()
    part_outbound_loop_guarded()
    part_wiring_present()
    part_worker_watching_reset()
    part_permission_gate_denies_on_crash()
    part_cli_bridge_encoding()

    print()
    bad = _results.count(False)
    print(f"  {len(_results) - bad}/{len(_results)} passed\n")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
