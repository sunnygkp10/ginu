#!/usr/bin/env python3
"""A session loop that fails to start returns failure from open().

The audit found that when a remote session loop failed to start, open()
still returned success (ok=True), leaving the QR code showing but no way
to pair. The session lifecycle was not ended, and only a DEBUG line was
logged. This fixture tests that the fix catches the failure, ends the
lifecycle cleanly, and returns ok=False.

Run: python scripts/test_remote_loop_fails.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-remotefail-"), "home")

from vori.config import CFG
from vori.remote.controller import RemoteController
from vori.remote import log

CFG.REMOTE_LOG = True
CFG.INCOGNITO = False

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def main() -> int:
    # Set up a minimal controller for testing
    from vori.remote.lifecycle import RemoteLifecycle

    print("testing that a session loop failure returns ok=False from open()")

    # Create a controller with valid base URL
    controller = RemoteController(
        base_url="http://localhost:8765",
        secret_path=os.path.expanduser("~/.vori/remote-secret.json"))

    # Set up a test lifecycle and mock client
    controller._lifecycle = RemoteLifecycle()

    # Create a minimal mock client
    class MockClient:
        def open_session(self, token, passcode, duration):
            return None  # success
        def end_session(self):
            return None  # success

    controller._client = MockClient()

    # Monkey-patch _start_session_loop to fail
    def failing_start():
        raise RuntimeError("simulated session loop startup failure")
    controller._start_session_loop = failing_start

    result = controller.open(3600)

    check("open() returns ok=False when loop fails to start",
          not result.ok, f"got ok={result.ok}")
    check("open() provides an error message",
          bool(result.message), f"got: {result.message!r}")
    check("error message mentions the failure reason",
          "loop" in result.message.lower() or "failed" in result.message.lower(),
          f"got: {result.message!r}")

    # Check that the failure was logged to the remote log
    log_entries = log.read()
    session_loop_failures = [e for e in log_entries
                             if e.get("event") == "session_loop_start_failed"]
    check("session_loop_start_failed was logged",
          bool(session_loop_failures),
          f"log had {len(log_entries)} entries, none session_loop_start_failed")
    if session_loop_failures:
        entry = session_loop_failures[-1]
        check("failure log includes the error message",
              "simulated" in entry.get("error", "").lower(),
              f"got: {entry.get('error')!r}")

    # Check that the lifecycle is properly closed
    snap = controller.snapshot()
    check("lifecycle is not live after failure",
          not snap.live, f"live={snap.live}, peer_attached={snap.peer_attached}, "
                         f"wake_held={snap.wake_held}, loop_running={snap.loop_running}")

    print()
    bad = _results.count(False)
    print(f"  {len(_results) - bad}/{len(_results)} passed\n")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
