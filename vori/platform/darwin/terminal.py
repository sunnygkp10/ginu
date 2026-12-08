"""A real pty for the built-in shell, and the tmux preflight in front of it.

Two things cross this seam, and it is worth saying why they are not one.

**`available()` and `manager()`** are the interface (`services.Terminal`).
`available()` answers before anything is opened, so the Shell surface can
say why it is empty — no tmux, a tmux under the version floor, no pty at
all — carrying `shell/tmux.Preflight`'s own `hint` verbatim rather than
re-deriving the sentence. `manager()` hands back
`vori.shell.manager.ShellManager`, which this seam deliberately does not
re-describe: restating five hundred lines of session, frame and repaint
contract here would create a second description of it that could drift,
and there is no second implementation to hold to it (Windows' answer is
`Absent`, FR-13).
It returns the **class**, not an instance. `ShellManager.__init__` claims
the `shells` state pen, and a pen is claimed exactly once — a second claim
raises, which is how Work half-booted. Building one here
would mean selecting the service was the same event as starting the Shell
subsystem, and selection happens at boot for reporting, before anything
has decided a shell will ever be opened.

**The three pty primitives** — `openpty`, `set_winsize`,
`set_controlling_tty` — are not in the Protocol, and are here because
`fcntl`, `pty` and `termios` cannot be above it. `ShellManager` keeps the
fork, the fds, the threads and every line of policy; what it hands down is
the three calls that name an OS API. A Windows ConPTY implementation
(deferred and unowned, §11) will need a different three, and the moment
someone takes that on is the moment to write the shape down — not before.
`ShellManager` resolves this object *before* it forks, because a child
between `fork` and `exec` must not import anything.
"""
from __future__ import annotations

import struct

try:
    import fcntl
    import pty
    import termios
except ImportError:                      # pragma: no cover — not this target
    fcntl = pty = termios = None         # `available()` is where that is said

from ...capability import Availability
from .. import services

id = "pty"
service = services.TERMINAL


def available() -> Availability:
    """Can this machine fork a pty at all.

    Not "is tmux installed" — that is the built object's `available()`,
    asked later and shown on the Shell screen. A machine with a pty and no
    tmux still *has* this implementation; it has an empty Shell surface
    with a sentence on it, which is a different thing from a target with
    no terminal service.
    """
    if pty is None or termios is None or fcntl is None:
        return Availability.no(
            "this build of Python has no pty, termios or fcntl")
    return Availability.yes()


def build() -> "PtyTerminal":
    return PtyTerminal()


class PtyTerminal:
    id = "pty"

    def available(self) -> Availability:
        from ...shell import tmux

        result = tmux.preflight()
        if result.ok:
            return Availability.yes()
        reason = (f"tmux {result.version} is below the version Ginu needs"
                  if result.present else "tmux is not installed")
        return Availability.no(reason, hint=result.hint)

    def manager(self) -> object:
        from ...shell.manager import ShellManager

        return ShellManager

    # -- the primitives ShellManager forks onto ---------------------------

    def openpty(self) -> tuple[int, int]:
        """`(master, slave)`. Opened rather than `pty.fork()`ed because the
        pair must be *sized* before the child execs: a window size arriving
        after tmux has drawn is the repaint bug `manager._do_attach` orders
        its steps to avoid."""
        return pty.openpty()

    def set_winsize(self, fd: int, cols: int, rows: int) -> None:
        fcntl.ioctl(fd, termios.TIOCSWINSZ,
                    struct.pack("HHHH", rows, cols, 0, 0))

    def set_controlling_tty(self, fd: int) -> None:
        """Make `fd` the controlling terminal of the calling process.

        Called in the child between `fork` and `exec`, after `setsid`.
        Nothing here imports, allocates or locks: this is the one method on
        the seam with that constraint, and it is why the object is resolved
        before the fork rather than looked up inside the child.
        """
        fcntl.ioctl(fd, termios.TIOCSCTTY, 0)
