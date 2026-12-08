"""One vori per vault, enforced by the kernel: POSIX `flock`.

Non-blocking, always. A second vori must be told immediately that the
first one has the vault, not wait behind it — the caller's answer is a
refusal a supervisor can show, and a caller that blocked would look like a
hang.

`flock` rather than a pidfile because the guarantee wanted here is the one
a pidfile cannot give: the lock goes away when the process dies, however
it died, with nothing to unwind. A vori killed with `-9` leaves no stale
claim on the vault, and the next start is clean.

The lock is held for the process lifetime; `release()` exists for the test
that has to prove exclusion and for a tool that takes the vault for one
operation. Where the file lives, and the sentence the user reads when it
is held, are `storage/bootstrap.py`'s — the kernel's answer and vori's
wording stay separate things.
"""
from __future__ import annotations

import os

try:
    import fcntl
except ImportError:                      # pragma: no cover — not this target
    fcntl = None                         # `available()` is where that is said

from ...capability import Availability
from .. import services

id = "flock"
service = services.FILE_LOCK


def available() -> Availability:
    if fcntl is None:
        return Availability.no(
            "this build of Python has no fcntl, so the vault cannot be "
            "locked against a second Ginu")
    return Availability.yes()


def build() -> "Flock":
    return Flock()


class FlockHandle:
    """A held `flock`, and the fd it is held on.

    `fd` is public because the lock's whole mechanism is that fd staying
    open: `storage.BootReport` keeps it for the process lifetime, and the
    bootstrap test closes it to hand the vault to a second `start()`
    without unwinding a whole boot. A Windows handle will expose the same
    field over `msvcrt.locking`'s one-byte region (T2.3) — it is the
    handle's identity, not this implementation's leak.
    """

    def __init__(self, fd: int) -> None:
        self.fd: int | None = fd

    def release(self) -> None:
        """Unlock and close, at most once, whatever state the fd is in.

        Tolerant of a descriptor that has already gone: closing the fd is
        itself a complete release (the kernel drops the lock with the last
        reference), so a caller that did that directly has released the
        lock and must not be handed an `EBADF` for saying so twice.
        """
        fd, self.fd = self.fd, None
        if fd is None:
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass


class Flock:
    id = "flock"

    def acquire(self, path: str) -> FlockHandle:
        """Take the lock at `path`, or raise `services.LockHeld`.

        The file is created if it is not there; the *file* existing has
        never meant the lock is held, which is the other half of why this
        is not a pidfile.
        """
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            os.close(fd)
            raise services.LockHeld(
                f"another process holds the lock at {path}") from e
        return FlockHandle(fd)
