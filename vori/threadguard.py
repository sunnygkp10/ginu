"""One guard for a long-lived thread body a whole subsystem depends on
staying alive for the rest of the session (graceful-failure audit G7, §1
#8) — `_outbound_loop`, `relay._loop`, `mouth._synth_loop`, and the janitor
loop, all bare `threading.Thread(target=...)` bodies whose only exit was
"silently stop existing".

Mirrors `ears._guarded_listen_loop`, which is where this shape was proven:
that guard is inlined because `Ears` doesn't need a second copy of it
threaded through the module, but every caller here does, so it lives once,
named, instead of four times with four chances to drift.

This is deliberately log-only, no automatic restart: `_guarded_listen_loop`
itself doesn't restart the ears loop either (§2 of the audit calls it out as
a pattern that already works), because a loop that failed once and is
immediately restarted with no backoff just fails again, tight, and turns
one bad log line into thousands. A caller that has a real degraded state to
publish, or a flag a dead thread would otherwise leave stuck, does that
itself through `on_error` — logging the failure is this module's whole job.
"""
from __future__ import annotations

import traceback
from typing import Callable, Optional

from . import ui


def guarded(fn: Callable[[], None], *, label: str,
            on_error: Optional[Callable[[BaseException], None]] = None) -> None:
    """Run `fn()` — a thread's entire body. If it raises anything but
    `KeyboardInterrupt`/`SystemExit`, log it at QUIET with a traceback
    (the machine ledger an incident gets reconstructed from, naming which
    subsystem's loop died rather than leaving a bare thread name for
    `threading.excepthook` to report) and, when given, call `on_error(exc)`
    so the caller can publish a degraded state or clear a flag a dead loop
    would otherwise leave wedged. Never raises: a failure in `on_error` is
    logged the same way rather than escaping in its place.
    """
    try:
        fn()
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as e:      # noqa: BLE001 — any class, logged alike
        try:
            ui.event(
                "error",
                f"  ✗ {label} died ({type(e).__name__}: {e})\n"
                f"{traceback.format_exc().rstrip()}", ui.QUIET)
        except Exception:
            pass
        if on_error is not None:
            try:
                on_error(e)
            except Exception as e2:      # noqa: BLE001
                try:
                    ui.event(
                        "error",
                        f"  ✗ {label}'s own error handler failed "
                        f"({type(e2).__name__}: {e2})", ui.QUIET)
                except Exception:
                    pass
