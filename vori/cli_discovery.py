"""Small, read-only probes for the agent CLIs vori knows about.

This is deliberately not configuration discovery.  The registry in
``models.py`` says what vori supports; this module answers what is present on
this machine *right now* and whether that CLI says it has credentials.  It
never reads credential files and never returns account names or tokens.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from .config import CFG
from . import winproc

_TIMEOUT_S = 5
_TTL_S = 30

#: How long a **yes** may be reused as a gate decision, as opposed to as a
#: line on a settings page — `_TTL_S` above is about repaint cost and is far
#: too short for this. A credential is a slowly-changing fact, so a run of
#: four spawns should ask once, not four times. Safe because this is only
#: the front half of the defence: a credential that dies inside the window
#: is caught at turn level by `Turn.auth_failed`.
AUTH_TRUST_S = 300.0

_lock = threading.Lock()
_cached_at = 0.0
_cached: dict[str, dict[str, Any]] = {}
_refreshing = False
_checked_at: float | None = None


@dataclass(frozen=True)
class Cli:
    """One CLI vori knows how to look for. Data, not code.

    Adding a CLI is a row here, which is the whole point: the old shape
    hard-coded two ids in `probe()`, their binaries in one helper, their
    sign-in commands in a dict and their auth parsing in an if/elif, so a
    third CLI meant editing four places and the fourth was always the one
    someone forgot.

    `binary` is a callable rather than a string because `CFG` is the
    user's file/env layer and is resolved per call — the same reason
    `storage/paths.py` resolves the home per call rather than at import.

    `auth` and `login` may be `None`/empty. A CLI whose sign-in we do not
    know offers nothing rather than guessing a command (ON-15), and its
    row reads "installed · sign-in status unknown".
    """
    id: str
    label: str
    binary: Callable[[], str]
    version_args: tuple[str, ...] = ("--version",)
    auth: Callable[[str], str] | None = None
    login: tuple[str, ...] = ()
    #: Where the CLI keeps its own user-level files. Read by the context
    #: scanner (onboarding design §9.1), never by detection.
    home_env: str = ""
    home_default: str = ""
    install_hint: str = ""

    def home(self) -> str:
        """This CLI's user-level directory, override honoured (ON-17)."""
        if self.home_env and os.environ.get(self.home_env):
            return os.path.expanduser(os.environ[self.home_env])
        return os.path.expanduser(self.home_default) if self.home_default else ""


def _auth_claude(binary: str) -> str:
    code, output = _run(binary, ["auth", "status"])
    try:
        payload = json.loads(output)
    except ValueError:
        payload = {}
    if isinstance(payload, dict) and payload.get("loggedIn") is True:
        return "authenticated"
    if isinstance(payload, dict) and payload.get("loggedIn") is False:
        return "unauthenticated"
    return _auth_from_prose(code, output, expect_zero=False)


def _auth_codex(binary: str) -> str:
    code, output = _run(binary, ["login", "status"])
    return _auth_from_prose(code, output, expect_zero=True)


def _auth_from_prose(code: int, output: str, *, expect_zero: bool) -> str:
    text = output.lower()
    if expect_zero and code == 0 and "logged in" in text and "not logged in" not in text:
        return "authenticated"
    if "not logged in" in text or "logged out" in text or "login required" in text:
        return "unauthenticated"
    return "unknown"


#: Anthropic's own native installer, the same one the prerequisites screen's
#: Install button runs — never `npm install -g`, which is the stale route.
#: It drops `claude` in `~/.local/bin` and adds nothing to PATH, which is why
#: `resolve_binary` below checks that directory directly.
_CLAUDE_INSTALL_HINT = (
    "irm https://claude.ai/install.ps1 | iex" if sys.platform.startswith("win")
    else "curl -fsSL https://claude.ai/install.sh | bash")


#: Every CLI vori looks for, in the order a screen lists them.
#:
#: Kiro is detect-only: no auth probe and no sign-in command are
#: documented (R §3.3), so both are empty and the row says so rather than
#: running a guess at someone's shell.
CLIS: tuple[Cli, ...] = (
    Cli("claude", "Claude Code", lambda: CFG.CLAUDE_BIN, ("--version",),
        _auth_claude, ("auth", "login"), "CLAUDE_CONFIG_DIR", "~/.claude",
        _CLAUDE_INSTALL_HINT),
    Cli("codex", "Codex CLI", lambda: CFG.CODEX_BIN, ("--version",),
        _auth_codex, ("login",), "CODEX_HOME", "~/.codex",
        "npm install -g @openai/codex"),
    Cli("kiro", "Kiro CLI", lambda: CFG.KIRO_BIN, ("--version",),
        None, (), "KIRO_HOME", "~/.kiro",
        "see kiro.dev/docs/cli/setup"),
    # Like Kiro, detect-only: its credential probe and sign-in command are
    # both unknown, so both stay empty and the row says "installed ·
    # sign-in status unknown" rather than running a guess at someone's
    # shell (ON-15). Its readiness that DOES matter is reachable — it is a
    # CLI, so `bridge_unavailable_reason` answers None for it and this row
    # is what tells a screen whether the executable is actually there.
    # Its home is where `GEMINI.md` lives (`engine_memory.GEMINI`); no
    # override variable is documented, so none is guessed at.
    Cli("gemini", "Gemini CLI", lambda: CFG.GEMINI_BIN, ("--version",),
        None, (), "", "~/.gemini", "see antigravity.google"),
)

