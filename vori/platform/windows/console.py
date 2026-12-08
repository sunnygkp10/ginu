"""Console output detection — Windows: check if stdout has a live console buffer.

Uses GetConsoleMode to detect whether a Windows console buffer is attached,
enabling fallback to PlainTextOutput when prompt_toolkit's Win32Output would
crash with NoConsoleScreenBufferError.

`ctypes` and `msvcrt` are imported inside `is_available()` rather than at
module scope, so this module can be imported on any platform without
touching Windows-only libraries.
"""
from __future__ import annotations

import sys


def is_available(stdout=None) -> bool:
    """Whether `stdout` is attached to a live Windows console buffer.

    GetConsoleMode rather than GetConsoleScreenBufferInfo — the same
    fact `Win32Output` discovers, checked here first instead of left to
    raise from inside it. Safe to call on any platform or with any stream:
    it answers False rather than raising when the Windows API isn't there
    to ask (non-Windows, or a `stdout` with no real file descriptor), which
    is exactly the answer that degrades rather than crashes.
    """
    stdout = stdout if stdout is not None else sys.stdout
    if stdout is None:
        return False
    try:
        import ctypes
        import msvcrt

        handle = msvcrt.get_osfhandle(stdout.fileno())
        mode = ctypes.c_uint32()
        return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))
    except Exception:
        return False
