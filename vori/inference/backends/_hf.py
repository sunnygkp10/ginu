"""The one place huggingface_hub's own logging is routed off the terminal.

Not a backend — the leading underscore says so, same as `_ort.py` beside
it — but the door any backend that touches the Hugging Face Hub goes
through first, so "never mind: unauthenticated requests…" lands in the
machine channel instead of a user's terminal mid-onboarding, once, rather
than being remembered again by every backend that resolves a repo id.

`mlx_whisper` (Mac) fetches its weights straight through huggingface_hub's
own downloader at call time — this module never imports it directly, since
that library never asks vori first about what it prints. `logging.getLogger`
by name needs no import of the package it names, which is what lets this
live outside `vori/inference/backends/`'s usual "one import per runtime"
rule without tripping `scripts/check_seam_imports.py`: there is nothing
here to trip it on.
"""
from __future__ import annotations

import logging
import threading

_lock = threading.Lock()
_quiet = False


class _MachineHandler(logging.Handler):
    """Every huggingface_hub log line, to the machine channel (§4.3) —
    `weights.py`'s own `_note()` writes to the same ledger for the same
    class of "server behaviour a person might want to read back" line."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            from ...storage import machine
            machine.record("notice", f"[huggingface_hub] {self.format(record)}")
        except Exception:
            pass


def quiet_hub_logging() -> None:
    """Mute huggingface_hub's own logger, once, on the first backend that
    asks. Idempotent and safe to call from every backend's `_load()` —
    the second and later calls are a no-op, same shape as
    `_ort.runtime()`'s own guard.

    `propagate = False` is what actually silences the terminal: Python's
    root logger has a last-resort handler that prints anything at WARNING
    or above straight to stderr, and huggingface_hub's own notices ride
    that path by default. Handing them to `_MachineHandler` instead, and
    cutting the walk to root there, is the whole fix.
    """
    global _quiet
    if _quiet:
        return
    with _lock:
        if _quiet:
            return
        logger = logging.getLogger("huggingface_hub")
        logger.addHandler(_MachineHandler())
        logger.propagate = False
        _quiet = True
