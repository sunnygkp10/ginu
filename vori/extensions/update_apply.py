"""The modified rule and auto-update apply (Extensions design §2.8, §9.2
decision 5; implementation task 52 `updateapply`, extending task 29's
`vori/extensions/install.py`).

Task 51 `updatecheck` owns the CHECK side: whether a source moved, on what
schedule, cached in `~/.vori/local.json`. Nothing here decides *when* to
check or writes that cache — this module is handed items already fetched
from their `source`, the same way `install.plan()` is handed bundle rows
regardless of where they came from, and decides what to do about them.

**The modified rule beats auto-update, absolutely.** `install.plan()`
already marks a modified item's verdict `differs-modified` and always sets
`show_diff=True` on it (§2.8 rule 1) — that a hand-edited item always asks
is task 29's rule, not repeated here. What this module adds is the other
half: an *unmodified* `differs` row may be applied without asking, if
`auto_update` says so.

`auto_update` is **tri-state per item** (`inherit|on|off`, already on the
common envelope and validated by `envelope.py` since task 1) **plus one
global switch**, `settings.extensions.auto_update` — **default off**
(decision 5, confirmed: an update pulls someone else's content and changes
what the item does; auto-*migrate* is the one that defaults on, and it is
a different setting for that reason). `inherit` follows the global switch;
`on`/`off` override it either direction, per item.
An item auto-updated this way is never told about at the moment it
happens — `Mouth.say` is for things that need the user now, and an unattended
background update is not one of them (SR-11). It is **flagged, not told**:
queued here as a low-priority, shown-not-spoken report, for whatever reads
`~/.vori/local.json`'s `extension_update_reports` to surface at the next
natural gap. Nothing in this module speaks.
"""
from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

import yaml

from ..state.disk import write_json_atomic
from ..storage import paths as storage_paths
from ..storage.schema import utcnow
from . import install

#: The route segment a report's `ref` points at. Mirrors `index.py`'s own
#: `_LABEL`, plus the two kinds that table leaves out because they are
#: never rendered into the index block but still have a detail page.
_ROUTE: dict[str, str] = {
    "agent": "agents", "workflow": "workflows", "surface": "surfaces",
    "integration": "integrations", "trigger": "triggers", "skill": "skills",
    "vocab": "vocabulary",
}

#: Where a queued report waits to be flagged (never spoken, never the
#: vault — this is exactly the kind of machine-local, re-derivable value
#: `local.json` exists for, the same reason `update_available` itself
#: lives there and not in an item's file).
LOCAL_KEY = "extension_update_reports"

_local_lock = threading.RLock()


# ── the global switch ────────────────────────────────────────────────────

def _read_settings() -> dict[str, Any]:
    p = storage_paths.vault() / "settings" / "settings.yaml"
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def global_auto_update(settings: Mapping[str, Any] | None = None) -> bool:
    """`settings.extensions.auto_update`, **default off**. `settings=` is a
    test seam; by default the vault's own settings file is read, the same
    way `install.baseline()` reads the permissions baseline rather than
    taking it as an argument."""
    data = settings if settings is not None else _read_settings()
    ext = data.get("extensions") if isinstance(data, Mapping) else None
    if not isinstance(ext, Mapping):
        return False
    return bool(ext.get("auto_update", False))


def effective_auto_update(item_auto_update: str, *, global_on: bool) -> bool:
    """Tri-state per item over the one global switch. `inherit` — the
    common default, and what an item that has never touched the field
    reads as — follows the global switch; `on` and `off` are the item
    overriding it, either direction, regardless of what the switch says."""
    if item_auto_update == "on":
        return True
    if item_auto_update == "off":
        return False
    return global_on


# ── splitting a plan: what may go quiet, what still needs the user ────────────

