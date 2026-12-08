#!/usr/bin/env python3
"""First run on a fresh Mac (Tart VM, build 0.2.2): two bugs.

1. The Install button's native installer puts `claude` in `~/.local/bin` and
   leaves PATH alone, so Sign In opened Terminal and the shell said
   `command not found: claude`.
2. The brain warmed up while Claude was still installing, found nothing, and
   said "I can't think right now — the engine isn't available" for the rest
   of the process, even once Claude was installed and signed in. Quit and
   reopen was the only cure. Hard requirement: no restart.

Red-prove notes (each was made to fail on purpose):
  * `_cli_login` handing `argv` through unresolved  -> A fails.
  * `_fallback_candidates` with no `~/.local/bin`     -> B and D fail.
  * `_send_turn` not calling `_retry_brain`           -> D's next-turn fails.
  * `acts.recheck` not calling `_revive_brain`        -> E fails.
  * `_bring_up_brain` starting with no blocker check  -> D's "never spawned"
    fails (it would try a launch against a missing binary).

    python scripts/test_brain_late_cli.py
"""
from __future__ import annotations

import os
import pathlib
import stat
import sys
import tempfile
import time
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

_TMP = tempfile.mkdtemp(prefix="vori-latecli-")
HOME = os.path.join(_TMP, "home")
os.makedirs(os.path.join(HOME, ".local", "bin"))
os.environ["HOME"] = HOME
os.environ["VORI_HOME"] = os.path.join(_TMP, "vori")
# No claude on PATH at all: only the system basics the fake script needs.
os.environ["PATH"] = "/usr/bin:/bin"

from vori import cli_bridge, cli_discovery, session as session_mod   # noqa: E402
from vori.config import CFG                                          # noqa: E402
from vori.onboarding import acts, installer, pathprobe               # noqa: E402
from vori.platform.darwin import login_console as mac_console        # noqa: E402
from vori.session import VoiceSession                                # noqa: E402

CFG.INCOGNITO = True
CFG.WORKERS = False
CFG.REMOTE = False
CFG.TRIGGERS = False
CFG.VOICEID = False
CFG.SPOKEN_ACKS = False
CFG.KEEPWARM = False
CFG.CLAUDE_BIN = "claude"

FAILS: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


# Hermetic: a real /opt/homebrew or /usr/local claude on this machine must
# not make "no claude yet" untrue. Only candidates under the fake HOME count.
_real_candidates = cli_discovery._fallback_candidates
cli_discovery._fallback_candidates = lambda cid: [
    c for c in _real_candidates(cid) if c.startswith(HOME)]

CLAUDE_PATH = os.path.join(HOME, ".local", "bin", "claude")


def install_fake_claude() -> None:
    """A `claude` that answers `auth status` and `--version`, and otherwise
    stays alive reading stdin — a bridge that started and is waiting."""
    with open(CLAUDE_PATH, "w") as f:
        f.write('#!/bin/sh\n'
                'case "$1" in\n'
                '  auth) echo \'{"loggedIn": true}\';;\n'
                '  --version) echo "2.1.0 (fake)";;\n'
                '  *) exec sleep 120;;\n'
                'esac\n')
    os.chmod(CLAUDE_PATH, os.stat(CLAUDE_PATH).st_mode | stat.S_IXUSR)


def remove_fake_claude() -> None:
    if os.path.exists(CLAUDE_PATH):
        os.remove(CLAUDE_PATH)


class _Mouth(SimpleNamespace):
    def __init__(self) -> None:
        super().__init__(
            muted=False, is_speaking=False, first_audio_at=None,
            delivery_fault=lambda: "", silent_for=float("inf"),
            has_salvage=False, cut_remaining=None, output_level=0.0,
            playback_position=None)
        self.said: list[str] = []
        self.say = lambda text: self.said.append(text)
        self.stop = lambda salvage=False: None
        self.stop_bed = lambda: None
        self.start_bed = lambda: None
        self.play_audio = lambda a: None
        self.mark_turn_start = lambda: None
        self.drop_salvage = lambda: None


class _Reached(Exception):
    """The turn got past the brain gate and into `bridge.send`."""


def part_a() -> None:
    print("\n\033[1mA. Sign In runs Claude by its resolved absolute path\033[0m")
    install_fake_claude()
    calls: list[list[str]] = []
    real_open, real_plat = mac_console.open_login_console, session_mod.sys.platform
    mac_console.open_login_console = lambda label, argv: (
        calls.append(list(argv)) or (True, "opened"))
    session_mod.sys.platform = "darwin"
    try:
        ok, _why = VoiceSession._cli_login(SimpleNamespace(), "claude")
    finally:
        mac_console.open_login_console = real_open
        session_mod.sys.platform = real_plat
    check(ok and len(calls) == 1, "the terminal opens", str(calls))
    check(bool(calls) and calls[0][0] == CLAUDE_PATH,
          "argv[0] is ~/.local/bin/claude, not the bare name 'claude'",
          str(calls))
    check(bool(calls) and calls[0][1:] == ["auth", "login"],
          "…and the sign-in arguments are unchanged", str(calls))
    remove_fake_claude()


