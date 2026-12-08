"""Keep awake — Windows, `SetThreadExecutionState` (§1.2).

One flag on the calling thread, held or not held. It has the property
`wakelock.py`'s docstring asks of every target: the assertion dies with
the process by definition, because it lives on a thread the OS reclaims
the moment this process is gone — there is no child to leak and no
cleanup handler to forget.

The kernel32 call sits behind `_Kernel32Api`, built lazily inside
`available()`/`build()` so importing this module never touches
`ctypes.windll` — an attribute that raises `AttributeError` the instant
you look at it on anything that is not Windows, which is every machine
this module is unit-tested on.
"""
from __future__ import annotations

import sys
from typing import Protocol

from ...capability import Availability
from .. import services as S

id = "set_thread_execution_state"
service = S.KEEP_AWAKE

# SetThreadExecutionState flags (winnt.h). ES_CONTINUOUS alone releases
# every requirement this process previously asserted; OR'd with the other
# two it asserts them.
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002
_HOLD_FLAGS = ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED


class _Kernel32Api(Protocol):
    def set_thread_execution_state(self, flags: int) -> int: ...


def available() -> Availability:
    if sys.platform != "win32":
        return Availability.no(
            f"windows.keepawake only runs on Windows (this is {sys.platform})")
    try:
        _real_api()
    except Exception as e:
        return Availability.no(f"SetThreadExecutionState is not reachable: {e!r}")
    return Availability.yes()


def build() -> "WindowsKeepAwake":
    return WindowsKeepAwake(_real_api())


class WindowsKeepAwake:
    """§1.2: `hold()` means *ensure held*, not increment — the refcount by
    reason lives above the seam in `wakelock.WakeLock`, which calls this
    exactly like it calls `caffeinate` on macOS today."""

    id = id

    def __init__(self, api: _Kernel32Api):
        self._api = api
        self._held = False

    def hold(self) -> None:
        if self._set(_HOLD_FLAGS):
            self._held = True
            return
        self._held = False
        raise RuntimeError("SetThreadExecutionState refused the requested state")

    def drop(self) -> None:
        # Calling this whether or not we believe we are holding: an
        # assertion this process never actually held costs nothing to
        # release, and a caller that lost track must still be able to ask.
        self._set(ES_CONTINUOUS)
        self._held = False

    def _set(self, flags: int) -> bool:
        # SetThreadExecutionState returns the previous state on success,
        # and NULL (0) on failure (MSDN).
        return self._api.set_thread_execution_state(flags) != 0


def _real_api() -> _Kernel32Api:
    import ctypes

    kernel32 = ctypes.windll.kernel32  # AttributeError off Windows — the point

    class _Real:
        def set_thread_execution_state(self, flags: int) -> int:
            return kernel32.SetThreadExecutionState(flags)

    return _Real()
