#!/usr/bin/env python3
"""The updates slice's one pen (updates-and-distribution §2.2).
The claim-once rule is not a style note. `runtime.claim` raises on a
second claim, and a subsystem that swallows that raise comes up half
booted without saying so — Work. So the test that matters
here is the one that provokes the raise on purpose.

    python scripts/test_updates_pen.py
"""

from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori import __version__  # noqa: E402
from vori.state import runtime  # noqa: E402
from vori.state.bus import MILESTONE  # noqa: E402
from vori.updates import pen  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def main() -> int:
    print("\n\033[1mthe updates pen (§2.2)\033[0m\n")
    runtime.reset()
    pen.reset_for_tests()
    rt = runtime.get()
    events: list = []
    sub = rt.bus.subscribe("t", {MILESTONE}, events.append)

    # The claim is lazy — nothing has happened yet.
    check(rt._claimed.get("updates") is None,
          "importing the pen claims nothing")

    pen.note_auto_update(True)
    sub.drain()
    check(rt._claimed.get("updates") == "updates",
          "the first write claims the slice, once")
    check(pen.view()["current"] == __version__,
          "…and seeds `current` from vori.__version__")
    check(pen.view()["auto_update"] is True,
          "the write itself lands")
    check(pen.view()["available"] is False and pen.view()["latest"] == "",
          "the seed invents no answer about the network")
    check(any(e.slice == "updates" for e in events),
          "…and publishes a milestone on the updates slice")

    # The rule this module exists for.
    raised = ""
    try:
        rt.claim("updates", by="somebody-else")
    except RuntimeError as e:
        raised = str(e)
    check("already claimed" in raised, "a second claim on the pen raises")
    check("'updates'" in raised and "somebody-else" in raised,
          "…naming both the slice and the second claimant")

    # A successful check, then a user-initiated failure after it.
    pen.note_result(latest="0.2.0", available=True, notes="### Fixed\n",
                    pub_date="2026-09-22T09:14:03Z", size=806115220,
                    min_os="14.0", checked_at="2026-09-22T09:31:00Z",
                    dismissed="0.1.9")
    v = pen.view()
    check(v["latest"] == "0.2.0" and v["available"] is True
          and v["size"] == 806115220 and v["dismissed"] == "0.1.9",
          "a successful check writes the whole answer")

    pen.note_check_error("couldn't reach the update service")
    v = pen.view()
    check(v["check_error"] == "couldn't reach the update service",
          "a user-initiated failure sets check_error")
    check(v["latest"] == "0.2.0" and v["available"] is True,
          "…and never erases the update the last good check found")

    pen.note_result(latest="0.2.0", available=True,
                    checked_at="2026-09-22T10:00:00Z")
    check(pen.view()["check_error"] is None,
          "a later success clears the error")
    check(pen.view()["dismissed"] == "0.1.9",
          "…and dismissed=None leaves the dismissal alone")

    pen.note_stage("fetching")
    pen.note_stage("failed", "the signature did not verify")
    v = pen.view()
    check(v["stage"] == "failed"
          and v["stage_error"] == "the signature did not verify",
          "the stage seam carries its refusal in words")

    # Tests rebuild the runtime between files; the pen has to notice and
    # re-claim rather than write through a dead token.
    runtime.reset()
    rt2 = runtime.get()
    pen.note_dismissed("0.2.0")
    check(rt2._claimed.get("updates") == "updates",
          "a rebuilt runtime is re-claimed, not written through stale")
    check(pen.view()["dismissed"] == "0.2.0",
          "…and the write lands on the new runtime")

    # No runtime at all is a no-op, not a crash: a check can fire before
    # the state store exists.
    runtime.reset()
    CFG.STATE_STORE = False
    pen.reset_for_tests()
    ok = True
    try:
        pen.note_auto_update(False)
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"    raised: {e}")
    check(ok and pen.view() == {},
          "with no runtime the pen does nothing and raises nothing")

    pen.reset_for_tests()
    runtime.reset()
    n = 17
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
