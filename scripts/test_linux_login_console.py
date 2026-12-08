#!/usr/bin/env python3
"""L06 — `vori.platform.linux.login_console`: a clickable sign-in on Linux.

    python scripts/test_linux_login_console.py
"""
from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.platform.linux import login_console as lc  # noqa: E402

FAILS: list[str] = []
ARGV = ["/home/u/.local/bin/claude", "auth", "login"]
DISPLAY = {"DISPLAY": ":0"}


def check(ok: bool, what: str, detail: str = "") -> None:
    print(f"  {'ok' if ok else 'FAIL'}  {what}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


def run(have: set[str], *, env=DISPLAY, boom: set[str] = frozenset()):
    calls: list[list[str]] = []

    def which(name):
        return f"/usr/bin/{name}" if name in have else None

    def popen(argv, **kw):
        calls.append(argv)
        if pathlib_name(argv[0]) in boom:
            raise OSError("exec format error")
        return object()

    return lc.open_login_console("Claude Code", ARGV, which=which, popen=popen,
                                 environ=dict(env)), calls


def pathlib_name(p: str) -> str:
    return p.rsplit("/", 1)[-1]


def main() -> int:
    print("\nlinux login_console\n")
    expect_flag = {t: f for t, f in lc.TERMINALS}
    for term, flag in lc.TERMINALS:
        res, calls = run({term})
        check(res is not None and res[0] and len(calls) == 1,
              f"{term}: one window opened", str(res))
        if calls:
            a = calls[0]
            check(a[0] == f"/usr/bin/{term}" and tuple(a[1:1 + len(flag)]) == flag,
                  f"{term}: its own run-command flag {flag}", str(a))
            check(a[-3:] == ARGV, f"{term}: the login argv rides through untouched", str(a))

    res, calls = run({"xterm", "konsole"})
    check(pathlib_name(calls[0][0]) == "konsole", "first in the list wins (konsole before xterm)")

    res, calls = run(set())
    check(res is None and not calls, "no terminal found falls through (None)", str(res))

    res, calls = run({"xterm"}, env={})
    check(res is None and not calls, "no display falls through without trying", str(res))

    res, calls = run({"gnome-terminal", "xterm"}, boom={"gnome-terminal"})
    check(res is not None and res[0] and pathlib_name(calls[-1][0]) == "xterm"
          and len(calls) == 2, "a terminal that will not start falls through to the next", str(calls))

    res, calls = run({"xterm"}, boom={"xterm"})
    check(res is None, "every terminal failing falls through (None), no raise", str(res))

    res = lc.open_login_console("Claude Code", [], environ=dict(DISPLAY))
    check(res is not None and not res[0], "empty argv refuses plainly", str(res))

    # the wrapper really runs the command and survives odd arguments
    import subprocess
    out = subprocess.run(
        ["sh", "-c", lc._WRAPPER, "sh", "banner", "printf", "%s|", "a b", "c'd"],
        input="\n", capture_output=True, text=True, timeout=10).stdout
    check("a b|c'd|" in out and out.startswith("banner"),
          "wrapper keeps arguments intact and prints the banner first", out)

    print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
