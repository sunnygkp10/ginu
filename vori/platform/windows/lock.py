"""File lock — Windows, `msvcrt.locking` on a one-byte region (§1.2).

The same promise as Linux's `flock`: exclusive, non-blocking, held for the
process lifetime, gone if the process dies without unwinding — Windows
releases file locks itself when the handle that held them closes, which
happens automatically on process exit.

`msvcrt` only exists on Windows, so the lock/unlock calls sit behind
`_LockApi`, built lazily by `_real_api()`.
"""
from __future__ import annotations

import os
import sys
from typing import Protocol

from ...capability import Availability
from .. import services as S
from ..services import LockHeld

id = "msvcrt"
service = S.FILE_LOCK


class _LockApi(Protocol):
    def open_and_lock(self, path: str) -> int: ...
    def unlock_and_close(self, fd: int) -> None: ...


def available() -> Availability:
    if sys.platform != "win32":
        return Availability.no(
            f"windows.lock only runs on Windows (this is {sys.platform})")
    try:
        _real_api()
    except Exception as e:
        return Availability.no(f"msvcrt.locking is not reachable: {e!r}")
    return Availability.yes()


def build() -> "WindowsFileLock":
    return WindowsFileLock(_real_api())


class _Handle:
    def __init__(self, api: _LockApi, fd: int):
        self._api = api
        self._fd = fd

    def release(self) -> None:
        if self._fd is None:
            return
        self._api.unlock_and_close(self._fd)
        self._fd = None


class WindowsFileLock:
    id = id

    def __init__(self, api: _LockApi):
        self._api = api

    def acquire(self, path: str) -> _Handle:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        try:
            fd = self._api.open_and_lock(path)
        except OSError:
            raise LockHeld(f"another process holds the lock at {path}")
        return _Handle(self._api, fd)


def _real_api() -> _LockApi:
    import msvcrt

    class _Real:
        def open_and_lock(self, path: str) -> int:
            fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                # locking() needs at least one byte in the region it locks.
                if os.fstat(fd).st_size == 0:
                    os.write(fd, b"\0")
                    os.fsync(fd)
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError:
                os.close(fd)
                raise
            return fd

        def unlock_and_close(self, fd: int) -> None:
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            finally:
                os.close(fd)

    return _Real()
