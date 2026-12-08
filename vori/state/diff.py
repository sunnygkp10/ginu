"""The two-level keyed diff (state-sync design §3.2).

One algorithm, two implementations — this one and
`vori-web/src/store/diff.ts` — and one fixture set in
`vori-types/fixtures/diff/` that both of them are tested against, because
a diff that the two sides disagree about is a silently corrupted screen
rather than an error anyone would see.

The shape is chosen to be exactly as deep as this schema's entities go and
no deeper:

  level 1   a slice's own fields (`agents`, `scratchpad`; `mode`,
            `activity`, `remote`, …)
  level 2   the keys of a level-1 field that is a DICT — which is where
            every entity in every slice lives, keyed by the id it minted
            once (decision 0035). A level-2 VALUE is replaced whole; the
            diff never reaches inside a record.
  lists     a level-1 list is diffed as a bounded log: when the new list
            is the old one with `k` items dropped off the head and some
            appended, that is what goes on the wire. Every list in the
            schema is either append-only-with-trim (`conversation.lines`,
            `machine_channel.lines`) or small.

Rejected, and written down so it is not re-proposed: JSON-Patch op lists
(arbitrary-depth paths need a path-walking applier on both sides, and its
array-index semantics are wrong under concurrent trims); writer-supplied
ops (a writer that touches two records in one `update` would ship one);
per-client diffs (N × the cost for the same answer).

Cost: ~0.2 ms on a 462-record `agents` dict, against the 5.3 ms the
`deepcopy` in `rt.snapshot()` already spends. It is free relative to what
exists.
"""

from __future__ import annotations

from typing import Any

#: `diff()` says this when the change cannot be expressed in the sections
#: below and the caller must send the slice whole. Today there is exactly
#: one such case — a level-1 field changing between a dict and a non-dict
#: is expressible, but a slice whose top-level SHAPE is not a dict at all
#: is not — and the caller always has a full-slice path, so this is a
#: fallback rather than an error.
FULL = "full"


def diff(old: dict, new: dict) -> dict | None | str:
    """`None` when nothing changed, `FULL` when the change needs the whole
    slice, otherwise the patch sections.

    Sections, all optional and all omitted when empty:

      set      {field: {key: value}}   level-2 adds and changes
      del      {field: [key, …]}       level-2 removals
      replace  {field: value}          level-1 fields replaced whole
      drop     [field, …]              level-1 fields that went away
      list     {field: {drop_head: k, append: [...], edit: {index: item}}}

    `drop` is the one addition to the design's four sections. It exists so
    the algebra is total: without it a level-1 key disappearing has no
    expression and the only honest answer would be a full slice. Schema
    slices are dataclasses with a fixed field set so it should never fire
    in production — which is exactly why it must not be the case that
    silently sends a megabyte if it ever does.
    """
    if not isinstance(old, dict) or not isinstance(new, dict):
        return FULL

    sets: dict[str, dict] = {}
    dels: dict[str, list] = {}
    replace: dict[str, Any] = {}
    drop: list[str] = []
    lists: dict[str, dict] = {}

    for field, new_value in new.items():
        if field not in old:
            replace[field] = new_value
            continue
        old_value = old[field]
        if old_value == new_value:
            continue
        if isinstance(old_value, dict) and isinstance(new_value, dict):
            changed = {k: v for k, v in new_value.items()
                       if k not in old_value or old_value[k] != v}
            removed = [k for k in old_value if k not in new_value]
            if changed:
                sets[field] = changed
            if removed:
                dels[field] = removed
            continue
        if isinstance(old_value, list) and isinstance(new_value, list):
            op = _list_op(old_value, new_value)
            if op is not None:
                lists[field] = op
            else:
                replace[field] = new_value
            continue
        replace[field] = new_value

    for field in old:
        if field not in new:
            drop.append(field)

    patch: dict[str, Any] = {}
    if sets:
        patch["set"] = sets
    if dels:
        patch["del"] = dels
    if replace:
        patch["replace"] = replace
    if drop:
        patch["drop"] = sorted(drop)
    if lists:
        patch["list"] = lists
    return patch or None


