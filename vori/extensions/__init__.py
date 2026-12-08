"""Extensions — the six areas (agents, skills, triggers, integrations,
workflows, surfaces) plus vocabulary, and the spine they share.

This package's spine is `envelope` (the item format every area stores
through) and `migrations` (how an older item is brought forward). This
module is the **façade** over the two state slices those areas render
through (design §2.9).

Two slices, split by **volatility, not by area**: `extensions` holds the
definitions and changes only when the vault changes; `ext_activity` holds
what moves on its own — a trigger's countdown, a live run, a probe. The
relay pushes the whole slice body on any change to it, so keeping them
apart is what stops one trigger fire re-broadcasting every agent, skill,
workflow and surface row.
**Both pens are claimed here, once.** `rt.claim("extensions")` and
`rt.claim("ext_activity")` happen in `_pens()` and nowhere else; a second
claim raises and names both sides (`vori/state/runtime.py:81-92`), which is
the whole point — a slice claimed twice is what half-booted Work. An area never
writes a slice. It registers:

    from vori import extensions
    extensions.register_area("agents", view)

and returns its rows from `view()`:

    def view() -> dict:
        return {"extensions": {"agents": rows, "counts": {"agent": len(rows)}}}

That one line is all a later area adds. `refresh()` calls every registered
`view()`, composes the two bodies, and writes whichever of them actually
changed — an unchanged body is never re-published, because publishing it
costs every connected client the whole slice.

Three files move together or CI fails, because `vori-types` is hand-written
and `generate.py` is a stale-check rather than a generator: `SLICES` in
`vori/state/schema.py`, `SLICE_TO_INTERFACE` in `vori-types/generate.py`,
and the interfaces in `vori-types/src/schema.ts`.
"""
from __future__ import annotations

import copy
import threading
from collections.abc import Callable, Mapping
from dataclasses import fields as dc_fields
from typing import Any

from ..state import runtime
from ..state.schema import ExtActivitySlice, ExtensionsSlice

#: The two slice names, exactly as `SLICES` and `vori-types` spell them.
DEFINITIONS = "extensions"
ACTIVITY = "ext_activity"
SLICE_NAMES: tuple[str, ...] = (DEFINITIONS, ACTIVITY)

_SLICE_CLASSES: dict[str, type] = {
    DEFINITIONS: ExtensionsSlice,
    ACTIVITY: ExtActivitySlice,
}

_FIELDS: dict[str, frozenset[str]] = {
    name: frozenset(f.name for f in dc_fields(cls))
    for name, cls in _SLICE_CLASSES.items()
}

#: The lists on the definitions slice whose entries are item rows. `packs`
#: is not one of them — a pack receipt is not an item.
ITEM_LISTS: tuple[str, ...] = (
    "agents", "skills", "triggers", "integrations", "workflows", "surfaces",
)

#: What every item row carries, whatever area it came from (§2.9). An area
#: may add its own display fields; it may not drop one of these, because
#: the screens read them on every row without guarding. `modified` is
#: three-valued (None = nothing to compare against) and `source` may be
#: None — present-and-null is the fact, absent is the bug.
REQUIRED_ROW_KEYS: tuple[str, ...] = (
    "kind", "slug", "name", "use_when", "enabled", "products", "system",
    "source", "modified", "update_available", "auto_update", "updated_at",
)

#: Fields that are a **map every area adds its own keys to**, rather than
#: a field one area owns outright. `extensions.counts` is the only one:
#: each area contributes `{<its kind>: n}` (the module docstring's example
#: shows it), so the six areas would all collide on the field if ownership
#: were checked at field granularity. For these the check moves down one
#: level — two areas claiming the same *key* is still the conflict it was.
MERGED_MAPS: dict[str, frozenset[str]] = {
    DEFINITIONS: frozenset({"counts"}),
    ACTIVITY: frozenset(),
}

#: The event each slice publishes when it is rewritten.
EVENT_KINDS: dict[str, str] = {
    DEFINITIONS: "extensions_changed",
    ACTIVITY: "ext_activity_changed",
}


class AreaConflict(RuntimeError):
    """Two areas want the same name or the same field. Names both sides —
    the same discipline the double-claim refusal keeps for slices."""


class AreaViewInvalid(RuntimeError):
    """An area's `view()` returned something the slices cannot hold, or
    raised. Names the area, so the failure is never anonymous."""


_lock = threading.RLock()
_areas: dict[str, Callable[[], Mapping[str, Any]]] = {}
_ext_pen = None
_act_pen = None
_rt = None