_BY_ID = {c.id: c for c in CLIS}


def cli(name: str) -> Cli | None:
    return _BY_ID.get(name)


def _binary(name: str) -> str:
    row = _BY_ID.get(name)
    return row.binary() if row else ""


def _cli_id_for(binary: str) -> str:
    """Best-effort CLI id from a bare binary name, for the fallback lookup
    below — `claude`, `claude.exe` and `claude.cmd` all mean the `claude`
    row. Safe because every configured `*_BIN` defaults to exactly its CLI
    id (`config.py`: `CLAUDE_BIN = "claude"`, and so on) — this is reading
    that convention back, not inventing one."""
    base = os.path.basename(binary)
    for suffix in (".exe", ".cmd", ".bat", ".ps1"):
        if base.lower().endswith(suffix):
            base = base[: -len(suffix)]
            break
    base = base.lower()
    return _ID_ALIASES.get(base, base)


def _fallback_candidates(cli_id: str) -> list[str]:
    """Known install locations a fresh PATH may not have merged yet,
    checked directly rather than through `os.environ["PATH"]` — so this
    agrees with reality even in a process that never ran
    `onboarding.pathprobe.refresh_environ()`, which is most of them
    (workers, the dreamer's one-shot calls, a plain settings-screen probe
    taken at boot). Claude-specific today: Anthropic's own installer drops
    the `claude` binary in `~/.local/bin` (`claude.exe` in
    `%USERPROFILE%\\.local\\bin` on Windows) and never touches PATH at all
    (ON-7 addendum, found on a real Windows box, the same on a fresh Mac, Tart
    first-run test, where Sign In then said `command not found: claude`). An
    npm-managed install lands a shim in the npm global bin instead
    (`%APPDATA%\\npm\\claude.cmd`, or `<prefix>/bin`), and Homebrew / the old
    `~/.claude/local` installer have their own.
    """
    names = _FALLBACK_NAMES.get(cli_id)
    if not names:
        return []
    home = os.path.expanduser("~")
    if sys.platform.startswith("win"):
        userprofile = os.environ.get("USERPROFILE", "") or home
        appdata = os.environ.get("APPDATA", "")
        out = []
        if cli_id == "claude":
            out.append(os.path.join(userprofile, ".local", "bin", "claude.exe"))
        if appdata:
            out += [os.path.join(appdata, "npm", n + ".cmd") for n in names]
        return out
    dirs = []
    if cli_id == "claude":
        dirs += [os.path.join(home, ".local", "bin"),
                 os.path.join(home, ".claude", "local")]
    prefix = _npm_prefix()
    if prefix:
        dirs.append(os.path.join(prefix, "bin"))
    dirs += ["/opt/homebrew/bin", "/usr/local/bin",
             os.path.join(home, ".npm-global", "bin")]
    return [os.path.join(d, n) for d in dirs for n in names]


#: CLI id -> the binary names its installs may use.
_FALLBACK_NAMES = {"claude": ("claude",), "codex": ("codex",),
                   "gemini": ("gemini", "agy")}
_ID_ALIASES = {"agy": "gemini"}
_NPM_PREFIX: list[str] = []


def _npm_prefix() -> str:
    """`npm prefix -g`, asked once per process and time-boxed; "" when npm is
    not reachable or slow. Never raises."""
    if _NPM_PREFIX:
        return _NPM_PREFIX[0]
    out = ""
    npm = shutil.which("npm")
    if npm:
        try:
            done = subprocess.run([npm, "prefix", "-g"],
                                  stdin=subprocess.DEVNULL, capture_output=True,
                                  text=True, timeout=3.0,
                                  creationflags=winproc.creationflags())
            if done.returncode == 0:
                out = done.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
        _NPM_PREFIX.append(out)   # only cache once npm was reachable
    return out


