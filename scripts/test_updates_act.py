#!/usr/bin/env python3
"""The on-demand check act (§2.5).

`register_act`'s own docstring says a handler "runs on the connection's
reader thread — must be quick or hand off", and a five-second network read
is not quick. So the test that matters is the timing one: the act returns
while the check is still running, and the answer arrives later on the
slice.

    python scripts/test_updates_act.py
"""

from __future__ import annotations

import pathlib
import sys
import threading
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori.state import runtime  # noqa: E402
from vori.updates import acts, check as chk, pen  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


class FakeServer:
    """Records what was registered. `register_act`'s contract is a name
    and a handler; nothing here needs a socket."""

    def __init__(self) -> None:
        self.acts: dict = {}

    def register_act(self, name, handler) -> None:
        self.acts[name] = handler


def main() -> int:
    print("\n\033[1mthe update_check act (§2.5)\033[0m\n")
    runtime.reset()
    pen.reset_for_tests()
    runtime.get()

    server = FakeServer()
    acts.register(server)
    check("update_check" in server.acts, "the act is registered as update_check")

    # It takes no params, and must not mind being handed none.
    handler = server.acts["update_check"]

    started = threading.Event()
    release = threading.Event()
    seen: dict = {}

    def slow_run(*, force=False, fetcher=None):
        seen["force"] = force
        started.set()
        release.wait(10)
        pen.note_result(latest="0.2.0", available=True,
                        checked_at="2026-09-22T09:31:00Z")
        return {"outcome": "started", "detail": "0.2.0 available"}

    real = chk.run_check
    chk.run_check = slow_run
    try:
        t0 = time.monotonic()
        ok, why = handler({})
        elapsed = time.monotonic() - t0
        check(ok, f"the act accepts the request ({why!r})")
        check(elapsed < 1.0,
              f"…and returns off the request thread in {elapsed:.3f}s")
        check(started.wait(5), "…while the check runs on its own thread")
        check(seen.get("force") is True,
              "…as a user-initiated check, force=True")
        check(pen.view().get("latest") == "",
              "the slice has not moved yet — the ack is not the answer")

        # A second press while one is in flight.
        ok2, why2 = handler({})
        check(ok2 is False and "already" in why2,
              "a second press is refused in words, not queued")

        release.set()
        for _ in range(100):
            if pen.view().get("latest") == "0.2.0":
                break
            time.sleep(0.05)
        check(pen.view().get("latest") == "0.2.0",
              "…and the slice is pushed when the check resolves")
        for _ in range(100):
            if not acts.in_flight():
                break
            time.sleep(0.05)
        check(not acts.in_flight(),
              "the in-flight flag clears, so the next press is accepted")

        # And it clears even when the check blows up — a stuck flag would
        # make the button dead for the rest of the session.
        def explode(*, force=False, fetcher=None):
            raise RuntimeError("boom")
        chk.run_check = explode
        handler({})
        for _ in range(100):
            if not acts.in_flight():
                break
            time.sleep(0.05)
        check(not acts.in_flight(),
              "…and clears after a check that raised, not just one that ran")
        check("unexpectedly" in (pen.view().get("check_error") or ""),
              "…and the person is told, rather than a traceback on stderr")
    finally:
        chk.run_check = real

    pen.reset_for_tests()
    runtime.reset()
    CFG.STATE_STORE = False
    n = 11
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
