"""macOS's start-at-login: a launchd user agent, plist and all.

launchd rather than cron or a login-items hack, consistent with the "no
cron" packaging decision the janitor already made. Disable removes the
plist entirely (the uninstall story from the packaging checklist), never
leaves it unloaded-but-present.

**The plist is private to this file.** Nothing above the seam knows vori
starts through launchd, what a `Label` is, or where `~/Library/
LaunchAgents` lives: Windows writes a Run key and Linux drops a `.desktop`
entry, and a caller that had learned the shape of one of the three would
have to learn all three. What crosses the seam is `AutostartStatus` —
enabled, loaded, and a sentence when the entry exists but will not work.
The one exception is `where()`, which hands the facade a human location to
quote in its "on" line; that is a string for a person to read, not a
structure for a caller to pick apart.

`enabled` and `loaded` are genuinely two facts on launchd — a plist can be
present and unloaded — which is the reason the interface has both.

The command comes from above (`vori/autostart.default_command()`),
resolved at enable time rather than left to whatever `vori` is on
launchd's PATH: launchd agents get a bare environment, and resolving the
binary at enable-time is what makes the agent survive it. The cost is
honest and `status()` reports it — re-enabling after moving the virtualenv
is required, and the recorded interpreter having vanished is exactly a
`broken_reason`.
"""
from __future__ import annotations

import os
import plistlib
import subprocess

from ...capability import Availability
from ... import brand
from ...storage import paths
from .. import services

id = "launchd"
service = services.AUTOSTART

#: `ai.ginu.*`, under the same reverse-DNS root as the app bundle
#: (`tauri.conf.json`'s `ai.ginu.app`). This label names a file that lands in
#: a USER's `~/Library/LaunchAgents/`, so it is a shipped identifier in every
#: sense that matters, and a personal reverse-DNS root under somebody else's
#: name has no business there (updates-and-distribution §5.4's rule, applied
#: past the bundle it was written about).
LABEL = brand.AUTOSTART_LABEL

#: The labels this agent shipped under before the rename to Ginu. launchd keys
#: on the label, so a rename alone would leave the old agent installed AND
#: loaded — two sessions racing for the port and the microphone at the next
#: login. `enable` and `disable` both evict them, which is the only reason
#: they are still named here.
LEGACY_LABELS = brand.LEGACY_AUTOSTART_LABELS


def _legacy_plist(label: str) -> str:
    return os.path.expanduser(f"~/Library/LaunchAgents/{label}.plist")


LEGACY_PLIST_PATHS = tuple(_legacy_plist(label) for label in LEGACY_LABELS)

PLIST_PATH = os.path.expanduser(f"~/Library/LaunchAgents/{LABEL}.plist")
LOG_PATH = str(paths.home() / "log/autostart.log")


def available() -> Availability:
    return (Availability.yes() if os.path.isdir(os.path.expanduser("~"))
            else Availability.no("this process has no home directory to "
                                 "write a LaunchAgent into"))


def build() -> "Launchd":
    return Launchd()


def plist_dict(command: list[str], workdir: str | None = None) -> dict:
    """The agent definition, as data — testable without touching launchd.

    RunAtLoad with no KeepAlive: start when the user logs in, and if it
    crashes, stay down — a voice agent relaunching itself in a loop is how
    a bug becomes a haunting.
    """
    return {
        "Label": LABEL,
        "ProgramArguments": list(command),
        "RunAtLoad": True,
        "KeepAlive": False,
        # launchd starts agents in `/`; the session's project context reads
        # from cwd. Home is the neutral choice — point VORI_WORKDIR at a
        # project in the environment block if one workspace is the default.
        "WorkingDirectory": os.path.expanduser(workdir or "~"),
        "StandardOutPath": LOG_PATH,
        "StandardErrorPath": LOG_PATH,
    }


def _gui_domain() -> str:
    return f"gui/{os.getuid()}"


def _launchctl(*args: str) -> tuple[int, str]:
    try:
        proc = subprocess.run(["launchctl", *args],
                              capture_output=True, text=True, timeout=15)
        return proc.returncode, (proc.stderr or proc.stdout).strip()
    except Exception as e:
        return 1, str(e)


