#!/usr/bin/env python3
"""R findings B/C — `vori.platform.windows.login_console`, the one
deliberately visible console vori ever opens.

A real Windows box found the bug this file pins: a bare
`subprocess.Popen` of the CLI's own login command still gets a console
auto-allocated by Windows (a windowless parent's child that writes to one
gets one whether asked for or not) — but with no title and no banner, it
reads as broken, not as "sign in here". `open_login_console` fixes that
with one deliberate, titled, bannered console — and CREATE_NEW_CONSOLE is
the one place in the whole codebase that asks for a visible window rather
than hiding one.

    python scripts/test_login_console.py
"""
from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.platform.windows import login_console  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


def main() -> int:
    print("\n\033[1mlogin_console.py — the one visible console (R findings B/C)\033[0m\n")
    real_popen = login_console.subprocess.Popen

    try:
        print("no login command known")
        ok, why = login_console.open_login_console("Kiro CLI", [])
        check(not ok and "Kiro CLI" in why,
              "refuses plainly rather than opening an empty console", why)

        print("\nopening the console")
        calls: list[tuple] = []

        def fake_popen(argv, **kw):
            calls.append((argv, kw))
            return object()

        login_console.subprocess.Popen = fake_popen
        ok, why = login_console.open_login_console(
            "Claude Code", ["claude", "auth", "login"])
        check(ok, "reports success once the console is asked for", why)
        check(len(calls) == 1, "Popen is called exactly once", str(calls))
        argv, kw = calls[0]
        check(argv[0] == "cmd.exe" and argv[1] == "/c",
              "runs through cmd.exe /c, not a bare exec", str(argv))
        script = argv[2]
        check("claude auth login" in script,
              "the CLI's own login command is in the script, verbatim", script)
        check("title Claude Code sign-in" in script,
              "the console is titled, unlike the bare one a real box found", script)
        check("Claude Code" in script and "Ginu never sees" in script,
              "a one-line banner says what it is and what Ginu does not do",
              script)
        check(kw.get("creationflags") == 0x00000010,
              "CREATE_NEW_CONSOLE (0x00000010) — the one deliberate exception to a "
              "windowless child process", str(kw))

        print("\nquoting an argument that needs it")
        calls.clear()
        login_console.open_login_console(
            "A CLI", ["a cli", "--flag", 'has "quotes"'])
        script = calls[0][0][2]
        check('"a cli"' in script, "a space forces quoting", script)
        check('--flag' in script and '"--flag"' not in script,
              "a plain word is left unquoted", script)
        check('"has ""quotes"""' in script,
              "an embedded quote is doubled, cmd.exe's own escape", script)

        print("\na console that fails to open")
        def boom(argv, **kw):
            raise OSError("CreateProcess failed")
        login_console.subprocess.Popen = boom
        ok, why = login_console.open_login_console(
            "Claude Code", ["claude", "auth", "login"])
        check(not ok and "CreateProcess failed" in why,
              "a failure to spawn reports a plain reason, never a crash", why)
    finally:
        login_console.subprocess.Popen = real_popen

    print(f"\n  {len(FAILS)} failures" if FAILS else "\n  ALL PASS")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
