#!/usr/bin/env python3
"""`capability.detect_target()` and `updates.check.platform_key()` under
Windows arch emulation.

`platform.machine()` answers for the *host* on Windows, not the running
process. Prism (arm64 Windows running our x64 build under emulation)
leaves `machine()` saying ``ARM64`` regardless, so `detect_target()` used
to look up `windows-arm64` and find no row — reading a machine whose
bundled x64 binaries would run perfectly as one with no implementations
at all. `windows_machine()` (capability.py) reads `sysconfig.get_platform()`
instead — the interpreter's own build target — which is what this process
can actually load, emulated or not.

Pinned here, against both consumers of the arch:

- emulated x64 process on an arm64 host -> `windows-x64` / `windows-x86_64`
- a native arm64 interpreter -> `windows-arm64` / `windows-aarch64`
  (ADR 0035: an arm64 machine must still read arm64, never default wider)
- mac and linux untouched (no Windows-only branch taken)

Run:  python scripts/test_capability_target_arch.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import capability as cap  # noqa: E402
from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori.updates import check as chk  # noqa: E402
from vori.platform import select as _psel  # noqa: E402
from vori.inference import select as _isel, roles as _roles  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


class _AsWindows:
    """`sys.platform == 'win32'` with a chosen `sysconfig.get_platform()`,
    restored on exit. Patches the real `sys` and `sysconfig` modules —
    `capability` and `updates.check` both do `import sys` / `import
    sysconfig as _sysconfig` at module scope, so this is what actually
    reaches their lookups."""

    def __init__(self, sysconfig_platform: str) -> None:
        self._sysconfig_platform = sysconfig_platform

    def __enter__(self):
        self._real_platform = sys.platform
        self._real_get_platform = cap._sysconfig.get_platform
        sys.platform = "win32"
        cap._sysconfig.get_platform = lambda: self._sysconfig_platform
        return self

    def __exit__(self, *a):
        sys.platform = self._real_platform
        cap._sysconfig.get_platform = self._real_get_platform


def main() -> int:
    print("\n\033[1mWindows arch detection under emulation\033[0m\n")

    # -- capability.detect_target() -----------------------------------
    with _AsWindows("win-amd64"):
        check("emulated x64 process on an arm64 host -> windows-x64",
              cap.detect_target() == ("windows", "x64"),
              cap.detect_target())

    with _AsWindows("win-arm64"):
        check("native arm64 interpreter -> windows-arm64 (ADR 0035: no "
              "wider default)",
              cap.detect_target() == ("windows", "arm64"),
              cap.detect_target())

    with _AsWindows("win-arm64"):
        check("target_key() is the selector key windows-arm64, which both "
              "tables carry a row for",
              cap.target_key() == "windows-arm64"
              and all("windows-arm64" in row for row in _psel.CANDIDATES.values())
              and "windows-arm64" in _isel.CANDIDATES[_roles.STT],
              cap.target_key())

    with _AsWindows("win32"):
        check("a 32-bit interpreter -> windows-x86, not the host's arch",
              cap.detect_target() == ("windows", "x86"),
              cap.detect_target())
        check("...and windows-x86 has no row in either table: refused, not widened",
              not any(cap.target_key() in row for row in _psel.CANDIDATES.values())
              and cap.target_key() not in _isel.CANDIDATES[_roles.STT],
              cap.target_key())

    check("mac/linux take no Windows-only branch: this machine's own "
          "target is unaffected",
          cap.detect_target() == (cap._OS.get(sys.platform, sys.platform),
                                   cap._ARCH.get(cap._platform.machine().lower(),
                                                  cap._platform.machine().lower())),
          cap.detect_target())

    # -- updates.check.platform_key() (same bug, its own arch spelling) --
    with _AsWindows("win-amd64"):
        check("update check: emulated x64 on an arm64 host -> "
              "windows-x86_64, the manifest's spelling",
              chk.platform_key() == "windows-x86_64", chk.platform_key())

    with _AsWindows("win-arm64"):
        check("update check: native arm64 -> windows-aarch64",
              chk.platform_key() == "windows-aarch64", chk.platform_key())

    n = len(_results)
    failed = n - sum(_results)
    print(f"\n  {n - failed}/{n} passed"
          + (f" — \033[31m{failed} FAILED\033[0m" if failed else "") + "\n")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