# ── registration ─────────────────────────────────────────────────────────

def register_area(name: str, view_fn: Callable[[], Mapping[str, Any]]) -> None:
    """Add one area to the composition. `view_fn()` returns

        {"extensions": {<field>: value, …}, "ext_activity": {…}}

    with either key optional. A field an area does not mention keeps the
    slice's own empty default — the slices are computed from the vault on
    every refresh, never accumulated.

    **Registering the same view again replaces it** — last one wins,
    exactly what `index.register_kind` does and for the same reason: this
    is a view over the vault, not a state pen, so there is nothing to lose
    by recomputing it. A *different* view under a name somebody else holds
    still raises, naming both sides.

    "The same view" compares `__func__` when there is one, because
    `Skills.view` is a bound method and `store.view is store.view` is False
    even for one store. Without that, `boot.wire()` could not be called
    twice — and a second session in one process (which every e2e test is)
    has to be safe. A fresh `Skills` over a fresh vault replacing the old
    one is also the answer you want. For a plain function or a lambda,
    `__func__` does not exist and this is the identity test it always was.
    """
    if not name:
        raise AreaConflict("an extensions area needs a name")
    with _lock:
        existing = _areas.get(name)
        if existing is not None and (getattr(existing, "__func__", existing)
                                     is not getattr(view_fn, "__func__", view_fn)):
            raise AreaConflict(
                f"extensions area {name!r} is already registered by "
                f"{_describe(existing)} (second registration from "
                f"{_describe(view_fn)})")
        _areas[name] = view_fn


def registered_areas() -> tuple[str, ...]:
    with _lock:
        return tuple(_areas)


def _describe(fn: Callable[..., Any]) -> str:
    mod = getattr(fn, "__module__", "?")
    qual = getattr(fn, "__qualname__", repr(fn))
    return f"{mod}.{qual}"


# ── composition ──────────────────────────────────────────────────────────

def _empty(slice_name: str) -> dict[str, Any]:
    blank = _SLICE_CLASSES[slice_name]()
    return {f.name: getattr(blank, f.name) for f in dc_fields(blank)}


def compose() -> dict[str, dict[str, Any]]:
    """The two slice bodies as the registered areas describe them right
    now. Pure: no store, no pen, nothing published — the shape a test or a
    caller can look at without a runtime.

    With nothing registered this is the empty pair, which is a real answer:
    every field present, every list `[]`, every map `{}`.
    """
    out = {name: _empty(name) for name in SLICE_NAMES}
    owner: dict[tuple[str, str], str] = {}
    with _lock:
        areas = list(_areas.items())
    for area, view_fn in areas:
        try:
            view = view_fn()
        except Exception as e:                       # one area, named
            raise AreaViewInvalid(
                f"the {area!r} extensions area could not build its rows: {e}") from e
        _fold(area, view, out, owner)
    return out


def _fold(area: str, view: Any, out: dict[str, dict[str, Any]],
          owner: dict[tuple[str, str], str]) -> None:
    if not isinstance(view, Mapping):
        raise AreaViewInvalid(
            f"the {area!r} extensions area returned {type(view).__name__}, "
            f"not a map of {' / '.join(SLICE_NAMES)} fields")
    for slice_name, contribution in view.items():
        if slice_name not in _FIELDS:
            raise AreaViewInvalid(
                f"the {area!r} extensions area wrote to {slice_name!r}; the "
                f"only slices are {' and '.join(SLICE_NAMES)}")
        if not isinstance(contribution, Mapping):
            raise AreaViewInvalid(
                f"the {area!r} extensions area's {slice_name!r} contribution "
                f"is {type(contribution).__name__}, not a map of fields")
        for field, value in contribution.items():
            if field not in _FIELDS[slice_name]:
                raise AreaViewInvalid(
                    f"the {area!r} extensions area wrote {slice_name}.{field}, "
                    f"which is not a field of that slice")
            if field in MERGED_MAPS[slice_name]:
                _merge_map(area, slice_name, field, value, out, owner)
                continue
            held = owner.get((slice_name, field))
            if held is not None:
                raise AreaConflict(
                    f"{slice_name}.{field} is written by both {held!r} and "
                    f"{area!r}; one area owns one field")
            if slice_name == DEFINITIONS and field in ITEM_LISTS:
                _check_rows(area, field, value)
            owner[(slice_name, field)] = area
            # A copy, always: an area hands over the list it is holding, and
            # the store must own what it publishes. Sharing it means the
            # relay can catch a half-built row mid-edit, and — worse — an
            # in-place append is invisible to the "did anything change?"
            # test below, so the change is never published at all.
            out[slice_name][field] = copy.deepcopy(value)


