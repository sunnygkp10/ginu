#!/usr/bin/env python3
"""R findings B/C, and macprereq — `VoiceSession._cli_login` picks its door
by platform.

Windows has no Terminal capability yet (`platform/windows/terminal.py`
declares it absent), so the tmux-shell path this act used everywhere else
has nothing to run on there — it used to fail quietly, or spawn a bare,
unlabelled console (a real box found both). This pins that fix: Windows
always goes through `windows.login_console.open_login_console`.
A second, later bug (macprereq, found on a real Mac test box):
mac fell through to the SAME tmux-shell path Linux uses, on the theory
that the shell rail is what renders on the phone — but before the vault
has necessarily booted (the Prerequisites/Engine screens), `_shell`/
`_registry` do not exist yet, and that path degrades to a plain sentence
with no window opening at all. On a machine with no other vori window
open, clicking "Sign in" there did nothing visible. mac now gets its own
visible Terminal.app window (`darwin.login_console`), same contract as
Windows' console; Linux is unchanged.

`_cli_login` only touches `self._registry`/`self._shell` on the Linux
path, so a bare `SimpleNamespace` stands in for the session here rather
than a real `VoiceSession` — the same trick `test_onboarding_
prereqs.py` uses to keep this fast and to the point.

    python scripts/test_cli_login.py
"""
from __future__ import annotations

import pathlib
import sys
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori import cli_discovery, session as session_mod           # noqa: E402
from vori.platform.darwin import login_console as mac_console    # noqa: E402
from vori.platform.windows import login_console as win_console   # noqa: E402

FAILS: list[str] = []
RESOLVED = "/usr/local/bin/claude"   # what the stub resolver below answers


def check(ok: bool, what: str, detail: str = "") -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


def main() -> int:
    print("\n\033[1m_cli_login — one door per platform (R findings B/C, macprereq)\033[0m\n")
    real_platform = session_mod.sys.platform
    real_login_argv = cli_discovery.login_argv
    real_cli = cli_discovery.cli
    real_resolve = cli_discovery.resolve_binary
    real_win_open = win_console.open_login_console
    real_mac_open = mac_console.open_login_console

    # Deterministic regardless of what is actually on this machine's own
    # PATH — "claude" resolves, everything else does not.
    cli_discovery.resolve_binary = lambda binary: (
        f"/usr/local/bin/{binary}" if binary == "claude" else None)
    cli_discovery.login_argv = lambda platform: (
        ["claude", "auth", "login"] if platform == "claude" else
        ["not-installed-cli", "login"] if platform == "notinstalled" else [])
    cli_discovery.cli = lambda platform: (
        SimpleNamespace(label="Claude Code") if platform == "claude" else
        SimpleNamespace(label="Not Installed CLI") if platform == "notinstalled" else None)

    try:
        print("no sign-in command known — refused before any platform check")
        fake = SimpleNamespace()
        ok, why = session_mod.VoiceSession._cli_login(fake, "nosuchcli")
        check(not ok and "nosuchcli" in why, "a plain refusal, no console and no shell", why)

        print("\na CLI that resolves to nothing on PATH — Install, not Sign in")
        for plat in ("win32", "darwin", "linux"):
            session_mod.sys.platform = plat
            fake = SimpleNamespace(_registry=None, _shell=None)
            ok, why = session_mod.VoiceSession._cli_login(fake, "notinstalled")
            check(not ok and "Not Installed CLI" in why and "Install" in why,
                  f"{plat}: says so, never opens anything, on a CLI vori "
                  f"cannot find on this machine", why)
        session_mod.sys.platform = real_platform

        print("\nWindows: always the visible console, never the tmux shell")
        session_mod.sys.platform = "win32"
        calls: list[tuple] = []
        win_console.open_login_console = lambda label, argv: (
            calls.append((label, argv)) or (True, f"opened a sign-in window for {label}"))
        # A shell layer present or not must never matter on Windows — the
        # console path never even looks at it.
        fake = SimpleNamespace(_registry=object(), _shell=object())
        ok, why = session_mod.VoiceSession._cli_login(fake, "claude")
        check(ok, "reports success through the console path", why)
        check(calls == [("Claude Code", [RESOLVED, "auth", "login"])],
              "the CLI's label reaches the console, with its sign-in argv and the "
              "binary as its resolved absolute path",
              str(calls))

        fake_no_shell = SimpleNamespace(_registry=None, _shell=None)
        calls.clear()
        ok, _why = session_mod.VoiceSession._cli_login(fake_no_shell, "claude")
        check(ok and calls, "no shell layer on Windows is irrelevant — still the console", str(calls))

        print("\nmac: its own visible Terminal window, never the tmux shell (macprereq)")
        session_mod.sys.platform = "darwin"
        calls.clear()
        mac_calls: list[tuple] = []
        mac_console.open_login_console = lambda label, argv: (
            mac_calls.append((label, argv)) or (True, f"opened a terminal for {label}"))
        fake_no_shell = SimpleNamespace(_registry=None, _shell=None)
        ok, why = session_mod.VoiceSession._cli_login(fake_no_shell, "claude")
        check(ok, "reports success through the mac console path even with no shell layer at all", why)
        check(mac_calls == [("Claude Code", [RESOLVED, "auth", "login"])],
              "the CLI's label reaches the mac console, with its sign-in argv and "
              "the binary as its resolved absolute path",
              str(mac_calls))
        check(not calls, "…and the Windows console is never touched from mac", str(calls))
        mac_calls.clear()

        print("\nLinux: the existing tmux-shell path, untouched")
        session_mod.sys.platform = "linux"
        calls.clear()
        fake_no_shell = SimpleNamespace(_registry=None, _shell=None)
        ok, why = session_mod.VoiceSession._cli_login(fake_no_shell, "claude")
        check(not ok and "claude auth login" in why,
              "on Linux, no shell layer says the command rather than "
              "opening a console it was never asked to", why)
        check(not calls and not mac_calls,
              "…and neither the Windows nor the mac console is ever touched here",
              str(calls) + str(mac_calls))
    finally:
        session_mod.sys.platform = real_platform
        cli_discovery.login_argv = real_login_argv
        cli_discovery.cli = real_cli
        cli_discovery.resolve_binary = real_resolve
        win_console.open_login_console = real_win_open
        mac_console.open_login_console = real_mac_open

    print(f"\n  {len(FAILS)} failures" if FAILS else "\n  ALL PASS")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