def split_for_auto_update(plan: install.Plan, *,
                          global_on: bool) -> tuple[install.Plan, install.Plan]:
    """Partition a plan's rows into `(auto_plan, ask_plan)`.

    `auto_plan` is everything `install.apply()` may carry out without a
    resolution beyond what auto-update already decided: the verdicts that
    were always silent (`new`, `identical`, `refused`), plus a `differs`
    row whose effective `auto_update` is on.
    `ask_plan` is everything still needing the user: every `differs-modified`
    row, **whatever auto-update says** — that is the whole of this task's
    rule, enforced in exactly this one line — plus a `differs` row whose
    effective `auto_update` is off.

    Splitting rather than mutating verdicts in place keeps `install.py`'s
    own vocabulary intact: a row's verdict still means what `plan()` said
    it means, and this is a second, independent decision layered on top.
    """
    auto_rows: list[install.PlanRow] = []
    ask_rows: list[install.PlanRow] = []
    for row in plan.rows:
        if row.verdict == install.DIFFERS and row.local is not None and row.local.item is not None:
            # The decision is the LOCAL copy's own setting, never the
            # incoming one's — an update naming `auto_update: on` on
            # itself must not be able to grant itself the silent path;
            # only what is already installed gets a say (the same
            # tighten-only spirit `install.clamp()` applies to an agent's
            # mandate and tools).
            auto = str(row.local.item.common.get("auto_update") or "inherit")
            if effective_auto_update(auto, global_on=global_on):
                auto_rows.append(row)
                continue
        if row.asks:
            ask_rows.append(row)
        else:
            auto_rows.append(row)
    return install.Plan(rows=auto_rows), install.Plan(rows=ask_rows)


# ── the report: flagged, never told ──────────────────────────────────────

@dataclass
class UpdateReport:
    """One item auto-updated without asking. `spoken` is always `False` by
    construction — its own verb is *flag*, never *tell* (SR-11) — and
    `priority` is always `"low"`: nothing installed this way is
    time-critical, or it would have asked."""
    kind: str
    slug: str
    name: str
    outcome: str
    tag: str
    ref: str
    text: str
    priority: str = "low"
    spoken: bool = False
    queued_at: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind, "slug": self.slug, "name": self.name,
            "outcome": self.outcome, "tag": self.tag, "ref": self.ref,
            "text": self.text, "priority": self.priority,
            "spoken": self.spoken, "queued_at": self.queued_at,
        }


def _report_for(row: install.PlanRow, outcome: str, now: str) -> UpdateReport:
    kind, slug = row.kind, row.slug
    route = _ROUTE.get(kind, f"{kind}s")
    return UpdateReport(
        kind=kind, slug=slug, name=row.name, outcome=outcome,
        tag=f"{kind}:{slug}", ref=f"/extensions/{route}/{slug}",
        queued_at=now,
        text=f"{row.name} updated itself from its source — auto-update is "
             f"on and nothing about it was changed by hand.")


def _local_path():
    return storage_paths.local_json()


