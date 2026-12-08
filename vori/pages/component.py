"""The `page` component (htmlpad design §1 decision 1, §10.3, task 1.5).

A page travels as `{type: "page", page, version, title, text}` (plus
`scenes: true` when its recording has a scene cut): the id the
frame fetches the HTML by, and the plain form for the stub, the terminal
and the fallback. The HTML itself never rides in the scratchpad slice or a
conversation line (§10.4).

The object is always rebuilt here from the stored manifest — never taken
from a caller — so a hand-built `show-component` push cannot name a title
or a plain form the page does not have, or a page that was never stored.
"""
from __future__ import annotations

from . import store

KIND = "page"


def resolve(page_id: object) -> dict:
    """The component for a stored page. Raises `store.PageMissing`."""
    man = store.manifest(page_id)  # validates the id before any path
    obj = {"type": KIND, "page": man["id"], "version": man.get("version", 1),
           "title": man.get("title") or "", "text": man.get("plain") or ""}
    cut = man.get("scenes")
    if isinstance(cut, dict) and cut.get("version") == obj["version"]:
        # a recording with a scene cut plays as video (vori/pages/scenes.py);
        # the browser fetches the cut only when this says there is one
        obj["scenes"] = True
    return obj


def refusal(obj: dict) -> str | None:
    """Why a `page` component may not be placed, or None. The check at the
    screen door (`screen.show_component`), and `components.mobile_refusal`'s
    page branch: a page that passed the validator fits a phone by
    construction (its `phone-fit` rule ran at save), so the only refusal is
    a page that is not in the store."""
    if obj.get("type") != KIND:
        return None
    try:
        man = store.manifest(obj.get("page"))
    except store.PageMissing:
        return "a page component may only name a page in Ginu's own store"
    if not store.valid_version(obj.get("version")) or obj["version"] > int(man.get("version") or 1):
        return "a page component may only name a stored version of that page"
    return None