def _expose_dir(path: str) -> None:
    """A CLI found off PATH is a Node script that needs `node` at spawn time;
    node sits beside the shim in every npm/nvm/Homebrew layout, so put that
    directory on PATH for this process and everything it spawns."""
    d = os.path.dirname(path)
    sep = ";" if sys.platform.startswith("win") else ":"
    parts = os.environ.get("PATH", "").split(sep)
    if d and d not in parts:
        os.environ["PATH"] = sep.join([*parts, d]) if parts != [""] else d


def resolve_binary(binary: str) -> str | None:
    """Where `binary` actually is, so a launcher hands `Popen`/`run` a path
    instead of a bare name.

    THE one resolver — every caller that needs to know whether a CLI can
    actually be run funnels through this, from the settings screen's own
    probe (`_installed`, `_run`) to a live turn's spawn
    (`cli_bridge.ClaudeBridge.start`) to a bare one-shot call
    (`oneshot.run`, the dreamer's own model seam). Before this was true a
    Windows machine could show Settings > Engine reading "signed in" for
    a `claude` that a fresh PowerShell could not find at all — not because
    the two ever looked in genuinely different places, but because the
    settings probe's process had, at some point, had its PATH refreshed
    with the install-location fallback below (a prerequisites-screen visit
    running `pathprobe.refresh_environ()`) and a later spawn either had or
    had not, depending on ordering nothing here controlled. One function,
    called everywhere the question comes up, removes the ordering
    dependency instead of trying to get every caller to run the refresh
    first.
    A bare name (no directory component — the common case, e.g. `"claude"`)
    is looked up with `shutil.which`, which honours `PATHEXT` on Windows.
    `CreateProcess` does not: given a bare name it only ever auto-appends
    `.exe`, so a bare `"claude"` never finds npm's `claude.cmd` global-bin
    shim there, even with it sitting right on `PATH` (cloud install test,
    Windows re-test finding B). Failing that, the known install locations
    `_fallback_candidates` names are checked directly, so this agrees with
    reality even before PATH itself has caught up. An explicit path — a
    `CFG.*_BIN` override — is trusted as given, matching `_installed`'s rule,
    and is never re-resolved.

    `None` means genuinely not found, so a caller can raise its own clean
    refusal instead of leaving the OS to raise a raw `FileNotFoundError` (or,
    on Windows, nothing at all — the same bare name that fails to resolve
    here would also fail inside `Popen`, just later and less legibly).
    """
    if os.path.dirname(binary):
        return binary
    found = shutil.which(binary)
    if found:
        return found
    for candidate in _fallback_candidates(_cli_id_for(binary)):
        if os.path.isfile(candidate) and (
                sys.platform.startswith("win") or os.access(candidate, os.X_OK)):
            _expose_dir(candidate)
            return candidate
    return None


def _installed(binary: str) -> bool:
    # A configured absolute/relative path and a PATH command are both useful
    # deployments.  Do not execute a missing command just to find that out.
    # Routed through `resolve_binary` — the same function a spawn uses —
    # so "installed" can never say yes to a binary a launcher then fails to
    # find; see that function's docstring for the fault this closes.
    if os.path.dirname(binary):
        return os.path.isfile(binary) and os.access(binary, os.X_OK)
    return resolve_binary(binary) is not None


def _run(binary: str, args: list[str]) -> tuple[int, str]:
    try:
        done = subprocess.run([resolve_binary(binary) or binary, *args],
                              stdin=subprocess.DEVNULL,
                              capture_output=True, text=True,
                              timeout=_TIMEOUT_S,
                              creationflags=winproc.creationflags())
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, str(exc)
    return done.returncode, (done.stdout or done.stderr or "").strip()


def _version(binary: str, args: tuple[str, ...]) -> str:
    code, output = _run(binary, list(args))
    if code:
        return ""
    match = re.search(r"\d+\.\d+\.\d+(?:[-.\w]*)?", output)
    return match.group(0) if match else (output.splitlines() or [""])[0][:40]


def _driveable(name: str) -> tuple[bool, str]:
    """Can vori actually run a conversation through this CLI, and if not,
    why not — in the registry's own words.

    Capability, never a hard-coded exclusion (working copy ON-14). The day
    a CLI's bridge lands, `models.py` stops giving a reason and the row
    flips with no change here or on any screen that reads it.
    """
    from . import models
    if name not in models.REGISTRY:
        return False, "no adapter for this CLI yet"
    reason = models.bridge_unavailable_reason(name)
    return reason is None, reason or ""


