"""Terminal — Windows: declared absent, not attempted (FR-11, FR-12, FR-13).

This is the one file in T2.3 that is not an implementation. `services.py`'s
own comment on the candidate table says why the row is not simply empty:
"the module exists and declares itself unavailable with FR-13's sentence,
rather than the row being empty: the Shell screen shows that sentence, not
a generic 'no implementation'." `available()` always answers no, so
`select._select` never calls `build()` — the whole point of this seam is
that a missing capability is *reported*, reaching `Absent`'s surface,
never raised as an exception the Shell screen would have to catch.

A Windows terminal over ConPTY is deferred and unowned (services.py's
`Terminal` docstring, design §11): when someone takes it, this file is
where it lands.
"""
from __future__ import annotations

from ...capability import Availability
from .. import services as S

id = "declared_absent"
service = S.TERMINAL

REASON = "not available on Windows in this release"


def available() -> Availability:
    return Availability.no(REASON)


def build():
    # Unreachable in production: `select._select` only calls `build()` after
    # `available()` has answered ok, and this one never does. Defined so the
    # module still satisfies `services.Implementation`'s shape, and so a
    # selector bug that skipped the `available()` check would fail loudly
    # here instead of quietly handing back something that pretends to be a
    # terminal.
    raise AssertionError(
        "windows.terminal.build() was called despite available() answering "
        "no — the selector should never reach this")
