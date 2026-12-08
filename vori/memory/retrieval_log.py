"""Which notes memory actually uses, and when.

`recall()` has always returned hits and the caller has always dropped
them into the prompt; nothing recorded that it happened. The memory page
cannot state that a single note has ever been retrieved, and — the reason
this lands now rather than with the page — **that history cannot be
backfilled**. A counter started next month starts at zero next month.

Two fields per note, named to match the vocabulary the frontmatter
already uses for the other half of the story:

    "mem_01M2E…": {"last_retrieved": "2026-09-22T01:12:00Z",
                   "retrievals": 41}

`last_confirmed`/`confirmations` say when the *user* last stood behind a
note. `last_retrieved`/`retrievals` say when *memory* last leaned on it.
A note high on one and zero on the other is interesting in both
directions, which is the whole point of keeping them apart.

**Machine-local, never the vault.** Twelve notes ride every turn; in the
vault that is a git commit per turn (`storage/paths.py`'s own reasoning
for `last_used.json`, only more so).

**A retrieval is a note reaching a prompt.** This is called from the two
places that put notes in front of the model — the turn context and the
personal catch-up — and deliberately not from inside `recall()`, because
`memory.search` on the page calls `recall()` too and a page search is
somebody looking for a note, not memory using one. Counting both would
make the number mean nothing at exactly the moment somebody went looking
at the page.

**Cheap by construction.** The map is read once per process and kept in
memory; writes are throttled, and a turn that changes nothing writes
nothing. The worst case of losing an unflushed window is a few seconds of
counts, which is a price worth paying to keep a per-turn path off the
disk.
"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Iterable

from ..storage import paths as storage_paths
from ..storage.schema import utcnow

#: At most one write per this many seconds. A turn is seconds apart at
#: best, so this collapses a burst (a turn, its retry, a re-ask) into one
#: file write without ever holding a count for long.
FLUSH_S = 5.0

_lock = threading.RLock()
_cache: dict[str, dict[str, Any]] | None = None
_dirty = False
#: `None` until this process has written once — a fresh process
#: persists its first retrieval immediately rather than holding it for a
#: window that started before it existed.
_last_write: float | None = None


def _path():
    return storage_paths.memory_retrieval_json()


def _load() -> dict[str, dict[str, Any]]:
    global _cache
    if _cache is None:
        try:
            with open(_path(), encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        _cache = {k: v for k, v in data.items()
                  if isinstance(k, str) and isinstance(v, dict)} \
            if isinstance(data, dict) else {}
    return _cache


def _write(data: dict[str, dict[str, Any]]) -> None:
    from ..state.disk import write_json_atomic

    os.makedirs(os.path.dirname(_path()), exist_ok=True)
    write_json_atomic(str(_path()), data)


def record(hits: Iterable[Any], *, at: str | None = None,
           now: float | None = None) -> int:
    """Count one retrieval for every note in `hits`. Returns how many
    notes were counted.

    Takes `Hit`s, ids, or index entries — anything a caller already has —
    so no call site has to reach into a Hit's shape to use this. A hit
    with no id is skipped rather than keyed by path: a path is not an
    identity (decision 0035), and a note renamed tomorrow would otherwise
    split its own history in two.

    Never raises. A retrieval that cannot be counted must not cost the
    turn it happened on.
    """
    global _dirty, _last_write
    try:
        stamp = at or utcnow()
        ids = [i for i in (_id_of(h) for h in hits) if i]
        if not ids:
            return 0
        with _lock:
            data = _load()
            for note_id in ids:
                row = data.get(note_id)
                if not isinstance(row, dict):
                    row = {"retrievals": 0}
                row["last_retrieved"] = stamp
                row["retrievals"] = int(row.get("retrievals") or 0) + 1
                data[note_id] = row
            _dirty = True
            t = time.time() if now is None else now
            if _last_write is None or t - _last_write >= FLUSH_S:
                _write(data)
                _dirty = False
                _last_write = t
        return len(ids)
    except Exception:
        return 0


def _id_of(hit: Any) -> str:
    if isinstance(hit, str):
        return hit
    entry = getattr(hit, "entry", None)
    if isinstance(entry, dict):
        return str(entry.get("id") or "")
    if isinstance(hit, dict):
        return str(hit.get("id") or "")
    return ""


def flush() -> None:
    """Write anything held back by the throttle. Called at shutdown, so
    the last turn of a session counts like every other one."""
    global _dirty, _last_write
    try:
        with _lock:
            if not _dirty:
                return
            _write(_load())
            _dirty = False
            _last_write = time.time()
    except Exception:
        pass


def get(note_id: str) -> dict[str, Any]:
    """One note's history — `{"last_retrieved": "", "retrievals": 0}` when
    it has never been retrieved or was never recorded. Absence reads as
    zero, the same convention `last_used.get` uses."""
    with _lock:
        row = _load().get(str(note_id or ""))
    if not isinstance(row, dict):
        return {"last_retrieved": "", "retrievals": 0}
    return {"last_retrieved": str(row.get("last_retrieved") or ""),
            "retrievals": int(row.get("retrievals") or 0)}


def all_stats() -> dict[str, dict[str, Any]]:
    """The whole map, copied — for whatever eventually displays it."""
    with _lock:
        return {k: dict(v) for k, v in _load().items()}


def reset_cache() -> None:
    """Drop the in-memory map. For tests and for a `VORI_HOME` that moved
    under us; a real process loads once and never calls this."""
    global _cache, _dirty, _last_write
    with _lock:
        _cache, _dirty, _last_write = None, False, None
