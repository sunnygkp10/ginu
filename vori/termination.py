"""SIGTERM and SIGHUP end the session the way ctrl-C does.
Neither signal used to reach `VoiceSession.shutdown()`: closing the Warp tab
(SIGHUP) or a supervisor's stop (SIGTERM) killed the process where it stood,
so the lane stamp (`interrupted_by="shutdown"`), the janitor, the state-server
marker and the session summary were all skipped and the next boot read a
quit as a crash. The handler raises `KeyboardInterrupt` on the main thread,
which `VoiceSession.run` already turns into `shutdown()`
(gap 4, T10).

A signal can only be handled on the main thread, so `install()` is a no-op
anywhere else rather than an error. The first signal ends the session; any
further one is ignored so a second HUP (the terminal closing under us) cannot
interrupt the teardown half way. SIGKILL still ends it, as it must.
"""

from __future__ import annotations

import signal
import threading

_requested = threading.Event()

_SIGNALS = tuple(
    getattr(signal, name) for name in ("SIGTERM", "SIGHUP") if hasattr(signal, name))


def requested() -> bool:
    """True once SIGTERM/SIGHUP has asked the session to end. The terminal
    prompt swallows `KeyboardInterrupt` (ctrl-C clears the line), so it asks
    this to tell a signal from a keystroke."""
    return _requested.is_set()


def _handler(signum, frame) -> None:
    if _requested.is_set():
        return
    _requested.set()
    raise KeyboardInterrupt(f"signal {signum}")


def install() -> bool:
    """Install the handlers. False when not on the main thread."""
    if threading.current_thread() is not threading.main_thread():
        return False
    for sig in _SIGNALS:
        signal.signal(sig, _handler)
    return True
