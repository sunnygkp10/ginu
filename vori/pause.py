"""The manual pause's durable sentinel, and
reports-paused riding the same file.
A boolean that lives only on the session object is exactly as durable as
the process — a context swap (decision 0022) rebuilds the process, an
unplanned crash rebuilds it worse, and neither may silently drop the user back
into voice mode mid-pause. So the fact is one line of JSON on disk, written
atomically on entry and removed on exit, read once at boot: a session that
finds it comes up already paused, mic never opened, nothing said.
reports-paused is the same story for a smaller fact: it stops driving-item
deliveries from reaching the user, not the mic or the mouth, but a crash mid-mode
must not silently drop them back into narrating everything either — so it
gets the same durability, in the same file, under its own two keys. Full
pause and reports-paused are independent booleans; either, both, or neither
may be set, and the file is removed only once both are off.

Only the sentinel lives here. The switch itself — what pause does to the
mic, the mouth, the outbound queue and a parked permission ask, and what
reports-paused does to a driving item's `silent` flag — is the session's
(`VoiceSession._set_paused`, `_set_reports_paused`, and the gates each
names).
"""
from __future__ import annotations

import json
import os

from .state import disk
from .storage import paths


def path() -> str:
    """`~/.vori/pause.json`, under `VORI_HOME` like every other durable
    fact, so the tests run against a scratch store."""
    return str(paths.home() / "pause.json")


def _read_raw() -> dict:
    """Never raises: a corrupt sentinel is treated as absent — the failure
    direction that costs one press of the pause button, not a session that
    can never open its mic."""
    try:
        with open(path(), encoding="utf-8") as fh:
            row = json.load(fh)
    except (OSError, ValueError):
        return {}
    return row if isinstance(row, dict) else {}


def _write_raw(row: dict) -> None:
    """Atomic, same posture as `TaskStore.save()` — except when neither
    switch is on, where the honest state is no file at all, same as
    before either flag existed."""
    if not row.get("paused") and not row.get("reports_paused"):
        try:
            os.remove(path())
        except FileNotFoundError:
            pass
        return
    disk.write_json_atomic(path(), row, indent=None)


def write(since: float) -> None:
    """Entry into full pause. Merges over whatever reports-paused was
    already doing — the two switches are independent."""
    row = _read_raw()
    row["paused"] = True
    row["since"] = float(since)
    _write_raw(row)


def clear() -> None:
    """Exit from full pause. Reports-paused, if it was on, survives this —
    only its own door turns it off."""
    row = _read_raw()
    row["paused"] = False
    row["since"] = 0.0
    _write_raw(row)


def read() -> float:
    """The wall time full pause began, or 0.0 when not paused."""
    row = _read_raw()
    if not row.get("paused"):
        return 0.0
    try:
        return float(row.get("since") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def write_reports_paused(since: float) -> None:
    """Entry into reports-paused. Merges over whatever full pause was
    already doing."""
    row = _read_raw()
    row["reports_paused"] = True
    row["reports_since"] = float(since)
    _write_raw(row)


def clear_reports_paused() -> None:
    """Exit from reports-paused. Full pause, if it was on, survives this."""
    row = _read_raw()
    row["reports_paused"] = False
    row["reports_since"] = 0.0
    _write_raw(row)


def read_reports_paused() -> float:
    """The wall time reports-paused began, or 0.0 when it is not on."""
    row = _read_raw()
    if not row.get("reports_paused"):
        return 0.0
    try:
        return float(row.get("reports_since") or 0.0)
    except (TypeError, ValueError):
        return 0.0
