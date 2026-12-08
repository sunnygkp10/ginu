#!/usr/bin/env python3
"""ON-7 — the prerequisite rows, present, absent and old.

The rows run before the vault boot and carry the fix with them, so what
matters is not "does git exist on this machine" — it does — but that each
of the three answers renders as a row a screen can show: a version when
present, a hint naming this platform's install command when absent, a
row that reads as a fact rather than a task where the prerequisite does
not exist at all, and `blocks_text` False throughout (ON-8).

    python scripts/test_onboarding_prereqs.py
"""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import types
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.onboarding import prereqs, record  # noqa: E402
from vori.shell import tmux  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


class _Fake:
    """A `subprocess.run` stand-in answering one fixed way."""

    def __init__(self, *, stdout: str = "", code: int = 0, raises=None):
        self.stdout, self.code, self.raises = stdout, code, raises

    def __call__(self, *a, **kw):
        if self.raises is not None:
            raise self.raises
        return subprocess.CompletedProcess(a[0], self.code, self.stdout, "")


def _row(rows, rid):
    return next(r for r in rows if r.id == rid)


def main() -> int:
    print("\n\033[1mthe prerequisite rows (ON-7, ON-8)\033[0m\n")
    real_run = subprocess.run
    real_platform = prereqs.sys.platform

    try:
        print("git")
        prereqs.subprocess.run = _Fake(stdout="git version 2.39.5\n")
        row = prereqs._git_row()
        check(row.ok and row.version == "2.39.5" and row.hint == "",
              "a current git is ok, with its version and no hint", repr(row))
        check("memory" in row.required_for and "Work" in row.required_for,
              "…and says what stops working without it", row.required_for)

        prereqs.subprocess.run = _Fake(raises=FileNotFoundError("no git"))
        row = prereqs._git_row()
        check(not row.ok and row.version == "", "an absent git is not ok", repr(row))
        check(bool(row.hint), "…and carries an install hint", repr(row))
        check(bool(row.command) and row.command != row.hint,
              "…and a separate, bare command Copy can actually paste", repr(row))

        prereqs.subprocess.run = _Fake(stdout="git version 2.20.1\n")
        row = prereqs._git_row()
        check(not row.ok, "an old git is not ok", repr(row))
        check(row.version == "2.20.1" and bool(row.hint),
              "…and still shows the version it found, with the hint", repr(row))

        # The Command Line Tools stub blocks on its own install dialog
        # (R §1.4). A first run that waits forever on that is a first run
        # that never renders, so the timeout reads as absent.
        prereqs.subprocess.run = _Fake(
            raises=subprocess.TimeoutExpired("git", prereqs.GIT_PROBE_TIMEOUT_S))
        row = prereqs._git_row()
        check(not row.ok and bool(row.hint),
              "a git that never answers reads as absent, with the hint")

        print("\nhints name this platform")
        for plat, needle in (("darwin", "xcode-select"),
                             ("win32", "Git for Windows"),
                             ("linux", "apt install git")):
            prereqs.sys.platform = plat
            check(needle in prereqs._git_hint(),
                  f"{plat}: the hint says {needle!r}", prereqs._git_hint())
        prereqs.sys.platform = real_platform

        print("\ncommands are bare — no leading prose, nothing a shell would choke on")
        for plat, needle in (("darwin", "xcode-select --install"),
                             ("win32", "Invoke-WebRequest"),
                             ("linux", "apt install")):
            prereqs.sys.platform = plat
            cmd = prereqs._git_command()
            check(cmd.startswith(needle) or needle in cmd,
                  f"{plat}: the command runs {needle!r}", cmd)
            check("vori needs" not in cmd and "Install" not in cmd,
                  f"{plat}: the command carries none of the hint's prose", cmd)
        # The Windows one-liner needs no winget at all (Windows Server has
        # none) — it is the same line whether or not winget is present, not
        # a second command only the no-winget case gets.
        prereqs.sys.platform = "win32"
        check("winget" not in prereqs._git_command(),
              "the Windows command works with no winget on the box",
              prereqs._git_command())
        prereqs.sys.platform = real_platform

        print("\ntmux")
        prereqs.subprocess.run = real_run
        real_preflight = tmux.preflight
        tmux.preflight = lambda **kw: tmux.Preflight(True, "3.5a", True, "")
        row = prereqs._tmux_row()
        check(row.ok and row.version == "3.5a" and row.hint == "",
              "a current tmux is ok", repr(row))
        check("Shell" in row.required_for, "…and names the Shell section",
              row.required_for)

        tmux.preflight = lambda **kw: tmux.Preflight(
            False, "", False, "tmux not found — install it: brew install tmux",
            command="brew install tmux")
        row = prereqs._tmux_row()
        check(not row.ok and "brew install tmux" in row.hint,
              "an absent tmux carries tmux.py's own hint verbatim", repr(row))
        check(row.command == "brew install tmux",
              "…and tmux.py's own bare command, not re-derived here", repr(row))

        tmux.preflight = lambda **kw: tmux.Preflight(
            True, "2.8", False, "tmux 2.8 found, vori needs 3.0 or newer",
            command="brew install tmux")
        row = prereqs._tmux_row()
        check(not row.ok and row.version == "2.8" and "3.0" in row.hint,
              "an old tmux is not ok and says the floor", repr(row))

        # On Windows the row is a fact, not a task: there is no tmux to
        # install, and "run apt install tmux" would be asking for the
        # impossible.
        prereqs.sys.platform = "win32"
        row = prereqs._tmux_row()
        check(not row.ok and row.absent_here and not row.hint,
              "on Windows the row reads as absent_here, with no hint", repr(row))
        prereqs.sys.platform = real_platform
        tmux.preflight = real_preflight

        print("\na supported CLI to talk through — one row, a card per CLI (macprereq)")
        from vori import cli_discovery
        real_probe = cli_discovery.probe
        real_clis = cli_discovery.CLIS

        # Driveability is read from models.py's registry, never frozen
        # here — the design was written when Codex had no live bridge and
        # it has one now, which is precisely the drift the capability rule
        # exists to absorb (working copy ON-14). So the check is the rule:
        # a CLI the registry can drive counts, one it cannot does not.
        from vori import models
        driveable_id = next(k for k in models.REGISTRY
                            if models.bridge_unavailable_reason(k) is None)

        def _spec(cli_id, label):
            from types import SimpleNamespace
            return SimpleNamespace(id=cli_id, label=label)

        cli_discovery.CLIS = (_spec(driveable_id, "A Driveable CLI"),
                              _spec("nosuchcli", "Unknown CLI"))
        cli_discovery.probe = lambda **kw: {
            driveable_id: {"id": driveable_id, "label": "A Driveable CLI",
                           "installed": True},
            "nosuchcli": {"id": "nosuchcli", "label": "Unknown CLI",
                          "installed": True}}
        row = prereqs._cli_row()
        check(row.ok and "A Driveable CLI" in row.version,
              "an installed driveable CLI makes the row ok, and is named", repr(row))
        check("Unknown CLI" not in row.version,
              "…and a CLI with no adapter does not count", repr(row))
        check(len(row.clis) == 2 and row.clis[0]["id"] == driveable_id
              and row.clis[0]["ready"] and row.clis[0]["installable"] is False,
              "…and carries a card for it — ready, no Install button since "
              "it is already there", row.clis)
        check(row.clis[1]["id"] == "nosuchcli" and not row.clis[1]["driveable"]
              and not row.clis[1]["ready"],
              "…and a card for the undriveable one too, honestly not ready", row.clis)

        cli_discovery.CLIS = (_spec("claude", "Claude Code"),
                              _spec("codex", "Codex CLI"))
        cli_discovery.probe = lambda **kw: {
            "claude": {"id": "claude", "label": "Claude Code", "installed": False,
                      "driveable": True},
            "codex": {"id": "codex", "label": "Codex CLI", "installed": True,
                     "driveable": True, "login": "codex login",
                     "auth": "authenticated"}}
        row = prereqs._cli_row()
        check(row.ok, "Codex-only, installed and signed in, is enough on its own — "
              "no Claude anywhere near this machine and the row still passes", repr(row))
        claude_card = next(c for c in row.clis if c["id"] == "claude")
        codex_card = next(c for c in row.clis if c["id"] == "codex")
        check(not claude_card["ready"] and not claude_card["installed"],
              "…and Claude's own card still honestly says not installed — "
              "the row passing is never a silent claim about Claude", claude_card)
        check(codex_card["ready"], "…with Codex's card the one that is ready", codex_card)

        cli_discovery.CLIS = (_spec("claude", "Claude Code"),)
        cli_discovery.probe = lambda **kw: {
            "claude": {"id": "claude", "label": "Claude Code", "installed": False,
                      "driveable": True}}
        row = prereqs._cli_row()
        check(not row.ok, "no CLI installed anywhere is not ok", repr(row))

        # `driveable` in the row wins over recomputing it, so the day the
        # declarative CLI table supplies the field this reads it instead.
        cli_discovery.CLIS = (_spec("kiro", "Kiro CLI"),)
        cli_discovery.probe = lambda **kw: {
            "kiro": {"id": "kiro", "label": "Kiro CLI", "installed": True,
                     "driveable": True}}
        row = prereqs._cli_row()
        check(row.ok and "Kiro" in row.version,
              "a row that declares driveable is believed", repr(row))

        print("\nthe third state (R finding A): installed, not confirmed signed in")
        cli_discovery.CLIS = (_spec(driveable_id, "A Driveable CLI"),)
        cli_discovery.probe = lambda **kw: {
            driveable_id: {"id": driveable_id, "label": "A Driveable CLI",
                           "installed": True, "login": "a-driveable-cli auth login",
                           "auth": "authenticated"}}
        row = prereqs._cli_row()
        check(row.ok and not row.needs_sign_in and row.sign_in_target == "",
              "a driveable CLI that says it is authenticated is ok, plainly",
              repr(row))
        check(row.clis[0]["has_login"] and row.clis[0]["auth"] == "authenticated",
              "…and its card says has_login true, auth authenticated — a real "
              "verified sign-in, not an assumed one", row.clis)

        cli_discovery.probe = lambda **kw: {
            driveable_id: {"id": driveable_id, "label": "A Driveable CLI",
                           "installed": True, "login": "a-driveable-cli auth login",
                           "auth": "unauthenticated"}}
        row = prereqs._cli_row()
        check(not row.ok and row.needs_sign_in and row.sign_in_target == driveable_id,
              "signed out reads needs_sign_in, naming the id to sign into",
              repr(row))
        check(row.clis[0]["installable"] is False,
              "…with no Install button on its card — it is already there, "
              "just not signed in", row.clis)

        cli_discovery.probe = lambda **kw: {
            driveable_id: {"id": driveable_id, "label": "A Driveable CLI",
                           "installed": True, "login": "a-driveable-cli auth login",
                           "auth": "unknown"}}
        row = prereqs._cli_row()
        check(not row.ok and row.needs_sign_in,
              "an inconclusive probe is not a yes — unknown reads needs_sign_in too",
              repr(row))

        # Kiro/Gemini (ON-15): no login command of their own to offer, so
        # there is nothing to confirm — installed and driveable is ready,
        # the same as before this row grew per-CLI cards, but the card says
        # so honestly rather than claiming a verified sign-in (macprereq
        # finding f).
        cli_discovery.CLIS = (_spec("kiro", "Kiro CLI"),)
        cli_discovery.probe = lambda **kw: {
            "kiro": {"id": "kiro", "label": "Kiro CLI", "installed": True,
                     "driveable": True, "login": "", "auth": "unknown"}}
        row = prereqs._cli_row()
        check(row.ok and not row.needs_sign_in,
              "a CLI with no sign-in command of its own is never stuck "
              "needing one", repr(row))
        check(row.clis[0]["ready"] and not row.clis[0]["has_login"],
              "…its card is ready but says has_login false — installed is "
              "the honest claim, not a sign-in nothing checked", row.clis)

        # A probe that spawns processes can fail; "none found" is the only
        # honest reading, and it must never be a traceback on a boot path.
        def _boom(**kw):
            raise RuntimeError("probe exploded")
        cli_discovery.probe = _boom
        row = prereqs._cli_row()
        check(not row.ok, "a probe that raises reads as no CLI, never a crash")
        cli_discovery.probe = real_probe
        cli_discovery.CLIS = real_clis

        print("\ninstallable (ON-7 addendum, extended by macprereq): Mac and Windows both")
        from vori.onboarding import installer as _installer
        real_installer_platform = _installer.sys.platform
        real_which = _installer.shutil.which
        cli_discovery.probe = lambda **kw: {}

        _installer.sys.platform = "darwin"
        check(prereqs._git_row().installable is False,
              "mac never gets an automatic git install, missing or not")
        row = prereqs._cli_row()
        check(not row.ok and all(c["installable"] for c in row.clis if c["driveable"]),
              "…but every driveable, not-installed CLI's own card offers Install on mac now",
              row.clis)

        _installer.sys.platform = "win32"
        _installer.shutil.which = lambda name: "/x/winget.exe" if name == "winget" else None
        prereqs.subprocess.run = _Fake(raises=FileNotFoundError("no git"))
        check(prereqs._git_row().installable is True,
              "Windows with winget offers git an Install button once it's missing")
        row = prereqs._cli_row()
        check(all(c["installable"] for c in row.clis if c["driveable"]),
              "…and every CLI's own installer needs no winget at all", row.clis)

        _installer.shutil.which = lambda name: None
        check(prereqs._git_row().installable is False,
              "Windows Server (no winget) degrades git back to the copyable hint")
        row = prereqs._cli_row()
        check(all(c["installable"] for c in row.clis if c["driveable"]),
              "…but never takes any CLI's own installer down with it", row.clis)

        _installer.shutil.which = lambda name: "/x/winget.exe" if name == "winget" else None
        prereqs.subprocess.run = _Fake(stdout="git version 2.43.0\n")
        check(prereqs._git_row().installable is False,
              "an already-ok row never offers Install, winget or not")

        print("\nnothing installed at all: every driveable CLI offers Install (macprereq)")
        row = prereqs._cli_row()
        check(not row.ok, "the row is not ok with nothing installed")
        driveable_cards = [c for c in row.clis if c["driveable"]]
        check(len(driveable_cards) == 3
              and {c["id"] for c in driveable_cards} == {"claude", "codex", "gemini"},
              "claude, codex and gemini are the three driveable, installable "
              "CLIs — kiro has no adapter and offers nothing", row.clis)
        check(all(c["installable"] for c in driveable_cards),
              "…and every one of the three gets its own Install button", row.clis)
        check(not any(c["ready"] for c in row.clis),
              "…with no card claiming ready", row.clis)

        _installer.sys.platform = real_installer_platform
        _installer.shutil.which = real_which
        cli_discovery.probe = real_probe

        print("\nno engine configured yet: the first ready CLI preselects itself")
        real_home = os.environ.get("VORI_HOME")
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["VORI_HOME"] = tmp

            cli_discovery.CLIS = (_spec("codex", "Codex CLI"),)
            cli_discovery.probe = lambda **kw: {
                "codex": {"id": "codex", "label": "Codex CLI", "installed": True,
                         "driveable": True}}
            record.save(record.FirstRunRecord())
            prereqs._cli_row()
            check(record.load().pending_engine == "codex",
                  "a machine with only Codex ready pre-selects Codex as the "
                  "pending engine — never the registry's own Claude default",
                  record.load().pending_engine)

            print("\n…but a real choice, or one already made, is never overwritten")
            rec = record.load()
            rec.pending_engine = "claude"
            record.save(rec)
            prereqs._cli_row()
            check(record.load().pending_engine == "claude",
                  "a pending choice already on record wins — this only fills a hole",
                  record.load().pending_engine)

            rec = record.load()
            rec.pending_engine = None
            record.mark(rec, "engine", "skipped")
            record.save(rec)
            prereqs._cli_row()
            check(record.load().pending_engine is None,
                  "an engine step already answered (done or skipped) is a real "
                  "decision — a later poll must not reopen it", record.load().pending_engine)

            record.save(record.FirstRunRecord())
            cli_discovery.probe = lambda **kw: {
                "codex": {"id": "codex", "label": "Codex CLI", "installed": False,
                         "driveable": True}}
            prereqs._cli_row()
            check(record.load().pending_engine is None,
                  "nothing ready yet is never a reason to preselect anything")

        cli_discovery.probe = real_probe
        cli_discovery.CLIS = real_clis
        if real_home is None:
            os.environ.pop("VORI_HOME", None)
        else:
            os.environ["VORI_HOME"] = real_home

        print("\nthe set")
        prereqs.subprocess.run = real_run
        rows = prereqs.check()
        check([r.id for r in rows] == ["git", "tmux", "cli"],
              "check() returns the three rows in screen order",
              str([r.id for r in rows]))
        check(all(r.blocks_text is False for r in rows),
              "no row blocks a text conversation (ON-8)")
        check(all(set(r.as_dict()) == {"id", "ok", "version", "required_for",
                                       "blocks_text", "hint", "command",
                                       "absent_here",
                                       "label", "optional", "installable",
                                       "needs_sign_in", "sign_in_target",
                                       "clis"} for r in rows),
              "every row serialises to the published shape")
        check(next(r for r in rows if r.id == "cli").clis != (),
              "the cli row's own clis card list is never empty when CLIs exist "
              "to check", next(r for r in rows if r.id == "cli").clis)
        check(all(r.clis == () for r in rows if r.id != "cli"),
              "no other row carries cards — clis is the cli row's own field")
        check(all(r.optional is False for r in rows if r.id in ("git", "cli")),
              "git and the CLI both hold Continue back — no vault without "
              "git, no way to talk to vori without a signed-in CLI")
        check(next(r for r in rows if r.id == "tmux").optional is True,
              "tmux alone is truly optional — missing turns off a section, never memory")

        print("\nLinux: every driveable missing CLI card is installable")
        from vori.onboarding import installer
        real_isys = installer.sys
        installer.sys = types.SimpleNamespace(platform="linux")
        try:
            for cid in ("claude", "codex", "gemini"):
                card = prereqs._cli_card({"id": cid, "label": cid, "driveable": True,
                                          "installed": False})
                check(card["installable"] is True, f"linux: {cid} card is installable", card)
        finally:
            installer.sys = real_isys
    finally:
        subprocess.run = real_run
        prereqs.subprocess.run = real_run
        prereqs.sys.platform = real_platform

    print(f"\n  {len(FAILS)} failures" if FAILS else "\n  ALL PASS")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
