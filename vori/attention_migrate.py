"""The one-time move from the old bell to attention items (plan §4.9).

Run once, marked done in local state, never again. It converts nothing
mechanically: a follow-up sentence is the noise this redesign exists to
drop. What it does:

  - a record already closed stays closed (history is not re-raised);
  - a record that would have reached the bell (`needs_you`), is unread and
    unclosed and went terminal in the last 7 days is OFFERED to the
    conversation in one context line. The conversation raises what the user
    really owes through the door and closes the rest as loose ends;
  - an older unread one is retired with a note, so it stops counting;
  - blocked lanes, permission asks, notices and the rest are adapted live
    and need nothing here.
"""
from __future__ import annotations

import os
import time

from . import tasks, tasklog
from .state import disk
from .storage import paths

WINDOW_S = 7 * 24 * 3600.0
RETIRED_NOTE = "retired by the attention redesign"
_MARKER = ".redesign-migration.json"      # not an att_ id: the store skips it


def marker_path() -> str:
    return str(paths.home() / "attention" / _MARKER)


def _went_terminal(rec) -> float:
    return rec.terminal_at or rec.updated_at or 0.0


def _candidate(rec) -> bool:
    """Would the old bell have shown this, and has nobody dealt with it?"""
    if rec.status not in tasks.ATTENTION_STATES or rec.status == tasks.BLOCKED:
        return False
    if rec.closed_at or rec.seen_at:
        return False
    return tasks.needs_you(rec)


def run(store, *, marker: str | None = None, now: float | None = None) -> dict:
    """Returns {"ran", "offered": [labels], "retired": [labels]}. A second
    call (the marker exists) returns ran False and touches nothing."""
    marker = marker or marker_path()
    if os.path.exists(marker):
        return {"ran": False, "offered": [], "retired": []}
    now = time.time() if now is None else now
    offered: list[str] = []
    retired: list[str] = []
    for rec in sorted(store.all(), key=lambda r: r.label):
        if not _candidate(rec):
            continue
        if now - _went_terminal(rec) <= WINDOW_S:
            offered.append(rec.label)
            continue
        rec.closed_at = now
        rec.closed_note = RETIRED_NOTE
        store.save(rec)
        tasklog.write({"ts": round(now, 3), "label": rec.label,
                       "to": "attention_closed", "reason": RETIRED_NOTE})
        retired.append(rec.label)
    os.makedirs(os.path.dirname(marker), exist_ok=True)
    disk.write_json_atomic(marker, {"at": now, "offered": offered,
                                    "retired": retired})
    return {"ran": True, "offered": offered, "retired": retired}


def offer_line(labels: list[str]) -> str:
    """The one context line for the conversation. Empty when nothing is owed."""
    if not labels:
        return ""
    names = ", ".join(f"'{x}'" for x in labels)
    return (f"The attention panel now holds only actions the user owes. "
            f"{len(labels)} recent unread lane(s) used to show on the bell: "
            f"{names}. Read each with `taskctl attention list`; raise an item "
            f"with `taskctl attention raise` for anything the user truly owes, and "
            f"`taskctl attention close <label> <note>` the rest as loose ends. "
            f"Do not convert follow-up text into items as it stands.")
