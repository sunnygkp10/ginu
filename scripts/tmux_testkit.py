"""Every test that starts a REAL tmux server goes through here.
A tmux server daemonises: it reparents to init and outlives whatever asked
for it. So the usual "clean up in a `finally`" is not a plan, it is a hope —
`kill -9` on the test process, a task timeout, a hand `pkill`, and
teardown simply never runs. Leftover servers can live for hours, each rendering
an infinite `yes` at 100 % of a core, next to
~200 stale `vori-test-*` socket files from every run that ever died badly.

The standard this module is written to is **"the machine is clean after
`kill -9`"**, not "teardown ran". Nothing in one process can guarantee that,
so it is four independent layers, each of which is enough on its own for a
different way of dying:

1. **The busy command is bounded by construction** (`busy_command`). The
   fixture that floods a pane is `yes` with a killer alongside it, so an
   orphaned server goes idle by itself after N seconds. This is the layer
   that survives *everything*, including this file being bypassed by a
   future test that hand-rolls its own server — an orphan that costs nothing
   after a minute is a far smaller bug than one that spins forever.

2. **A sibling watchdog owns the socket** (`private_socket`). A detached
   `/bin/sh` polls the owning PID and kills the server within ~1 s of it
   disappearing, however it disappeared. This is the layer that covers
   `kill -9`, where no Python code of ours will ever run again.

3. **Normal teardown** — `atexit`, plus handlers that turn SIGTERM/SIGHUP
   into a normal exit so the interpreter's own teardown (and every test's
   `finally`) still runs. SIGINT already does this via `KeyboardInterrupt`.
   This is the fast, deterministic path for the 99 % of runs that end well.

4. **A sweep at the edges of a run** (`sweep`). `run_offline_tests.py` calls
   it before and after the suite, and `private_socket()` calls it before
   claiming a name, so wreckage left by an older revision — or by a layer
   that somehow missed — is reclaimed rather than accumulating for months.

Layer 3 is the only one anybody usually sees working. It is also the only
one that a `kill -9` removes, which is the whole reason for the other three.

**The default socket is never touched.** The user's real vori shells live on
`default`; `sweep` refuses, loudly, any socket name that is not
`vori-test-*`, and `_kill_server` asserts the same thing one level down
(a leaked tmux server is what happens when a test is
careless with someone else's tmux).
"""

from __future__ import annotations

import atexit
import getpass
import os
import pathlib
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

# Sockets this module owns. Anything not matching this is somebody else's and
# is never killed, listed or unlinked — see the module docstring.
SOCKET_PREFIX = "vori-test-"

# `vori-test-<pid>-<hex>`. The PID is in the name on purpose: it is what lets
# a sweep in one worktree tell a genuinely orphaned server from another
# worktree's suite running right now, without a lock file or a registry.
_NAME_RE = re.compile(rf"^{re.escape(SOCKET_PREFIX)}(\d+)-[0-9a-f]+$")

# How long the watchdog waits before killing the server even though the owner
# still looks alive. Only reachable if a test hangs (the runner's own per-test
# timeout is 300 s) or if the owner's PID was recycled onto a live process, so
# it is deliberately far above any real run rather than tuned.
WATCHDOG_TTL_S = int(os.environ.get("VORI_TMUX_TEST_TTL", "900"))

# A socket whose name carries no PID predates this module, so nothing running
# can own it — but another worktree might still be on the old revision, so
# give it a wide berth before reclaiming.
LEGACY_MIN_AGE_S = 900.0

# ...and a PID-named socket whose owner still answers `kill -0` is only
# reclaimed once it is far older than any suite can legitimately be, which is
# the PID-reuse escape hatch.
MAX_AGE_S = 1800.0

_armed: dict[str, int] = {}          # socket name -> watchdog pid
_handlers_installed = False


# ---------------------------------------------------------------------------
# where tmux keeps its sockets
# ---------------------------------------------------------------------------

def socket_dir() -> pathlib.Path:
    """`tmux -L <name>` resolves to `$TMUX_TMPDIR/tmux-<uid>/<name>`, falling
    back to `/tmp` — measured, not read off the man page: on this machine
    that resolves through the symlink to `/private/tmp/tmux-501/`.

    `os.getuid` does not exist in Python's `os` module on Windows at all
    (not "returns nothing" — the attribute is absent), and there is no tmux
    on Windows to resolve a path for in the first place, so nothing there
    ever reads this value for real; `tmux_available()` is what keeps `sweep`
    from calling this function on a box with no tmux to sweep. It still has
    to return *something* real rather than raise, for `socket_path()` and
    direct callers, so the fallback reuses `getpass.getuser()` — the same
    per-user identifier `vori/report_excerpt.py` already uses — paired with
    `tempfile.gettempdir()` instead of `/tmp`: unlike POSIX's `/tmp`, which
    is shared across every account on the box (hence tmux salting it with a
    uid), Windows' temp root is already per-user (`%TEMP%`), so the pairing
    is stable and never collides without needing a numeric id at all."""
    getuid = getattr(os, "getuid", None)
    if getuid is None:
        return pathlib.Path(tempfile.gettempdir()) / f"tmux-{getpass.getuser()}"
    base = os.environ.get("TMUX_TMPDIR") or "/tmp"
    return pathlib.Path(base) / f"tmux-{getuid()}"


