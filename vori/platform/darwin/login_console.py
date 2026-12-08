"""A single, deliberately visible Terminal.app window for a CLI's own
install or sign-in — the Mac analogue of `platform/windows/login_console.py`
(see that module's docstring for why this needs to be visible, and left
entirely to the CLI's own flow, rather than run headlessly or through
vori's own tmux-backed Shell tab).
**Why not the Shell tab, which is what mac used before.** The Shell tab is
real and remote-reachable (the phone can see it too), which is right for a
sign-in reached *from inside a running conversation* — but on the
Prerequisites/Engine screens, before the vault has necessarily even booted,
`_shell`/`_registry` may not exist yet, and the old path degraded to a
plain sentence ("run `claude login` in a terminal to sign in") with no
window opening at all. On a machine with no other vori window open, that
reads as the button doing nothing (found on a real Mac test box) — the same
failure Windows' console exists to avoid. This module is the fix for Mac
specifically; Linux keeps the tmux-shell path (`vori/session.py`'s
`_cli_login`), which is not known to have this bug.

AppleScript's `do script` hands the command to a new Terminal window and
returns as soon as Terminal has started it — it does not wait for the
command to finish — so this never blocks, the same promise `windows.
login_console.open_login_console` makes.
"""
from __future__ import annotations

import shlex
import subprocess


def _applescript_string(text: str) -> str:
    """Escape `text` for embedding inside a double-quoted AppleScript
    string literal — backslash and the quote itself are the only two
    characters that mean anything there."""
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _open(label: str, command_line: str, banner: str) -> tuple[bool, str]:
    if not command_line:
        return False, f"no command known for {label!r}"
    script = f"echo {shlex.quote(banner)}; echo; {command_line}"
    applescript = (
        'tell application "Terminal"\n'
        f'  do script "{_applescript_string(script)}"\n'
        "  activate\n"
        "end tell"
    )
    try:
        subprocess.Popen(["osascript", "-e", applescript])
    except OSError as e:
        return False, f"could not open a terminal window: {e}"
    return True, f"opened a terminal for {label} — finish it there, then Re-check"


def open_console(label: str, command_line: str) -> tuple[bool, str]:
    """Open a new, visible Terminal.app window running an install command.
    Never blocks."""
    return _open(label, command_line,
                f"Installing {label} — Ginu never sees what happens here.")


def open_login_console(label: str, argv: list[str]) -> tuple[bool, str]:
    """Open a new, visible Terminal.app window running `argv` — a CLI's own
    sign-in. Never blocks.

    vori never reads or types into this window. What happens inside it,
    start to finish, belongs entirely to the CLI's own login flow — same
    contract as `windows.login_console.open_login_console`.
    """
    if not argv:
        return False, f"no sign-in command known for {label!r}"
    command_line = " ".join(shlex.quote(a) for a in argv)
    return _open(label, command_line,
                f"This window belongs to {label}'s own sign-in -- Ginu "
                f"never sees what you type here or the token it gives back.")
