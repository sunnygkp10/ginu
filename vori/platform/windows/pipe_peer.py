"""Who is on the other end of a named pipe -- Windows.

The ctypes calls live here, under `vori/platform/<os>/`, because the seam
lint (`scripts/check_seam_imports.py`, §1 q2) keeps OS-specific APIs out of
the modules above the seam; `vori.ipc.peer_pid` used to carry them inline.
"""
from __future__ import annotations


def client_pid(conn) -> int:
    """`GetNamedPipeClientProcessId` on the pipe's handle, `0` when it cannot
    be read (callers treat 0 as "unknown", never "safe"). Written blind --
    this has never run on a real Windows box -- and fenced by the caller so
    any failure is 0."""
    import ctypes
    from ctypes import wintypes
    inner = getattr(conn, "_conn", None)
    handle = getattr(inner, "_handle", None)
    if handle is None:
        return 0
    out = wintypes.ULONG(0)
    if not ctypes.windll.kernel32.GetNamedPipeClientProcessId(
            wintypes.HANDLE(handle), ctypes.byref(out)):
        return 0
    return int(out.value)
