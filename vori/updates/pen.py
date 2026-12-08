"""The `updates` slice's one pen (updates-and-distribution design §2.2).
Two writers reach this slice — the daily trigger callback and the act
handlers a person's click arrives on — and they must not each claim it.
`vori/state/runtime.py:claim` raises on a second claim, and that is how
Work came up half-booted: a slice claimed twice does not
produce a warning, it produces a subsystem that silently never started.
So the claim happens here, lazily, once, and every writer goes through a
`note_*` function.

The shape is `vori/state/settingspen.py:26-36` exactly — lazy claim,
re-claim when tests have rebuilt the runtime, `_seed` on first claim —
including the "if the runtime isn't up yet, do nothing" rule, which is
what lets a check that fires before the state store exists be a no-op
rather than a crash.

`_seed` writes only `current`, this build's own version. Everything else
is an answer about the network or the user, and inventing one before it
has been looked up would put a claim on screen that nothing stands
behind: `available` stays false and the chip stays absent until a check
has actually succeeded.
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
            _writer = rt.claim("updates", by="updates")
            _rt = rt
            _seed(_writer)
        return _writer


def _seed(w) -> None:
    from .. import __version__
    w.update(lambda d: d.update(current=__version__))


def note_result(*, latest: str, available: bool, notes: str = "",
                pub_date: str = "", size: int = 0, min_os: str = "",
                checked_at: str = "", dismissed: str | None = None) -> None:
    """A check that succeeded. Clears `check_error` — the service answered,
    so whatever it said last time is no longer true of now.

    `dismissed` is passed in rather than read here because the pen does no
    I/O: `check.py` owns `local.json` and hands over what it found. `None`
    means "leave it alone", which is what an on-demand check that never
    touched the dismissal store should do."""
    def _apply(d):
        d.update(latest=latest, available=available, notes=notes,
                 pub_date=pub_date, size=size, min_os=min_os,
                 checked_at=checked_at or d.get("checked_at"),
                 check_error=None)
        if dismissed is not None:
            d["dismissed"] = dismissed
    w = _pen()
    if w is not None:
        w.update(_apply, kind="updates_changed",
                 payload={"latest": latest, "available": available})


def note_check_error(message: str) -> None:
    """A **user-initiated** check that failed (§2.5). Never called from the
    background path: FR-5's silence is about the check nobody asked for.

    The last good answer is left standing — a failed check never erases a
    previously-found update, so `latest`/`available` are untouched."""
    w = _pen()
    if w is not None:
        w.update(lambda d: d.update(check_error=message),
                 kind="updates_changed", payload={"check_error": True})


def clear_check_error() -> None:
    """A user-initiated check starting: drop the previous refusal so the
    settings group is not showing last attempt's sentence next to this
    attempt's spinner."""
    w = _pen()
    if w is not None:
        w.update(lambda d: d.update(check_error=None), kind="updates_changed")


def note_dismissed(version: str) -> None:
    """Mirror `local.json`'s `dismissed_version` (§4.4). The chip's rule is
    an exact string comparison against `latest`, so a later version is a
    different string and re-raises on its own."""
    w = _pen()
    if w is not None:
        w.update(lambda d: d.update(dismissed=version),
                 kind="updates_changed", payload={"dismissed": version})


def note_auto_update(on: bool) -> None:
    """Mirror `settings.updates.auto_update` from the vault (§4.5)."""
    w = _pen()
    if w is not None:
        w.update(lambda d: d.update(auto_update=bool(on)),
                 kind="updates_changed", payload={"auto_update": bool(on)})


def note_stage(stage: str, error: str | None = None) -> None:
    """The apply lifecycle: `idle | fetching | ready | failed`. The seam
    phase 4 writes through — this module owns the pen, not the download."""
    w = _pen()
    if w is not None:
        w.update(lambda d: d.update(stage=stage, stage_error=error),
                 kind="updates_changed", payload={"stage": stage})


def view() -> dict:
    """The slice as it stands, or `{}` with no runtime. For tests and for
    a caller that needs to read its own last write back."""
    rt = runtime.get()
    if rt is None:
        return {}
    data, _ = rt.snapshot("updates")
    return dict(data)


def reset_for_tests() -> None:
    global _writer, _rt
    with _lock:
        _writer = None
        _rt = None
