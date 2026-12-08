"""One `last_used_at` scalar, on every kind (Extensions design decision 9, B4).

The audit's "forgotten" verdict (`audit.py:_forgotten_findings`) wants to
say when an item was last *used* — a workflow run, an agent spawned by
role, a surface pushed, a trigger firing. Before this module nothing wrote
that field anywhere, so the audit fell back to `updated_at`, which is a
file's mtime and moves on an *edit*. Editing a workflow is not using it;
the fallback was measuring the wrong thing and reading as evidence anyway.

**Machine-local, never the vault**, for the same reason `trigger_state.py`
keeps `last_fired_at` out of a trigger's own file: a five-minute schedule
or a busy workflow would otherwise commit to git every time it did the one
thing it exists to do. `~/.vori/last_used.json`, one flat map keyed
`"<kind>:<slug>"` rather than one file per kind — a use is a use whatever
area owns the item, and the four call sites (`workflow_runner` on a step,
the worker pool on a spawn by role, `surfaces_host` on a render,
the trigger engine on a fire) share this one store rather than each
inventing its own.

**Use is not edit.** Nothing here is called from a create, an update, a
list or a preview — `touch()` is only ever called from the four places an
item is genuinely used, never from the path a screen or a voice edit takes
to save one. A wrong touch would make the audit confidently wrong instead
of visibly empty, which is worse than the gap this module closes.

Every area's own `_row()` (or `rows()`, for skills) merges this in as
`row["last_used_at"]`, the same derived-field pattern `updated_at` already
uses (`_mtime(path)`) — so `ext_index.list()`/`get()`, `ext show`, and a
workflow's own `get_workflow()` all carry it with no second lookup at the
call site. `workflow_runner._HASH_IGNORED` already excludes
`last_used_at` from `definition_hash` — a field recording when a thing was
used is not part of what the thing *is*, and must never make a run think
its definition changed.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from .. import clock
from ..storage import paths as storage_paths

_lock = threading.RLock()


def _path() -> Path:
    return storage_paths.last_used_json()


def _key(kind: str, slug: str) -> str:
    return f"{kind}:{slug}"


def _load() -> dict[str, Any]:
    try:
        with open(_path(), encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(d: dict[str, Any]) -> None:
    from ..state.disk import write_json_atomic

    os.makedirs(os.path.dirname(_path()), exist_ok=True)
    write_json_atomic(str(_path()), d)


def touch(kind: str, slug: str, *, now: float | None = None) -> None:
    """Record `kind:slug` as used right now. A no-op for an empty kind or
    slug — a call site that cannot name what it used has nothing to
    record, and recording nothing is safer than guessing."""
    kind, slug = str(kind or ""), str(slug or "")
    if not kind or not slug:
        return
    ts = clock.wall() if now is None else now
    with _lock:
        d = _load()
        d[_key(kind, slug)] = ts
        _save(d)


def get(kind: str, slug: str) -> float:
    """When `kind:slug` was last used, or `0.0` — never used, or never
    known. `0.0` is not a timestamp anything predates; every caller treats
    it as absence, the same convention `integration_probe.status_of` and
    `trigger_state.get` already use for their own "nothing yet" case."""
    kind, slug = str(kind or ""), str(slug or "")
    if not kind or not slug:
        return 0.0
    v = _load().get(_key(kind, slug))
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def clear(kind: str, slug: str) -> None:
    """Drop one item's record — called when the definition is deleted, so
    a recreated item with the same slug starts clean rather than inheriting
    a stranger's history."""
    kind, slug = str(kind or ""), str(slug or "")
    key = _key(kind, slug)
    with _lock:
        d = _load()
        if key in d:
            del d[key]
            _save(d)
