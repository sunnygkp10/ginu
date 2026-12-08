"""A visible terminal window for a CLI's own sign-in on Linux.

Same contract as the Windows and macOS consoles: vori asks for one window
running the CLI's own login command and stands back. It never reads or types
into it. Linux has no single "open a terminal" call, so the first emulator
found among a fixed list is used, each with its own "run this command"
flag. The window stays open after the command so the result can be read.

`open_login_console` returns `None` when no window could be opened — no
display, no emulator found, or every one failed to start — and the caller
falls through to the tmux shell tab, then to the plain instruction. Nothing
here raises.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
from typing import Callable

log = logging.getLogger(__name__)

#: (binary, the flag that means "run the rest of argv as a command"). Order
#: is the order tried: the distribution's own choice first.
TERMINALS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("x-terminal-emulator", ("-e",)),
    ("gnome-terminal", ("--",)),
    ("konsole", ("-e",)),
    ("xfce4-terminal", ("-x",)),
    ("xterm", ("-e",)),
)

# One argv for every emulator: print a banner, run the command, wait for
# Enter. "$@" keeps every argument intact with no shell quoting of our own.
_WRAPPER = ('printf "%s\\n\\n" "$1"; shift; "$@"; '
            'printf "\\nPress Enter to close this window. "; read _')


def _has_display(environ: dict[str, str]) -> bool:
    return bool(environ.get("DISPLAY") or environ.get("WAYLAND_DISPLAY"))


def build_argv(terminal: str, flag: tuple[str, ...], label: str,
               argv: list[str]) -> list[str]:
    banner = (f"This window belongs to {label}'s own sign-in -- "
              f"Ginu never sees what you type here or the token it gives back.")
    return [terminal, *flag, "sh", "-c", _WRAPPER, "sh", banner, *argv]


def open_login_console(
    label: str, argv: list[str], *,
    which: Callable[[str], str | None] = shutil.which,
    popen: Callable[..., object] = subprocess.Popen,
    environ: dict[str, str] | None = None,
) -> tuple[bool, str] | None:
    if not argv:
        return False, f"no sign-in command known for {label!r}"
    env = os.environ if environ is None else environ
    if not _has_display(env):
        return None
    failed: list[str] = []
    for terminal, flag in TERMINALS:
        path = which(terminal)
        if not path:
            continue
        try:
            popen(build_argv(path, flag, label, argv),
                  stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError as e:
            failed.append(f"{terminal}: {e}")
            continue
        if failed:
            log.warning("terminals that would not start before %s did: %s",
                        terminal, "; ".join(failed))
        return True, (f"opened a terminal for {label} sign-in — finish it "
                      f"there, then press refresh status")
    if failed:
        log.warning("no terminal would start for sign-in: %s", "; ".join(failed))
    return None