def _local() -> dict[str, Any]:
    try:
        with open(_local_path(), encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_local(d: dict[str, Any]) -> None:
    os.makedirs(str(_local_path().parent), exist_ok=True)
    write_json_atomic(str(_local_path()), d)


def _queue_reports(reports: Sequence[UpdateReport]) -> None:
    if not reports:
        return
    with _local_lock:
        d = _local()
        queued = dict(d.get(LOCAL_KEY) or {})
        for r in reports:
            queued[r.tag] = r.as_dict()
        d[LOCAL_KEY] = queued
        _save_local(d)


def pending_reports() -> list[dict[str, Any]]:
    """Every auto-update report nobody has been told about yet, oldest
    first — what a `flag` surface reads."""
    queued = _local().get(LOCAL_KEY)
    if not isinstance(queued, dict):
        return []
    return sorted((dict(v) for v in queued.values() if isinstance(v, dict)),
                 key=lambda r: str(r.get("queued_at") or ""))


def clear_reports(tags: Sequence[str]) -> None:
    """Drop reports once they have been flagged — read once, gone, the
    same contract `Struck` and every other "said once" list in this
    package keeps."""
    if not tags:
        return
    with _local_lock:
        d = _local()
        queued = dict(d.get(LOCAL_KEY) or {})
        for t in tags:
            queued.pop(t, None)
        d[LOCAL_KEY] = queued
        _save_local(d)


# ── the apply itself ─────────────────────────────────────────────────────

@dataclass
class UpdateOutcome:
    """What `apply_updates()` did. `receipt` is `None` when nothing was
    ready to write without asking first. `ask` is the plan still needing
    the user — pass it to the same choice surface `install.Plan.ask()` already
    feeds (task 32); nothing in `ask` has touched disk."""
    receipt: install.Receipt | None
    reports: list[UpdateReport] = field(default_factory=list)
    ask: install.Plan = field(default_factory=install.Plan)


def apply_updates(items, *, writer, actor: str,
                  source: Mapping[str, Any] | None = None,
                  pack: str | None = None,
                  settings: Mapping[str, Any] | None = None,
                  local: install.LocalLookup | None = None,
                  adapter: Any = None) -> UpdateOutcome:
    """Plan `items` (freshly fetched from their own `source`, task 51's
    concern how and when) and carry out whatever auto-update allows
    without asking, in one call.

    A modified item never lands in the silent half of this split — see
    `split_for_auto_update` — so calling this with global auto-update on
    still produces an `ask` plan whenever a modified item's source moved.
    """
    p = install.plan(items, local=local)
    global_on = global_auto_update(settings)
    auto_plan, ask_plan = split_for_auto_update(p, global_on=global_on)

    receipt: install.Receipt | None = None
    reports: list[UpdateReport] = []
    if auto_plan.writes or auto_plan.refusals:
        resolutions = {row.ref: install.REPLACE for row in auto_plan.rows
                       if row.verdict == install.DIFFERS}
        for row in auto_plan.rows:
            # The written copy keeps the LOCAL `auto_update` setting, not
            # whatever the incoming version declares for itself — an
            # update must never be able to switch its own future updates
            # from asking to silent (or the reverse) on someone's behalf.
            if (row.verdict == install.DIFFERS and row.item is not None
                    and row.local is not None and row.local.item is not None):
                row.item.common["auto_update"] = row.local.item.common.get(
                    "auto_update", "inherit")
        receipt = install.apply(auto_plan, resolutions, writer=writer,
                                actor=actor, source=source, pack=pack,
                                adapter=adapter)
        now = utcnow()
        for row in auto_plan.rows:
            if row.verdict != install.DIFFERS:
                continue
            outcome = receipt.outcome(row.kind, row.slug)
            if outcome in (install.INSTALLED, install.REPLACED):
                reports.append(_report_for(row, outcome, now))
        _queue_reports(reports)

    return UpdateOutcome(receipt=receipt, reports=reports, ask=ask_plan)


# ── fetching a source, the explicit door (PR-15, SK-5's own convention) ──

def _http_get(url: str) -> str:
    """The default fetch door for a `source.url`. A caller injects
    `fetch_url=` on `fetch_source()` instead of patching this — the same
    convention `agent_verbs.py` and `skill_verbs.py` already use for their
    own install-from-url doors."""
    import urllib.request

    with urllib.request.urlopen(url, timeout=10) as resp:  # noqa: S310 — an explicit fetch door
        return resp.read().decode("utf-8")


def fetch_source(source: Mapping[str, Any], *,
                 fetch_url: Callable[[str], str] | None = None) -> str:
    """The bytes at `source.url`, for building the incoming `Item` this
    module's `apply_updates()` plans against. Only `repo` and `file`
    sources carry a url at all (`envelope.SOURCE_KINDS`); anything else
    has nothing here to fetch."""
    url = str(source.get("url") or "")
    if not url:
        raise install.InstallRefused(
            f"source kind {source.get('kind')!r} has no url to check for an "
            f"update")
    fetch = fetch_url or _http_get
    return fetch(url)
