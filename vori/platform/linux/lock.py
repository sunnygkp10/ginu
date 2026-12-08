"""File lock — Linux, POSIX `flock` (§1.2).

The same mechanism `storage/bootstrap._take_lock` already uses: exclusive,
non-blocking, held for the process lifetime, gone the instant the process
dies without unwinding — no separate release path needed for the crash
case. `fcntl` is POSIX and happens to work on this Mac too, so unlike the
Windows module this one is exercised through the real syscall in tests,
not a fake — the mechanism is identical to what Linux does with it.
"""
from __future__ import annotations

import fcntl
import os
import sys

from ...capability import Availability
from .. import services as S
from ..services import LockHeld

id = "flock"
service = S.FILE_LOCK


def available() -> Availability:
    if sys.platform != "linux":
        return Availability.no(
            f"linux.lock only runs on Linux (this is {sys.platform})")
    return Availability.yes()


def build() -> "LinuxFileLock":
    return LinuxFileLock()


class _Handle:
    def __init__(self, fd: int):
        self._fd = fd

    def release(self) -> None:
        if self._fd is None:
            return
        try:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
        finally:
            os.close(self._fd)
            self._fd = None


class LinuxFileLock:
    id = id

    def acquire(self, path: str) -> _Handle:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise LockHeld(f"another process holds the lock at {path}")
        return _Handle(fd)