def _evict_legacy() -> None:
    """Boot out and delete the pre-rename agent, if one is installed.

    Idempotent and silent: on every machine but the handful that ran the old
    label there is nothing here to do, and a failure to remove somebody else's
    leftover is not a reason to refuse to enable this one."""
    for path in LEGACY_PLIST_PATHS:
        if not os.path.exists(path):
            continue
        _launchctl("bootout", _gui_domain(), path)
        _launchctl("unload", "-w", path)
        try:
            os.remove(path)
        except OSError:
            pass


class Launchd:
    """`enable` / `disable` / `status` over one LaunchAgent plist.

    Every method reads `PLIST_PATH` as a module global rather than a value
    captured at construction, because the service is selected once per
    process and a test that points the module at a path which cannot exist
    must still be answered honestly by the object that was built before it
    did so.
    """

    id = "launchd"

    def enable(self, command: list[str],
               workdir: str | None = None) -> services.AutostartStatus:
        _evict_legacy()
        os.makedirs(os.path.dirname(PLIST_PATH), exist_ok=True)
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        # Re-enabling must replace a stale definition, and launchd caches by
        # label — boot the old one out first so the rewrite actually lands.
        if os.path.exists(PLIST_PATH):
            _launchctl("bootout", _gui_domain(), PLIST_PATH)
        with open(PLIST_PATH, "wb") as f:
            plistlib.dump(plist_dict(command, workdir), f)
        code, msg = _launchctl("bootstrap", _gui_domain(), PLIST_PATH)
        if code != 0:
            # Older macOS spells it differently; the plist is already in
            # place either way, so login-time RunAtLoad works even if this
            # load fails. Enabled, not loaded — which is precisely the
            # distinction the two flags exist to carry.
            code, msg = _launchctl("load", "-w", PLIST_PATH)
        return services.AutostartStatus(
            enabled=True, loaded=code == 0,
            broken_reason="" if code == 0 else f"load failed: {msg}")

    def disable(self) -> services.AutostartStatus:
        _evict_legacy()
        if not os.path.exists(PLIST_PATH):
            return services.AutostartStatus(enabled=False, loaded=False)
        _launchctl("bootout", _gui_domain(), PLIST_PATH)
        try:
            os.remove(PLIST_PATH)
        except OSError as e:
            return services.AutostartStatus(
                enabled=True, loaded=False,
                broken_reason=f"could not remove {PLIST_PATH}: {e}")
        return services.AutostartStatus(enabled=False, loaded=False)

    def status(self) -> services.AutostartStatus:
        if not os.path.exists(PLIST_PATH):
            old = next((p for p in LEGACY_PLIST_PATHS if os.path.exists(p)),
                       None)
            if old:
                return services.AutostartStatus(
                    enabled=False, loaded=False,
                    broken_reason=f"on under the old label "
                                  f"({old}) — re-run ginu "
                                  f"autostart enable to move it")
            return services.AutostartStatus(enabled=False, loaded=False)
        try:
            with open(PLIST_PATH, "rb") as f:
                recorded = plistlib.load(f).get("ProgramArguments", [""])[0]
        except Exception:
            return services.AutostartStatus(
                enabled=True, loaded=False,
                broken_reason=f"broken plist at {PLIST_PATH} — re-run enable")
        code, _ = _launchctl("print", f"{_gui_domain()}/{LABEL}")
        loaded = code == 0
        if recorded and not os.path.exists(recorded):
            return services.AutostartStatus(
                enabled=True, loaded=loaded,
                broken_reason=f"installed, but its python is gone "
                              f"({recorded}) — re-run ginu autostart enable")
        return services.AutostartStatus(enabled=True, loaded=loaded)

    def where(self) -> str:
        """A human location for the facade's "on" line. Not a path a caller
        may act on — Windows' answer is a registry key and Linux's is a
        `.desktop` file, and neither is openable the way this one is."""
        return f"plist {PLIST_PATH}"
