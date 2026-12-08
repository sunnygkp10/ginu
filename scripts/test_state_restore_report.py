"""state/15 — the honest report: one line, worst news first, silence when clean.

    python scripts/test_state_restore_report.py
"""

from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.session import _restore_line  # noqa: E402
from vori.state.restore import RestoreReport  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def main() -> int:
    print("\n\033[1mthe honest report (state/15)\033[0m\n")

    rep = RestoreReport(found=True,
                        agents_dead=["auth", "tickets", "echo"])
    line = _restore_line(rep)
    check(line == "3 agents were running when I went down — none survived "
                  "(auth, tickets, echo).",
          f"the canonical line reads right: {line!r}")

    rep = RestoreReport(found=True, agents_dead=["echo"],
                        agents_running=["auth", "tickets"])
    line = _restore_line(rep)
    check("2 agents survived" in line and "(echo)" in line,
          f"mixed survival is stated plainly: {line!r}")

    rep = RestoreReport(found=True,
                        asks_died=[{"agent": "auth",
                                    "obj": "push to origin main"}])
    line = _restore_line(rep)
    check("permission ask died with the restart" in line
          and "'auth'" in line,
          f"a dead ask is a death notice, not a resurrection: {line!r}")

    check(RestoreReport(found=True).has_news is False,
          "a clean restart has no news — and therefore no line")

    n = 4
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
