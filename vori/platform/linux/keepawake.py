"""Keep awake — Linux, `systemd-inhibit` (§1.2).

The same shape as macOS's `caffeinate -dims -w <pid>` (`wakelock.py`): one
child process holding the inhibitor for as long as it lives, spawned with
`PR_SET_PDEATHSIG` so it dies with this process even if nobody calls
`drop()` — no cleanup handler to forget, the same property the docstring
on `KeepAwake` asks for.

`_spawn` is a constructor parameter precisely so the unit tests never
spawn a real `systemd-inhibit`: they drive `LinuxKeepAwake` against a fake
process object, and `build()` is the only place the real subprocess is
wired in.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from typing import Callable, Protocol

from ...capability import Availability
from .. import services as S

id = "systemd_inhibit"
service = S.KEEP_AWAKE

_PR_SET_PDEATHSIG = 1
_SIGTERM = 15


class _Proc(Protocol):
    def poll(self) -> int | None: ...
    def terminate(self) -> None: ...
    def wait(self, timeout: float | None = None) -> int: ...


def available() -> Availability:
    if sys.platform != "linux":
        return Availability.no(
            f"linux.keepawake only runs on Linux (this is {sys.platform})")
    if shutil.which("systemd-inhibit") is None:
        return Availability.no(
            "no systemd-inhibit — the machine may sleep during long tasks",
            hint="install systemd, or run a desktop environment that ships it")
    return Availability.yes()


def build() -> "LinuxKeepAwake":
    return LinuxKeepAwake(_spawn)


class LinuxKeepAwake:
    id = id

    def __init__(self, spawn: Callable[[], _Proc]):
        self._spawn = spawn
        self._proc: _Proc | None = None

    def hold(self) -> None:
        # Ensure held, not increment: a live child is one assertion no
        # matter how many times this is called, and re-take it if the
        # previous child was reaped out from under us.
        if self._proc is not None and self._proc.poll() is None:
            return
        self._proc = self._spawn()

    def drop(self) -> None:
        if self._proc is None:
            return
        if self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=2.0)
            except Exception:
                pass
        self._proc = None


def _set_pdeathsig() -> None:  # pragma: no cover — runs in the forked child
    import ctypes

    libc = ctypes.CDLL("libc.so.6", use_errno=True)
    libc.prctl(_PR_SET_PDEATHSIG, _SIGTERM, 0, 0, 0)


def _spawn() -> subprocess.Popen:
    return subprocess.Popen(
        ["systemd-inhibit", "--what=idle:sleep", "--who=Ginu",
         "--why=voice session active", "--mode=block", "sleep", "infinity"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        preexec_fn=_set_pdeathsig,
    )
