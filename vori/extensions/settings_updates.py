"""The Updates / Schema / Modified-items settings sections (Extensions
design, implementation task 54 `settingsupdates`; the extension decisions
§5, §11-19 "Update-check interval").

This module owns the **settings page's** three sections. It does not own
the mechanisms underneath them — task 51 (`update_check.py`) owns the
clock and the moved-revision check, task 29 (`install.py`) owns
plan/apply, task 52 (`update_apply.py`) owns the auto-update split, and
task 53 (`migrateapply`, running in parallel, not necessarily merged yet)
owns migration itself. What is missing before this task is a door onto
each of those for the screen: reading the two global switches, editing
the update-check trigger's interval without deleting it, a "check now"
button, and the "view diff" / "revert to source" pair the modified-items
list needs, which nothing before this task built.

## Two switches, one file

`settings.extensions.auto_update` and `settings.extensions.auto_migrate`
live in `settings/settings.yaml`, which the vault skeleton already writes
as `{}` and `SettingsFile` (`vori/storage/schema.py`) already validates
permissively. Nothing before this task ever *wrote* to it — `update_check`
and `update_apply` only read it. Writes go through the same `VaultWriter`
every other vault edit uses, one commit each, so a settings change is
exactly as auditable and revertible as an item edit.

## The interval control is the trigger, not a new field
Decision: "'never' disables the trigger rather than deleting it." The
update-check trigger (`trigger:update-check`, task 51's `SLUG`) is a
seeded, `system: false` item once `update_check.register()` has run —
`ext show trigger:update-check` already answers for it, and task 3.1 means the
user can delete it outright rather than only disabling it, unlike the six
system agents' `system: true` lock. This module's interval control edits that
trigger's own `trigger_source.interval_s` and `enabled` fields directly,
through `triggers.update_trigger`, and reads `trig is None` (never registered,
or since deleted) the same way either time. "Never" sets `enabled: False`;
anything else sets `enabled: True` and the chosen interval. The engine
(`vori/triggers.py`) reads `trigger_source` fresh every tick, so an edit here
takes effect on the trigger's own clock without a restart —
`settings.extensions.check_interval_s` (still read by
`update_check.check_interval_s()`) only ever seeds a
*brand-new* registration and is left alone here.

## Modified items: read from the one index, act through the one install path

A modified item already carries everything the list needs
(`REQUIRED_ROW_KEYS`: `kind`, `slug`, `name`, `use_when`, `modified`,
`source`, …) on every area's own rows — no new field, no new store.
"View diff" and "revert to source" are new, though: nothing before this
task compares a modified local copy against its *source* (`ext.diff`
in `verbs.py` says as much — `unavailable`, "needs the source/pack
machinery"). Both reuse `install.plan()`/`install.apply()` exactly as a
pack install would, fed a single fetched item instead of a bundle: fetch
the bytes at `source.url` (`update_apply.fetch_source`, the one existing
door), plan it against the local copy, and either read `.diff` off the
one row or `apply()` it with `REPLACE`. A `source.kind == "vori"` item —
today only the six system agents (task 10) — has no `url` to refetch:
there is nothing here to diff or revert *to*, so both refuse with
`unavailable` naming that, rather than fabricating a comparison.
"""
from __future__ import annotations

from typing import Any, Mapping

import yaml

from ..state.registry import HandlerError
from ..storage import paths as storage_paths
from . import index as ext_index
from . import install
from . import triggers
from . import trigger_state
from . import update_apply
from . import update_check

#: Vault-relative path of the one settings file every area's switches live
#: in (`vori/storage/vault.py:42` writes it as `{}` at skeleton time).
SETTINGS_PATH = "settings/settings.yaml"

#: The check-interval control's named choices (decision: daily by
#: default, plus "never"). A raw `interval_s` that matches none of these
#: still round-trips — the control just shows it as the closest named
#: option is never invented; `check_interval_preset()` returns `""` for an
#: unnamed value rather than guessing.
INTERVAL_PRESETS: dict[str, int] = {
    "hourly": 3600,
    "daily": 86400,
    "weekly": 604800,
}


# ── settings.yaml: read, and the one write path ──────────────────────────

def _settings_path():
    return storage_paths.vault() / SETTINGS_PATH


