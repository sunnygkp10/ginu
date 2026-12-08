"""Live gates shown as attention items, never stored (task 2.6).

A permission ask, a standing consent, a blocked lane, a missing Work
artifact, a failing trigger and a service notice each already have a source
of truth and an exit of their own. Copying them into the item store would
recreate the orphan-card bug fixed once before (`workers.attention_close`),
so each is adapted into the item shape at publish time instead. Pure
functions over plain dicts: the caller reads the sources, this module only
names the action, the kind and the exit.

The ids are the stable keys the browser already uses for these cards
(`perm:…`, `consent:…`, `blocked:…`), so a card does not remount when the
slice is republished. They are not `att_` ids and nothing can write to one.
"""
from __future__ import annotations

from . import attention
from . import brand
from .attention import MAX_ACTION, Item


def _fit(text: str) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= MAX_ACTION else text[: MAX_ACTION - 1].rstrip() + "…"


def _item(item_id: str, action: str, *, why: str = "", ref: str = "",
          source_kind: str, source_id: str = "", done_when: str,
          raised_at: float = 0.0, facts: dict | None = None) -> Item:
    action = _fit(action)
    return Item(id=item_id, action=action, kind=attention.kind_of(action),
                why=why, ref=ref, source_kind=source_kind,
                source_id=source_id, done_when=done_when,
                raised_at=float(raised_at or 0.0),
                facts={"live": True, **(facts or {})})


def permission(ask: dict) -> Item:
    """A permission ask parked at a gate. Exit: the gate resolves."""
    agent = str(ask.get("agent") or "")
    obj = ask.get("obj")
    what = obj if isinstance(obj, str) and obj else str(ask.get("action_class") or "a request")
    at = ask.get("asked_at") or 0
    return _item(f"perm:{agent}:{at}", f"Approve {what}",
                 why=f"{agent} is waiting on it" if agent else "a lane is waiting on it",
                 source_kind="lane", source_id=agent,
                 done_when=f"gate:{agent}:{at}", raised_at=at,
                 facts={"blocking": 1,
                        "irreversible": bool(ask.get("irreversible"))})


def consent(pending: dict | None) -> Item | None:
    """A spoken ask awaiting the user's yes. Exit: the user answers it."""
    if not pending or not (pending.get("label") or pending.get("obj")):
        return None
    label = str(pending.get("label") or "")
    obj = str(pending.get("obj") or "a spoken ask")
    return _item(f"consent:{label}", f"Answer the consent for {obj}",
                 why=f"agent {label} is waiting" if label else "",
                 source_kind="conversation", source_id=label,
                 done_when=f"gate:consent:{label}", facts={"blocking": 1})


def blocked(rec: dict) -> Item | None:
    """A lane blocked on a question. Exit: the lane leaves the blocked state."""
    if rec.get("status") != "blocked" or rec.get("needs_you") is not True:
        return None
    label = str(rec.get("label") or "")
    question = str(rec.get("question") or "")
    action = f"Answer {label}: {question}" if question else f"Answer {label}"
    return _item(f"blocked:{label}", action,
                 why="the lane cannot continue until the user answers",
                 ref=f"/tasks?task={label}", source_kind="lane",
                 source_id=str(rec.get("run_id") or label),
                 done_when=f"answered:{label}",
                 raised_at=rec.get("blocked_since") or rec.get("updated_at") or 0,
                 facts={"blocking": 1 + int(rec.get("dependents") or 0)})


def work_flag(entry: dict) -> Item:
    """An artifact verified before and missing now (`Work.attention_items`).
    Exit: the check passes again."""
    name = str(entry.get("artifact") or "the artifact")
    product = str(entry.get("product") or "the product note")
    tag = str(entry.get("tag") or "")
    return _item(f"work:{tag}", f"Fix {name} or take it off {product}",
                 why=str(entry.get("reason") or "verified before, missing now"),
                 ref=str(entry.get("ref") or ""), source_kind="work",
                 source_id=tag, done_when=f"check_ok:{tag}",
                 raised_at=entry.get("queued_at") or 0)


def failing_trigger(row: dict) -> Item | None:
    """A trigger failing repeatedly. Exit: it passes again (or the user pauses it)."""
    slug = str(row.get("slug") or "")
    if row.get("status") != "error" or not slug:
        return None
    n = int(row.get("consecutive_errors") or 0)
    return _item(f"trigger:{slug}", f"Fix or pause the failing trigger {slug}",
                 why=f"it has failed {n} time{'' if n == 1 else 's'} in a row",
                 ref=f"/extensions/triggers/{slug}/runs",
                 source_kind="trigger", source_id=slug,
                 done_when=f"check_ok:trigger:{slug}",
                 raised_at=row.get("last_fired_at") or 0)


def notice(n: dict) -> Item | None:
    """A service notice from the product site. Exit: the user closes it, or its
    end time."""
    nid = str(n.get("id") or "")
    if not nid:
        return None
    ends = str(n.get("ends") or "")
    return _item(f"notice:{nid}",
                 f"Acknowledge the notice: {n.get('title') or nid}",
                 why=str(n.get("body") or ""), ref=str(n.get("url") or ""),
                 source_kind="work", source_id=brand.SITE_HOST,
                 done_when=f"expires:{ends}" if ends else "manual")


def live_items(*, asks=(), pending_consent=None, agents=(), work=(),
               triggers=(), notices=()) -> list[Item]:
    """Every live gate in the item shape. A lane whose block IS a pending
    permission ask is left to the ask's own item, not shown twice."""
    out: list[Item] = [permission(a) for a in asks]
    asking = {str(a.get("agent") or "") for a in asks}
    c = consent(pending_consent)
    if c is not None:
        out.append(c)
    for rec in agents:
        if str(rec.get("label") or "") in asking:
            continue
        b = blocked(rec)
        if b is not None:
            out.append(b)
    out.extend(work_flag(w) for w in work)
    out.extend(t for t in map(failing_trigger, triggers) if t is not None)
    out.extend(n for n in map(notice, notices) if n is not None)
    return out
