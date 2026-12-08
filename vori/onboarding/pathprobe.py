"""Rebuild `PATH` for a prerequisite re-check (ON-16's fresh-install gap).

`os.environ["PATH"]` is inherited once, at process spawn. A tool installed
*after* vori started — someone runs the installer while the Prerequisites
screen is open — never lands on it, so a naive re-check keeps every probe
(`shutil.which`, `subprocess.run` with a bare command) answering "missing"
until the whole app restarts. That defeats the point of *Re-check* (ON-11):
the moment that matters is exactly the one a stale PATH cannot see.

`refresh_environ()` re-derives PATH from the OS's own source of truth —
the registry on Windows, well-known install directories elsewhere — merges
anything new onto the front of the running value, and writes the merged
string back into `os.environ["PATH"]`. Every lookup after that call sees
it: `shutil.which` reads `os.environ` at call time, and `subprocess.run`/
`Popen` inherit the current environment by reference when no explicit
`env=` is passed (`cli_bridge.py`'s `dict(os.environ)`, `cli_discovery.py`'s
`resolve_binary`, `storage/git.py`'s bare `["git", ...]` all do this) — so
one mutation here is enough; nothing downstream needs to change.

`prereqs.check()` calls this before every probe, so it runs on the initial
boot check, the manual *Re-check* button, and the screen's own auto-refresh
alike.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from typing import Callable

from .. import winproc

#: `(hive_name, subkey) -> the key's "Path" value, or "" when absent.`
#: `hive_name` is a `winreg` constant's attribute name ("HKEY_LOCAL_MACHINE",
#: "HKEY_CURRENT_USER") rather than the constant itself, so this stays
#: importable — and fakeable in a test — on a machine with no `winreg` at
#: all.
RegistryReader = Callable[[str, str], str]

#: The two keys Windows itself merges into a fresh process's PATH at
#: logon — system-wide, then per-user (`setx`/the Environment Variables
#: dialog write here). Reading them straight is how a re-check sees an
#: install that ran after this process started without needing the
#: broadcast `WM_SETTINGCHANGE` message every launcher is supposed to send
#: and not all of them do.
_HKLM_SUBKEY = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
_HKCU_SUBKEY = "Environment"


def _expand(value: str) -> str:
    """`%VARS%` expanded against `os.environ`.

    `ntpath.expandvars` is pure string handling — no filesystem or registry
    call — so it is safe to use on every platform, including inside a test
    running on macOS/Linux against a faked Windows registry value.
    """
    if not value:
        return ""
    import ntpath
    return ntpath.expandvars(value)


def _default_registry_reader(hive_name: str, subkey: str) -> str:
    from ..platform.windows.pathprobe import default_registry_reader
    return default_registry_reader(hive_name, subkey)


#: `(hive_name, subkey, value) -> None`, writing the raw (unexpanded)
#: string as `REG_EXPAND_SZ` — same fakeable-in-a-test shape as
#: `RegistryReader`, and for the same reason.
RegistryWriter = Callable[[str, str, str], None]


def _default_registry_writer(hive_name: str, subkey: str, value: str) -> None:
    from ..platform.windows.pathprobe import default_registry_writer
    default_registry_writer(hive_name, subkey, value)


#: `() -> None`, telling other top-level windows the environment changed.
#: Fakeable in a test for the same reason the reader/writer are — a test
#: must never touch `ctypes.windll`, which does not exist off Windows.
Broadcaster = Callable[[], None]


def _default_broadcaster() -> None:
    from ..platform.windows.pathprobe import broadcast_environment_change
    broadcast_environment_change()


def _windows_candidates() -> list[str]:
    """Install directories a launcher may not have broadcast yet.

    Named after the three tools the Prerequisites screen actually checks
    for (git, a driveable CLI) plus the runtime node/npm need to run one —
    not a general PATH-repair tool. `%USERPROFILE%\\.local\\bin` earns its
    place here for a very concrete reason: Anthropic's own Windows
    installer (`irm https://claude.ai/install.ps1 | iex`) drops `claude`
    there and does not touch PATH at all — it prints "not in your PATH,
    add it yourself" and stops (found on a real Windows box, ON-7
    addendum). Without this, `onboarding_install` could finish the CLI
    install and the row would still read missing until the user did that
    by hand.
    """
    program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    appdata = os.environ.get("APPDATA", "")
    userprofile = os.environ.get("USERPROFILE", "")
    candidates = [
        os.path.join(program_files, "Git", "cmd"),
        os.path.join(program_files, "nodejs"),
    ]
    if appdata:
        candidates.append(os.path.join(appdata, "npm"))
    if userprofile:
        candidates.append(os.path.join(userprofile, ".local", "bin"))
    return candidates


def _unix_candidates() -> list[str]:
    home = os.path.expanduser("~")
    candidates = [
        "/opt/homebrew/bin", "/opt/homebrew/sbin",
        "/usr/local/bin", "/usr/local/sbin",
        os.path.join(home, ".local", "bin"),
        os.path.join(home, ".npm-global", "bin"),
    ]
    npm_prefix = _npm_global_prefix()
    if npm_prefix:
        candidates.append(os.path.join(npm_prefix, "bin"))
    return candidates


def _npm_global_prefix() -> str:
    """`npm config get prefix`, best-effort.

    Only worth asking once npm itself is reachable — the standard
    Homebrew/nvm-free locations above already cover the common case, so
    this only matters for a custom prefix. Never fatal: a probe with no
    npm on PATH, or one that hangs or errors, reads as "no extra
    candidate", not a refusal to check anything else.
    """
    npm = shutil.which("npm")
    if not npm:
        return ""
    try:
        done = subprocess.run([npm, "config", "get", "prefix"],
                              stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=3.0,
                              creationflags=winproc.creationflags())
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def _merge(existing: list[str], extra: list[str], *, sep: str,
           case_insensitive: bool) -> str:
    """`existing` (PATH-shaped strings, split on `sep`) with any directory
    in `extra` that is real and not already present appended, in order."""
    seen: set[str] = set()
    ordered: list[str] = []

    def key(p: str) -> str:
        return p.lower() if case_insensitive else p

    for chunk in existing:
        for piece in chunk.split(sep):
            piece = piece.strip()
            if not piece or key(piece) in seen:
                continue
            seen.add(key(piece))
            ordered.append(piece)
    for cand in extra:
        if not cand or key(cand) in seen or not os.path.isdir(cand):
            continue
        seen.add(key(cand))
        ordered.append(cand)
    return sep.join(ordered)


def rebuild_windows_path(current: str, *, reader: RegistryReader | None = None) -> str:
    reader = reader or _default_registry_reader
    system = _expand(reader("HKEY_LOCAL_MACHINE", _HKLM_SUBKEY))
    user = _expand(reader("HKEY_CURRENT_USER", _HKCU_SUBKEY))
    return _merge([system, user, current], _windows_candidates(),
                  sep=";", case_insensitive=True)


def rebuild_unix_path(current: str) -> str:
    return _merge([current], _unix_candidates(), sep=":", case_insensitive=False)


def rebuild(*, reader: RegistryReader | None = None) -> str:
    """The merged PATH this machine should have right now, without writing
    anything. Split out from `refresh_environ()` so a test can assert on
    the computed value without touching `os.environ`."""
    current = os.environ.get("PATH", "")
    if sys.platform.startswith("win"):
        return rebuild_windows_path(current, reader=reader)
    return rebuild_unix_path(current)


def _login_shell_path(timeout: float = 2.0) -> str:
    """PATH as the user's login shell builds it — what a Dock/Finder launch
    never inherits. Time-boxed and fail-soft: "" on any problem."""
    shell = os.environ.get("SHELL") or "/bin/zsh"
    mark = "__VORI_PATH__"
    try:
        done = subprocess.run(
            [shell, "-ilc", f'printf "{mark}%s{mark}" "$PATH"'],
            stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdout=subprocess.PIPE, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return ""
    out = done.stdout
    if out.count(mark) < 2:
        return ""
    return out.split(mark)[1].strip()


def bootstrap_environ(*, login_shell: Callable[[], str] | None = None,
                      reader: RegistryReader | None = None) -> str:
    """Once, at startup, before any CLI probe: merge the user's real PATH into
    `os.environ` so this process and everything it spawns (workers, the
    dreamer's one-shot calls, codex finding its `node`) see it. On Mac/Linux
    that includes the login shell's PATH; idempotent and never raises."""
    try:
        if not sys.platform.startswith("win"):
            probe = login_shell or _login_shell_path
            shell_path = probe()
            if shell_path:
                cur = os.environ.get("PATH", "")
                os.environ["PATH"] = _merge([cur, shell_path], [], sep=":",
                                            case_insensitive=False)
        return refresh_environ(reader=reader)
    except Exception:       # noqa: BLE001 — startup must never fail on this
        return os.environ.get("PATH", "")


def refresh_environ(*, reader: RegistryReader | None = None) -> str:
    """Rebuild PATH and write it into `os.environ` in-process.

    Every lookup after this call — `shutil.which`, a `subprocess.run`/
    `Popen` with no explicit `env=` — sees the merged value with no
    restart. Returns the merged string.
    """
    merged = rebuild(reader=reader)
    if merged:
        os.environ["PATH"] = merged
    return merged


def ensure_user_path_has(directory: str, *, reader: RegistryReader | None = None,
                         writer: RegistryWriter | None = None,
                         broadcaster: Broadcaster | None = None) -> bool:
    """Add `directory` to HKCU's own `Path` if it is not already there,
    case-insensitively, preserving `REG_EXPAND_SZ`. Returns whether a
    write happened — a no-op reports `False` rather than writing an
    unchanged value back.

    Windows only, and a no-op everywhere else: this is `install_acts.py`'s
    fix-up after the Claude CLI's own installer finishes (it drops
    `claude` in `%USERPROFILE%\\.local\\bin` and never touches PATH
    itself), not a general registry-editing tool. `refresh_environ()`
    already sees the new directory this process's own way (`_windows_
    candidates`); this is the one write that makes a *plain terminal*,
    opened fresh after the install, see it too — and, since a registry
    write alone does not reach an already-running Explorer, only once
    `broadcast_environment_change()` runs after it (a no-op result never
    broadcasts: nothing changed for anyone to hear about).
    """
    if not sys.platform.startswith("win") or not directory:
        return False
    reader = reader or _default_registry_reader
    writer = writer or _default_registry_writer
    broadcaster = broadcaster or _default_broadcaster
    current = reader("HKEY_CURRENT_USER", _HKCU_SUBKEY)
    parts = [p for p in current.split(";") if p.strip()]
    if any(p.strip().lower() == directory.lower() for p in parts):
        return False
    new_value = ";".join([*parts, directory]) if parts else directory
    writer("HKEY_CURRENT_USER", _HKCU_SUBKEY, new_value)
    # Never allowed to turn a successful write into a failed one: the PATH
    # is already correct at this point regardless of what happens next.
    try:
        broadcaster()
    except Exception:
        pass
    return True


#: Marks the line `ensure_profile_path_has` owns, so a second run finds it
#: and writes nothing — and a person reading their own `.zprofile` can see
#: where it came from.
_PROFILE_MARK = "# added by Ginu: Claude CLI install directory"


def ensure_profile_path_has(directory: str, *, home: str | None = None) -> list[str]:
    """Put `directory` on PATH for *login shells* on macOS and Linux —
    the Unix twin of `ensure_user_path_has`. Returns the profile files that
    were written; `[]` means nothing changed (already there, or not a Unix).
    Anthropic's native installer drops `claude` in `~/.local/bin` and does
    not touch PATH (Tart first-run test: Sign In opened Terminal
    and the shell said `command not found: claude`). Terminal.app opens a
    *login* shell, so `~/.zprofile` (zsh, the Mac default) and
    `~/.bash_profile` are the files that matter.

    Idempotent two ways: our own marker line, and any existing line that
    already names the directory. Every profile that already exists gets the
    line; if none does, one is created (`~/.zprofile` on macOS,
    `~/.profile` on Linux) — a `~/.bash_profile` is never created on its
    own, because bash reads it *instead of* `~/.profile` and creating it
    would silently shadow the user's existing setup.
    """
    if sys.platform.startswith("win") or not directory:
        return []
    home = home or os.path.expanduser("~")
    shown = directory
    if directory == os.path.join(home, ".local", "bin"):
        shown = "$HOME/.local/bin"
    line = f'export PATH="{shown}:$PATH"'
    existing = [os.path.join(home, n) for n in (".zprofile", ".bash_profile")
                if os.path.isfile(os.path.join(home, n))]
    if not existing:
        existing = [os.path.join(
            home, ".zprofile" if sys.platform == "darwin" else ".profile")]
    written: list[str] = []
    for path in existing:
        try:
            try:
                with open(path, encoding="utf-8") as f:
                    body = f.read()
            except FileNotFoundError:
                body = ""
            if _PROFILE_MARK in body or directory in body or shown in body:
                continue
            lead = "" if not body or body.endswith("\n") else "\n"
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"{lead}\n{_PROFILE_MARK}\n{line}\n")
            written.append(path)
        except OSError:
            continue        # PATH housekeeping never breaks an install
    return written
