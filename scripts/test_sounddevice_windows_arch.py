#!/usr/bin/env python3
"""`vori.platform._sounddevice.import_sounddevice()` under Prism.
The field bug (a Windows 11 ARM64 Surface running vori's x64
build): "speech recognition unavailable: cannot load library
...libportaudioarm64.dll: error 0x7e", then "no output device after 8
attempts", then "no microphone". Root cause, read straight out of
sounddevice 0.5.5 (`sounddevice.py` lines ~77-85, pinned in
requirements-windows.txt):

    if _platform.machine().lower() in ('arm64', 'aarch64'):
        _platform_suffix = 'arm64'
    else:
        _platform_suffix = _platform.architecture()[0]
    _libname = 'libportaudio' + _platform_suffix + '.dll'

`platform.machine()` answers for the *host* CPU on Windows, not the
process's — the same read `capability.windows_machine()`'s docstring
already worked out for target detection (ADR 0035). Under Prism, an x64
vori process on an ARM64 Surface still has `platform.machine() ==
'ARM64'`, so sounddevice loads the arm64 DLL into an x64 interpreter and
it fails to load.

Two things are pinned here:

1. `import_sounddevice()` patches `platform.machine` for the span of the
   import when, and only when, `capability.windows_machine()` (the arch
   this *process* can load) disagrees with `platform.machine()` in
   exactly the emulation direction — proven against a stand-in module that
   reproduces sounddevice's own branch (not the real compiled extension,
   which needs an actual PortAudio binary this offline suite has no
   access to on a Mac).
2. Nothing under `vori/` imports `sounddevice` directly except the guard
   itself — an AST walk, `scripts/check_seam_imports.py`-style, that
   fails the moment a new call site bypasses it and reintroduces the bug.

Run:  python scripts/test_sounddevice_windows_arch.py
"""
from __future__ import annotations

import ast
import importlib.abc
import importlib.util
import os
import pathlib
import platform as _platform
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import capability as cap  # noqa: E402
from vori.platform import _sounddevice as guard  # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
VORI_ROOT = REPO_ROOT / "vori"
GUARD_FILE = pathlib.Path("platform") / "_sounddevice.py"

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


# -- a stand-in for sounddevice.py's own DLL-name branch (0.5.5, ~77-85) ---
# Reduced to exactly the decision this bug lives in: real PortAudio is not
# on this Mac to dlopen, and that is not what's under test — only which
# name sounddevice *would* have asked for.
_FAKE_SOUNDDEVICE_SRC = """
import platform as _platform

if _platform.machine().lower() in ('arm64', 'aarch64'):
    _platform_suffix = 'arm64'
else:
    _platform_suffix = _platform.architecture()[0]
_libname = 'libportaudio' + _platform_suffix + '.dll'
"""


class _FakeSounddeviceLoader(importlib.abc.Loader):
    def create_module(self, spec):
        return None

    def exec_module(self, module: types.ModuleType) -> None:
        exec(compile(_FAKE_SOUNDDEVICE_SRC, "<fake sounddevice>", "exec"),
             module.__dict__)


class _FakeSounddeviceFinder(importlib.abc.MetaPathFinder):
    """Makes `import sounddevice` resolve to the stand-in above, and only
    that name — real `sounddevice` (which is installed in this dev venv)
    stays reachable for every other test that needs it."""

    def find_spec(self, name, path, target=None):
        if name != "sounddevice":
            return None
        return importlib.util.spec_from_loader(name, _FakeSounddeviceLoader())


class _AsWindowsArch:
    """`sys.platform == 'win32'`, a chosen `sysconfig.get_platform()`, and a
    chosen `platform.machine()` (the value Prism/a real host would report) —
    all three restored on exit. Also swaps in the fake `sounddevice` for the
    span of the block, so the DLL-name decision runs against fresh module
    execution every time rather than a cached real import."""

    def __init__(self, sysconfig_platform: str, host_machine: str) -> None:
        self._sysconfig_platform = sysconfig_platform
        self._host_machine = host_machine

    def __enter__(self):
        self._real_sys_platform = sys.platform
        self._real_get_platform = cap._sysconfig.get_platform
        self._real_machine = _platform.machine
        self._real_sd_module = sys.modules.pop("sounddevice", None)

        sys.platform = "win32"
        cap._sysconfig.get_platform = lambda: self._sysconfig_platform
        _platform.machine = lambda: self._host_machine
        sys.meta_path.insert(0, _FakeSounddeviceFinder())
        return self

    def __exit__(self, *a):
        sys.meta_path.pop(0)
        sys.modules.pop("sounddevice", None)
        if self._real_sd_module is not None:
            sys.modules["sounddevice"] = self._real_sd_module
        sys.platform = self._real_sys_platform
        cap._sysconfig.get_platform = self._real_get_platform
        _platform.machine = self._real_machine


def _dll_name(sysconfig_platform: str, host_machine: str) -> str:
    with _AsWindowsArch(sysconfig_platform, host_machine):
        sd = guard.import_sounddevice()
        return sd._libname


def main() -> int:
    print("\n\033[1msounddevice DLL selection under Prism\033[0m\n")

    # -- the field bug: x64 build, ARM64 host, unguarded reads arm64 -----
    name = _dll_name("win-amd64", "ARM64")
    check("emulated x64 process on an arm64 host -> NOT the arm64 DLL",
          "arm64" not in name.lower(), name)

    # -- native arm64 interpreter must still get the arm64 DLL -----------
    name = _dll_name("win-arm64", "ARM64")
    check("native arm64 interpreter -> the arm64 DLL (ADR 0035: no wider "
          "default)",
          name == "libportaudioarm64.dll", name)

    # -- a real x64 box, no emulation: nothing to guard against -----------
    name = _dll_name("win-amd64", "AMD64")
    check("real x64 host, no Prism -> NOT the arm64 DLL",
          "arm64" not in name.lower(), name)

    # -- 32-bit process emulated on an arm64 host -------------------------
    name = _dll_name("win32", "ARM64")
    check("emulated x86 process on an arm64 host -> NOT the arm64 DLL",
          "arm64" not in name.lower(), name)

    # -- no second `import sounddevice` anywhere under vori/ --------------
    violations: list[str] = []
    for path in sorted(VORI_ROOT.rglob("*.py")):
        rel = path.relative_to(VORI_ROOT)
        if rel == GUARD_FILE:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for n in names:
                if n == "sounddevice" or n.startswith("sounddevice."):
                    violations.append(f"{rel}:{node.lineno}")
    check("only vori/platform/_sounddevice.py imports sounddevice directly",
          not violations, ", ".join(violations))

    n = len(_results)
    failed = n - sum(_results)
    print(f"\n  {n - failed}/{n} passed"
          + (f" — \033[31m{failed} FAILED\033[0m" if failed else "") + "\n")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
