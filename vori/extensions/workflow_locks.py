"""Named locks a workflow step can hold (workflow redesign plan §5.2, D19).

A step with `lock: <name>` starts only when no other step — in any run,
of any workflow — holds that name. That is the whole merge queue: two
merge steps fast-forwarding the same shared branch take turns, so the
shared branch only ever moves to a tested commit and never by two steps
at once.

One file, `~/.vori/workflows/locks.json`:

    {"held":    {<name>: {run_id, step, since}},
     "waiting": {<name>: [{run_id, step, at}, …]}}     # arrival order

Every write is atomic, and every caller already holds the runner's own
lock, so a read-modify-write here cannot interleave with another. A
waiter takes a free lock only when it is first in line, so arrival order
is kept. A lock is released when its step settles in any way, when its
run reaches any end, and — for a run that died with it — when the next
startup scan finds the run no longer live.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from ..storage import paths as storage_paths

#: What a lock name may be: it is shown on screen and written in YAML.
LOCK_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,79}$")


def path() -> Path:
    return storage_paths.workflow_runs_dir().parent / "locks.json"


def _load() -> dict[str, Any]:
    try:
        with open(path(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    held = data.get("held") if isinstance(data.get("held"), dict) else {}
    waiting = data.get("waiting") if isinstance(data.get("waiting"), dict) else {}
    return {"held": held, "waiting": waiting}


def _save(data: dict[str, Any]) -> None:
    from ..state.disk import write_json_atomic

    p = path()
    os.makedirs(p.parent, exist_ok=True)
    data["waiting"] = {k: v for k, v in data["waiting"].items() if v}
    write_json_atomic(str(p), data)


def _same(entry: Any, run_id: str, step: str) -> bool:
    return isinstance(entry, dict) and entry.get("run_id") == run_id \
        and entry.get("step") == step


def state() -> dict[str, Any]:
    """The whole file, for a screen or a test."""
    return _load()


def holder(name: str) -> dict[str, Any] | None:
    entry = _load()["held"].get(name)
    return dict(entry) if isinstance(entry, dict) else None


def acquire(name: str, run_id: str, step: str, *, now: float) -> tuple[bool, dict[str, Any] | None, bool]:
    """Take `name` for `run_id`/`step`, or join its queue.

    Returns `(taken, holder, newly_queued)`: `holder` is who has it when
    not taken; `newly_queued` is true only the first time this step joins
    the line, so the caller logs `lock_waiting` once, not every beat.
    Taking a lock this step already holds is a yes."""
    data = _load()
    held = data["held"].get(name)
    queue = data["waiting"].setdefault(name, [])
    if _same(held, run_id, step):
        return True, None, False
    first = queue[0] if queue else None
    if held is None and (first is None or _same(first, run_id, step)):
        data["held"][name] = {"run_id": run_id, "step": step, "since": now}
        data["waiting"][name] = [w for w in queue if not _same(w, run_id, step)]
        _save(data)
        return True, None, False
    newly = not any(_same(w, run_id, step) for w in queue)
    if newly:
        queue.append({"run_id": run_id, "step": step, "at": now})
        _save(data)
    blocker = held if held is not None else first
    return False, dict(blocker) if isinstance(blocker, dict) else None, newly


def release(name: str, run_id: str, step: str) -> bool:
    """Let go of `name` if this step holds it; also leave its queue."""
    data = _load()
    changed = False
    if _same(data["held"].get(name), run_id, step):
        data["held"].pop(name, None)
        changed = True
    queue = data["waiting"].get(name) or []
    kept = [w for w in queue if not _same(w, run_id, step)]
    if len(kept) != len(queue):
        data["waiting"][name] = kept
        changed = True
    if changed:
        _save(data)
    return changed


def release_run(run_id: str, *, held: bool = True) -> list[str]:
    """Everything `run_id` holds (when `held`) and every place it waits.
    Returns the names it let go of."""
    data = _load()
    freed: list[str] = []
    if held:
        for name, entry in list(data["held"].items()):
            if isinstance(entry, dict) and entry.get("run_id") == run_id:
                data["held"].pop(name)
                freed.append(name)
    left_queue = False
    for name, queue in data["waiting"].items():
        kept = [w for w in queue if not (isinstance(w, dict) and w.get("run_id") == run_id)]
        if len(kept) != len(queue):
            data["waiting"][name] = kept
            left_queue = True
    if freed or left_queue:
        _save(data)
    return freed


def drop_stale(live_run_ids: set[str]) -> list[str]:
    """Drop every hold and every place in line whose run is no longer
    live — a run that died holding a lock must not hold it forever."""
    data = _load()
    dropped: list[str] = []
    for name, entry in list(data["held"].items()):
        if not isinstance(entry, dict) or entry.get("run_id") not in live_run_ids:
            data["held"].pop(name)
            dropped.append(name)
    changed = bool(dropped)
    for name, queue in data["waiting"].items():
        kept = [w for w in queue if isinstance(w, dict) and w.get("run_id") in live_run_ids]
        if len(kept) != len(queue):
            data["waiting"][name] = kept
            changed = True
    if changed:
        _save(data)
    return dropped
