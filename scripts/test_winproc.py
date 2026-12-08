#!/usr/bin/env python3
"""`vori.winproc` — the one flag every subprocess call site adds.

`creationflags()` is the whole module: `CREATE_NO_WINDOW` when
`sys.platform == "win32"`, `0` everywhere else. `sys.platform` is
monkeypatched rather than actually running on Windows — the point under
test is the branch, not the OS.

    python scripts/test_winproc.py
"""
from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori import winproc  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


def main() -> int:
    print("\n\033[1mwinproc.creationflags() (Windows: no visible console)\033[0m\n")
    real_platform = winproc.sys.platform

    try:
        winproc.sys.platform = "win32"
        got = winproc.creationflags()
        check(got == winproc.CREATE_NO_WINDOW == 0x08000000,
              "win32 gets CREATE_NO_WINDOW", repr(got))

        for other in ("darwin", "linux", "cygwin"):
            winproc.sys.platform = other
            got = winproc.creationflags()
            check(got == 0, f"{other} gets no flag (0)", repr(got))
    finally:
        winproc.sys.platform = real_platform

    if FAILS:
        print(f"\n{len(FAILS)} FAILED:")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("\nALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