def _row(spec: Cli, *, probed: bool) -> dict[str, Any]:
    binary = spec.binary()
    installed = _installed(binary) if probed else None
    driveable, reason = _driveable(spec.id)
    return {
        "id": spec.id, "label": spec.label,
        "installed": installed,
        # A CLI with no known auth probe reads "unknown", not
        # "unauthenticated": we have not found out, which is a different
        # thing from having found out that it is signed out (ON-15).
        "auth": ("unavailable" if installed is False else
                 (spec.auth(binary) if (installed and spec.auth) else "unknown")),
        "version": _version(binary, spec.version_args) if installed else "",
        # The sign-in command, so a screen can offer it without keeping its
        # own copy of which CLI calls it what — the drift that would follow
        # is a button that runs the wrong thing. A command, never a
        # credential; empty where no sign-in is known.
        "login": " ".join(login_argv(spec.id)),
        "driveable": driveable,
        "reason": reason,
        "install_hint": spec.install_hint,
        # Shown on screen, so a wrong home override is visible rather than
        # a scan that silently finds nothing (§8.4).
        "home": spec.home(),
    }


def probe(*, force: bool = False) -> dict[str, dict[str, Any]]:
    """Return one safe status record per CLI vori knows about.

    Results are briefly cached because rebuilding the settings slice happens
    on every engine edit, while calling a CLI is still a process spawn.
    """
    global _cached_at, _cached
    with _lock:
        if not force and _cached and time.monotonic() - _cached_at < _TTL_S:
            return {key: dict(value) for key, value in _cached.items()}
    result = {spec.id: _row(spec, probed=True) for spec in CLIS}
    with _lock:
        _cached = result
        _cached_at = time.monotonic()
    return {key: dict(value) for key, value in result.items()}


def snapshot() -> dict[str, dict[str, Any]]:
    """The last probe without starting processes on a state repaint."""
    with _lock:
        if _cached:
            return {key: dict(value) for key, value in _cached.items()}
    return {spec.id: _row(spec, probed=False) for spec in CLIS}


def auth_for(platform: str, *, trust_s: float = AUTH_TRUST_S) -> dict[str, Any]:
    """One CLI's credential status, cheap enough to ask *before* the work.

    This is the front half of "check before the long wait, not after". The
    back half is `Turn.auth_failed`; neither is sufficient alone, because a
    probe can only ever describe the moment it ran.

    Asymmetric, and the asymmetry is the design:

    - a cached **yes** is reused for up to `trust_s`, which is what makes
      this safe to put on a spawn path at all;
    - a cached **no** — signed out, not installed, or unknown — is *never*
      reused. It is re-probed every single time. A negative is the answer
      that refuses work, and the most likely thing the user does after
      being told to sign in is sign in; a gate that went on saying no for
      five minutes afterwards would be worse than no gate.

    A miss costs one process spawn per supported CLI, bounded by
    `_TIMEOUT_S` and measured at 0.11 s (`claude auth status`) and 0.01 s
    (`codex login status`) — against a `git worktree add` on the same path
    that costs an order of magnitude more. `probe` refreshes every CLI at
    once rather than one, deliberately: the cache is read whole by
    `snapshot()` for the settings screen, and a half-updated one would show
    two answers taken at two different times without saying so.
    """
    with _lock:
        row = _cached.get(platform)
        fresh = row and time.monotonic() - _cached_at < trust_s
        if fresh and row.get("auth") == "authenticated":
            return dict(row)
    return probe(force=True).get(
        platform, {"id": platform, "label": platform, "installed": None,
                   "auth": "unknown", "version": ""})


def login_argv(platform: str) -> list[str]:
    """The CLI's own sign-in command, ready to run. Empty for one we have
    no sign-in for, so a caller shows nothing rather than guessing."""
    spec = _BY_ID.get(platform)
    return [spec.binary(), *spec.login] if (spec and spec.login) else []


def refresh_state() -> dict[str, Any]:
    with _lock:
        return {"running": _refreshing, "checked_at": _checked_at}


def _publish() -> None:
    from .state import settingspen
    settingspen.note_engine()


def refresh_async() -> tuple[bool, str]:
    """Hand off bounded status probes; never wait on a CLI in an act handler."""
    global _refreshing
    with _lock:
        if _refreshing:
            return False, "CLI status is already refreshing"
        _refreshing = True

    def run():
        global _refreshing, _checked_at
        try:
            _publish()
            probe(force=True)
        finally:
            with _lock:
                _refreshing = False
                _checked_at = time.time()
            _publish()

    try:
        threading.Thread(target=run, name="cli-status", daemon=True).start()
    except Exception:
        with _lock:
            _refreshing = False
        raise
    return True, "refreshing CLI status"


def reset_for_tests() -> None:
    _NPM_PREFIX.clear()
    global _cached_at, _cached, _refreshing, _checked_at
    with _lock:
        _cached_at, _cached = 0.0, {}
        _refreshing, _checked_at = False, None
