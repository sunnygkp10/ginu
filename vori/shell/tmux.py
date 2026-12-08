"""Every tmux invocation in the codebase lives here — nothing else shells out
to tmux (design.md §1.2). A shell is a tmux session named `vori-<slug>`, and
every verb below is one line from §1.3, run against real tmux 3.7c and
copied down from what it actually did rather than from the man page.

**Preflight, not a doctor framework.** `preflight()` runs `tmux -V` once and
caches the verdict; every other verb consults the cache instead of shelling
out a second time to ask "are you there" before asking the real question —
a resize can fire on every keystroke, and that must stay one process, not
two. `TmuxUnavailable` is the one way a missing or too-old tmux reaches a
caller: never a bare `FileNotFoundError` out of `subprocess.run`, never a
raw stack trace (design.md §6).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass

from ..config import CFG

# `vori-<slug>` is deliberately human-readable rather than opaque — design.md
# assumption 11 wants a shell attachable from a plain `tmux attach` outside
# vori, and a name that says what it is is most of what that needs.
SESSION_PREFIX = "vori-"

# The newest thing this module uses is `window-size manual` (tmux 2.9); one
# release of margin lands on the oldest version still shipped by a
# distribution in support (design.md §6).
VERSION_FLOOR = (3, 0)

CONF_PATH = os.path.join(os.path.dirname(__file__), "vori.tmux.conf")

# Env the attached pty's child process needs (design.md §1.3 "Attach").
# `manager.py` sets this in the forked child; naming tmux invocations,
# including the environment they run under, is this module's job.
ATTACH_ENV = {"TERM": "xterm-256color", "COLORTERM": "truecolor"}

# `#{window_width}x#{window_height}` is not in the design's own written
# format string (§1.3) but IS in the output the design quotes as measured —
# the doc dropped the field it was transcribing. Kept here because resize
# verification and the registry's reconcile pass both need geometry.
_LIST_FORMAT = (
    "#{session_name}|#{session_created}|#{session_activity}|"
    "#{session_attached}|#{pane_current_path}|#{pane_current_command}|"
    "#{window_width}x#{window_height}|"
    "#{pane_dead}|#{pane_dead_status}|#{window_bell_flag}"
)


@dataclass
class Preflight:
    present: bool     # a tmux binary answered -V at all
    version: str      # "3.7c", "" if none was found
    ok: bool          # present AND at or above VERSION_FLOOR
    hint: str         # empty when ok; otherwise the sentence the panel shows
    # empty when ok; otherwise the bare install command Copy should paste —
    # never the sentence above, which reads fine but doesn't run in a shell
    command: str = ""
    # Which binary this preflight actually ran (`tmux`, an explicit
    # `CFG.TMUX_BIN`, or the Mac bundle's own copy — see `_select_binary`).
    # Cached here rather than re-resolved by every verb, so a single
    # preflight and every call it gates agree on which tmux they mean.
    binary: str = ""


class TmuxUnavailable(Exception):
    """Raised by every verb in this module when the cached preflight says
    tmux is missing or under the version floor. Carries the `Preflight` so
    the caller can show `.hint` verbatim instead of re-deriving it."""

    def __init__(self, result: Preflight) -> None:
        self.result = result
        super().__init__(result.hint)


@dataclass
class SessionInfo:
    """One row of `list-sessions`, live from tmux — nothing here is read
    from the registry file (design.md §4: "restore validates against tmux,
    it does not trust the file")."""

    name: str          # "vori-notes" — the raw tmux session name
    slug: str          # "notes" — name with the vori- prefix stripped
    created: float
    activity: float
    attached: bool
    cwd: str
    cmd: str
    cols: int
    rows: int
    # `session_attached` is a COUNT, not a flag — measured 2 with two clients
    # on one session. The manager needs the number, not the boolean: "someone
    # outside vori is looking at this" is `clients > (the ptys vori holds)`,
    # and a boolean cannot answer it (design.md §5, "a second client attaches").
    clients: int = 0
    # `remain-on-exit on` (the conf) keeps a session whose shell exited: the
    # pane reads `pane_dead=1` with the exit status, and the output stays.
    dead: bool = False
    exit_status: int | None = None
    # tmux's own bell flag. Cleared by an attach and never raised while a
    # client is attached to the (only) window — so the manager scans the stream too.
    bell: bool = False


def session_name(slug: str) -> str:
    return f"{SESSION_PREFIX}{slug}"


def slug_of(name: str) -> str:
    return name[len(SESSION_PREFIX):] if name.startswith(SESSION_PREFIX) else name


_preflight_cache: Preflight | None = None


# `ID` / `ID_LIKE` from /etc/os-release -> the package manager's own command.
# `ID_LIKE` is what makes Mint, Pop!_OS, Rocky and the rest resolve: they
# name the family they derive from when their own `ID` is not in this table.
_PKG_COMMANDS = {
    "debian": "sudo apt install tmux", "ubuntu": "sudo apt install tmux",
    "fedora": "sudo dnf install tmux", "rhel": "sudo dnf install tmux",
    "centos": "sudo dnf install tmux", "rocky": "sudo dnf install tmux",
    "almalinux": "sudo dnf install tmux",
    "arch": "sudo pacman -S tmux", "manjaro": "sudo pacman -S tmux",
    "opensuse": "sudo zypper install tmux", "suse": "sudo zypper install tmux",
    "sles": "sudo zypper install tmux",
    "alpine": "sudo apk add tmux",
}

OS_RELEASE_PATH = "/etc/os-release"


def _os_release_ids(path: str) -> list[str]:
    """`ID` first, then each word of `ID_LIKE`; empty if the file is
    unreadable — an unknown distro is a generic hint, never an error."""
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    fields: dict[str, str] = {}
    for line in lines:
        key, sep, value = line.partition("=")
        if sep:
            fields[key.strip()] = value.strip().strip("\"'").lower()
    return ([fields["ID"]] if fields.get("ID") else []) + \
        fields.get("ID_LIKE", "").split()


def install_command(platform: str | None = None,
                    os_release: str | None = None) -> str:
    """The bare command that installs tmux here, or "" when there is none
    to name: Windows (no tmux exists there — never an apt line) and a Linux
    distro this table does not know."""
    platform = platform or sys.platform
    if platform == "darwin":
        return "brew install tmux"
    if not platform.startswith("linux"):
        return ""
    for distro in _os_release_ids(os_release or OS_RELEASE_PATH):
        if distro in _PKG_COMMANDS:
            return _PKG_COMMANDS[distro]
    return ""


def _install_hint() -> str:
    return install_command()


#: `Contents/Resources/bin/tmux` inside a packaged Mac build — a static-ish
#: arm64 tmux, ISC-licensed (its own runtime deps, libevent and ncurses,
#: are BSD and MIT-style; see `THIRD_PARTY_NOTICES.md`), built and signed
#: by `scripts/release.py`'s `step_tmux`/`step_app`. Never present in a
#: source checkout or on Windows/Linux, which carry no bundle at all.
BUNDLED_TMUX_RELPATH = os.path.join("Resources", "bin", "tmux")


def _bundle_root(start: str | None = None) -> str | None:
    """The `…/vori.app/Contents` this module is running from, or None.

    A small, deliberate duplicate of `platform.darwin.audio.bundle_root` —
    that module imports numpy at load time for CoreAudio, and a plain "is
    there a bundled tmux" check on every preflight should not drag the
    audio stack in just to answer it. Same walk, same contract.
    """
    path = os.path.abspath(start or __file__)
    while True:
        parent = os.path.dirname(path)
        if parent == path:
            return None
        path = parent
        if os.path.basename(path) == "Contents" and \
                os.path.dirname(path).endswith(".app"):
            return path


def bundled_tmux(start: str | None = None) -> str | None:
    """The tmux vori ships inside a packaged Mac build, or None off Mac,
    outside a bundle, or when this build carries none.

    `start` is the same test seam as `_bundle_root`'s own — unused in
    production, where the walk always starts from this file.
    """
    if sys.platform != "darwin":
        return None
    root = _bundle_root(start)
    if root is None:
        return None
    path = os.path.join(root, BUNDLED_TMUX_RELPATH)
    return path if os.path.exists(path) else None


def _select_binary() -> str:
    """Which tmux a preflight actually runs.

    An explicit `CFG.TMUX_BIN` is a deliberate override — a developer
    pointing at a specific build — and always wins. Otherwise a system
    tmux already on PATH wins over the bundled copy: it might be newer or
    built with options the bundled binary lacks, and a user's own install
    is never second-guessed. The bundle (Mac only) is the last resort,
    used only once the system has none at all — the whole point of
    shipping it (macprereq).
    """
    if CFG.TMUX_BIN != "tmux":
        return CFG.TMUX_BIN
    if shutil.which("tmux"):
        return "tmux"
    return bundled_tmux() or "tmux"


def _missing_sentence() -> str:
    cmd = _install_hint()
    if cmd:
        return f"tmux not found — install it: {cmd}"
    if sys.platform.startswith("linux"):
        return "tmux not found — install it with your package manager"
    return "tmux not found — shells need tmux, which isn't available on this system"


def _run_preflight() -> Preflight:
    binary = _select_binary()
    try:
        r = subprocess.run(
            [binary, "-V"], capture_output=True, text=True, timeout=5.0
        )
    except FileNotFoundError:
        return Preflight(
            False, "", False, _missing_sentence(), command=_install_hint(),
            binary=binary,
        )
    except Exception as e:
        return Preflight(False, "", False, f"couldn't run tmux -V: {e}", binary=binary)
    out = (r.stdout or r.stderr or "").strip()
    m = re.search(r"(\d+)\.(\d+)", out)
    if not m:
        return Preflight(
            False, out, False, f"couldn't read a version from tmux -V ({out!r})",
            binary=binary,
        )
    version = out.split()[-1] if out else m.group(0)
    found = (int(m.group(1)), int(m.group(2)))
    if found < VERSION_FLOOR:
        floor = ".".join(str(n) for n in VERSION_FLOOR)
        return Preflight(
            True, version, False,
            f"tmux {version} found, Ginu needs {floor} or newer — "
            f"{_install_hint() or 'upgrade it with your package manager'}",
            command=_install_hint(), binary=binary,
        )
    return Preflight(True, version, True, "", binary=binary)


def preflight(*, force: bool = False) -> Preflight:
    """Run and cache the version check. Safe to call often — repeat calls
    without `force=True` are a dict read, not a subprocess."""
    global _preflight_cache
    if _preflight_cache is None or force:
        _preflight_cache = _run_preflight()
    return _preflight_cache


def _ensure() -> None:
    result = preflight()
    if not result.ok:
        raise TmuxUnavailable(result)


def _argv(*args: str) -> list[str]:
    """`[tmux, *args]`, with `-L <socket>` inserted first when `CFG.TMUX_SOCKET`
    is set — the one place both `_tmux()` and `attach_argv()` route through,
    so a private socket can never be threaded through one and forgotten in
    the other.

    The binary named is `preflight().binary` — whatever a preflight already
    settled on (system tmux, an explicit override, or the Mac bundle's own
    copy) — never `CFG.TMUX_BIN` read fresh here, so a verb can never name a
    different tmux than the one its own preflight just checked. `preflight()`
    is a cached dict read after the first call, so this costs nothing extra;
    `attach_argv()` calls this directly, ahead of `_ensure()`, which is why
    the resolution has to live here rather than only in `_run_preflight`.
    """
    base = [preflight().binary or CFG.TMUX_BIN]
    if CFG.TMUX_SOCKET:
        base += ["-L", CFG.TMUX_SOCKET]
    return base + list(args)


def _tmux(*args: str, timeout: float = 10.0) -> subprocess.CompletedProcess:
    _ensure()
    return subprocess.run(
        _argv(*args), capture_output=True, text=True, timeout=timeout
    )


def new_session(slug: str, *, cols: int, rows: int, cwd: str) -> None:
    """Detached, sized and rooted at creation — `-f` so the config above is
    the whole environment tmux runs the session under, never the user's own
    `~/.tmux.conf` (design.md §1.3)."""
    r = _tmux(
        "-f", CONF_PATH, "new-session", "-d", "-s", session_name(slug),
        "-x", str(cols), "-y", str(rows), "-c", os.path.expanduser(cwd) or ".",
    )
    if r.returncode != 0:
        raise RuntimeError(f"tmux new-session failed: {r.stderr.strip()}")
    # Geometry is vori's to set, so a second client never shrinks the window.
    # Set here, on the finished window, and not in vori.tmux.conf: tmux 3.4
    # (Ubuntu 24.04) exits the server outright if the config sets
    # window-size manual while a detached -x/-y session is being created.
    r = _tmux("set-option", "-w", "-t", session_name(slug), "window-size", "manual")
    if r.returncode != 0:
        raise RuntimeError(f"tmux set window-size failed: {r.stderr.strip()}")
    # The conf's `set -g` only applies when `-f` starts a fresh server; a
    # server already running (the user's, from before this option existed)
    # never read it. Setting it on the window here makes every shell vori
    # creates keep its output on exit whichever server it landed on.
    _tmux("set-option", "-w", "-t", session_name(slug) + ":", "remain-on-exit", "on")


def respawn(slug: str, *, cwd: str) -> None:
    """Start a new shell in a stopped session's dead pane (`remain-on-exit`
    kept it), in `cwd`. The session, and so the record's id and name, stay.

    Deliberately no `-k`: without it tmux itself refuses a pane that is
    still alive, so a restart that raced a shell coming back can never kill
    running work. The scrollback above the new prompt is the old output."""
    r = _tmux("respawn-pane", "-t", session_name(slug) + ":",
              "-c", os.path.expanduser(cwd) or ".")
    if r.returncode != 0:
        raise RuntimeError(f"tmux respawn-pane failed: {r.stderr.strip()}")


def has_session(slug: str) -> bool:
    return _tmux("has-session", "-t", session_name(slug)).returncode == 0


def list_sessions() -> list[SessionInfo]:
    """Every tmux session, `vori-*` and otherwise. No server running reads as
    an empty list rather than an error — a fresh machine has never started
    one, and that is not a failure."""
    r = _tmux("list-sessions", "-F", _LIST_FORMAT)
    if r.returncode != 0:
        return []
    out = []
    for line in r.stdout.splitlines():
        parts = line.split("|")
        if len(parts) != 10:
            continue
        name, created, activity, attached, cwd, cmd, geom, dead, status, bell = parts
        cols_s, _, rows_s = geom.partition("x")
        try:
            clients = int(attached)
        except ValueError:
            clients = 0
        out.append(SessionInfo(
            name=name, slug=slug_of(name), created=float(created),
            activity=float(activity), attached=clients > 0, cwd=cwd,
            cmd=cmd, cols=int(cols_s or 0), rows=int(rows_s or 0),
            clients=clients, dead=dead == "1",
            exit_status=int(status) if status.lstrip("-").isdigit() else None,
            bell=bell == "1",
        ))
    return out


def send_keys(slug: str, line: str) -> bool:
    """Type one line into a session's shell and press Enter, as a person
    would. False if tmux refused either half.

    Two calls, not one, and `-l` on the first: `-l` means the text is sent
    literally, so nothing inside `line` can be read as the name of a tmux
    key — `Enter` typed by a user stays the five characters they typed.
    Sending the newline as a key name afterwards is then the only way the
    shell actually runs it, and is the only part that is a key.

    The shell that receives this is a real interactive one belonging to the
    person watching, not a place to run things behind their back: whatever
    is sent here is visible on screen, in their history, and interruptible
    by them.
    """
    if _tmux("send-keys", "-t", session_name(slug), "-l", line).returncode != 0:
        return False
    return _tmux("send-keys", "-t", session_name(slug), "Enter").returncode == 0


def attach_argv(slug: str) -> list[str]:
    """The argv `manager.py` execvp's inside the forked pty child. Building
    the command line is this module's job even though running it under a
    fork is not — see `ATTACH_ENV` for the other half of that child's setup."""
    return _argv("-f", CONF_PATH, "attach-session", "-t", session_name(slug))


def detach_client(tty: str) -> bool:
    """Detach ONE client, named by the tty of the pty vori gave it.

    Corrects design.md §1.3, which writes this as
    `detach-client -t vori-<slug>`. Measured on 3.7c: `-t` here is a
    target-CLIENT, so a session name gives `can't find client: vori-<slug>`
    and rc 1 — every detach in the design as written is a silent no-op that
    happens to look right because closing the master fd detaches anyway.
    Worse, the working session form (`-s`) detaches *every* client of the
    session, which would throw a second browser and an outside
    `tmux attach` off the moment one pane closed — the opposite of §5's
    "both get the byte stream".

    `os.ttyname()` of the slave, taken before the parent closes it, is the
    client's name, and `-t <tty>` detaches exactly that one: measured, the
    other client stayed attached and the detached child exited 0.

    Best-effort, same as before: a client that has already gone is not an
    error worth raising over."""
    return _tmux("detach-client", "-t", tty).returncode == 0


def refresh_client(tty: str) -> bool:
    """Ask tmux to redraw one client's whole screen through its pty.

    The truncation repair's authoritative half (design.md §1.4). Measured:
    `capture-pane` returns the pane's *text*, but tmux's redraw returns
    cursor addressing, erases and the real cursor position — the state a
    text dump cannot carry. Best-effort for the same reason as `detach_client`."""
    return _tmux("refresh-client", "-t", tty).returncode == 0


def resize(slug: str, *, cols: int, rows: int) -> None:
    """Only tmux's own model of the window — `window-size manual` (in the
    conf) means this is the one thing that ever changes it, and the caller
    still owns `TIOCSWINSZ` on the pty's master fd to match (design.md
    §1.3: both calls are required, in this order, or tmux paints at the old
    width)."""
    r = _tmux(
        "resize-window", "-t", session_name(slug), "-x", str(cols), "-y", str(rows)
    )
    if r.returncode != 0:
        raise RuntimeError(f"tmux resize-window failed: {r.stderr.strip()}")


def capture(slug: str, *, history_only: bool = False) -> str:
    """The visible pane with SGR escapes intact (`-e`). `history_only` asks
    for the scrollback above the screen instead (`-S - -E -1`) — the seed
    frame an attach sends before tmux's own repaint paints the visible rows
    on top (design.md §1.4)."""
    args = ["capture-pane", "-p", "-e", "-t", session_name(slug)]
    if history_only:
        args += ["-S", "-", "-E", "-1"]
    r = _tmux(*args)
    if r.returncode != 0:
        raise RuntimeError(f"tmux capture-pane failed: {r.stderr.strip()}")
    return r.stdout


def kill(slug: str) -> bool:
    """Best-effort, same reasoning as `detach`: killing a session that is
    already gone is the common race in the failure paths of §5, not a
    caller error."""
    return _tmux("kill-session", "-t", session_name(slug)).returncode == 0