def _read_settings() -> dict[str, Any]:
    """The settings document with the declared defaults filling its holes
    (`vori/storage/defaults.py`). `_write_extensions_field` reads through
    here too, so a write to one extensions key persists the declared block
    alongside it — the same bytes migration 0002 writes, arriving one
    switch earlier."""
    from ..storage import defaults
    try:
        data = yaml.safe_load(_settings_path().read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        data = {}
    return defaults.merged(data)


def _write_extensions_field(field: str, value: Any, *, writer, actor: str) -> None:
    if writer is None:
        raise HandlerError(
            "unavailable",
            "settings cannot be written this session — the vault writer "
            "never came up")
    data = _read_settings()
    ext = dict(data.get("extensions") or {})
    ext[field] = value
    data["extensions"] = ext
    text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    writer.write_sync(
        [(SETTINGS_PATH, text)], actor=actor,
        reason=f"settings: extensions.{field}",
        summary=f"settings: extensions.{field} = {value!r}")


def auto_update_enabled() -> bool:
    """`settings.extensions.auto_update`, default off (decision 5)."""
    return update_apply.global_auto_update()


def set_auto_update(value: bool, *, writer, actor: str = "user") -> None:
    _write_extensions_field("auto_update", bool(value), writer=writer, actor=actor)


def auto_migrate_enabled() -> bool:
    """`settings.extensions.auto_migrate`, default **on** (decision 5) —
    the one place this task's own default differs from `auto_update`'s."""
    ext = _read_settings().get("extensions")
    if not isinstance(ext, Mapping):
        return True
    return bool(ext.get("auto_migrate", True))


def set_auto_migrate(value: bool, *, writer, actor: str = "user") -> None:
    _write_extensions_field("auto_migrate", bool(value), writer=writer, actor=actor)


# ── the check-interval control: the trigger itself ───────────────────────

def check_interval_preset(interval_s: int) -> str:
    for name, seconds in INTERVAL_PRESETS.items():
        if seconds == interval_s:
            return name
    return ""


def set_check_interval(preset: str | None, *, writer, actor: str = "user") -> dict[str, Any]:
    """`preset` is one of `INTERVAL_PRESETS`, or `None` for "never".
    "Never" disables `trigger:update-check` — `enabled: False` — and
    leaves its definition, and its `trigger_source.interval_s`, exactly as
    they were; picking a preset again re-enables it rather than recreating
    it from scratch."""
    if writer is None:
        raise HandlerError(
            "unavailable",
            "settings cannot be written this session — the vault writer "
            "never came up")
    trig = triggers.get_trigger(update_check.SLUG)
    if trig is None:
        raise HandlerError(
            "unavailable",
            "the update-check trigger has not been registered yet")
    if preset is None:
        return triggers.update_trigger(
            update_check.SLUG, {"enabled": False}, writer=writer, actor=actor)
    seconds = INTERVAL_PRESETS.get(preset)
    if seconds is None:
        raise HandlerError(
            "invalid",
            f"check_interval: {preset!r} is not one of "
            f"{', '.join(INTERVAL_PRESETS)}")
    source = dict(trig.get("trigger_source") or {})
    source["interval_s"] = seconds
    return triggers.update_trigger(
        update_check.SLUG, {"enabled": True, "trigger_source": source},
        writer=writer, actor=actor)


def check_now() -> dict[str, Any]:
    """The settings page's "check now" button. Runs the same pass the
    trigger fires on its own clock, synchronously, so the caller can show
    its result immediately rather than waiting for the next tick."""
    try:
        return update_check.run_check()
    except update_check.CheckFailed as e:
        return {"outcome": "error", "detail": str(e)}


def outstanding_migrations() -> int:
    """Task 53 (`migrateapply`) owns the migrate mechanism and is running
    in parallel — it may not be merged yet, and this module's job is the
    settings screen, not that mechanism. Reading it lazily and degrading
    to 0 (no count, no one-action link shown) when it is absent keeps this
    module buildable and testable on either side of that merge."""
    try:
        from . import migrate_apply
    except ImportError:
        return 0
    try:
        status = migrate_apply.status()
    except Exception:
        return 0
    if not isinstance(status, Mapping):
        return 0
    return int(status.get("outstanding") or 0)


def get_settings() -> dict[str, Any]:
    """Everything the settings page's Updates and Schema sections show, in
    one call."""
    trig = triggers.get_trigger(update_check.SLUG)
    state = trigger_state.get(update_check.SLUG) if trig else {}
    src = (trig or {}).get("trigger_source") or {}
    enabled = bool((trig or {}).get("enabled")) if trig else False
    interval_s = int(src.get("interval_s") or update_check.DEFAULT_INTERVAL_S)
    return {
        "auto_update": auto_update_enabled(),
        "auto_migrate": auto_migrate_enabled(),
        "check_registered": trig is not None,
        "check_enabled": enabled,
        "check_interval_s": interval_s,
        "check_interval_preset": check_interval_preset(interval_s),
        "last_check_at": float(state.get("last_fired_at") or 0.0),
        "next_check_at": float(state.get("next_due_at") or 0.0) if enabled else 0.0,
        "outstanding_migrations": outstanding_migrations(),
    }


# ── modified items: view diff, revert to source ──────────────────────────

def modified_items() -> list[dict[str, Any]]:
    """Every row across every kind whose `modified` is `True` — not
    `None` (nothing to compare against) and not `False`. One list, drawn
    from the one index every area already registers into, so a kind that
    lands after this task needs no change here to be included."""
    return [row for row in ext_index.list() if row.get("modified") is True]


def _fetch_incoming(kind: str, slug: str) -> tuple[dict[str, Any], install.Item]:
    row = ext_index.get(kind, slug)
    if row is None:
        raise HandlerError("not_found", f"no {kind}:{slug}")
    source = row.get("source")
    if not isinstance(source, dict) or not source.get("url"):
        raise HandlerError(
            "unavailable",
            f"{kind}:{slug} has no addressable source (it was hand-authored "
            f"or shipped with Ginu itself) — there is nothing to compare it "
            f"against or revert it to")
    try:
        text = update_apply.fetch_source(source)
    except install.InstallRefused as e:
        raise HandlerError("unavailable", str(e))
    try:
        item = install.Item.from_text(kind, text)
    except HandlerError:
        raise
    return row, item


def _plan_one(kind: str, slug: str) -> tuple[dict[str, Any], "install.PlanRow"]:
    row, item = _fetch_incoming(kind, slug)
    plan = install.plan([item])
    plan_row = plan.rows[0] if plan.rows else None
    if plan_row is None or plan_row.verdict == install.REFUSED:
        reason = plan_row.reason if plan_row else "could not be compared"
        raise HandlerError("unavailable", reason)
    return row, plan_row


def modified_diff(kind: str, slug: str) -> dict[str, Any]:
    """`{diff, identical}` for one modified item against what its source
    currently publishes. Fetches, the same door an update check would use
    — no bytes are ever written here."""
    _row, plan_row = _plan_one(kind, slug)
    if plan_row.verdict == install.IDENTICAL:
        return {"diff": "", "identical": True}
    return {"diff": plan_row.diff, "identical": False}


def revert_to_source(kind: str, slug: str, *, writer, actor: str = "user") -> dict[str, Any]:
    """Overwrite the local, hand-edited copy with what `source` currently
    publishes — one vault commit, through the same `install.apply()` a
    pack install or an update uses, with `replace` as the one resolution."""
    if writer is None:
        raise HandlerError(
            "unavailable",
            "nothing can be written this session — the vault writer never "
            "came up")
    row, plan_row = _plan_one(kind, slug)
    if plan_row.verdict == install.IDENTICAL:
        return {"reverted": False, "reason": "already matches its source"}
    plan = install.Plan(rows=[plan_row])
    receipt = install.apply(
        plan, {plan_row.ref: install.REPLACE}, writer=writer, actor=actor,
        source=dict(row.get("source") or {}))
    return {"reverted": True, "outcome": receipt.outcome(kind, slug)}


# ── the browser's door ────────────────────────────────────────────────────

_WRITER: Any = None


def register(reg, *, writer: Any = None) -> None:
    """`ext.settings*` and `ext.modified_*` queries and commands — the
    door `/extensions/settings` calls, the same shape
    `packs.register()`/`surface_verbs.register()` already use."""
    global _WRITER
    if writer is not None:
        _WRITER = writer

    from pydantic import BaseModel

    @reg.query("ext.settings")
    def _settings(_p: Any = None) -> dict[str, Any]:
        return get_settings()

    class BoolParams(BaseModel):
        value: bool

    @reg.command("ext.settings_set_auto_update", params=BoolParams)
    def _set_auto_update(p: BoolParams) -> dict[str, Any]:
        set_auto_update(p.value, writer=_WRITER)
        return get_settings()

    @reg.command("ext.settings_set_auto_migrate", params=BoolParams)
    def _set_auto_migrate(p: BoolParams) -> dict[str, Any]:
        set_auto_migrate(p.value, writer=_WRITER)
        return get_settings()

    class IntervalParams(BaseModel):
        preset: str | None = None

    @reg.command("ext.settings_set_check_interval", params=IntervalParams)
    def _set_check_interval(p: IntervalParams) -> dict[str, Any]:
        set_check_interval(p.preset, writer=_WRITER)
        return get_settings()

    @reg.command("ext.settings_check_now")
    def _check_now(_p: Any = None) -> dict[str, Any]:
        result = check_now()
        return {**result, "settings": get_settings()}

    @reg.query("ext.modified_items")
    def _modified_items(_p: Any = None) -> dict[str, Any]:
        return {"rows": modified_items()}

    class RefParams(BaseModel):
        kind: str
        slug: str

    @reg.query("ext.modified_diff", params=RefParams)
    def _modified_diff(p: RefParams) -> dict[str, Any]:
        return modified_diff(p.kind, p.slug)

    @reg.command("ext.modified_revert", params=RefParams)
    def _modified_revert(p: RefParams) -> dict[str, Any]:
        return revert_to_source(p.kind, p.slug, writer=_WRITER)
