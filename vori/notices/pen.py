"""The `notices` slice's one pen.

Two writers reach this slice — the fetch callback and the dismiss act —
and they must not each claim it: `runtime.claim` raises on a second claim,
and a slice claimed twice produces a subsystem that silently never
started. So the claim happens here, lazily, once, and every writer goes
through a `note_*` function. The shape is `vori/updates/pen.py` exactly:
lazy claim, re-claim after a runtime rebuild, and a no-op while the
runtime is not up yet.

`_seed` reads the machine-local cache so a restart while offline still
shows a notice that is live: the last good list (expired entries
dropped) and the dismissed ids. It is the one place the pen touches disk.
"""

from __future__ import annotations

import threading

from ..state import runtime

_lock = threading.Lock()
_writer = None
_rt = None


def _pen():
    rt = runtime.get()
    if rt is None:
        return None
    global _writer, _rt
    with _lock:
        if _writer is None or _rt is not rt:
            _writer = rt.claim("notices", by="notices")
            _rt = rt
            _seed(_writer)
        return _writer


def _seed(w) -> None:
    from . import check

    try:
        items, dismissed = check.cached(), check.dismissed_ids()
        checked_at = check.record().get("checked_at") or None
    except Exception:  # noqa: BLE001 — a cache we cannot read is an empty one
        items, dismissed, checked_at = [], [], None
    w.update(lambda d: d.update(items=items, dismissed=dismissed,
                                checked_at=checked_at))


def note_result(items: list[dict], checked_at: str) -> None:
    """A fetch that succeeded: the validated list replaces the old one.
    Dismissals are not touched — they belong to the install, not the file."""
    w = _pen()
    if w is not None:
        w.update(lambda d: d.update(items=list(items), checked_at=checked_at),
                 kind="notices_changed", payload={"count": len(items)})


def note_dismissed(ids: list[str]) -> None:
    """Mirror `local.json`'s dismissed ids."""
    w = _pen()
    if w is not None:
        w.update(lambda d: d.update(dismissed=list(ids)),
                 kind="notices_changed", payload={"dismissed": len(ids)})


def view() -> dict:
    """The slice as it stands, or `{}` with no runtime."""
    rt = runtime.get()
    if rt is None:
        return {}
    data, _ = rt.snapshot("notices")
    return dict(data)


def reset_for_tests() -> None:
    global _writer, _rt
    with _lock:
        _writer = None
        _rt = None
