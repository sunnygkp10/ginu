"""Durable rows for what the loudness stage actually did — notes/
Before this, "was it ducked" and
"how loud did that sentence actually come out" were both a guess from code,
never a fact from a log — `duck()`/`unduck()` printed to screen and
`normalize_sentence` (`audio_dsp.py`) reported nothing at all.

One JSON line per event, `logs/audio/<UTC day>.jsonl` (day files, same
retention shape as `machine.py`), in `remote/log.py`'s `event()` shape —
`{"at", "event", ...fields}` — because this covers every leg (the Mac's own
speaker and the phone alike), not the remote lifecycle that module is for.

Never raises: this rides the synth thread and the duck/unduck edges, and a
ledger that can't be written is not a fault (same rule as
`machine.record`).
"""
from __future__ import annotations

from datetime import datetime, timezone

from . import logs


def _clean(value):
    if isinstance(value, float):
        return round(value, 4)
    return value


def path_for(when: datetime | None = None) -> str:
    """`audio/<UTC day>.jsonl` — the rel path `logs.append` takes."""
    when = when or datetime.now(timezone.utc)
    return f"audio/{when.astimezone(timezone.utc):%Y-%m-%d}.jsonl"


def record(event: str, **fields) -> bool:
    """One row. `event` names what happened (`utterance_level`, `duck`,
    `unduck`); the fields are whatever that event knows."""
    from ..config import CFG

    if CFG.INCOGNITO:
        return False
    when = datetime.now(timezone.utc)
    row: dict = {"at": when.strftime("%Y-%m-%dT%H:%M:%SZ"), "event": event}
    for key, value in fields.items():
        row[key] = _clean(value)
    try:
        logs.append(path_for(when), row)
    except Exception:
        return False
    return True
