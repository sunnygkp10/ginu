"""Terminal — Linux, the existing tmux-backed `ShellManager` (§1.2).

POSIX has one answer to "a real pty for the built-in shell" regardless of
which POSIX it is: `vori.shell.tmux.preflight()` says whether tmux is
present and at or above the version floor, and `vori.shell.manager.
ShellManager` is the object the Shell area already drives. This module is
a thin candidate around both — the same pairing darwin's `terminal.py`
will wrap once T2.2 moves it (`services.Terminal`'s docstring says so
explicitly).

`preflight` and `manager_factory` are constructor parameters so the unit
tests drive `LinuxTerminal` against fakes and never spawn a real tmux
server — `build()` is the only place the real objects are wired in.
"""
from __future__ import annotations

import struct
import sys
from typing import Callable

try:
    import fcntl
    import pty
    import termios
except ImportError:                      # pragma: no cover -- not a POSIX build
    fcntl = pty = termios = None

from ...capability import Availability
from .. import services as S

id = "pty"
service = S.TERMINAL


def available() -> Availability:
    if sys.platform != "linux":
        return Availability.no(
            f"linux.terminal only runs on Linux (this is {sys.platform})")
    from vori.shell import tmux

    result = tmux.preflight()
    return Availability.yes() if result.ok else Availability.no(result.hint)


def build() -> "LinuxTerminal":
    from vori.shell import tmux
    from vori.shell.manager import ShellManager

    return LinuxTerminal(preflight=tmux.preflight, manager_factory=ShellManager)


class LinuxTerminal:
    id = id

    def __init__(self, preflight: Callable[[], object],
                 manager_factory: Callable[[], object]):
        self._preflight = preflight
        self._manager_factory = manager_factory
        self._manager: object | None = None

    def available(self) -> Availability:
        result = self._preflight()
        return Availability.yes() if result.ok else Availability.no(result.hint)

    def manager(self) -> object:
        if self._manager is None:
            self._manager = self._manager_factory()
        return self._manager

    # -- the primitives ShellManager forks onto -----------------------------
    #
    # `vori.shell.host.attach` resolves the Terminal service before it forks
    # and calls these three on the object it gets back, exactly as it does on
    # the Mac (darwin/terminal.py explains why they live behind the seam).
    # They were missing here, so on Linux every attach died with
    # "'LinuxTerminal' object has no attribute 'openpty'".

    def openpty(self) -> tuple[int, int]:
        """`(master, slave)`, opened so the pair can be sized before the
        child execs."""
        return pty.openpty()

    def set_winsize(self, fd: int, cols: int, rows: int) -> None:
        fcntl.ioctl(fd, termios.TIOCSWINSZ,
                    struct.pack("HHHH", rows, cols, 0, 0))

    def set_controlling_tty(self, fd: int) -> None:
        """Called in the child between `fork` and `exec`, after `setsid`:
        nothing here may import or allocate."""
        fcntl.ioctl(fd, termios.TIOCSCTTY, 0)
