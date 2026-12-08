#!/usr/bin/env python3
"""Regression checks for the safe CLI availability/authentication probe.

The probe is a declarative table now (onboarding design §8.1), so these
check the table's properties rather than two hard-coded ids: every row
probes, every row says whether vori can *drive* it and why not, and a CLI
whose binary does not exist reads as `installed: False` — never an error.

Run: .venv/bin/python scripts/test_cli_discovery.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, got, want=True) -> int:
    ok = got == want
    print(f"  {'ok' if ok else 'FAIL'}  {name}")
    if not ok:
        print(f"        got {got!r}, want {want!r}")
    return 0 if ok else 1


def main() -> int:
    global FAILED
    from vori import cli_discovery, models

    calls: list[tuple[str, ...]] = []
    original_installed, original_run = cli_discovery._installed, cli_discovery._run
    cli_discovery.reset_for_tests()
    cli_discovery._installed = lambda _binary: True

    def run(binary: str, args: list[str]):
        calls.append(tuple(args))
        if args == ["--version"]:
            return 0, "1.2.3"
        if binary == "claude":
            return 0, '{"loggedIn": false}'
        return 0, "Logged in using ChatGPT"

    cli_discovery._run = run
    try:
        status = cli_discovery.probe(force=True)
    finally:
        cli_discovery._installed, cli_discovery._run = original_installed, original_run
        cli_discovery.reset_for_tests()

    failed = 0
    # Every engine vori can drive, in declaration order. DeepSeek and Gemini
    # were both added to the registry without this list being extended, so
    # it had been failing since 992c9b88 — the assertion is deliberately a
    # literal (the point is that the registry is EXACTLY this), which means
    # a new engine has to come here and say so.
    failed += check("the registry lists every engine vori supports",
                    list(models.REGISTRY), ["claude", "codex", "deepseek", "gemini"])
    # The table is a superset: every engine, plus CLIs vori can only detect.
    failed += check("the table lists every CLI, detect-only ones included",
                    [c.id for c in cli_discovery.CLIS],
                    ["claude", "codex", "kiro", "gemini"])
    failed += check("every table row is probed", sorted(status),
                    ["claude", "codex", "gemini", "kiro"])
    failed += check("Claude JSON auth status is surfaced", status["claude"]["auth"], "unauthenticated")
    failed += check("Codex login status is surfaced", status["codex"]["auth"], "authenticated")
    failed += check("versions are exposed without account details",
                    (status["claude"]["version"], status["codex"]["version"]),
                    ("1.2.3", "1.2.3"))
    failed += check("both documented auth commands were used",
                    {("auth", "status"), ("login", "status")} <= set(calls))

    # Kiro has no documented auth probe, so nothing was run for it and the
    # row says "unknown" — which is not the same claim as "signed out".
    failed += check("no auth command was run for the CLI that has none",
                    sum(1 for c in calls if c in (("auth", "status"), ("login", "status"))), 2)
    failed += check("a CLI with no auth probe reads unknown",
                    status["kiro"]["auth"], "unknown")
    failed += check("…and offers no sign-in command rather than guessing one",
                    status["kiro"]["login"], "")

    # driveable/reason come from models.py's registry, so the answer moves
    # when a bridge lands and never needs editing here.
    for name, row in status.items():
        want_driveable = (name in models.REGISTRY
                          and models.bridge_unavailable_reason(name) is None)
        failed += check(f"{name}: driveable matches the registry",
                        row["driveable"], want_driveable)
        failed += check(f"{name}: a non-driveable row carries a reason, a driveable one does not",
                        bool(row["reason"]), not want_driveable)
    failed += check("a CLI with no adapter says so in words",
                    status["kiro"]["reason"], "no adapter for this CLI yet")

    # A binary name that does not exist is data being wrong, not the probe
    # failing. Kiro's is an unverified guess (design §17 item 2), so this
    # is the case that will actually happen.
    from vori.config import CFG
    old_bin = CFG.KIRO_BIN
    CFG.KIRO_BIN = "definitely-not-a-real-binary-xyzzy"
    cli_discovery.reset_for_tests()
    try:
        fresh = cli_discovery.probe(force=True)
        failed += check("a nonexistent KIRO_BIN reads as not installed",
                        fresh["kiro"]["installed"], False)
        failed += check("…with no version and no traceback",
                        fresh["kiro"]["version"], "")
        failed += check("…and auth reads unavailable, not a failed probe",
                        fresh["kiro"]["auth"], "unavailable")
    finally:
        CFG.KIRO_BIN = old_bin
        cli_discovery.reset_for_tests()

    # ON-17: the CLI's own home override wins, so the scanner looks where
    # the user actually keeps the files.
    os.environ["KIRO_HOME"] = "/tmp/kiro-elsewhere"
    try:
        failed += check("a home override is honoured",
                        cli_discovery.cli("kiro").home(), "/tmp/kiro-elsewhere")
    finally:
        os.environ.pop("KIRO_HOME", None)
    failed += check("…and the default is the documented one",
                    cli_discovery.cli("codex").home(),
                    os.path.expanduser("~/.codex"))

    # snapshot() must answer without spawning anything, for every row.
    cli_discovery.reset_for_tests()
    snap = cli_discovery.snapshot()
    failed += check("snapshot covers every row", sorted(snap),
                    ["claude", "codex", "gemini", "kiro"])
    failed += check("…and reports installed as unknown rather than guessing",
                    [r["installed"] for r in snap.values()], [None, None, None, None])

    # Settings > Engine could read "signed in" on a Windows box
    # where a fresh PowerShell could not find `claude` at all. `resolve_binary`
    # is now the one function every caller (the settings probe's `_installed`
    # and `_run`, a live turn's spawn, a worker, the dreamer's `oneshot.run`)
    # funnels through, so "installed" and "actually runnable" cannot diverge —
    # this checks the resolver itself: PATH first, known install locations
    # second, and the same answer either way `_installed` reads it.
    print("\nresolve_binary: PATH, then the known Windows install locations")
    import shutil as _shutil
    import tempfile as _tempfile

    real_which, real_platform = _shutil.which, sys.platform
    real_environ = dict(os.environ)
    tmp = _tempfile.TemporaryDirectory()
    try:
        root = tmp.name
        local_bin = os.path.join(root, "User", ".local", "bin")
        npm_dir = os.path.join(root, "AppData", "npm")
        os.makedirs(local_bin)
        os.makedirs(npm_dir)
        claude_exe = os.path.join(local_bin, "claude.exe")
        claude_cmd = os.path.join(npm_dir, "claude.cmd")
        open(claude_exe, "w").close()
        open(claude_cmd, "w").close()

        os.environ["USERPROFILE"] = os.path.join(root, "User")
        os.environ["APPDATA"] = os.path.join(root, "AppData")
        sys.platform = "win32"
        _shutil.which = lambda name: None
        try:
            found = cli_discovery.resolve_binary("claude")
            failed += check(
                "not on PATH: falls back to %USERPROFILE%\\.local\\bin\\claude.exe",
                found, claude_exe)
            failed += check("…and `_installed` agrees with the same answer",
                            cli_discovery._installed("claude"), True)

            os.remove(claude_exe)
            found = cli_discovery.resolve_binary("claude")
            failed += check("…or the npm global shim if that one is missing",
                            found, claude_cmd)

            os.remove(claude_cmd)
            found = cli_discovery.resolve_binary("claude")
            failed += check("neither exists: genuinely not found, not a guess",
                            found, None)
            failed += check("…and `_installed` says so too — the two cannot "
                            "disagree", cli_discovery._installed("claude"), False)

            open(claude_exe, "w").close()
            _shutil.which = lambda name: (
                os.path.join(root, "PATH-bin", "claude.exe") if name == "claude"
                else None)
            found = cli_discovery.resolve_binary("claude")
            failed += check(
                "PATH wins over the fallback when both would answer",
                found, os.path.join(root, "PATH-bin", "claude.exe"))
        finally:
            sys.platform = real_platform

        if real_platform.startswith("win"):
            print("  (on Windows: the off-Windows layout checks do not apply)")
        else:
            _shutil.which = lambda name: None
            # Off Windows the `.exe`/npm-shim layout above is never consulted; the
            # Unix layout is (the native installer's ~/.local/bin, which it does
            # not put on PATH, Tart first-run test). HOME is the
            # temp dir, so nothing on this machine can answer for it.
            os.environ["HOME"] = os.path.join(root, "User")
            found = cli_discovery.resolve_binary("claude")
            failed += check("off Windows, the .exe fallback never applies even "
                            "though the file is right there", found, None)
            unix_claude = os.path.join(local_bin, "claude")
            open(unix_claude, "w").close()
            found = cli_discovery.resolve_binary("claude")
            failed += check("off Windows, a non-executable file is not a CLI",
                            found, None)
            os.chmod(unix_claude, 0o755)
            found = cli_discovery.resolve_binary("claude")
            failed += check("off Windows: not on PATH, falls back to "
                            "~/.local/bin/claude", found, unix_claude)
            failed += check("…and `_installed` agrees",
                            cli_discovery._installed("claude"), True)
    finally:
        _shutil.which = real_which
        sys.platform = real_platform
        os.environ.clear()
        os.environ.update(real_environ)
        tmp.cleanup()

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
