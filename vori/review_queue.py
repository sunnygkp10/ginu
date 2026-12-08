"""Parked reviews: the third door, "not now" (defer), made durable.

A deferred review is neither a finished-task loose end (`tasks.py`'s
attention queue) nor a spoken reminder (`outbound.py`'s queue, the
`AttentionSlice`) — it is its own small, distinct kind of open item: a
review someone chose to set aside rather than decide. One JSON file, one
entry per parked review, written atomically on every add/remove — sized
down from the task registry's one-file-per-record scheme because there is
one field that matters (which review, and how to reopen it) and the count
is always small.

`ReviewManager` (`review.py`) is the only writer. Each entry's `kind` is
always `"review-pending"`, carried in the record itself rather than left
implicit, so a consumer reading a merged feed of several kinds later
(if the user ever asks for that) can tell them apart without guessing.
"""

from __future__ import annotations

import json
import os
import time

from .state.disk import write_json_atomic
from .storage import paths

PATH = str(paths.home() / "review_pending.json")

KIND = "review-pending"

# How long a parked review stays on the scratchpad (reviewstuck).
#
# Nothing governed this before: `deferred_at` was written on every park and
# read by nobody, so a chip could sit in the scratchpad's heading forever —
# past the merge of the work it pointed at, past its worktree being reaped,
# past any memory of having parked it. That is the bug.
# A day, and the number is reasoned rather than picked. The comparison is
# R9, which gives an OPEN review 30 idle minutes — but an open review holds
# a file lease that refuses every worker that comes near the file, so its
# expiry is charged for by the whole session. A parked review holds nothing:
# the only cost of leaving it is a chip, and the only cost of expiring it
# early is a review the user meant to come back to. So the window is set by human
# rhythm, not by resource pressure — park something in the evening and it is
# still there in the morning, which is the entire point of "not now", while
# a review nobody has returned to in a day is one nobody is coming back to.
TTL_S = 24 * 60 * 60


def _load() -> dict[str, dict]:
    try:
        with open(PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def _save(items: dict[str, dict]) -> None:
    write_json_atomic(PATH, items)


def list_items() -> list[dict]:
    """Every parked review, oldest first — the chip row's whole feed."""
    return sorted(_load().values(), key=lambda d: d.get("deferred_at", 0.0))


def put(key: str, *, label: str, display: str, target: dict) -> dict:
    """Park one review. `key` is the review's own identity (the task label,
    or `vori:<scope>/<file>` for a vault review) — parking the same review
    twice overwrites its entry rather than piling up duplicates."""
    items = _load()
    entry = {"key": key, "kind": KIND, "label": label, "display": display,
              "target": target, "deferred_at": time.time()}
    items[key] = entry
    _save(items)
    return entry


def expire(now: float | None = None, ttl_s: float = TTL_S) -> list[dict]:
    """Drop parked reviews older than `ttl_s`, oldest first, and return what
    went. An entry with no `deferred_at` is left alone rather than treated as
    ancient — a missing stamp is a malformed entry, not an old one.

    Run from `ReviewManager._live_pending()`, i.e. on every publish and at
    boot, so a stale chip clears itself the next time anything touches the
    review slice — no timer of its own to start, and nothing to miss while
    vori is closed. A parked review holds no lease (defer releases it on the
    way in), so there is nothing to release here: expiry costs only the
    chip.

    When it actually fires, precisely: at boot, on any review event at all,
    and otherwise on the janitor's pass (`reconcile_pending` → a publish) —
    every `JANITOR_ACTIVE_S` (120s) while workers are running, every
    `JANITOR_IDLE_S` (600s) when the registry is quiet. So a chip that
    crosses the TTL is gone within ten minutes even in a session where
    nothing else happens, which is the honest bound rather than "instantly"."""
    now = time.time() if now is None else now
    items = _load()
    gone = [e for e in items.values()
            if e.get("deferred_at") is not None
            and now - e["deferred_at"] > ttl_s]
    if gone:
        for entry in gone:
            items.pop(entry.get("key", ""), None)
        _save(items)
    return sorted(gone, key=lambda d: d.get("deferred_at", 0.0))


def pop(key: str) -> dict | None:
    """Remove one parked review — reopened, accepted, abandoned, or binned
    from the chip row by hand."""
    items = _load()
    entry = items.pop(key, None)
    if entry is not None:
        _save(items)
    return entry


def pending_task_labels() -> set[str]:
    """Task labels with a parked review pointing at them — for a chip to
    reopen, its record has to still be live and its worktree still has to
    exist. The janitor reads this before it archives a finished record or
    reaps its worktree, so neither happens out from under a chip still on
    Home (review-deferral-stuck.md §7A)."""
    return {item["key"] for item in _load().values()
            if item.get("target", {}).get("type") == "task"}
