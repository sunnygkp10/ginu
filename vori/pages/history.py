"""Pages in conversation history (htmlpad design §10.3, task 1.9).

`page show` appends the turn it ran on to the page's manifest (`shown`).
For history older than the live window, `conversation.history` asks here
which turns of a conversation showed a page and attaches the same stub
payload a live `page show` recorded — `{type: "page", page, version,
title, text}` — so the old turn still has its clickable stub. A page
pruned since is simply absent: the join finds no manifest, and the turn
reads as it did without one.
"""
from __future__ import annotations

from . import component, store


def stubs_for(conv: str) -> dict[int, list[dict]]:
    """seq → the page components shown on that turn of `conv`, in the
    order they were shown."""
    if not conv:
        return {}
    found: list[tuple[float, int, dict]] = []
    for man in store.list_pages():
        shown = man.get("shown") if isinstance(man.get("shown"), list) else []
        for s in shown:
            if not isinstance(s, dict) or s.get("conv") != conv:
                continue
            seq = s.get("seq")
            if not isinstance(seq, int) or isinstance(seq, bool):
                continue
            try:
                obj = component.resolve(man["id"])
            except (store.PageMissing, KeyError):
                continue
            found.append((float(s.get("at") or 0), seq, obj))
    found.sort(key=lambda t: t[0])
    out: dict[int, list[dict]] = {}
    for _, seq, obj in found:
        row = out.setdefault(seq, [])
        if all(o["page"] != obj["page"] for o in row):
            row.append(obj)
    return out
