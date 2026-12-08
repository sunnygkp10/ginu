"""state/runtime.py — claim() vs share(), the bug class.

A second `claim()` of a slice someone already holds must raise, naming the
slice and both claimants (state/runtime.py's single-writer rule made
physical). A second *legitimate* writer — Work folding fields into
memmeta's memory_meta slice — must NOT raise: it calls `share()` and gets
the same Writer back, no contest.

    python scripts/test_state_runtime.py
"""

from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori.state import runtime  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def main() -> int:
    print("\n\033[1mclaim() vs share() (state/runtime.py)\033[0m\n")

    runtime.reset()
    rt = runtime.get()

    w1 = rt.claim("memory_meta", by="memmeta")
    check(w1 is not None, "the first claim succeeds")

    raised = None
    try:
        rt.claim("memory_meta", by="work")
    except RuntimeError as e:
        raised = e
    check(raised is not None, "a second claim of the same slice raises")
    msg = str(raised) if raised else ""
    check("memory_meta" in msg, "…naming the slice")
    check("memmeta" in msg, "…naming the first claimant")
    check("work" in msg, "…naming the second claimant")

    w2 = rt.share("memory_meta")
    check(w2 is w1, "share() hands back the SAME Writer — one pen, two callers")

    # share() doesn't care whether anyone has claimed the slice at all
    w3 = rt.share("projects")
    check(w3 is not None, "share() works even with no prior claim")
    w4 = rt.claim("projects", by="work")
    check(w4 is w3, "…and a later claim() gets the identical Writer back")

    runtime.reset()
    CFG.STATE_STORE = False
    n = 8
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