def _list_op(old: list, new: list) -> dict | None:
    """The bounded-log rule: the smallest `k ≥ 0` for which `new` starts
    with `old[k:]`, or None when no such k leaves anything of the old list
    behind — in which case the caller replaces the field, which is both
    shorter to describe and shorter on the wire.

    `k == len(old)` is deliberately NOT a match: it says "drop everything
    and append everything", which is a replace wearing a costume.

    Second rule, tried only when the first finds nothing: the smallest `k`
    for which `new` starts with `old[k:]` EXCEPT at a few positions — at
    most a quarter of the retained items — and the op carries those items
    as `edit`, `{index: item}`, the index counted in the retained list
    (after `drop_head`, before `append`). A record changed in place, which
    the bounded-log rule can only call "replace the whole list": a past
    conversation line gaining its `seq` replaced 200 lines (~69 KB) for a
    one-field change, and one project's task ticking over replaced the
    210 KB `projects` list. Fewer than four retained items never qualifies
    (a quarter of three is none), so a short list still just replaces.
    """
    for k in range(len(old)):
        tail = old[k:]
        if new[:len(tail)] == tail:
            return {"drop_head": k, "append": new[len(tail):]}
    for k in range(len(old)):
        kept = len(old) - k
        allowed = kept // 4
        if allowed < 1 or len(new) < kept:
            continue
        edit: dict[str, Any] = {}
        for i in range(kept):
            if old[k + i] != new[i]:
                if len(edit) == allowed:
                    break
                edit[str(i)] = new[i]
        else:
            return {"drop_head": k, "append": new[kept:], "edit": edit}
    return None


def apply(data: dict, patch: dict) -> dict:
    """The patch, onto a snapshot, producing a new dict.

    New objects only along the changed path: the level-1 dict is copied,
    and so is each level-1 field the patch touches — nothing else. On the
    client this is what lets React re-render the rows that changed instead
    of every row on every patch; here it mostly documents that `data` is
    never mutated, which the relay's `_last_sent` bookkeeping relies on.

    Idempotent at level 2, which is what makes design §3.4's `held >= from`
    rule (rather than `==`) correct: applying a diff computed from an older
    base onto a newer state still yields the server's state.
    """
    out = dict(data)
    for field, value in (patch.get("replace") or {}).items():
        out[field] = value
    for field in (patch.get("drop") or []):
        out.pop(field, None)
    for field, entries in (patch.get("set") or {}).items():
        base = out.get(field)
        target = dict(base) if isinstance(base, dict) else {}
        target.update(entries)
        out[field] = target
    for field, keys in (patch.get("del") or {}).items():
        base = out.get(field)
        if not isinstance(base, dict):
            continue
        target = dict(base)
        for key in keys:
            target.pop(key, None)
        out[field] = target
    for field, op in (patch.get("list") or {}).items():
        base = out.get(field)
        current = list(base) if isinstance(base, list) else []
        head = int(op.get("drop_head") or 0)
        kept = current[head:]
        for index, item in (op.get("edit") or {}).items():
            if 0 <= int(index) < len(kept):
                kept[int(index)] = item
        out[field] = kept + list(op.get("append") or [])
    return out


def sections(patch: dict) -> dict:
    """Just the diff sections of a wire frame — the frame carries `type`,
    `slice`, `from` and `version` alongside them, and `apply` must not see
    those. One place that knows the list, so the two sides cannot drift."""
    return {k: patch[k] for k in ("set", "del", "replace", "drop", "list")
            if k in patch}


def is_diff(frame: dict) -> bool:
    """A patch frame carrying a diff rather than a whole slice. `from`
    absent IS the definition of a full replacement (design §3.3) — it is
    the one field an old server never sends and an old client never reads."""
    return frame.get("from") is not None
