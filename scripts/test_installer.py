#!/usr/bin/env python3
"""ON-7 addendum, extended by macprereq — `vori.onboarding.installer`, the
Prerequisites screen's own install actions for git and a supported CLI.

git stays Windows-only (`winget`) and headless — two checks here exist
because a real Windows box, not a spec, found the gap:

- winget's own silence was not enough for Git for Windows' Inno Setup
  installer — mid-install message boxes popped up unattended, and
  `run()` now double-checks with a direct `git --version` rather than
  trusting winget's exit code alone.
- Anthropic's own CLI installer drops `claude` in
  `%USERPROFILE%\\.local\\bin` and never touches PATH — the Windows visible
  path pre-writes that fix itself now, since there is no exit code left to
  hang it on (see `_run_visible`'s docstring).

A supported CLI's own install command (Claude, Codex, Gemini) is Mac and
Windows now, and always visible — a real terminal window opens and `run()`
returns the moment it does, never waiting for it to finish.

    python scripts/test_installer.py
"""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import tempfile

# The Mac install pre-writes the login-shell profile; never the real one.
os.environ["HOME"] = tempfile.mkdtemp(prefix="vori-installer-home-")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.onboarding import installer, pathprobe  # noqa: E402
from vori import winproc  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


class _Proc:
    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = ""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def main() -> int:
    print("\n\033[1minstaller.py — git via winget, the CLI via Anthropic's own script (ON-7 addendum)\033[0m\n")
    real_run = subprocess.run
    real_which = installer.shutil.which
    real_platform = installer.sys.platform
    real_refresh = pathprobe.refresh_environ
    real_ensure = pathprobe.ensure_user_path_has

    try:
        print("winget_available")
        installer.sys.platform = "win32"
        installer.shutil.which = lambda name: "/x/winget.exe" if name == "winget" else None
        check(installer.winget_available(), "true on Windows with winget on PATH")
        installer.shutil.which = lambda name: None
        check(not installer.winget_available(),
              "false on Windows with no winget — Windows Server, the licence carve-out")
        installer.sys.platform = "darwin"
        installer.shutil.which = lambda name: "/x/winget.exe" if name == "winget" else None
        check(not installer.winget_available(), "false off Windows even if something answers to the name")

        print("\nplan_for — git stays Windows-only, headless")
        installer.sys.platform = "darwin"
        check(installer.plan_for("git") is None, "mac never gets an automatic git install")

        installer.sys.platform = "win32"
        installer.shutil.which = lambda name: None
        check(installer.plan_for("git") is None,
              "Windows with no winget (Windows Server) degrades the same way for git")

        installer.shutil.which = lambda name: "/x/winget.exe" if name == "winget" else None
        git_plan = installer.plan_for("git")
        check(git_plan is not None, "git gets a plan once winget is there")
        check(not git_plan.visible, "git's plan is headless, never a visible terminal")
        check("--override" in git_plan.argv, "…and it overrides the installer's own silence")
        override = git_plan.argv[git_plan.argv.index("--override") + 1]
        check(all(flag in override for flag in
                  ("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-")),
              "…with the flags a real box needed (message boxes mid-install otherwise)",
              override)

        print("\nplan_for — a supported CLI's own install, Mac and Windows, always visible")
        for cli_id in ("claude", "codex", "gemini"):
            installer.sys.platform = "darwin"
            plan = installer.plan_for(cli_id)
            check(plan is not None and plan.visible and plan.shell_command,
                  f"mac gets a visible plan for {cli_id}", plan)
            installer.sys.platform = "win32"
            plan = installer.plan_for(cli_id)
            check(plan is not None and plan.visible and plan.shell_command,
                  f"Windows gets a visible plan for {cli_id} too — no winget needed", plan)
            installer.sys.platform = "linux"
            plan = installer.plan_for(cli_id)
            check(plan is not None and not plan.visible and plan.argv and "sudo" not in " ".join(plan.argv),
                  f"Linux gets a hidden, sudo-free plan for {cli_id}", plan)
        check(installer.plan_for("nosuchcli") is None,
              "an unknown id is never a plan, on any platform")

        installer.sys.platform = "darwin"
        claude_plan = installer.plan_for("claude")
        check("install.sh" in claude_plan.shell_command and "curl" in claude_plan.shell_command,
              "mac's Claude install runs Anthropic's own shell script",
              claude_plan.shell_command)
        installer.sys.platform = "win32"
        claude_plan_win = installer.plan_for("claude")
        check("install.ps1" in claude_plan_win.shell_command,
              "Windows' Claude install still runs Anthropic's own script, "
              "just visibly now instead of headless", claude_plan_win.shell_command)
        for cli_id in ("codex", "gemini"):
            installer.sys.platform = "darwin"
            plan = installer.plan_for(cli_id)
            check(plan.shell_command == installer.CLI_INSTALL_COMMANDS[cli_id]["darwin"],
                  f"{cli_id}'s command is the one documented table entry, nothing invented",
                  plan.shell_command)
        # Back to the platform the git run() tests below assume — the loop
        # above deliberately visits mac/Windows/Linux in turn and would
        # otherwise leave this on whichever it checked last.
        installer.sys.platform = "win32"

        print("\nrun() — git: winget's exit code is not trusted alone")
        git_run_calls: list[tuple] = []
        def mock_run_git_probe(argv, **kw):
            git_run_calls.append((argv, kw))
            if argv[0] == "winget":
                return _Proc(0)
            else:
                return _Proc(1, "", "not found")
        installer.subprocess.run = mock_run_git_probe
        pathprobe.refresh_environ = lambda **kw: None
        ok, why = installer.run(git_plan)
        check(not ok, "exit 0 from winget but git still doesn't respond is NOT success", why)
        check("git" in why.lower(), "…and says so in the reason", why)
        check(all(kw.get("creationflags") == 0x08000000 for argv, kw in git_run_calls),
              "both subprocess.run calls pass creationflags=0x08000000", str(git_run_calls))

        git_run_calls.clear()
        def mock_run_git_ok(argv, **kw):
            git_run_calls.append((argv, kw))
            if argv[0] == "winget":
                return _Proc(0)
            else:
                return _Proc(0, "git version 2.43.0\n", "")
        installer.subprocess.run = mock_run_git_ok
        ok, why = installer.run(git_plan)
        check(ok, "exit 0 from winget AND a working git --version together are success", why)
        check(any(kw.get("creationflags") == 0x08000000 for argv, kw in git_run_calls),
              "successful git install also passes creationflags=0x08000000", str(git_run_calls))

        git_run_calls.clear()
        installer.subprocess.run = lambda argv, **kw: (
            git_run_calls.append((argv, kw)) or _Proc(1, "", "network error\nno candidates found"))
        ok, why = installer.run(git_plan)
        check(not ok and why == "no candidates found",
              "a real winget failure reports its own last line, not a generic message", why)

        print("\nrun() — git: the two ways a headless process never starts or never finishes")
        installer.sys.platform = "win32"
        installer.subprocess.run = lambda argv, **kw: (_ for _ in ()).throw(
            subprocess.TimeoutExpired(argv, installer.INSTALL_TIMEOUT_S))
        ok, why = installer.run(git_plan)
        check(not ok and "did not finish" in why, "a hung installer times out with a plain reason", why)

        installer.subprocess.run = lambda argv, **kw: (_ for _ in ()).throw(
            FileNotFoundError("winget not found"))
        ok, why = installer.run(git_plan)
        check(not ok and why, "a process that never starts still reports a reason, never a crash", why)

        print("\nrun() — a CLI's visible install opens a window and returns; never waits")
        from vori.platform.darwin import login_console as mac_console
        from vori.platform.windows import login_console as win_console
        real_mac_open_console = mac_console.open_console
        real_win_open_console = win_console.open_console

        console_calls: list[tuple] = []
        mac_console.open_console = lambda label, cmd: (
            console_calls.append(("mac", label, cmd)) or (True, f"opened a terminal for {label}"))
        win_console.open_console = lambda label, cmd: (
            console_calls.append(("win", label, cmd)) or (True, f"opened a window for {label}"))

        installer.sys.platform = "darwin"
        claude_plan = installer.plan_for("claude")
        ok, why = installer.run(claude_plan)
        check(ok, "opening the terminal is itself success — no exit code to wait for", why)
        check(console_calls == [("mac", "Claude Code", claude_plan.shell_command)],
              "mac routes through its own Terminal.app launcher, with the plan's exact command",
              str(console_calls))

        console_calls.clear()
        installer.sys.platform = "win32"
        fixed: list[str] = []
        pathprobe.ensure_user_path_has = lambda directory, **kw: fixed.append(directory) or True
        installer.os.environ["USERPROFILE"] = r"C:\Users\tester"
        ok, why = installer.run(claude_plan)
        check(ok, "Windows' Claude install still reports success once the window opens", why)
        check(console_calls == [("win", "Claude Code", claude_plan.shell_command)],
              "…through the Windows console launcher", str(console_calls))
        expected_dir = installer.os.path.join(r"C:\Users\tester", ".local", "bin")
        check(fixed == [expected_dir],
              "…and pre-writes HKCU's Path for the directory the script is about to use "
              "(there is no exit code left to hang this on)", str(fixed))

        installer.sys.platform = "linux"
        lp = installer.plan_for("claude")
        check(lp.argv == ["sh", "-c", "curl -fsSL https://claude.ai/install.sh | bash"],
              "Linux's Claude install is exactly Anthropic's one-line script", lp.argv)
        installer.sys.platform = "win32"
        console_calls.clear()
        fixed.clear()
        codex_plan = installer.plan_for("codex")
        ok, _why = installer.run(codex_plan)
        check(ok and not fixed,
              "Codex's install never touches the Claude-specific HKCU fix-up")
        del installer.os.environ["USERPROFILE"]

        print("\nrun() — a visible install that fails to open reports why, never crashes")
        win_console.open_console = lambda label, cmd: (False, "could not open a window: boom")
        ok, why = installer.run(claude_plan)
        check(not ok and "boom" in why, "the launcher's own reason reaches the screen", why)

        installer.sys.platform = "linux"
        ok, why = installer.run(installer.Plan("claude", shell_command="echo hi", visible=True))
        check(not ok and "no visible terminal" in why,
              "a visible plan run somewhere with no launcher refuses plainly, never crashes", why)

        mac_console.open_console = real_mac_open_console
        win_console.open_console = real_win_open_console
    finally:
        installer.subprocess.run = real_run
        installer.shutil.which = real_which
        installer.sys.platform = real_platform
        pathprobe.refresh_environ = real_refresh
        pathprobe.ensure_user_path_has = real_ensure
        installer.os.environ.pop("USERPROFILE", None)

    print(f"\n  {len(FAILS)} failures" if FAILS else "\n  ALL PASS")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
