"""The owned-item migration notification and its one action (Extensions
design §2.2.4, §4.4, §9.2 decision 5; implementation task 53
`migrateapply`, layered on task 2's `vori/extensions/migrations` runner).

**SV-4/SV-5, restated as code.** §2.2.4 resolves ownership by one question:
*is there anything on the other end of this item that will ever bring it
forward?* An item still travelling in through `install.plan()` (task 29) is
migrated there, before it ever lands — that is SV-5, and nothing here
duplicates it. Everything already sitting in the vault is SV-4's, "on your
disk, so it is yours to migrate," **whether or not it carries a `source`**
(§2.2.4's own resolution of the case that looks ambiguous and is not: what
arrives from a source next time will already be current, so today's copy
is this module's business). `outstanding()` therefore scans every kind's
directory directly — the same "read off disk, not off the shared index"
reasoning `install.local_items()` gives, because an item no area has
registered this session is still an item that needs bringing forward.

**One attention item, never one per item.** §2.2.4: *"migrate everything"
migrates every eligible item in one operation, one commit, one sentence
back* — `attention_items()` returns at most one row regardless of how many
items are behind, naming the count rather than enumerating slugs (`ext
migrate status` is where the detail lives). It needs no separate "clear"
call either: it is a pure function of `outstanding()`, so the moment
`apply()` has committed everything, the next look already reads empty.
**`auto_migrate` — default ON**, the one asymmetry with
`update_apply.global_auto_update`'s default off (decision 5, §4.4): an
update is someone else's content and can change what an item does; a
migration is authored by the same release that changed the format and is
behaviour-preserving by construction — `migrations.migrate_item`'s own
modified-preserving rule is what makes that true, not a promise made here.
*"Either way it is surfaced — the setting decides whether the user is told before
or told after, never whether they are told"* (§4.4): with it on, whoever calls
`maybe_auto_apply()` writes immediately and the truth `attention_items()`
would have shown is `outstanding() == []`; with it off, nothing is written
until "migrate everything" is said.

Since `EXT_SCHEMA` is still 1 there is nothing real to migrate today — this
is proved with the same fixture-step pattern task 2's and task 29's own
tests use: point `migrations.MIGRATIONS_DIR` at a temp package holding one
fake `NNNN_*.py` hop, raise `envelope.EXT_SCHEMA` and this module's own
`EXT_SCHEMA` to match, and write a fixture item declaring the old format
straight onto disk. The day a real schema bump ships, nothing here changes.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

import yaml

from ..storage import paths as storage_paths
from ..storage.schema import utcnow
from . import envelope, index as ext_index, migrations
from . import skills as skills_area
from .envelope import EXT_SCHEMA

#: The route a "migrate everything" action lives behind — the Schema
#: section of the Extensions settings page (task 54 `settingsupdates`),
#: not a per-item page: there is nothing per-item to point at here.
_REF = "/extensions/settings"

#: The one aggregate item's tag — stable across calls so a screen holding
#: onto it (e.g. to dismiss a duplicate render) recognises it as the same
#: notification rather than a new one each time the count changes.
TAG = "extensions:schema-migration"


# ── the setting ───────────────────────────────────────────────────────────

def _read_settings() -> dict[str, Any]:
    p = storage_paths.vault() / "settings" / "settings.yaml"
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def global_auto_migrate(settings: Mapping[str, Any] | None = None) -> bool:
    """`settings.extensions.auto_migrate`, **default on** — a fresh vault
    with no settings file at all, or one that has never touched this key,
    reads as on (decision 5). `settings=` is a test seam, the same one
    `update_apply.global_auto_update` and `update_check.check_interval_s`
    each carry for their own settings read."""
    data = settings if settings is not None else _read_settings()
    ext = data.get("extensions") if isinstance(data, Mapping) else None
    if not isinstance(ext, Mapping):
        return True
    return bool(ext.get("auto_migrate", True))


# ── finding what is behind ───────────────────────────────────────────────

@dataclass
class OutstandingItem:
    """One item on disk still declaring a `schema_version` behind the
    target. `fmt` is carried rather than re-derived from `rel` at write
    time, because `envelope.render` needs it and a path's suffix is the
    only place that answer lives."""
    kind: str
    slug: str
    name: str
    declared: int
    rel: str
    fmt: str

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "slug": self.slug, "name": self.name,
                "declared": self.declared, "target": EXT_SCHEMA,
                "ref": f"/extensions/{_ROUTE.get(self.kind, self.kind + 's')}/{self.slug}"}


#: `<kind>` → its route segment, mirroring `update_apply._ROUTE` — used
#: only for `OutstandingItem.as_dict()`'s per-item link on `ext migrate
#: status`; the aggregate notification always points at the settings page.
_ROUTE: dict[str, str] = {
    "agent": "agents", "workflow": "workflows", "surface": "surfaces",
    "integration": "integrations", "trigger": "triggers", "skill": "skills",
    "vocab": "vocabulary", "pack": "packs",
}


def _kind_home(kind: str) -> tuple[Path, str]:
    """`(directory, suffix-or-filename)` for a kind, derived from
    `index.path_for` — the one public place §2.3's layout lives — so this
    module never restates it. A skill is a directory per slug; its
    "suffix" is the filename inside it."""
    probe = ext_index.path_for(kind, "probe")
    if kind == "skill":
        return probe.parent.parent, probe.name
    return probe.parent, probe.suffix


def _files_for(kind: str) -> list[tuple[str, Path]]:
    """`[(slug, path)]` for every file of one kind on disk right now.
    Deliberately independent of `install.local_items()`: that helper
    migrates each item forward in memory before handing it back (the read
    rule, §2.2.3), which is exactly the fact this module needs to see
    *underneath* — whether the bytes on disk are still behind."""
    try:
        home, suffix = _kind_home(kind)
    except (ValueError, ext_index.UnknownKind):
        return []
    if not home.is_dir():
        return []
    if kind == "skill":
        return [(f.parent.name, f) for f in sorted(home.glob(f"*/{suffix}"))
                if f.is_file()]
    return [(f.stem, f) for f in sorted(home.glob(f"*{suffix}")) if f.is_file()]


def _common_env(kind: str, text: str) -> dict[str, Any]:
    """The common-envelope map for either shape a file takes (§2.2, the
    same distinction `install.Item.common` draws): for every kind but
    `skill` the top-level frontmatter/YAML *is* the common envelope; a
    skill's is nested under its native frontmatter's `vori:` key, alongside
    fields that are the Claude Code CLI's, not vori's, to touch.

    `skills_area.parse()` hands the `vori:` block back exactly as PyYAML
    parsed it, unlike `envelope.split()`'s own two branches, which both
    coerce `created`/`updated` to the Z string before returning
    (`envelope._coerce_stamps`) — without the same coercion here, an
    unquoted ISO stamp round-trips as a `datetime` and fails
    `validate_common`'s string check downstream. Applying that helper is
    the whole of the difference from every other kind's read.
    """
    if kind == "skill":
        return envelope._coerce_stamps(dict(skills_area.parse(text).vori))
    env, _body = envelope.split(text)
    return env


def outstanding(*, kind: str | None = None,
                to_schema: int | None = None) -> list[OutstandingItem]:
    """Every item on disk still written behind `to_schema` (the current
    `EXT_SCHEMA` by default, read fresh so a test raising it takes effect
    without threading the argument through every call — the same "global
    looked up at call time" convention `install._migrate_forward` uses).

    Covers every kind, source or not (§2.2.4's resolution of the
    already-installed case) — a `--kind` filter narrows it the same way
    `ext list --kind` does. An item this build cannot even parse
    (`EnvelopeRefused` — most likely a genuinely newer file) is skipped
    rather than counted as behind; that is a different, louder problem
    than this module exists to solve.
    """
    goal = EXT_SCHEMA if to_schema is None else to_schema
    kinds = [kind] if kind else sorted(envelope.KINDS)
    vault = storage_paths.vault()
    out: list[OutstandingItem] = []
    for k in kinds:
        for slug, path in _files_for(k):
            try:
                text = path.read_text(encoding="utf-8")
                env = _common_env(k, text)
                declared = envelope.declared_schema(env)
            except (OSError, envelope.EnvelopeRefused, ValueError):
                continue
            if declared >= goal:
                continue
            out.append(OutstandingItem(
                kind=k, slug=slug, name=str(env.get("name") or slug),
                declared=declared,
                rel=str(path.relative_to(vault)).replace("\\", "/"),
                fmt="md" if path.suffix in (".md", ".markdown") else "yaml"))
    return out


def status(*, kind: str | None = None) -> dict[str, Any]:
    """`ext migrate status` (design §2.10, §4.4's own settings-page
    sentence: *"4 items are written in format 1 — this vori speaks
    2"*)."""
    items = outstanding(kind=kind)
    by_kind: dict[str, int] = {}
    for it in items:
        by_kind[it.kind] = by_kind.get(it.kind, 0) + 1
    return {"outstanding": len(items), "target_schema": EXT_SCHEMA,
            "by_kind": by_kind, "items": [it.as_dict() for it in items],
            "auto_migrate": global_auto_migrate()}


# ── the one attention item ────────────────────────────────────────────────

def attention_items() -> list[dict[str, Any]]:
    """Zero or exactly one row — never one per item (§2.2.4). Shape
    matches `vori/work.py:attention_items()` and
    `vori/storage/bootstrap.py:attention_items()`, the two existing
    sources an attention slice already knows how to render, so wiring
    this in later (once `EXT_SCHEMA` actually moves) is additive rather
    than a new shape to learn.

    A pure function of `outstanding()`: nothing here is written or
    cleared by hand, so a caller never has to remember to retire it —
    the moment `apply()` has committed everything, the next call already
    reads empty.
    """
    items = outstanding()
    if not items:
        return []
    n = len(items)
    kinds = ", ".join(sorted({it.kind for it in items}))
    return [{
        "text": f"{n} extension item{'s' if n != 1 else ''} "
                f"{'is' if n == 1 else 'are'} still written in an older "
                f"format ({kinds}) — say “migrate everything” to "
                f"bring {'it' if n == 1 else 'them'} forward in one step.",
        "source": "extensions", "priority": "low",
        "tag": TAG, "ref": _REF, "queued_at": 0.0, "expires_at": None,
    }]


# ── the one action ────────────────────────────────────────────────────────

@dataclass
class ApplyOutcome:
    commit: str | None = None
    migrated: list[OutstandingItem] = field(default_factory=list)
    failed: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"commit": self.commit,
                "migrated": [i.as_dict() for i in self.migrated],
                "failed": list(self.failed)}


def apply(*, kind: str | None = None, writer, actor: str,
          dry_run: bool = False, to_schema: int | None = None,
          available: list[migrations.Step] | None = None,
          items: Sequence[OutstandingItem] | None = None) -> ApplyOutcome:
    """"Migrate everything": every outstanding item (or one `kind`'s),
    **one vault commit**. `dry_run` runs the same migration in memory and
    reports what would move, without calling `writer` at all.

    A single item failing its own hops (`MigrationFailed`, a
    `MissingMigrationHop`, or the migrated result failing
    `validate_common`) does not abort the rest — SV-8, "a failed migration
    never loses the original," applies per item: it is named in `failed`,
    left exactly as it was on disk, and the other items still land in the
    one commit. `items=` is a test/caller seam for acting on a
    `status()`/`outstanding()` result already in hand, rather than
    re-scanning the vault a second time.
    """
    goal = EXT_SCHEMA if to_schema is None else to_schema
    targets = list(items) if items is not None else outstanding(
        kind=kind, to_schema=goal)
    outcome = ApplyOutcome()
    if not targets:
        return outcome

    vault = storage_paths.vault()
    mutation: list[tuple[str, str]] = []
    for it in targets:
        path = vault / it.rel
        try:
            text = path.read_text(encoding="utf-8")
            if it.kind == "skill":
                parsed = skills_area.parse(text)
                vori = envelope._coerce_stamps(dict(parsed.vori))
                new_vori, new_body = migrations.migrate_item(
                    "skill", vori, parsed.body,
                    to_schema=goal, available=available)
                new_vori["updated"] = utcnow()
                problems = envelope.validate_common(new_vori)
                if problems:
                    raise envelope.EnvelopeInvalid(problems)
                rendered = skills_area.render(
                    order=parsed.order, raw=parsed.raw, native_updates={},
                    vori=new_vori, body=new_body)
            else:
                env, body = envelope.split(text)
                new_env, new_body = migrations.migrate_item(
                    it.kind, env, body, to_schema=goal, available=available)
                new_env["updated"] = utcnow()
                problems = envelope.validate_common(new_env)
                if problems:
                    raise envelope.EnvelopeInvalid(problems)
                rendered = envelope.render(new_env, new_body, it.fmt)
        except (envelope.EnvelopeRefused, envelope.EnvelopeInvalid,
                migrations.MigrationFailed, OSError, ValueError) as e:
            outcome.failed.append(
                {"kind": it.kind, "slug": it.slug, "error": str(e)})
            continue
        mutation.append((it.rel, rendered))
        outcome.migrated.append(it)

    if dry_run or not mutation:
        return outcome

    n = len(mutation)
    outcome.commit = writer.write_sync(
        mutation, actor=actor, reason="extensions: migrate",
        summary=f"extensions: migrate {n} item{'s' if n != 1 else ''} to "
                f"schema {goal}")
    return outcome


def maybe_auto_apply(*, writer, actor: str = "vori") -> ApplyOutcome | None:
    """The auto-migrate half of decision 5: when the setting is on and
    something is outstanding, apply it now rather than waiting for
    "migrate everything" to be said — told after, not asked. Returns
    `None` when there was nothing to do (the setting is off, or nothing is
    behind).

    Nobody calls this in production yet, the same honest-seam discipline
    `install.clamp()` documents for its own empty baseline (GA-2):
    `EXT_SCHEMA` is still 1, so there is no boot sequence or system trigger
    that has anything to hand this function. The day one does, this is
    where it calls in.
    """
    if not global_auto_migrate():
        return None
    if not outstanding():
        return None
    return apply(writer=writer, actor=actor)
