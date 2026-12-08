#!/usr/bin/env python3
"""The Linux Terminal exposes the three pty primitives ShellManager forks onto.

`vori.shell.host.attach` resolves the Terminal service and calls
`openpty`, `set_winsize`, `set_controlling_tty` on it (the Mac's
darwin/terminal.py has them). LinuxTerminal had none, so every shell attach
on Linux died with "'LinuxTerminal' object has no attribute 'openpty'"
(platform-ci, test_shell_manager / test_shell_verbs / test_shell_status).
Real pty calls, so it runs on any POSIX box.

Run:  python scripts/test_linux_terminal_pty.py
"""
from __future__ import annotations

import fcntl
import os
import struct
import sys
import termios

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.platform.linux import terminal  # noqa: E402

bad = 0


def check(name, ok, detail=""):
    global bad
    print(("  ok  " if ok else "FAIL  ") + name + ("" if ok else f"  {detail}"))
    bad += not ok


t = terminal.LinuxTerminal(preflight=lambda: None, manager_factory=lambda: None)
for prim in ("openpty", "set_winsize", "set_controlling_tty"):
    check(f"LinuxTerminal has {prim}", callable(getattr(t, prim, None)))

if callable(getattr(t, "openpty", None)) and callable(getattr(t, "set_winsize", None)):
    master, slave = t.openpty()
    try:
        t.set_winsize(slave, 132, 41)
        rows, cols, _, _ = struct.unpack(
            "HHHH", fcntl.ioctl(slave, termios.TIOCGWINSZ, b"\0" * 8))
        check("set_winsize sizes the pty before anything execs",
              (cols, rows) == (132, 41), (cols, rows))
    finally:
        os.close(master)
        os.close(slave)

sys.exit(1 if bad else 0)