def _merge_map(area: str, slice_name: str, field: str, value: Any,
               out: dict[str, dict[str, Any]],
               owner: dict[tuple[str, str], str]) -> None:
    """One area's keys into a shared map (`extensions.counts`). Ownership
    is per key, and the conflict message names the key rather than the
    field, because "counts is written by both agents and skills" would be
    describing the design as a bug."""
    if not isinstance(value, Mapping):
        raise AreaViewInvalid(
            f"the {area!r} extensions area's {field} is "
            f"{type(value).__name__}, not a map")
    target = out[slice_name].setdefault(field, {})
    for key, entry in value.items():
        held = owner.get((slice_name, f"{field}.{key}"))
        if held is not None:
            raise AreaConflict(
                f"{slice_name}.{field}[{key!r}] is written by both {held!r} "
                f"and {area!r}; one area owns one key")
        owner[(slice_name, f"{field}.{key}")] = area
        target[key] = copy.deepcopy(entry)


def _check_rows(area: str, field: str, rows: Any) -> None:
    if not isinstance(rows, list):
        raise AreaViewInvalid(
            f"the {area!r} extensions area's {field} is "
            f"{type(rows).__name__}, not a list of rows")
    for i, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise AreaViewInvalid(
                f"the {area!r} extensions area's {field}[{i}] is "
                f"{type(row).__name__}, not a row")
        missing = [k for k in REQUIRED_ROW_KEYS if k not in row]
        if missing:
            where = row.get("slug") or f"{field}[{i}]"
            raise AreaViewInvalid(
                f"the {area!r} extensions area's {where!r} row is missing "
                f"{', '.join(missing)} — every row carries all of "
                f"{', '.join(REQUIRED_ROW_KEYS)}")


# ── the two pens ─────────────────────────────────────────────────────────

def _pens():
    """The two writers, claimed once. None when the state store is off —
    flag-off is byte-for-byte the old program."""
    rt = runtime.get()
    if rt is None:
        return None
    global _ext_pen, _act_pen, _rt
    with _lock:
        if _ext_pen is None or _rt is not rt:
            _ext_pen = rt.claim(DEFINITIONS, by="extensions")
            _act_pen = rt.claim(ACTIVITY, by="extensions")
            _rt = rt
        return rt, {DEFINITIONS: _ext_pen, ACTIVITY: _act_pen}


def refresh(*which: str) -> dict[str, int]:
    """Compose every registered area's `view()` into the slices and write
    the ones that changed. Returns `{slice: new version}` for the slices
    actually rewritten — empty when nothing moved, or when the store is off.

    `refresh()` writes both. `refresh("ext_activity")` writes only that
    one, which is how a trigger fire avoids re-broadcasting the whole
    definitions body to every connected client.
    """
    targets = which or SLICE_NAMES
    for name in targets:
        if name not in _FIELDS:
            raise AreaViewInvalid(
                f"{name!r} is not an extensions slice; the two are "
                f"{' and '.join(SLICE_NAMES)}")
    claimed = _pens()
    if claimed is None:
        return {}
    rt, pens = claimed
    bodies = compose()
    written: dict[str, int] = {}
    for name in targets:
        body = bodies[name]
        current, _version = rt.snapshot(name)
        if all(current.get(k) == v for k, v in body.items()):
            continue                                  # unchanged: never re-push
        written[name] = pens[name].update(
            lambda d, body=body: d.update(body),
            kind=EVENT_KINDS[name],
            payload={"areas": len(_areas)})
    return written


def snapshot(slice_name: str = DEFINITIONS) -> dict[str, Any]:
    """What the store currently holds for one of the two slices, or the
    empty body when the store is off — a reader never gets a half-answer."""
    if slice_name not in _FIELDS:
        raise AreaViewInvalid(
            f"{slice_name!r} is not an extensions slice; the two are "
            f"{' and '.join(SLICE_NAMES)}")
    rt = runtime.get()
    if rt is None:
        return _empty(slice_name)
    data, _version = rt.snapshot(slice_name)
    return data


def reset_for_tests() -> None:
    """Drop the registrations and the pens. `runtime.reset()` separately
    drops the store the pens came from."""
    global _ext_pen, _act_pen, _rt
    with _lock:
        _areas.clear()
        _ext_pen = None
        _act_pen = None
        _rt = None