def socket_path(name: str) -> pathlib.Path:
    return socket_dir() / name


def tmux_available() -> bool:
    """Whether `CFG.TMUX_BIN` resolves to a real binary on `PATH`.

    This, not `sys.platform`, is what `sweep()` and `run_offline_tests.py`
    gate on: the question a cleanup sweep actually needs answered is "is
    there a tmux to have left wreckage behind", not "is this POSIX". They
    usually agree (Windows has no tmux) but they are not the same question
    — a POSIX box that simply never installed tmux (the Linux CI job's own
    "GUESS, labelled as one" about `ubuntu-latest`) answers this correctly
    where a platform check would lie and say yes."""
    return shutil.which(CFG.TMUX_BIN) is not None


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


# ---------------------------------------------------------------------------
# layer 1 — the busy command is bounded by construction
# ---------------------------------------------------------------------------

def busy_command(*, token: str = "voribusy", megabytes: int = 800) -> str:
    """A `yes` flood that stops on its own, for tests that need a pane
    producing output faster than anything can consume it.

    Two things had to be true at once:

    - **Ctrl-C must still stop it**, because that is how the overflow test in
      `test_shell_manager.py` ends its flood.
    - **An orphan must stop anyway**, so a server left behind by a `kill -9`
      goes idle instead of rendering `yes` at 100 % of a core forever.

    A *time* bound was the first attempt and is a trap worth recording. Any
    shape of `yes ... & (sleep N; kill $!) &` has to run under `sh -c`, and
    POSIX requires a non-interactive shell to set SIGINT to **ignored** in an
    asynchronous subshell. Measured on this machine: Ctrl-C killed the `sh`
    and left `yes` orphaned onto init, still flooding the pty — the pane's
    own zsh could no longer get a keystroke in edgeways. That is the bug being
    fixed, made worse and harder to see.

    So the bound is bytes, through one plain foreground pipeline with no
    async job anywhere in it. Both halves sit in the pane's foreground process
    group and both die on Ctrl-C.

    Sizing, measured rather than guessed: an unattached pane sustains ~28 MB/s
    (200 MB in ~7 s), so the 800 MB default caps an orphan's burn near 30 s.
    The overflow test's flood window is ~7.6 s *with a client attached*, which
    is slower still, so it uses at most a quarter of the allowance — the
    margin is wide in both directions at once."""
    return f"yes {token * 3} | head -c {megabytes * 1000 * 1000}"


# ---------------------------------------------------------------------------
# layer 2 + 3 — a private socket, a watchdog, and ordinary teardown
# ---------------------------------------------------------------------------

def _watchdog_script(sock: str, pid: int, ttl: int) -> str:
    """Poll the owner, then kill the server and unlink the socket.

    `kill -0` rather than `wait`, because the watchdog is deliberately NOT a
    child of the process it is watching — it is `start_new_session`'d so that
    killing the test's process group, or the process group dying with a
    terminal, leaves it standing. Polling once a second is what makes the
    machine clean within about a second of a `kill -9`."""
    path = socket_path(sock)
    return (
        f'i=0; while [ "$i" -lt {ttl} ]; do\n'
        f'  kill -0 {pid} 2>/dev/null || break\n'
        f"  sleep 1; i=$((i+1))\n"
        f"done\n"
        f'"{CFG.TMUX_BIN}" -L {sock} kill-server >/dev/null 2>&1\n'
        f'rm -f "{path}"\n'
    )


def _install_handlers() -> None:
    """Make SIGTERM and SIGHUP exit the way SIGINT already does.

    Default disposition for both is immediate termination: no `finally`, no
    `atexit`, no teardown. `raise SystemExit` from the handler puts them back
    on the ordinary unwinding path, which is the only reason layer 3 covers
    anything more than a clean return."""
    global _handlers_installed
    if _handlers_installed:
        return
    _handlers_installed = True

    def _bail(signum, _frame):
        raise SystemExit(128 + signum)

    for sig in (signal.SIGTERM, signal.SIGHUP):
        try:
            signal.signal(sig, _bail)
        except (ValueError, OSError):
            pass          # not the main thread, or not supported — layer 2 covers it


