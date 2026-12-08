"""A single, deliberately visible console window for a CLI's own sign-in
(R findings B/C) — the one exception to vori keeping its child processes
windowless everywhere else.
No ConPTY-backed shell tab exists on Windows yet (`terminal.py` declares
the Terminal capability absent in this release), so `_cli_login`'s usual
tmux-shell path has nowhere to run there. Signing in is still genuinely
interactive, so it needs somewhere the user can see and type into — this opens
one plain `cmd.exe` console running the CLI's own login command, titled
and with a one-line banner saying what it is. Found on a real box: a
bare `subprocess.Popen` of the login command alone still gets a console
auto-allocated (a windowless parent's child that writes to a console gets
one from Windows whether anyone asked for it or not) — but an unlabelled
one reads as broken, not as "sign in here".

vori never reads or types into this window. What happens inside it,
start to finish, belongs entirely to the CLI's own login flow.
"""
from __future__ import annotations

import subprocess

#: The real flag on Windows; the literal value everywhere else so this
#: module — and a test importing it on mac/Linux — never has to guard an
#: attribute that only exists on one platform.
CREATE_NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)


def _quote(part: str) -> str:
    """cmd.exe's own quoting: wrap in `"`, doubling any `"` inside, and
    only when a space, tab or quote makes it necessary — a bare word
    quoted for no reason is how a `/c` flag or a switch some CLI parses
    itself ends up broken instead of left alone."""
    if not part or any(c in part for c in ' \t"'):
        return '"' + part.replace('"', '""') + '"'
    return part


def _open(title: str, command_line: str, banner: str) -> tuple[bool, str]:
    if not command_line:
        return False, f"no command known for {title!r}"
    script = f"title {title} && echo {banner} && echo. && {command_line} && pause"
    try:
        subprocess.Popen(["cmd.exe", "/c", script],
                         creationflags=CREATE_NEW_CONSOLE)
    except OSError as e:
        return False, f"could not open a console window: {e}"
    return True, f"opened a window for {title} — finish it there, then Re-check"


def open_console(label: str, command_line: str) -> tuple[bool, str]:
    """Open a new, visible `cmd.exe` console running an install command.
    Never blocks."""
    banner = f"Installing {label} -- Ginu never sees what happens here."
    return _open(f"{label} install", command_line, banner)


def open_login_console(label: str, argv: list[str]) -> tuple[bool, str]:
    """Open a new, visible `cmd.exe` console running `argv`, titled and
    bannered for `label`. Never blocks — the window is left running once
    it starts, and this returns as soon as it does."""
    if not argv:
        return False, f"no sign-in command known for {label!r}"
    command_line = " ".join(_quote(a) for a in argv)
    banner = (f"This window belongs to {label}'s own sign-in -- "
              f"Ginu never sees what you type here or the token it gives back.")
    return _open(f"{label} sign-in", command_line, banner)
