#!/usr/bin/env python3
"""ON-16's fresh-PATH gap — `vori.onboarding.pathprobe`.

A tool installed after vori started is not on the running process's
`os.environ["PATH"]` (inherited once, at spawn). `rebuild_windows_path` /
`rebuild_unix_path` re-derive PATH from the registry (faked here — no real
`winreg` needed to test this on macOS/Linux CI) or from well-known install
directories, and `refresh_environ` writes the result back into
`os.environ` so every lookup after it — `shutil.which`, a bare
`subprocess.run(["git", ...])` — sees the merged value with no restart.

    python scripts/test_pathprobe.py
"""
from __future__ import annotations

import os
import pathlib
import shutil
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.onboarding import pathprobe  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


def main() -> int:
    print("\n\033[1mfresh PATH after a mid-session install (ON-16)\033[0m\n")
    real_environ = dict(os.environ)
    tmp = tempfile.TemporaryDirectory()
    root = pathlib.Path(tmp.name)

    try:
        print("windows: registry PATH, freshly read")
        system_dir = root / "system-tool"
        user_dir = root / "user-tool"
        system_dir.mkdir()
        user_dir.mkdir()

        def fake_reader(hive: str, subkey: str) -> str:
            if hive == "HKEY_LOCAL_MACHINE":
                return f"{system_dir};%SystemRoot%"
            if hive == "HKEY_CURRENT_USER":
                return str(user_dir)
            raise AssertionError(f"unexpected hive {hive!r}")

        os.environ["SystemRoot"] = str(root / "windows")
        (root / "windows").mkdir()
        merged = pathprobe.rebuild_windows_path("", reader=fake_reader)
        parts = merged.split(";")
        check(str(system_dir) in parts, "the HKLM entry is on the merged PATH", merged)
        check(str(user_dir) in parts, "the HKCU entry is on the merged PATH", merged)
        check(str(root / "windows") in parts,
              "a %VAR% in the registry value is expanded", merged)

        print("\nwindows: a tool installed after this process started")
        git_cmd_dir = root / "Program Files" / "Git" / "cmd"
        git_cmd_dir.mkdir(parents=True)
        os.environ["ProgramFiles"] = str(root / "Program Files")
        os.environ["APPDATA"] = ""
        merged = pathprobe.rebuild_windows_path("", reader=lambda *a: "")
        check(str(git_cmd_dir) in merged.split(";"),
              "Git's own install directory is added even with an empty registry",
              merged)

        nodejs_dir = root / "Program Files" / "nodejs"
        npm_dir = root / "AppData" / "npm"
        nodejs_dir.mkdir()
        npm_dir.mkdir(parents=True)
        os.environ["APPDATA"] = str(root / "AppData")
        merged = pathprobe.rebuild_windows_path("", reader=lambda *a: "")
        check(str(nodejs_dir) in merged.split(";"), "…and nodejs's", merged)
        check(str(npm_dir) in merged.split(";"), "…and npm's global bin", merged)

        # ON-7 addendum, found on a real box: Anthropic's own installer
        # drops `claude` here and never touches PATH at all.
        local_bin_dir = root / "User" / ".local" / "bin"
        local_bin_dir.mkdir(parents=True)
        os.environ["USERPROFILE"] = str(root / "User")
        merged = pathprobe.rebuild_windows_path("", reader=lambda *a: "")
        check(str(local_bin_dir) in merged.split(";"),
              "…and the Claude CLI's own %USERPROFILE%\\.local\\bin", merged)
        os.environ["USERPROFILE"] = ""

        print("\nwindows: a directory that does not exist is never added")
        os.environ["ProgramFiles"] = str(root / "nothing-here")
        os.environ["APPDATA"] = ""
        merged = pathprobe.rebuild_windows_path("", reader=lambda *a: "")
        check(str(root / "nothing-here" / "Git" / "cmd") not in merged.split(";"),
              "a candidate that isn't a real directory is skipped", merged)

        print("\nwindows: no duplicate entries, case-insensitively")
        os.environ["APPDATA"] = str(root / "AppData")
        current = f"{git_cmd_dir}".upper()
        merged = pathprobe.rebuild_windows_path(current, reader=lambda *a: "")
        lowered = [p.lower() for p in merged.split(";")]
        check(lowered.count(str(git_cmd_dir).lower()) == 1,
              "the same directory in a different case is not duplicated", merged)

        print("\nunix: well-known install directories, when they exist")
        homebrew = root / "opt-homebrew-bin"
        local_bin = root / "home" / ".local" / "bin"
        local_bin.mkdir(parents=True)
        real_expanduser = os.path.expanduser
        real_which = shutil.which
        os.path.expanduser = lambda p: str(root / "home") if p == "~" else real_expanduser(p)
        shutil.which = lambda name: None  # no npm on this fake machine
        try:
            merged = pathprobe.rebuild_unix_path("/already/on/path")
        finally:
            os.path.expanduser = real_expanduser
            shutil.which = real_which
        parts = merged.split(":")
        check("/already/on/path" in parts, "the existing PATH is preserved", merged)
        check(str(local_bin) in parts, "~/.local/bin is added when it exists", merged)
        check(str(homebrew) not in parts,
              "a homebrew path that does not exist on this machine is skipped", merged)

        print("\nunix: npm's global prefix, when npm is reachable")
        npm_prefix = root / "custom-npm-prefix"
        npm_bin = npm_prefix / "bin"
        npm_bin.mkdir(parents=True)
        real_run = pathprobe.subprocess.run
        shutil.which = lambda name: "/usr/bin/npm" if name == "npm" else None
        pathprobe.subprocess.run = lambda *a, **kw: type(
            "R", (), {"returncode": 0, "stdout": f"{npm_prefix}\n"})()
        try:
            merged = pathprobe.rebuild_unix_path("")
        finally:
            shutil.which = real_which
            pathprobe.subprocess.run = real_run
        check(str(npm_bin) in merged.split(":"),
              "npm's own reported prefix/bin is added", merged)

        print("\nrefresh_environ writes os.environ in-process")
        os.environ["PATH"] = ""
        real_platform = sys.platform
        pathprobe.sys.platform = "linux"
        os.path.expanduser = lambda p: str(root / "home") if p == "~" else real_expanduser(p)
        shutil.which = lambda name: None
        try:
            returned = pathprobe.refresh_environ()
        finally:
            pathprobe.sys.platform = real_platform
            os.path.expanduser = real_expanduser
            shutil.which = real_which
        check(os.environ["PATH"] == returned,
              "the merged PATH is written back to os.environ", os.environ["PATH"])
        check(str(local_bin) in os.environ["PATH"].split(":"),
              "…and a caller that reads os.environ afterwards sees the new directory")

        print("\na tool findable only after refresh_environ")
        fresh_dir = root / "fresh-install"
        fresh_dir.mkdir()
        tool = fresh_dir / "sometool"
        tool.write_text("#!/bin/sh\n")
        tool.chmod(0o755)
        os.environ["PATH"] = "/does/not/have/it"
        before = shutil.which("sometool")
        os.environ["PATH"] = pathprobe._merge(
            [os.environ["PATH"]], [str(fresh_dir)], sep=":", case_insensitive=False)
        after = shutil.which("sometool")
        check(before is None, "before the refresh, a freshly-installed tool is not found")
        check(after == str(tool),
              "after merging its directory onto PATH, shutil.which finds it "
              "with no restart", str(after))

        print("\nensure_user_path_has (ON-7 addendum): HKCU's own Path,")
        print("  which the Claude CLI installer never touches on its own")
        writes: list[tuple[str, str, str]] = []

        def fake_writer(hive: str, subkey: str, value: str) -> None:
            writes.append((hive, subkey, value))

        cli_dir = str(root / "User" / ".local" / "bin")
        real_platform2 = pathprobe.sys.platform
        broadcasts = 0

        def fake_broadcaster() -> None:
            nonlocal broadcasts
            broadcasts += 1

        pathprobe.sys.platform = "win32"
        try:
            wrote = pathprobe.ensure_user_path_has(
                cli_dir, reader=lambda *a: r"C:\existing", writer=fake_writer,
                broadcaster=fake_broadcaster)
            check(wrote is True, "a missing directory gets added", str(writes))
            check(len(writes) == 1 and writes[0][0] == "HKEY_CURRENT_USER",
                  "…by writing HKCU, not HKLM", str(writes))
            check(writes[0][2] == rf"C:\existing;{cli_dir}",
                  "…appended after whatever was already there", writes[0][2])
            check(broadcasts == 1,
                  "…and other windows are told the environment changed "
                  "(WM_SETTINGCHANGE), so a NEW shell sees it without a logoff",
                  str(broadcasts))

            writes.clear()
            broadcasts = 0
            already = f"C:\\existing;{cli_dir.upper()}"
            wrote = pathprobe.ensure_user_path_has(
                cli_dir, reader=lambda *a: already, writer=fake_writer,
                broadcaster=fake_broadcaster)
            check(wrote is False and not writes,
                  "already present in a different case is a no-op, not a duplicate",
                  str(writes))
            check(broadcasts == 0,
                  "…and a no-op never broadcasts — nothing changed to announce",
                  str(broadcasts))

            print("\n  idempotent end-to-end: run it twice against the same "
                  "registry state")
            state = {"path": r"C:\existing"}

            def stateful_reader(hive: str, subkey: str) -> str:
                return state["path"]

            def stateful_writer(hive: str, subkey: str, value: str) -> None:
                state["path"] = value

            broadcasts = 0
            first = pathprobe.ensure_user_path_has(
                cli_dir, reader=stateful_reader, writer=stateful_writer,
                broadcaster=fake_broadcaster)
            second = pathprobe.ensure_user_path_has(
                cli_dir, reader=stateful_reader, writer=stateful_writer,
                broadcaster=fake_broadcaster)
            check((first, second) == (True, False),
                  "the first run writes, the second finds it already there",
                  str((first, second)))
            check(state["path"].split(";").count(cli_dir) == 1,
                  "…so the directory appears exactly once, never duplicated",
                  state["path"])
            check(broadcasts == 1,
                  "…and only the write broadcasts, not the no-op that follows it",
                  str(broadcasts))

            # No broadcaster override here on purpose: this exercises the
            # REAL default, `platform.windows.pathprobe.broadcast_
            # environment_change`, which reaches for `ctypes.windll` — absent
            # on this (non-Windows) test machine. It must swallow that itself
            # rather than let a missing Win32 API turn a successful PATH
            # write into a raised exception.
            other_dir = str(root / "User" / ".local" / "bin2")
            wrote_default = pathprobe.ensure_user_path_has(
                other_dir, reader=stateful_reader, writer=stateful_writer)
            check(wrote_default is True,
                  "the real default broadcaster never crashes the write, "
                  "even off Windows where its Win32 API doesn't exist")
        finally:
            pathprobe.sys.platform = real_platform2

        writes.clear()
        broadcasts = 0
        pathprobe.sys.platform = "darwin"
        try:
            wrote = pathprobe.ensure_user_path_has(
                cli_dir, reader=lambda *a: "", writer=fake_writer,
                broadcaster=fake_broadcaster)
            check(broadcasts == 0,
                  "off Windows this never broadcasts either — it never "
                  "gets past the platform check", str(broadcasts))
        finally:
            pathprobe.sys.platform = real_platform2
        check(wrote is False and not writes,
              "off Windows this never touches the registry at all", str(writes))
    finally:
        os.environ.clear()
        os.environ.update(real_environ)
        tmp.cleanup()

    print(f"\n  {len(FAILS)} failures" if FAILS else "\n  ALL PASS")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