def private_socket(*, sweep_first: bool = True) -> str:
    """Point `CFG.TMUX_SOCKET` at a fresh private socket and arm every layer
    that can be armed from inside this process. Returns the socket name.

    Call this BEFORE importing anything that reads `CFG.TMUX_SOCKET`, which
    in practice means directly under the `from vori.config import CFG` at the
    top of a test — the same place the tests already set the name by hand."""
    if sweep_first:
        sweep()
    sock = f"{SOCKET_PREFIX}{os.getpid()}-{uuid.uuid4().hex[:8]}"
    CFG.TMUX_SOCKET = sock
    _install_handlers()
    try:
        wd = subprocess.Popen(
            ["/bin/sh", "-c", _watchdog_script(sock, os.getpid(), WATCHDOG_TTL_S)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True,
        )
        _armed[sock] = wd.pid
    except Exception:
        _armed[sock] = 0          # no watchdog; layers 1, 3 and 4 still apply
    atexit.register(release, sock)
    return sock


def release(sock: str) -> None:
    """Tear one private socket down for good: kill the server, unlink the
    socket file, then kill the watchdog that would otherwise linger up to a
    second doing the same job. Idempotent — `atexit` and an explicit call in a
    test's `finally` both landing here is the expected case."""
    if not sock or not sock.startswith(SOCKET_PREFIX):
        return
    _kill_server(sock)
    wd = _armed.pop(sock, 0)
    if wd:
        try:
            os.kill(wd, signal.SIGKILL)
            os.waitpid(wd, 0)
        except (ProcessLookupError, ChildProcessError, PermissionError):
            pass


# ---------------------------------------------------------------------------
# layer 4 — the sweep
# ---------------------------------------------------------------------------

def _server_alive(sock: str) -> bool:
    """Connect to the socket directly rather than shelling out. A dead socket
    file answers ECONNREFUSED immediately, which matters because the first
    sweep on this machine had ~200 of them to get through and 200 `tmux`
    processes to say "nothing here" is a silly way to spend a second."""
    s = socket.socket(socket.AF_UNIX)
    try:
        s.settimeout(2.0)
        s.connect(str(socket_path(sock)))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _kill_server(sock: str) -> None:
    """The only place this module runs `kill-server`. The assert is the point
    of the function existing at all: `-L default` here would take out every
    shell the user has open."""
    assert sock.startswith(SOCKET_PREFIX), f"refusing to kill-server on {sock!r}"
    if _server_alive(sock):
        try:
            subprocess.run([CFG.TMUX_BIN, "-L", sock, "kill-server"],
                           capture_output=True, timeout=10.0)
        except Exception:
            pass
    try:
        socket_path(sock).unlink()
    except OSError:
        pass


def _sweepable(path: pathlib.Path, *, now: float) -> str | None:
    """Why this socket may be reclaimed, or None to leave it alone.

    The whole job here is telling an orphan from another worktree's suite
    running at this very moment — five parallel runs is a normal morning on
    this machine, and a sweep that kills a live sibling's server is a worse
    bug than the leak it is fixing."""
    name = path.name
    if not name.startswith(SOCKET_PREFIX):
        return None
    if name == CFG.TMUX_SOCKET or name in _armed:
        return None                                  # ours, and still running
    try:
        age = now - path.lstat().st_mtime
    except OSError:
        return None
    m = _NAME_RE.match(name)
    if m is None:
        # No PID in the name: predates this module, so nothing alive owns it.
        # Still aged out, because another worktree may be on the old revision.
        return "orphan (legacy name)" if age >= LEGACY_MIN_AGE_S else None
    pid = int(m.group(1))
    if not _alive(pid):
        return f"owner pid {pid} is gone"
    if age >= MAX_AGE_S:
        return f"age {age / 60:.0f} min (pid {pid} alive — recycled?)"
    return None


def sweep(*, verbose: bool = False) -> list[tuple[str, str]]:
    """Reclaim every stale `vori-test-*` socket: kill any server still on it,
    unlink the file. Returns `(socket, reason)` for each one taken.

    A no-op, not a crash and not a silent lie, where there is no tmux to
    sweep after (`tmux_available()`) — most commonly Windows, which has none
    at all, but this also covers a POSIX box that just never installed it.
    `verbose=True` says so explicitly rather than looking identical to "swept
    and found nothing stale", which is a different, meaningful fact."""
    if not tmux_available():
        if verbose:
            print(f"  tmux_testkit: no {CFG.TMUX_BIN!r} on PATH — nothing to sweep")
        return []
    d = socket_dir()
    if not d.is_dir():
        return []
    now = time.time()
    taken: list[tuple[str, str]] = []
    for path in sorted(d.iterdir()):
        try:
            reason = _sweepable(path, now=now)
        except Exception:
            continue
        if reason is None:
            continue
        _kill_server(path.name)
        taken.append((path.name, reason))
    if verbose and taken:
        print(f"  tmux_testkit: reclaimed {len(taken)} stale test socket(s)")
        for name, reason in taken[:5]:
            print(f"    {name}  — {reason}")
        if len(taken) > 5:
            print(f"    ... and {len(taken) - 5} more")
    return taken


def live_test_servers() -> list[str]:
    """Socket names under `vori-test-*` that still have a server answering.
    Used by the leak test to assert the machine is clean; cheap enough that
    the sweep does not need it."""
    d = socket_dir()
    if not d.is_dir():
        return []
    return [p.name for p in sorted(d.iterdir())
            if p.name.startswith(SOCKET_PREFIX) and _server_alive(p.name)]
