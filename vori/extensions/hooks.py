"""Hooks — the definition half (Extensions design §3.4.5, implementation
task 42 `hookcatalog`). The dispatcher, the deadline and the depth guard
are `vori/hooks.py`; this module is what a hook *is* and how it is saved.

**A hook is not a seventh area** (HK-4). It is a fifth trigger source, so
it is stored exactly where a trigger is — `extensions/triggers/<slug>.yaml`
— with `trigger_source.kind: hook` and an `event` naming one of the six
lifecycle points. Everything task 33 already built applies unchanged: the
envelope, the vault writer, the shared index, `ext show trigger:<slug>`,
run history, references, packs. This module adds a *validator* and a
*view*, not a storage layer.

Concretely, that means it registers itself with `triggers.py` rather than
reimplementing it:

```python
triggers.register_source_variant("hook", validate_hook_source,
                                 fields=("on_hang", "may_change"))
```

`triggers.SOURCE_KINDS` deliberately stays the five watch sources and
`triggers.source_kinds()` is what create/update actually check against, so
there is exactly one table of hook fields and it is here.

## The shape

| where | field | what it is |
|---|---|---|
| `trigger_source` | `kind: hook` | the discriminator |
| `trigger_source` | `event` | one of the six in `vori/hooks.py`'s `EVENTS` |
| `trigger_source` | `timeout_s` | how long vori will be held, default `CFG.HOOK_TIMEOUT_S` |
| top level | `on_hang` | `allow` (default) or `block` — the verdict if the deadline fires |
| top level | `may_change` | opt-in to the `change` verdict; default false |

The split is not arbitrary. `event` and `timeout_s` say *when vori looks
and for how long* — that is what a `trigger_source` is. `on_hang` and
`may_change` say *what vori may do with the answer*, which is a fact about
the definition, and `may_change` is written that way in the design.

## What is refused at save time, and why there

**A deadline above the event's own ceiling is refused, not clamped.** The
catalogue's `max_timeout_s` is 900s on the four workflow-capable events
and 10s or 2s on the three that sit on a path vori cannot afford to hold —
`session.pre_turn` runs before a user turn reaches the bridge, so two
seconds is already a noticeable pause and four would feel like a hang.
Silently clamping 30s to 2s would leave someone believing they had a
half-minute check; refusing says the true thing: *this is not a hook, it
is a watch trigger* (HK-5).

**A workflow action on a non-workflow-capable event is refused.** A review
workflow takes minutes, which is fine while a push waits and absurd while
a sentence does.

The two remaining save-time refusals — a `vault.pre_write` hook whose
action writes to the vault, and a `tool.pre` hook whose action is an agent
— are `validate_hook_source` below (task 45 `hookreentry`, design §5.2).
"""
from __future__ import annotations

from typing import Any

from ..config import CFG
from ..state.registry import HandlerError
from .. import hooks as dispatcher
from . import triggers

KIND = triggers.KIND

SOURCE_KIND = "hook"

#: The top-level envelope keys this variant owns, handed to
#: `register_source_variant` so `triggers.create_trigger` carries them
#: through without knowing what they mean.
VARIANT_FIELDS: tuple[str, ...] = ("on_hang", "may_change")

ON_HANG: tuple[str, ...] = ("allow", "block")


# ── validation ───────────────────────────────────────────────────────────

def validate_hook_source(trigger_source: dict[str, Any],
                         env: dict[str, Any]) -> list[str]:
    """`triggers.register_source_variant`'s contract: problems as
    `field: what is wrong`, never raising. Everything a hook can get wrong
    is caught here, before a byte is written."""
    problems: list[str] = []
    events = ", ".join(dispatcher.EVENT_NAMES)

    name = trigger_source.get("event")
    ev = dispatcher.event(name) if isinstance(name, str) else None
    if ev is None:
        problems.append(
            f"trigger_source.event: {name!r} must be one of {events}")
        return problems

    raw = trigger_source.get("timeout_s", CFG.HOOK_TIMEOUT_S)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        problems.append(
            "trigger_source.timeout_s: must be a number of seconds")
    elif raw <= 0:
        problems.append(
            "trigger_source.timeout_s: must be greater than zero — every "
            "hook has a deadline and there is no way to opt out")
    elif raw > ev.max_timeout_s:
        problems.append(
            f"trigger_source.timeout_s: {raw:g}s is longer than "
            f"{ev.name} allows ({ev.max_timeout_s}s). It fires at "
            f"{ev.fires_at}, and Ginu is holding that open the whole time. "
            f"A check that needs longer is not a hook, it is a watch "
            f"trigger")

    on_hang = env.get("on_hang", "allow")
    if not isinstance(on_hang, str) or on_hang.strip().lower() not in ON_HANG:
        problems.append(
            f"on_hang: {on_hang!r} must be 'allow' or 'block' — what the "
            f"verdict is when the deadline fires and the hook has still "
            f"not answered")

    if "may_change" in env and not isinstance(env["may_change"], bool):
        problems.append(
            "may_change: must be true or false — a hook may only rewrite "
            "a payload if it says so in its own definition")

    action = env.get("action")
    if isinstance(action, dict) and action.get("kind") == "workflow" and not ev.workflow_capable:
        problems.append(
            f"action.kind: {ev.name} cannot run a workflow — it fires at "
            f"{ev.fires_at}, where a run measured in minutes would be a "
            f"hang. The workflow-capable events are "
            f"{', '.join(e.name for e in dispatcher.EVENTS if e.workflow_capable)}")

    if isinstance(action, dict) and ev.name == "tool.pre" and action.get("kind") == "task":
        problems.append(
            "action.kind: a tool.pre hook cannot file a task — that task's "
            "agent uses tools of its own, each one firing tool.pre again. "
            "The depth guard would catch it live; refusing here catches it "
            "before it can fork at all")

    if isinstance(action, dict) and ev.name == "vault.pre_write" and action.get("kind") == "call":
        from . import verbs as ext_verbs

        words = str(action.get("verb") or "").split()
        resolved = "-".join(words[1:]) if len(words) >= 2 else ""
        if resolved in ext_verbs.VAULT_WRITE_ACTIONS:
            problems.append(
                f"action.verb: {action.get('verb')!r} writes to the vault, "
                f"and this hook fires inside the vault writer itself, before "
                f"staging — running it would deadlock on the writer's own "
                f"lock. A vault.pre_write hook may look, never write")

    return problems


