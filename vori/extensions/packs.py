"""`ext pack export|install|list|show|remove` and the pack receipt
(Extensions design §2.6, §2.8, §2.10; implementation task 31 `packverbs`).

A pack has two lives. On the way out, it is task 30's `vori.pack` bytes —
this module contributes nothing there beyond `export_picker()`, the
tick-all-by-default, per-kind-grouped shape a frontend picker (task 32)
ticks and unticks before calling `export()`, which is a thin door onto
`install.export_plan`. On the way in, `install_pack()` drives task 29's
`plan()`/`apply()` over the bundle's items exactly the way a single-item
install would, and then writes one more thing neither of those knows
about: the **receipt**, `extensions/packs/<slug>.yaml` —
`{schema_version, slug, name, description, source, installed_at, items:
[{kind, slug, name, origin_hash, outcome}]}` where `outcome` is one of
`installed · replaced · skipped · renamed · kept-mine` — plus
`claude_skills`, the `~/.claude/skills` paths any bundled skill wrote.
(A receipt is a pinned `kind` in `vori/storage/schema.py`'s validator
already, so it carries the rest of the common envelope too —
`PackReceipt.as_dict()` is where that is spelled out.)

**Removal is decision 14.** Flagged in the design, accepted as
recommended: a pack receipt is a record of an install, not ownership of
the files it wrote. Plain `remove` deletes only the receipt; every item
stays exactly where it is. `remove(items=True)` is the loud path — it
answers with exactly what it would delete and does nothing until called
again with `confirm=True`, the same arm-then-confirm shape
`verbs.py`'s `ext integration reconnect` already uses for a destructive
action outside git.

**The receipt is history, not a mirror.** Deleting an item independently
later — `ext skill delete`, say — never rewrites the stored receipt row.
`show_pack()` is where that gets reconciled: it reads the stored outcome,
checks whether the file is still there, and reports `removed` in what it
returns when it is not — without touching the file on disk. A future
`show` after a second independent delete reads the same way; nothing here
ever "catches up" the stored copy.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

import yaml

from ..state.registry import HandlerError
from ..storage import paths as storage_paths
from . import envelope
from . import index as ext_index
from . import install
from .adapters.claude_skills import ClaudeSkills

__all__ = [
    "PackRefused", "PackReceipt", "PackReceiptItem",
    "export_picker", "export_picker_detail", "export", "install_pack",
    "install_plan_preview", "list_packs", "show_pack", "remove_pack",
    "register",
]

KIND = "pack"

#: The receipt's own top-level `schema` — separate from `EXT_SCHEMA`
#: (that one stamps each *item*), because the receipt shape and an item's
#: envelope shape are free to evolve on different clocks.
PACK_SCHEMA = 1

#: A receipt-row state this module computes at read time and never writes
#: — install.py's four written outcomes plus this one, which only ever
#: appears in what `show_pack()` returns.
REMOVED = "removed"

#: The written outcomes that put a file on disk, and therefore the only
#: ones worth checking for "is it still there".
_WROTE = (install.INSTALLED, install.REPLACED, install.RENAMED)

#: The vault's one `VaultWriter`, the same module-level seam
#: `verbs.py`'s `_WRITER` uses, for the same reason: `register()` runs
#: once at boot with no request-scoped place to carry it, and `ext.pack_*`
#: commands (below) need it for `install`.
_WRITER: Any = None


class PackRefused(HandlerError):
    """Something about the pack cannot proceed. A `HandlerError` so the
    voice/CLI door (`verbs.py`) propagates it without translating it."""

    def __init__(self, message: str, code: str = "invalid") -> None:
        super().__init__(code, message)


def _receipt_path(slug: str) -> Path:
    return ext_index.path_for(KIND, slug)


def _rel(slug: str) -> str:
    return str(_receipt_path(slug).relative_to(storage_paths.vault())).replace("\\", "/")


def _still_present(kind: str, slug: str) -> bool:
    try:
        path = ext_index.path_for(kind, slug)
    except (ValueError, ext_index.UnknownKind):
        return False
    return path.is_file()


# ── the receipt shape ────────────────────────────────────────────────────

@dataclass
class PackReceiptItem:
    kind: str
    slug: str
    name: str
    origin_hash: str
    outcome: str

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "slug": self.slug, "name": self.name,
                "origin_hash": self.origin_hash, "outcome": self.outcome}


@dataclass
class PackReceipt:
    """The task's own naming calls the top field `schema`; on disk it is
    `schema_version`, the same key every other envelope uses — `pack` is
    already a pinned `kind` in `vori/storage/schema.py`'s `_MODELS`
    (`PackReceipt(ExtensionEnvelopeModel)`, wired before this task by
    whoever built the storage validation layer), and that model runs
    `envelope.validate_common` on write. So a receipt carries the full
    common envelope — `schema_version, kind, slug, name, enabled, system,
    products, auto_update, created, updated`, `source` when there is
    one — with `description`, `installed_at`, `items` and
    `claude_skills` riding along as the extra fields the envelope model
    allows. `created`/`updated` both read `installed_at`: a receipt is
    never edited in place, so the two stamps never diverge.
    """
    schema: int
    slug: str
    name: str
    description: str
    source: dict[str, Any]
    installed_at: str
    items: list[PackReceiptItem] = field(default_factory=list)
    claude_skills: list[str] = field(default_factory=list)
    #: What `install.clamp()` tightened on the way in, in the user's words. The
    #: clamp rule's own contract is that **every clamp is said out loud**,
    #: and until task 44 nothing here carried the sentences — which was
    #: harmless only while the one clamp that existed was a proven no-op.
    #: It stopped being harmless when `may_change` started being stripped
    #: from every hook a pack brings: an installed pack losing a capability
    #: without a word is exactly the silence this whole gate is against.
    clamps: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "schema_version": self.schema,
            "kind": KIND,
            "slug": self.slug,
            "name": self.name,
            "enabled": True,
            "system": False,
            "products": [],
            "auto_update": "inherit",
            "created": self.installed_at,
            "updated": self.installed_at,
            "description": self.description,
            "installed_at": self.installed_at,
            "items": [i.as_dict() for i in self.items],
            "claude_skills": list(self.claude_skills),
        }
        if self.clamps:
            out["clamps"] = list(self.clamps)
        if self.source:
            out["source"] = dict(self.source)
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "PackReceipt":
        items = [
            PackReceiptItem(
                kind=str(r.get("kind") or ""), slug=str(r.get("slug") or ""),
                name=str(r.get("name") or ""),
                origin_hash=str(r.get("origin_hash") or ""),
                outcome=str(r.get("outcome") or ""))
            for r in (data.get("items") or []) if isinstance(r, Mapping)
        ]
        return cls(
            schema=int(data.get("schema_version") or PACK_SCHEMA),
            slug=str(data.get("slug") or ""),
            name=str(data.get("name") or ""),
            description=str(data.get("description") or ""),
            source=dict(data.get("source") or {}),
            installed_at=str(data.get("installed_at") or ""),
            items=items,
            claude_skills=list(data.get("claude_skills") or []),
            clamps=[str(c) for c in (data.get("clamps") or [])],
        )


def _read_receipt(slug: str) -> PackReceipt:
    p = _receipt_path(slug)
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise HandlerError("not_found", f"no pack {slug!r}")
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise HandlerError("conflict", f"pack {slug!r} could not be read: {e}")
    if not isinstance(data, dict):
        raise HandlerError("conflict", f"pack {slug!r} is not readable")
    return PackReceipt.from_dict(data)


# ── export: the verb-level picker (§2.10; the UI itself is task 32) ─────

def export_picker(kinds: Iterable[str] | None = None) -> list[dict[str, Any]]:
    """Tick-all-by-default, per-kind grouping: `[{kind, items: [{kind,
    slug, name, checked}]}]` for every locally installed item, one group
    per kind that has any. This is the shape task 32's frontend picker
    ticks and unticks; `export()` takes whatever selection comes back.
    """
    wanted = list(kinds) if kinds is not None else sorted(envelope.KINDS - {KIND})
    groups: list[dict[str, Any]] = []
    for kind in wanted:
        rows = [
            {"kind": kind, "slug": li.slug, "name": li.name or li.slug, "checked": True}
            for li in install.local_items(kind) if li.item is not None
        ]
        if rows:
            groups.append({"kind": kind, "items": rows})
    return groups


def export(selection: Iterable[Any] | None = None, *, name: str,
          description: str = "", source: str = "") -> install.Export:
    """`ext pack export` — a thin door onto `install.export_plan` (task
    30 owns the bundle format in full). `selection=None` means every
    ticked box on the default picker, i.e. everything installed."""
    if selection is None:
        selection = [(row["kind"], row["slug"])
                     for group in export_picker() for row in group["items"]]
    return install.export_plan(list(selection), name=name,
                               description=description, source=source)


def export_picker_detail(kinds: Iterable[str] | None = None) -> list[dict[str, Any]]:
    """`export_picker()`, plus what task 32's frontend picker needs to draw
    its footer and its struck-through rows: each row also carries `bytes`
    (the size of what would actually travel — `stripped().text`, UTF-8) and
    `secret_reason` — set, and `checked` forced `False`, the moment
    `install._lint_reason` (the exact lint `export_plan()` itself runs)
    trips on the item's stripped body. **There is no second lint here** —
    this only *previews* the verdict `export()` will reach; `export_plan()`
    is still what actually decides and enforces it.
    """
    wanted = list(kinds) if kinds is not None else sorted(envelope.KINDS - {KIND})
    groups: list[dict[str, Any]] = []
    for kind in wanted:
        rows: list[dict[str, Any]] = []
        for li in install.local_items(kind):
            if li.item is None or li.item.common.get("system") is True:
                continue
            text = li.item.stripped().text
            reason = install._lint_reason(li.rel, text)
            rows.append({
                "kind": kind, "slug": li.slug, "name": li.name or li.slug,
                "checked": not reason, "bytes": len(text.encode("utf-8")),
                "secret_reason": reason,
            })
        if rows:
            groups.append({"kind": kind, "items": rows})
    return groups


def install_plan_preview(doc: Mapping[str, Any]) -> dict[str, Any]:
    """What task 32's install flow walks to ask the dedup questions: every
    row of `install.plan()` in a JSON-safe shape (`ref, kind, slug, name,
    verdict, asks, reason, diff, options, runs`), plus the plan's own
    `bulk_offer` ("and do the same for the rest") and `summary`. Nothing
    here writes — `ext.pack_install` (`register()` below) is what calls
    `install_pack()`/`apply()` once every asking row has an answer.
    """
    fmt = str(doc.get("format") or "")
    if fmt != install.PACK_FORMAT:
        raise PackRefused(f"not a {install.PACK_FORMAT} bundle (format={fmt!r})")
    items = doc.get("items") or []
    if not isinstance(items, list):
        raise PackRefused("a pack's `items` must be a list")
    plan = install.plan(items)
    rows = [{
        "ref": r.ref, "kind": r.kind, "slug": r.slug, "name": r.name,
        "verdict": r.verdict, "asks": r.asks, "reason": r.reason,
        "diff": r.diff if r.show_diff else "",
        "options": r.options() if r.asks else [],
        # what it would run here, for the user to read before saying yes
        "runs": (install.commands(r.item) if r.item is not None
                 and r.verdict not in (install.IDENTICAL, install.REFUSED)
                 else []),
    } for r in plan.rows]
    return {"rows": rows, "bulk_offer": plan.bulk_offer, "summary": plan.summary}


# ── install: plan + apply, then the one receipt ──────────────────────────

def install_pack(doc: Mapping[str, Any], *,
                 resolutions: Mapping[str, str] | None = None,
                 writer: Any, actor: str = "user", adapter: Any = None,
                 local: install.LocalLookup | None = None) -> PackReceipt:
    """`ext pack install` — `doc` is a parsed `vori.pack` bundle (task
    30's shape; turning bytes into this dict is the caller's job, the
    same way `install.plan` takes rows rather than bytes).

    Runs `install.plan`/`install.apply` unchanged, then writes one more
    file: the receipt, holding every non-refused row's outcome. A refused
    row never had anything of the pack's actually installed, so it is not
    part of the receipt's own vocabulary (`installed · replaced · skipped
    · renamed · kept-mine`) — it stays exactly where `install.apply`
    already reports it, on the `install.Receipt` this returns nothing of.
    """
    fmt = str(doc.get("format") or "")
    if fmt != install.PACK_FORMAT:
        raise PackRefused(f"not a {install.PACK_FORMAT} bundle (format={fmt!r})")
    items = doc.get("items") or []
    if not isinstance(items, list):
        raise PackRefused("a pack's `items` must be a list")

    name = str(doc.get("name") or "").strip() or "untitled pack"
    slug = str(doc.get("slug") or "").strip() or envelope.slugify(name)
    description = str(doc.get("description") or "")
    url = str(doc.get("source") or "")
    # `kind` here is one of envelope's `SOURCE_KINDS`; which pack this item
    # came from is carried separately as `source.pack` (`install._stamp`,
    # already validated as a slug) — that field, not this one, is what
    # `show_pack`/history reads back through.
    source_meta: dict[str, Any] = {"kind": "file" if url else "vori", "url": url}

    plan = install.plan(items, local=local)
    apply_receipt = install.apply(
        plan, resolutions or {}, writer=writer, actor=actor,
        source=source_meta, pack=slug, adapter=adapter)

    pack_items = [
        PackReceiptItem(kind=r.kind, slug=r.slug, name=r.name,
                        origin_hash=r.origin_hash, outcome=r.outcome)
        for r in apply_receipt.items if r.outcome != install.REFUSED
    ]
    receipt = PackReceipt(
        schema=PACK_SCHEMA, slug=slug, name=name, description=description,
        source=source_meta, installed_at=apply_receipt.installed_at,
        items=pack_items, claude_skills=list(apply_receipt.adapter_writes),
        clamps=list(apply_receipt.clamps))

    text = yaml.safe_dump(receipt.as_dict(), sort_keys=False,
                          allow_unicode=True, default_flow_style=False)
    writer.write_sync([(_rel(slug), text)], actor=actor, reason="pack-install",
                      summary=f"{actor}: install pack {slug}")
    return receipt


# ── list / show ───────────────────────────────────────────────────────────

def list_packs() -> list[dict[str, Any]]:
    """Every installed pack's summary, read off disk — `slug, name,
    description, installed_at, item_count`. Not the shared index: a
    receipt is not a routable item (`install.py`'s `_seed_areas` skips
    `pack` for the same reason), so it has no row there to read."""
    base = storage_paths.vault() / "extensions" / "packs"
    if not base.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(base.glob("*.yaml")):
        try:
            data = yaml.safe_load(p.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            continue
        if not isinstance(data, dict):
            continue
        items = data.get("items")
        out.append({
            "slug": str(data.get("slug") or p.stem),
            "name": str(data.get("name") or p.stem),
            "description": str(data.get("description") or ""),
            "installed_at": str(data.get("installed_at") or ""),
            "item_count": len(items) if isinstance(items, list) else 0,
        })
    return out


def show_pack(slug: str) -> dict[str, Any]:
    """One pack's receipt, read back with a live check: a row whose
    outcome once wrote a file reads `removed` here when that file is gone
    — the stored receipt is untouched either way, because the receipt is
    history and this is the one place that reconciles it against now."""
    receipt = _read_receipt(slug)
    out = receipt.as_dict()
    live_items = []
    for item in receipt.items:
        row = item.as_dict()
        if item.outcome in _WROTE and not _still_present(item.kind, item.slug):
            row["outcome"] = REMOVED
        live_items.append(row)
    out["items"] = live_items
    return out


# ── remove: decision 14 ───────────────────────────────────────────────────

def remove_pack(slug: str, *, items: bool = False, writer: Any,
                actor: str = "user", confirm: bool = False,
                adapter: Any = None) -> dict[str, Any]:
    """`ext pack remove [--items remove]` (decision 14).

    Plain (`items=False`): deletes only the receipt. Every item this pack
    installed is untouched — a receipt is a record, not ownership.

    `items=True` is the loud path. The first call (no `confirm`) writes
    nothing and returns exactly what would be deleted: every surviving
    item this receipt says it wrote, and which of those are skills whose
    `~/.claude/skills` sync directory would also go. Call again with
    `confirm=True` to actually carry it out — the same arm-then-confirm
    shape `ext integration reconnect` already uses in `verbs.py` for a
    destructive action that touches something outside git.
    """
    receipt = _read_receipt(slug)

    if not items:
        writer.write_sync(
            [(_rel(slug), None)], actor=actor, reason="pack-remove",
            summary=f"{actor}: remove pack {slug} (receipt only)")
        return {"slug": slug, "items_removed": False,
                "deleted": [], "unsynced_skill_dirs": [],
                "note": "the receipt was deleted; every item it installed "
                        "is untouched"}

    to_delete = [i for i in receipt.items
                if i.outcome in _WROTE and _still_present(i.kind, i.slug)]
    skills = [i for i in to_delete if i.kind == "skill"]

    if not confirm:
        return {
            "slug": slug, "confirm": "required",
            "would_delete": [f"{i.kind}:{i.slug}" for i in to_delete],
            "would_unsync": [i.slug for i in skills],
            "note": (f"say so again with confirm to delete {len(to_delete)} "
                    f"item(s) plus the receipt" +
                    (f", and undo {len(skills)} skill sync director"
                     f"{'y' if len(skills) == 1 else 'ies'}" if skills else "")),
        }

    vault = storage_paths.vault()
    mutation: list[tuple[str, str | None]] = [(_rel(slug), None)]
    for i in to_delete:
        if i.kind == "skill":
            base = ext_index.path_for("skill", i.slug).parent
            for f in sorted(base.rglob("*")):
                if f.is_file():
                    mutation.append(
                        (str(f.relative_to(vault)).replace("\\", "/"), None))
        else:
            path = ext_index.path_for(i.kind, i.slug)
            mutation.append((str(path.relative_to(vault)).replace("\\", "/"), None))

    writer.write_sync(
        mutation, actor=actor, reason="pack-remove",
        summary=f"{actor}: remove pack {slug} and its items")

    unsynced: list[str] = []
    if skills:
        sync = adapter
        if sync is None:
            v = getattr(writer, "vault", None)
            sync = ClaudeSkills(vault=v) if v is not None else None
        if sync is not None:
            for i in skills:
                try:
                    sync.sync_one(i.slug)
                    unsynced.append(str(sync.synced_dir(i.slug)))
                except Exception:
                    pass  # never fail a remove over a sync-side cleanup

    return {"slug": slug, "items_removed": True,
            "deleted": [f"{i.kind}:{i.slug}" for i in to_delete],
            "unsynced_skill_dirs": unsynced}


# ── the browser's door (task 32 `packsui`) ────────────────────────────────

def register(reg, *, writer: Any = None) -> None:
    """`ext.pack_*` queries and commands — the door the Extensions
    overview's "install pack"/"export pack" buttons call. `_pack_action`
    (`verbs.py`'s `on_ext`) is voice/CLI-origin only (memory spec §9.3:
    `on_ext` is the model's own door, not a screen's); nothing wired this
    module onto the socket a browser actually speaks until now, the same
    gap `surface_verbs.register()` closed for Surfaces.
    """
    global _WRITER
    if writer is not None:
        _WRITER = writer

    from pydantic import BaseModel

    @reg.query("ext.pack_export_picker")
    def _export_picker(_p: Any = None) -> dict[str, Any]:
        return {"groups": export_picker_detail()}

    class ExportParams(BaseModel):
        selection: list[list[str]] = []
        name: str
        description: str = ""

    @reg.command("ext.pack_export", params=ExportParams)
    def _export(p: ExportParams) -> dict[str, Any]:
        selection = [tuple(s) for s in p.selection] if p.selection else None
        ex = export(selection, name=p.name, description=p.description)
        return {"doc": ex.doc, "struck": [s.as_dict() for s in ex.struck]}

    class PlanParams(BaseModel):
        doc: dict[str, Any]

    @reg.command("ext.pack_install_plan", params=PlanParams)
    def _install_plan(p: PlanParams) -> dict[str, Any]:
        return install_plan_preview(p.doc)

    class InstallParams(BaseModel):
        doc: dict[str, Any]
        resolutions: dict[str, str] = {}

    @reg.command("ext.pack_install", params=InstallParams)
    def _install(p: InstallParams) -> dict[str, Any]:
        if _WRITER is None:
            raise HandlerError(
                "unavailable",
                "packs cannot be written this session — the vault writer "
                "never came up")
        receipt = install_pack(p.doc, resolutions=p.resolutions,
                               writer=_WRITER, actor="user")
        return {"pack": receipt.as_dict()}
