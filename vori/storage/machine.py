"""The machine channel, written to disk (`machine-channel.md` §4.3).

The `machine` slice (`state/schema.py`'s `MachineChannelSlice`) is the
present — 300 lines, gone on restart. This is the durable half: one JSONL
file per UTC day under `storage/logs.py`'s retention scheme, same reasoning
as `sessions.py` (day files age out; a single ever-growing file never
would).

It is a *separate* consumer of the same event `Interface._record` sees, not
a downstream of the in-memory slice — the slice can trim a line and the
ledger still has it, and the ledger falling behind (or failing to write)
must never affect what the panel shows. Two independent writers off one
route, same discipline as the sessions log sitting beside the transcript.

One JSON line per machine-kind entry:

    {"at": "2026-09-08T17:25:03Z", "session": "20260908-103056",
     "kind": "notice", "label": "convkinds", "text": "✔ [convkinds] finished"}

`label` is whatever leading `[...]` tag the text already carries (the
`[label] finished`/`[ctxswap] ...`-style notices this design is built
around) — empty string when a line doesn't carry one, since plenty of
machine-kind text doesn't.

A `held` row carries one extra key, `"status"` (§6.7: `recovered`, `left` or
`stopped`). Written only when there is one, so every other kind's row stays
the shape it already was — and read back by the resume report, which is why
it has to be here at all rather than only in the in-memory slice.

Privacy is the caller's, same as `sessions.py`: this module has no opinion
and no config import. `Interface._record` gates it on `CFG.INCOGNITO` in
the same branch as every other record (ruling R8).
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from . import logs

_LABEL_RE = re.compile(r"^\W*\[([^\]]+)\]")


def path_for(when: datetime | None = None) -> str:
    """`machine/<UTC day>.jsonl` — the rel path `logs.append` takes."""
    when = when or datetime.now(timezone.utc)
    return f"machine/{when.astimezone(timezone.utc):%Y-%m-%d}.jsonl"


def record(kind: str, text: str, *, session: str = "", status: str = "",
           when: datetime | None = None) -> bool:
    """Write one machine-channel row. True if a line was written.

    Never raises — this rides the hot printing path, and a ledger that
    cannot be written is not a fault (same rule as `sessions.record_turn`).
    """
    if not (text or "").strip():
        return False
    when = when or datetime.now(timezone.utc)
    m = _LABEL_RE.match(text.strip())
    row = {
        "at": when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "session": session,
        "kind": kind,
        "label": m.group(1) if m else "",
        "text": text,
    }
    if status:
        row["status"] = status
    try:
        logs.append(path_for(when), row)
    except Exception:
        return False
    return True
