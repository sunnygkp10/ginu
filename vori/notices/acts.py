"""`notice_dismiss`: close means acknowledged.

The dismissed id is stored in `~/.vori/local.json` and never shows again
on this install, even while the server still lists it; a new id shows
again. Dismissing from the Attention panel and from the outage banner is
the same act, so the two cannot disagree.

An id that is not on offer is refused in words rather than stored: the
only thing a person can have clicked is something the slice showed, so
anything else is a stale click or a caller guessing, and a store that
accepted guesses would fill its hundred slots with them. Machine-local,
never the vault.
"""

from __future__ import annotations

from . import check as _check
from . import pen


def notice_dismiss(params: dict | None = None) -> tuple[bool, str]:
    nid = str((params or {}).get("id") or "").strip()
    if not nid:
        return False, "no notice to dismiss"
    if nid not in {str(n.get("id")) for n in pen.view().get("items") or []}:
        return False, "that notice is not showing"
    try:
        ids = _check.dismiss(nid)
    except OSError as e:
        return False, f"could not write the dismissal: {e}"
    pen.note_dismissed(ids)
    return True, "dismissed"


def register(server) -> None:
    server.register_act("notice_dismiss", notice_dismiss)
