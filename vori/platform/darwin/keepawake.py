"""macOS's wake assertion: one `caffeinate -dims -w <our pid>` child.

The assertion itself, and nothing about who wants it. `wakelock.WakeLock`
keeps the refcount-by-reason above the seam — that is vori's policy about
when the machine should stay awake, and it is the same policy on every
target — so what lives here is the two verbs the policy drives.

The `-w os.getpid()` flag is the load-bearing choice and it is a property
of the *service*, not of this implementation: the assertion must die with
this process without a cleanup handler. A bare `caffeinate` child would
survive a crashed vori as an orphan and leave a Mac that never sleeps —
the `pmset disablesleep` failure in another costume, the exact reason
the unattended-run design ruling 1 rejected the
root-level approach. `-w` ties the child's life to this process at the
kernel's end.

Scope, stated once (ruling 1, and interface.md §17): `-d -i -m -s`
prevents display sleep, idle system sleep, disk sleep and (on AC) system
sleep with the **lid open**. Nothing user-space prevents lid-close sleep
without root. Closing the lid still sleeps the Mac, whatever this holds.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
from typing import Callable

from ...capability import Availability
from .. import services

id = "caffeinate"
service = services.KEEP_AWAKE


def available() -> Availability:
    return (Availability.yes() if shutil.which("caffeinate")
            else Availability.no(
                "caffeinate is not on PATH",
                hint="it ships with macOS at /usr/bin/caffeinate; a PATH "
                     "this bare is the thing to fix"))


def build() -> "Caffeinate":
    return Caffeinate()


def _spawn_caffeinate() -> subprocess.Popen:
    return subprocess.Popen(
        ["caffeinate", "-dims", "-w", str(os.getpid())],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


class Caffeinate:
    """`hold()` / `drop()` over one child process.

    `hold()` means *ensure held*, not *increment*: calling it twice is one
    child, and calling it again after the child died out from under us —
    killed by hand, reaped by something else — respawns it. That respawn
    is behaviour the interface promises, not an implementation detail, and
    it is why `hold()` is cheap enough for `WakeLock.acquire` to call on
    every acquire rather than tracking liveness itself.

    A machine that cannot spawn the child at all (a sandbox refusing it)
    degrades to no assertion rather than costing the caller's thread an
    exception. The wake assertion is the one thing here that is better
    missing than fatal: a Mac that sleeps mid-task is a bad night, and a
    voice session that will not start is a worse one.
    """

    id = "caffeinate"

    def __init__(self, spawn: Callable[[], subprocess.Popen] = _spawn_caffeinate) -> None:
        self._spawn = spawn
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None

    def with_spawn(self, spawn: Callable[[], subprocess.Popen]) -> "Caffeinate":
        """A second unit driving an injected process factory, for tests.

        A *new* instance rather than a mutation of this one: the selected
        service is a process-wide singleton, and a test that swapped the
        spawner on it would hand every other holder of the assertion a
        fake child. `WakeLock(spawn=…)` is the only caller.
        """
        return Caffeinate(spawn)

    def hold(self) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return
            try:
                self._proc = self._spawn()
            except Exception:
                self._proc = None

    def drop(self) -> None:
        with self._lock:
            proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            proc.terminate()
        except Exception:
            pass
