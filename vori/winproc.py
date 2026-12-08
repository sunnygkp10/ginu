"""One flag, added everywhere vori shells out, so Windows never flashes a
console.

A Windows child process opens its own console window unless told
otherwise. The desktop app has no console of its own (`vori-desktop`'s
`supervisor.rs` spawns the session with `CREATE_NO_WINDOW` for the same
reason) — every subprocess this package launches from inside that session
(git, npm, `ps`, the Claude CLI, a worker's own CLI) would otherwise pop a
black window titled after its own executable, visibly, every time it runs.

`subprocess.CREATE_NO_WINDOW` does not exist on macOS or Linux, so this
reads `sys.platform` directly rather than going through the platform
selection seam under `vori/platform/` (`select.py`'s module docstring):
that seam picks one implementation of a service per target, and there is
nothing to select here — every call site wants the same flag on Windows and
nothing anywhere else.
"""
from __future__ import annotations

import sys

#: Win32's own `CREATE_NO_WINDOW` process creation flag
#: (`processthreadsapi.h`), restated as a literal rather than read off
#: `subprocess.CREATE_NO_WINDOW` — that attribute exists only in a
#: `subprocess` module built for Windows, so referencing it here would make
#: this module unimportable everywhere else, and untestable by monkeypatching
#: `sys.platform` on a Mac or Linux CI box.
CREATE_NO_WINDOW = 0x08000000


def creationflags() -> int:
    """`CREATE_NO_WINDOW` on Windows, `0` everywhere else.

    `0` is a no-op `creationflags` value on every platform, so a call site
    can always pass `creationflags=winproc.creationflags()` rather than
    branching on `sys.platform` itself.
    """
    if sys.platform == "win32":
        return CREATE_NO_WINDOW
    return 0
