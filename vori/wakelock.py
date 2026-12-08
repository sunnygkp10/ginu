"""vori holds its own wake assertion whenever it has work.

The requirement is the unattended-run design's, measured
before it was designed: voice interaction produces zero HID input, so a
hands-free assistant is the one kind of program that can be working
continuously and look completely idle to macOS. An unattended run can stall
simply because nothing held sleep off. The usual workaround is a `caffeinate`
kept running by hand in a spare
terminal, and a habitual workaround is the evidence the product should own
the behaviour.

So: one refcounted holder of one wake assertion. Callers name a *reason* —
"voice session", "background tasks", "remote session" — and the assertion
is held while any reason is, released when the last one goes.
remote-build-plan.md remote/10 is deliberately **one caller of this, not
the owner** (the failure doc's own re-scoping): the stall it exists to
prevent had nothing to do with remote.

**The refcount is the part that is vori's, and it stays here** (design
§1.2). Who wants the machine awake, and the rule that the last reason
wins, are the same on every operating system. What differs is the
assertion itself — `caffeinate -dims -w <pid>` on macOS,
`systemd-inhibit` on Linux, `SetThreadExecutionState` on Windows — and
that is the `KeepAwake` service, one `hold()` and one `drop()`, selected
by `vori/platform/select.py`.

Two properties of the assertion are the service's promise rather than any
one implementation's habit, and the code here depends on both. `hold()`
means *ensure held*: calling it on every acquire is correct and cheap, and
it re-takes an assertion the OS dropped, which is the crash-recovery path
the plan asks for. And the assertion dies with this process without a
cleanup handler — so a crashed vori never leaves a machine that will not
sleep.

Scope, stated once (ruling 1, and interface.md §17): on macOS this
prevents display sleep, idle system sleep, disk sleep and (on AC) system
sleep with the **lid open**. Nothing user-space prevents lid-close sleep
without root. Closing the lid still sleeps the Mac, whatever this holds.
"""
from __future__ import annotations

import threading

from .capability import is_absent
from .platform import select as platform_select
from .platform import services as platform_services


def _selected():
    return platform_select.use(platform_services.KEEP_AWAKE)


def _with_spawn(keep, spawn):
    """Hand an injected process factory to an implementation that babysits
    a child process.

    The `spawn` injection predates the seam and still earns its keep: a
    test that wants to see acquire/release drive the assertion should not
    have to actually forbid the machine from sleeping to do it. An
    implementation built on a child process accepts one through
    `with_spawn` and returns a fresh unit; one that holds the assertion
    some other way (a registry flag, a D-Bus inhibitor) has nothing to
    inject and is handed back unchanged, which leaves such a test
    measuring the refcount — the part this module actually owns.
    """
    if is_absent(keep):
        return keep
    fn = getattr(keep, "with_spawn", None)
    return fn(spawn) if fn is not None else keep


class WakeLock:
    """Refcounted-by-reason wake assertion. Thread-safe; every method is a
    cheap lock-and-check, callable from any thread (worker events, the
    remote executor, the prompt thread) without ceremony.

    `keep` is the platform `KeepAwake`, selected once per process; pass one
    to drive a specific unit. `spawn` is the older, narrower injection —
    see `_with_spawn`.
    """

    def __init__(self, spawn=None, keep=None) -> None:
        keep = _selected() if keep is None else keep
        self._keep = keep if spawn is None else _with_spawn(keep, spawn)
        self._lock = threading.Lock()
        self._reasons: set[str] = set()

    def acquire(self, reason: str) -> None:
        """Hold the assertion for `reason`. Idempotent per reason. Also the
        crash-recovery path the plan asks for: `hold()` means *ensure
        held*, so a re-acquire of a reason already held re-takes an
        assertion the OS dropped out from under us."""
        with self._lock:
            self._reasons.add(reason)
            self._hold_locked()
        self._note_state()

    def release(self, reason: str) -> None:
        """Drop one reason; the assertion goes only when the last one does."""
        with self._lock:
            self._reasons.discard(reason)
            if not self._reasons:
                self._drop_locked()
        self._note_state()

    def _note_state(self) -> None:
        from .state import machinepen
        with self._lock:
            held = list(self._reasons)
        machinepen.note_wakelock(held)

    def stop(self) -> None:
        """Shutdown: drop everything. (Even unstopped, the assertion is
        guaranteed to follow this process down — this just makes it
        prompt.)"""
        with self._lock:
            self._reasons.clear()
            self._drop_locked()
        self._note_state()

    @property
    def held(self) -> bool:
        with self._lock:
            return bool(self._reasons)

    def reasons(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._reasons)

    def _hold_locked(self) -> None:
        # A machine with no implementation, or one whose assertion refuses
        # to start, degrades to no assertion rather than costing the
        # caller's thread an exception. This is the one capability that is
        # better missing than fatal: a Mac that sleeps mid-task is a bad
        # night, and a voice session that will not start is a worse one.
        if is_absent(self._keep):
            return
        try:
            self._keep.hold()
        except Exception:
            pass

    def _drop_locked(self) -> None:
        if is_absent(self._keep):
            return
        try:
            self._keep.drop()
        except Exception:
            pass
