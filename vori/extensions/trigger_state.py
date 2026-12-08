"""Trigger runtime state — machine-local, never the vault (implementation
task 33 `triggerdef`; Extensions design §3.4.3).

`last_fired_at`, `next_due_at`, `consecutive_errors`, `current_interval_s`,
`last_seen_commit` and `paused_reason` describe what a trigger's engine
(task 34+) is doing right now, not what the trigger *is*. Recording them in
the trigger's `extensions/triggers/<slug>.yaml` would mean a five-minute
schedule commits to the vault 288 times a day — the whole reason this file
exists apart from that one.

`~/.vori/triggers.json`, one JSON object keyed by trigger slug, written
atomically under a re-entrant lock — the same read-modify-write shape as
`Work._local` (`vori/work.py:254-267`) and
`vori/extensions/integration_probe.py`'s verdict store. Neither of those is
imported from here: each machine-local store is small enough that sharing
the *pattern* is right and sharing the *file* would not be — a trigger's
state has nothing to do with a probe's verdict or Work's artifact map.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from ..storage import paths as storage_paths

#: The fields the engine owns. A trigger's definition may never carry one of
#: these — `triggers.py`'s create/update refuse a field by this name before
#: a write is even attempted.
RUNTIME_FIELDS: frozenset[str] = frozenset({
    "last_fired_at", "next_due_at", "consecutive_errors",
    "current_interval_s", "last_seen_commit", "paused_reason",
    # The hook half (task 42 `hookcatalog`, design §3.4.3 lists it here
    # alongside the rest): how many times in a row this hook has blown its
    # deadline. Three and it pauses itself. Same reasoning as the others —
    # a strike is a fact about this machine's afternoon, not about what the
    # hook *is*, so it never touches the vault file.
    "hook_strikes",
    # ── task 64 (`workflowstop`) ── the run id currently holding this
    # trigger armed, or absent — `vori/extensions/workflow_stop.py`'s
    # `arms`/WF-24 bookkeeping. A trigger's `enabled` flag stays in the
    # vault and costs a commit to flip; arming happens at run-step cadence
    # and must not, so it lives here instead, one field, owned entirely by
    # `workflow_stop.py`.
    "armed_by",
    # An `at` (one-shot) source's end: `{for, at, outcome, detail}`, written
    # by the engine *before* the action runs so a crash mid-fire can never
    # fire it twice. `for` is the `trigger_source.at` string it was spent
    # for — editing the definition to a new time re-arms it without anyone
    # having to clear this. Here rather than `enabled: false` in the vault
    # because the engine has no writer and a fire must not cost a commit.
    "spent",
})

#: The cost-warning half (task 37 `triggercondition`, design §3.4.1/TR-9):
#: whether the current warning has already been surfaced once
#: (`cost_warning_shown` — cleared by "dismiss once", so it shows again next
#: time), and whether it is silenced forever (`cost_warning_muted` —
#: "never again for this trigger"). Same reasoning as `RUNTIME_FIELDS`: a
#: dismissal is a fact about this trigger's running history on this
#: machine, never part of what the trigger *is*, so it lives here and is
#: refused from the vault definition the same way.
WARNING_FIELDS: frozenset[str] = frozenset({
    "cost_warning_shown", "cost_warning_muted",
})

_lock = threading.RLock()


def _path() -> Path:
    return storage_paths.triggers_json()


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


def get(slug: str) -> dict[str, Any]:
    """One trigger's runtime record, or `{}` — never fired, or never known."""
    rec = _load().get(slug)
    return dict(rec) if isinstance(rec, dict) else {}


def update(slug: str, **fields: Any) -> dict[str, Any]:
    """Merge `fields` into one trigger's runtime record. Only names in
    `RUNTIME_FIELDS` or `WARNING_FIELDS` are accepted — anything else is a
    caller bug, not a trigger's problem, so it raises rather than silently
    writing it."""
    accepted = RUNTIME_FIELDS | WARNING_FIELDS
    unknown = set(fields) - accepted
    if unknown:
        raise ValueError(
            f"not a runtime-state field: {', '.join(sorted(unknown))} — "
            f"the accepted names are {', '.join(sorted(accepted))}")
    with _lock:
        d = _load()
        rec = dict(d.get(slug) or {})
        rec.update(fields)
        d[slug] = rec
        _save(d)
        return dict(rec)


def clear(slug: str) -> None:
    """Drop one trigger's runtime record — called when the definition is
    deleted, so a recreated trigger with the same slug starts clean."""
    with _lock:
        d = _load()
        if slug in d:
            del d[slug]
            _save(d)


def all_state() -> dict[str, dict[str, Any]]:
    return {k: dict(v) for k, v in _load().items() if isinstance(v, dict)}
