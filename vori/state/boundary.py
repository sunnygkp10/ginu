"""Session boundary ledger.

Tracks session transitions: when each session started and when we last saw
it. On boot, `current` becomes `previous` and a fresh `current` is written.
Two sessions back to back will have `second.previous.id == first.current.id`.
§A.3.

Written at boot, not at exit, so a crash cannot destroy the boundary.
"""

from __future__ import annotations

import json
import os
from datetime import datetime

from ..config import CFG
from .disk import write_json_atomic


def _path() -> str:
    """~/.vori/state/sessions.json."""
    return os.path.join(os.path.expanduser(CFG.STATE_DIR), "sessions.json")


def boundary() -> dict:
    """Read the current boundary ledger. Empty dict if not yet written."""
    try:
        with open(_path(), encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def init(session_id: str, session_started_at: float) -> None:
    """Initialize the session boundary on boot.

    Reads the existing ledger, shifts current→previous, writes new current.
    Called once per session, early in start().
    """
    existing = boundary()
    current = existing.get("current")
    previous = current if current is not None else {}
    new_boundary = {
        "current": {
            "id": session_id,
            "started_at": session_started_at,
            "last_seen_at": session_started_at,
        },
        "previous": previous,
    }
    write_json_atomic(_path(), new_boundary)


def update_last_seen(timestamp: float) -> None:
    """Bump last_seen_at on the current session.

    Called by the snapshotter on its own cadence, so restarts preserve
    continuity even in a long idle session.
    """
    existing = boundary()
    if "current" in existing and existing["current"]:
        existing["current"]["last_seen_at"] = timestamp
        write_json_atomic(_path(), existing)
