"""The task lifecycle log: one append-only row per state transition.
A task record is a single MUTABLE snapshot — every state change overwrites
the last one. That is fine for "what is true now" and useless for "what
happened", which is why nine worker deaths in one week needed three separate
investigations to explain. A record that
was blocked, unblocked, and later failed for an unrelated reason is
indistinguishable on disk from one that only ever failed.

So: every transition also lands here, once, forever, in the order it
happened.

    {"ts": 1755..., "label": "r9", "from": "running", "to": "blocked",
     "reason": "parked on a permission: delete outside the workspace",
     "pid": 42311, "tool_uses": 139}

Append-only on purpose. It is not the source of truth (the record is) and
nothing reads it to make a decision — it exists so the next diagnosis is a
`grep` rather than an archaeology project. Rows are tiny and transitions are
rare (single digits per task), so it is not rotated: a log that deletes its
own history would reintroduce the exact gap it was built to close.

Never raises. Bookkeeping must not be the second thing that fails.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time

from .config import CFG


def _default_path() -> str:
    """The live log, or a sibling for anything launched out of `scripts/`.
    Same rule the drop log settled on (`vori/drops.py`, `vori/context.py`,
    `vori/remote/log.py`): a test that drives `TaskStore.save()` produces
    real transitions, but they are not the user's session, and mixing fixture
    labels like `clean`/`dirty`/`orphan` into the file the next diagnosis
    reads is how a log stops being trusted — `scripts/test_janitor_reap.py`
    did exactly that on every offline-suite run, because
    nothing routed it to scratch. `tasklog.PATH` is still a plain module
    global a test can override directly (most already do); this is the
    fallback for the one that forgets.
    """
    path = os.path.expanduser(CFG.TASK_LOG_PATH)
    if os.environ.get("VORI_TASK_LOG_PATH"):
        return path             # named on purpose; nobody second-guesses it
    try:
        argv0 = os.path.abspath(sys.argv[0] or "")
    except Exception:
        return path
    if os.path.basename(os.path.dirname(argv0)) != "scripts":
        return path
    root, ext = os.path.splitext(path)
    return f"{root}.scripts{ext}"


PATH = _default_path()

_lock = threading.Lock()


def record(rec, previous: str = "", reason: str = "") -> None:
    """One row for one transition. `rec` is a TaskRecord (duck-typed, so this
    module stays importable from `tasks` without a cycle); `previous` is the
    status on disk before this save, "" for a record's first appearance."""
    if CFG.INCOGNITO:
        return                      # state/16: the session leaves no trace
    row = {
        "ts": round(time.time(), 3),
        "label": getattr(rec, "label", ""),
        "from": previous,
        "to": getattr(rec, "status", ""),
        "reason": reason,
        "pid": getattr(rec, "pid", 0),
        "tool_uses": getattr(rec, "tool_uses", 0),
    }
    write(row)


def write(row: dict) -> None:
    try:
        with _lock:
            os.makedirs(os.path.dirname(PATH), mode=0o700, exist_ok=True)
            with open(PATH, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
    except Exception:
        pass


def read(label: str = "", path: str | None = None) -> list[dict]:
    """Every row, or every row for one label — for diagnosis and tests.
    A corrupt line hides only itself, same rule as the registry."""
    out: list[dict] = []
    try:
        with open(os.path.expanduser(path or PATH), encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not label or row.get("label") == label:
                    out.append(row)
    except OSError:
        return out
    return out