def part_b() -> None:
    print("\n\033[1mB. Discovery, hint and PATH housekeeping\033[0m")
    remove_fake_claude()
    check(cli_discovery.resolve_binary("claude") is None,
          "no claude anywhere resolves to None")
    install_fake_claude()
    check(cli_discovery.resolve_binary("claude") == CLAUDE_PATH,
          "claude in ~/.local/bin resolves although it is not on PATH")
    remove_fake_claude()

    hint = cli_discovery.cli("claude").install_hint
    check("npm" not in hint and "claude.ai/install" in hint,
          "the install hint is the native installer, not npm", hint)
    msg = cli_bridge._missing_engine_message("claude")
    check("npm install" not in msg, "'brain unavailable' no longer says npm", msg)

    written = pathprobe.ensure_profile_path_has(
        os.path.join(HOME, ".local", "bin"), home=HOME)
    zp = os.path.join(HOME, ".zprofile")
    # darwin creates .zprofile; linux creates .profile — either is fine.
    made = written[0] if written else ""
    check(len(written) == 1 and os.path.isfile(made)
          and ".local/bin" in open(made).read(),
          "a profile is created carrying the PATH line", str(written))
    again = pathprobe.ensure_profile_path_has(
        os.path.join(HOME, ".local", "bin"), home=HOME)
    check(again == [] and open(made).read().count(".local/bin") == 1,
          "a second run writes nothing (idempotent)",
          f"{again} {open(made).read()!r}")
    check(not os.path.exists(os.path.join(HOME, ".bash_profile")),
          "no .bash_profile is invented")
    bp = os.path.join(HOME, ".bash_profile")
    open(bp, "w").write("alias ll='ls -l'")
    ensure = pathprobe.ensure_profile_path_has(
        os.path.join(HOME, ".local", "bin"), home=HOME)
    check(bp in ensure and open(bp).read().startswith("alias ll='ls -l'\n"),
          "an existing .bash_profile is appended to, not overwritten",
          str(ensure))
    os.remove(bp)
    if os.path.exists(zp):
        os.remove(zp)
    prof = os.path.join(HOME, ".profile")
    if os.path.exists(prof):
        os.remove(prof)

    real_plat = installer.sys.platform
    installer.sys.platform = "darwin"
    try:
        installer.fix_cli_path()
    finally:
        installer.sys.platform = real_plat
    check(os.path.isfile(zp) and ".local/bin" in open(zp).read(),
          "the Install step itself writes the login-shell PATH line")
    os.remove(zp)


def new_session() -> VoiceSession:
    sess = VoiceSession(no_ears=True)
    sess.mouth = _Mouth()
    sess._boot_continuity()      # what start() does before the brain thread
    return sess


def part_d() -> None:
    print("\n\033[1mD. No claude at boot; claude appears; the next turn works, "
          "no restart\033[0m")
    remove_fake_claude()
    sess = new_session()
    started: list[int] = []
    real_start = cli_bridge.ClaudeBridge.start
    cli_bridge.ClaudeBridge.start = lambda self: (
        started.append(1), real_start(self))[1]
    try:
        up = sess._bring_up_brain()          # what the boot thread runs
        check(not up and bool(sess._brain_error),
              "boot with no claude: brain unavailable, recorded",
              repr(sess._brain_error))
        check(not started,
              "…and no launch was even attempted (the brain waits for "
              "the prerequisites)", str(started))
        check("npm install" not in (sess._brain_error or ""),
              "…and the reason does not recommend npm", sess._brain_error)

        sess._send_turn("are you there")
        check(any("engine isn't available" in s for s in sess.mouth.said),
              "a turn with still no claude is refused, spoken",
              repr(sess.mouth.said))
        check(not sess._shutdown.is_set(), "…and does not end the session")

        install_fake_claude()                # the user finishes the install
        sess.mouth.said.clear()
        sent: list[str] = []

        def fake_send(self, text):
            sent.append(text)
            raise _Reached()
        real_send = cli_bridge.ClaudeBridge.send
        cli_bridge.ClaudeBridge.send = fake_send
        try:
            try:
                sess._send_turn("now can you hear me")
            except _Reached:
                pass
        finally:
            cli_bridge.ClaudeBridge.send = real_send
        check(sent == ["now can you hear me"] or
              any("now can you hear me" in t for t in sent),
              "the very next turn reaches the engine — no restart",
              f"sent={sent} said={sess.mouth.said}")
        check(not sess.mouth.said, "…with no refusal spoken",
              repr(sess.mouth.said))
        check(sess._brain_error is None and sess.bridge.alive,
              "brain error cleared and the bridge is alive")
        check(sess.bridge.proc is not None
              and sess.bridge.proc.args[0] == CLAUDE_PATH,
              "…launched by full path", str(getattr(sess.bridge.proc, "args", "")))
        try:
            sess.bridge.stop(grace=0.5)
        except Exception:       # noqa: BLE001
            pass
    finally:
        cli_bridge.ClaudeBridge.start = real_start
        remove_fake_claude()


def part_e() -> None:
    print("\n\033[1mE. The prerequisites row flips to signed in: brain comes "
          "up in-process\033[0m")
    remove_fake_claude()
    sess = new_session()
    sess._bring_up_brain()
    check(bool(sess._brain_error), "starts brainless")
    sess._vault_blocked_by_prereq = lambda: "test: skip the vault boot"
    install_fake_claude()
    acts.recheck(sess)
    end = time.monotonic() + 15
    while time.monotonic() < end and sess._brain_error:
        time.sleep(0.1)
    check(sess._brain_error is None and sess.bridge.alive,
          "Re-check with a signed-in CLI starts the brain, no restart",
          repr(sess._brain_error))
    try:
        sess.bridge.stop(grace=0.5)
    except Exception:       # noqa: BLE001
        pass
    remove_fake_claude()


def main() -> int:
    part_a()
    part_b()
    part_d()
    part_e()
    print()
    if FAILS:
        print(f"\033[31m{len(FAILS)} failed\033[0m")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(main())
