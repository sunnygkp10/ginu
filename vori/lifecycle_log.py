"""Durable rows for the session's own lifecycle: who set `_shutdown` and why,
which long-lived loop exited and how, each step of a bridge restart, and every
turn the readiness gate held, parked or replayed.
Without it a session that dies that way leaves no row for any of those events,
so a short diagnosis takes hours of reading around the gaps. Each row lands
in the machine ledger (`logs/machine/<day>.jsonl`) under the `lifecycle` label
— durable, but not a line on anybody's screen — and in an in-memory ring a test
can read without touching disk.

Never raises. A ledger that cannot be written is not a fault, and this is
called from `finally` blocks on threads that are already on their way out.
"""
from __future__ import annotations

import collections
import threading
import time

#: The last few hundred rows, newest last — `{"what", "at", **fields}`.
#: Process-wide. Tests read it; nothing in the product does.
RECENT: collections.deque = collections.deque(maxlen=400)
_lock = threading.Lock()


def _fmt(value) -> str:
    text = str(value)
    if not text or any(c.isspace() for c in text):
        return repr(text)
    return text


def record(what: str, **fields) -> None:
    """One lifecycle row: `[lifecycle] <what> k=v ...`."""
    try:
        row = {"what": what, "at": time.time(), **fields}
        with _lock:
            RECENT.append(row)
        from .config import CFG
        if CFG.INCOGNITO:
            return
        from . import ui
        from .storage import machine as machine_log
        tail = " ".join(f"{k}={_fmt(v)}" for k, v in fields.items())
        machine_log.record(ui.KIND_NOTICE,
                           f"[lifecycle] {what}" + (f" {tail}" if tail else ""))
    except Exception:
        pass


def rows(what: str | None = None) -> list[dict]:
    """A copy of `RECENT`, optionally only one kind of row."""
    with _lock:
        out = list(RECENT)
    return [r for r in out if what is None or r["what"] == what]
