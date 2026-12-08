"""One gate for `import sounddevice`, because sounddevice picks its bundled
PortAudio DLL by asking `platform.machine()` which CPU it is running on, and
on Windows that answer is the *host* CPU, not the process's. Under Prism (an
ARM64 Surface running vori's x64 build under emulation), `platform.machine()`
still says ``ARM64`` even though the interpreter itself can only load x64
code — sounddevice 0.5.5 (`sounddevice.py` lines ~77-85, pinned in
requirements-windows.txt) reads that and loads
`_sounddevice_data/portaudio-binaries/libportaudioarm64.dll` into an x64
process, which fails to load (WinError 0x7e) and takes speech recognition
and every audio device with it.

`capability.windows_machine()` already solved the same read for target
detection (ADR 0035, `capability.detect_target`): it sources
`sysconfig.get_platform()` instead, which reports the interpreter's own
build target (`win-amd64`, `win-arm64`, `win32`) and is immune to Prism.
When that disagrees with `platform.machine()` in exactly the emulation
direction — the process is x64/x86 but the host claims arm64 — this module
patches `platform.machine` to answer the process's own arch for the single
call sounddevice.py makes during its (lazy, first-import-only) DLL
selection, then restores it immediately. sounddevice is never told to load
anything the process cannot run, and no other code ever observes the patch.

A native win-arm64 interpreter has `windows_machine() == "arm64"` already,
so the patch never fires there and it still gets the real arm64 DLL it
needs — the emulation check is the whole condition, not a blanket "never
trust machine() on Windows".

Every `import sounddevice` in this tree — and in any script the shipped
app runs — must go through `import_sounddevice()` instead of importing the
module directly, so this guard is the only place the Prism bug can be
reintroduced. `scripts/test_seam_imports.py`-style enforcement lives in
`scripts/test_sounddevice_windows_arch.py`.
"""
from __future__ import annotations

import ctypes.util as _ctypes_util
import platform as _platform
import sys
from pathlib import Path

__all__ = ["import_sounddevice", "vendored_portaudio"]

#: Where `runtime_tree.bundle_linux_portaudio` puts the PortAudio the Linux
#: tree carries, relative to the interpreter's prefix. A clean Ubuntu
#: desktop has no `libportaudio2` and sounddevice's Linux wheel bundles
#: none, so without this the app has neither ears nor voice.
_VENDORED_PORTAUDIO = ("lib", "libportaudio.so.2")


def vendored_portaudio() -> Path | None:
    """The PortAudio shipped inside the Linux runtime tree, if this is one."""
    if not sys.platform.startswith("linux"):
        return None
    for prefix in (sys.prefix, sys.base_prefix):
        candidate = Path(prefix).joinpath(*_VENDORED_PORTAUDIO)
        if candidate.is_file():
            return candidate
    return None


def import_sounddevice():
    """Import and return the `sounddevice` module, Prism-safe on Windows
    and pointed at the tree's own PortAudio on Linux."""
    if sys.platform != "win32":
        bundled = vendored_portaudio()
        if bundled is None or "sounddevice" in sys.modules:
            import sounddevice as sd
            return sd
        # sounddevice resolves PortAudio once, at first import, through
        # `ctypes.util.find_library("portaudio")`, which on a box with no
        # PortAudio installed (and often no ldconfig/gcc) returns None.
        # Answer that one question with the vendored path, then put the
        # real function back.
        real_find = _ctypes_util.find_library
        _ctypes_util.find_library = (
            lambda name, _real=real_find: str(bundled) if name == "portaudio" else _real(name))
        try:
            import sounddevice as sd
        finally:
            _ctypes_util.find_library = real_find
        return sd

    from ..capability import windows_machine

    process_arch = windows_machine().lower()
    host_claims_arm = _platform.machine().lower() in ("arm64", "aarch64")
    emulated = process_arch != "arm64" and host_claims_arm

    if not emulated:
        import sounddevice as sd
        return sd

    # Any value outside ('arm64', 'aarch64') sends sounddevice down its
    # bitness-based branch instead — the exact string doesn't matter to
    # sounddevice.py, only that it stops reading as arm64 (see module
    # docstring). "x86" matches a real 32-bit process; everything else on
    # Windows is 64-bit and gets the same answer a native x64 host gives.
    spoofed = "x86" if process_arch == "x86" else "AMD64"
    real_machine = _platform.machine
    _platform.machine = lambda: spoofed
    try:
        import sounddevice as sd
    finally:
        _platform.machine = real_machine
    return sd