# ── reading ──────────────────────────────────────────────────────────────

def _is_hook(row: dict[str, Any]) -> bool:
    src = row.get("trigger_source")
    return isinstance(src, dict) and src.get("kind") == SOURCE_KIND


def _hook_row(row: dict[str, Any]) -> dict[str, Any]:
    """A trigger row with the hook facts filled in — the defaults live
    here rather than on disk, so a hook saved before a field existed still
    reads back complete."""
    src = row.get("trigger_source") or {}
    out = dict(row)
    out["event"] = src.get("event")
    out["timeout_s"] = src.get("timeout_s", CFG.HOOK_TIMEOUT_S)
    out["on_hang"] = str(row.get("on_hang") or "allow").strip().lower()
    out["may_change"] = bool(row.get("may_change", False))
    return out


def list_hooks() -> list[dict[str, Any]]:
    """Every hook, in slug order — the Triggers list's `hooks` filter and
    the dispatcher's own lister are both this."""
    return [_hook_row(r) for r in triggers.list_triggers() if _is_hook(r)]


def hooks_for(event_name: str) -> list[dict[str, Any]]:
    return [h for h in list_hooks() if h.get("event") == event_name]


def get_hook(slug: str) -> dict[str, Any] | None:
    row = triggers.get_trigger(slug)
    if row is None or not _is_hook(row):
        return None
    return _hook_row(row)


# ── CRUD ─────────────────────────────────────────────────────────────────

def create_hook(fields: dict[str, Any], *, writer, actor: str) -> dict[str, Any]:
    """`fields`: `name`, `event`, plus the usual trigger fields. `event`
    and `timeout_s` may be given flat — a spoken "before any gated tool
    call, run the lint check" has no reason to know that they live inside
    `trigger_source`."""
    return _hook_row(triggers.create_trigger(_shaped(fields), writer=writer, actor=actor))


def update_hook(slug: str, patch: dict[str, Any], *, writer, actor: str) -> dict[str, Any]:
    if get_hook(slug) is None:
        raise HandlerError("not_found", f"no hook:{slug}")
    existing = (triggers.get_trigger(slug) or {}).get("trigger_source") or {}
    return _hook_row(triggers.update_trigger(slug, _shaped(patch, base=existing),
                                             writer=writer, actor=actor))


def delete_hook(slug: str, *, writer, actor: str) -> None:
    if get_hook(slug) is None:
        raise HandlerError("not_found", f"no hook:{slug}")
    triggers.delete_trigger(slug, writer=writer, actor=actor)


def _shaped(fields: dict[str, Any], *, base: dict[str, Any] | None = None) -> dict[str, Any]:
    """Fold flat `event`/`timeout_s` into `trigger_source` and stamp the
    discriminator. An explicit `trigger_source` wins for anything it names,
    so a caller that already speaks the storage shape is untouched."""
    out = dict(fields)
    src = dict(base or {})
    src.update(out.pop("trigger_source", None) or {})
    for flat in ("event", "timeout_s"):
        if flat in out:
            src[flat] = out.pop(flat)
    src["kind"] = SOURCE_KIND
    out["trigger_source"] = src
    return out


# ── registration ─────────────────────────────────────────────────────────

def register(reg=None) -> None:
    """Wire the variant into the Triggers area and the dispatcher into its
    definitions, and — when handed the query registry — serve the
    catalogue. Not called at import, the same rule `triggers.register`
    states and for the same reason: importing this module for its
    validator must not have a side effect on a shared registry.

    There is no `register_kind` call here and there must never be one: a
    hook is a `trigger` in the shared index, which is exactly why the
    Triggers list can filter to `mode == "hook"` without a sixth tab.

    Registering the variant is a *prerequisite for saving a hook at all* —
    `triggers.source_kinds()` only accepts `hook` once this has run — so
    the production call site is `vori/extensions/verbs.py:register()`,
    which is the one thing that definitely runs at boot.
    """
    triggers.register_source_variant(SOURCE_KIND, validate_hook_source,
                                     fields=VARIANT_FIELDS)
    dispatcher.set_hook_lister(list_hooks)
    if reg is not None:
        _register_queries(reg)


def _register_queries(reg) -> None:
    """`ext.hook_events` — the catalogue, served rather than shipped. The
    frontend's event picker, the validator and the docs all read the same
    six rows out of `vori/hooks.py`; nothing writes the list down twice."""
    from pydantic import BaseModel

    class NoParams(BaseModel):
        pass

    @reg.query("ext.hook_events", params=NoParams)
    def ext_hook_events(_p: NoParams):
        return {"events": dispatcher.catalogue(),
                "default_timeout_s": int(CFG.HOOK_TIMEOUT_S),
                "strikes_max": int(CFG.HOOK_STRIKES_MAX),
                "hooks_wired": dispatcher.hooks_wired()}
