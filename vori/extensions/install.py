"""The one install / export / dedup path (Extensions design §2.6, §2.8,
§5.4; implementation task 29 `installcore`).

Four callers end up here — pack install, single-item install, workflow
bundle install, update-apply — and they must behave identically, because
behaving identically is what was asked for (SR-4, PK-4). So this module
owns four functions and nothing else owns any of them:

    plan(items) -> Plan                    # verdicts, no writes
    apply(plan, resolutions, ...) -> Receipt
    export(selection, *, name) -> bytes
    clamp(item) -> tuple[Item, list[str]]

**`plan()` migrates the incoming side first.** Every item is walked
forward to `EXT_SCHEMA` through task 2's runner *before* a hash is
compared or a verdict assigned, and an item written by a newer vori is
refused right there, by name, rather than being given a verdict at all.
Get that order wrong and an older pack reads as `differs` on formatting
drift alone — a question with no real answer, asked of someone who has no
way to tell it is spurious. It is the single most important line in this
file.

Matching is by `(kind, slug)` first, then by `name` within the kind.

| verdict | condition | what happens |
|---|---|---|
| `new` | no local match | installed silently |
| `identical` | `body_hash` equal | **skipped silently** — never a question |
| `differs` | hashes differ, local `modified` false or null | ask |
| `differs-modified` | hashes differ, local is modified | ask, **diff always shown** |

`refused` is a fifth row state, deliberately not a verdict: a newer-schema
item, an unreadable local copy, a duplicate inside the bundle. It carries
its reason and it is never asked about and never written.

The ask offers **replace · keep mine · install alongside** — renamed
`<name> (2)`, slug suffixed `-2`, with references *inside the bundle*
re-pointed to the new slug so the import stays internally consistent —
plus, on the first collision of a multi-item install, **and do the same
for the rest** (the `"*"` resolution key). Cancel is not a fifth answer:
a caller that cancels simply never calls `apply()`.

**`apply()` writes the whole plan as one vault commit**, plus N adapter
writes for any skill in it (task 16's `~/.claude/skills` sync), recorded
on the receipt and said on the install summary. A revert of the commit
does not undo a directory written outside git, and someone finding that
out during a bad revert is exactly the surprise `Receipt.summary` exists
to prevent (PK-9).

**A skill's envelope is nested.** Every other kind keeps the common
envelope at the top level of its file; a skill keeps it under `vori:`,
because its top level belongs to the CLI (decision 4, `skills.py`). That
is the whole of the special-casing here — `_common()` is the one place
that knows, and hashing, migrating, stamping and validating all read
through it.

**Areas plug in, this module does not grow.** `register_area_hooks()`
takes a kind's `dependencies(item)`, its reference fields, and its own
clamp rule. Every kind that exists today is seeded with an empty
dependency list, so tasks 30 and later fill in real lists without editing
this file.
"""
from __future__ import annotations

import base64
import binascii
import copy
import difflib
import json
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

import yaml

from ..state.registry import HandlerError
from ..storage import paths as storage_paths
from ..storage import secrets as secrets_store
from ..storage.schema import utcnow
from . import envelope
from . import index as ext_index
from . import migrations
from . import skills as skills_area
from .envelope import EXT_SCHEMA

# ── the vocabulary ───────────────────────────────────────────────────────

#: The four verdicts (§2.8). `REFUSED` is not one of them — see the module
#: docstring: it is a row that never became a verdict.
NEW = "new"
IDENTICAL = "identical"
DIFFERS = "differs"
DIFFERS_MODIFIED = "differs-modified"
REFUSED = "refused"

#: The two that stop and ask. `identical` never asks, by rule, and `new`
#: never asks, by rule — a build that asks about either is broken.
ASK_VERDICTS: tuple[str, ...] = (DIFFERS, DIFFERS_MODIFIED)

#: The three answers. `cancel` is the modal's escape, not a fourth answer:
#: a caller that cancels never calls `apply()`.
REPLACE = "replace"
KEEP = "keep"
ALONGSIDE = "alongside"
RESOLUTIONS: tuple[str, ...] = (REPLACE, KEEP, ALONGSIDE)

#: "…and do the same for the rest" — the bulk answer offered on the first
#: collision of a multi-item install, expressed as a resolution key rather
#: than a second mechanism.
ALL = "*"

#: Per-item outcomes on the receipt (task 31 writes these into the pack
#: receipt file verbatim).
INSTALLED = "installed"
REPLACED = "replaced"
SKIPPED = "skipped"
RENAMED = "renamed"
KEPT_MINE = "kept-mine"

#: The bundle format. Task 30 `packformat` owns this shape in full; what
#: is here is what `export()` has to emit to return bytes at all.
PACK_FORMAT = "vori.pack"

#: Where the PR-21 baseline lives. `vori/storage/vault.py:44` writes it as
#: `{}` into every new vault.
BASELINE_PATH = "permissions/baseline.yaml"

#: `mandate` from loosest to tightest (`agents.MANDATES`, same order).
#: "Toward `read_only`" means "later in this tuple".
_MANDATE_ORDER: tuple[str, ...] = ("code", "tests", "read_only")

#: `format` as the bundle spells it (§2.6), either way round.
_FMT_TO_PACK = {"md": "markdown", "yaml": "yaml"}
_PACK_TO_FMT = {"markdown": "md", "md": "md", "yaml": "yaml"}

_SKILL_FILE = "SKILL.md"


class InstallRefused(HandlerError):
    """Something about the install cannot proceed and guessing would be
    worse than stopping. A `HandlerError` so the verb layers above (task
    31) propagate it without translating it."""

    def __init__(self, message: str, code: str = "invalid") -> None:
        super().__init__(code, message)


# ── the item ─────────────────────────────────────────────────────────────

def _default_fmt(kind: str) -> str:
    """`"md"` or `"yaml"` for a kind, read off §2.3's own layout rather
    than restated here — `index.path_for` is where the layout lives."""
    if kind == "skill":
        return "md"
    return "md" if ext_index.path_for(kind, "probe").suffix == ".md" else "yaml"


@dataclass
class Item:
    """One extension item in memory, on its way in or out.

    `env` is the file's top-level map. For every kind but `skill` that map
    *is* the common envelope; for a skill the top level is the CLI's own
    frontmatter and the common envelope is nested under `vori:`. `common`
    is the one accessor that knows the difference, and everything else
    goes through it.

    `order` and `raw` are a skill's byte-for-byte passthrough spans
    (`skills.parse`). Nothing here ever authors a skill's native
    frontmatter, so they are copied out untouched on every render.
    """
    kind: str
    env: dict[str, Any]
    body: str
    fmt: str = "md"
    version: str = ""
    resources: list[dict[str, Any]] = field(default_factory=list)
    order: list[str] = field(default_factory=list)
    raw: dict[str, str] = field(default_factory=dict)

    # ── the common envelope, wherever it lives ───────────────────────────

    @property
    def common(self) -> dict[str, Any]:
        """The common envelope, mutable in place."""
        if self.kind == "skill":
            block = self.env.get("vori")
            if not isinstance(block, dict):
                block = {}
                self.env["vori"] = block
            return block
        return self.env

    @property
    def slug(self) -> str:
        return str(self.common.get("slug") or "")

    @property
    def name(self) -> str:
        return str(self.common.get("name") or "")

    @property
    def text(self) -> str:
        """The bytes this item would be written as."""
        if self.kind == "skill":
            return skills_area.render(
                order=list(self.order), raw=dict(self.raw),
                native_updates={}, vori=self.common, body=self.body)
        return envelope.render(self.env, self.body, self.fmt)

    @property
    def hash(self) -> str:
        """`body_hash` for this item — provenance excluded, wherever the
        provenance lives. Two exports of an unmodified item hash the same,
        which is the whole reason `identical` can be trusted (§2.6 rule 1).
        """
        return _hash(self.kind, self.env, self.body)

    def copy(self) -> "Item":
        return Item(kind=self.kind, env=copy.deepcopy(self.env), body=self.body,
                    fmt=self.fmt, version=self.version,
                    resources=copy.deepcopy(self.resources),
                    order=list(self.order), raw=dict(self.raw))

    def stripped(self) -> "Item":
        """A copy with `source`, `created` and `updated` gone — the form
        that travels in a bundle (§2.6 rule 1), so two exports of an
        unmodified item are byte-identical."""
        out = self.copy()
        for f in ("source", "created", "updated"):
            out.common.pop(f, None)
        return out

    # ── construction ─────────────────────────────────────────────────────

    @classmethod
    def from_text(cls, kind: str, text: str, *, fmt: str | None = None,
                  version: str = "",
                  resources: Sequence[Mapping[str, Any]] = ()) -> "Item":
        if kind == "skill":
            parsed = skills_area.parse(text)
            env: dict[str, Any] = {**parsed.native, "vori": dict(parsed.vori)}
            return cls(kind=kind, env=env, body=parsed.body, fmt="md",
                       version=version, resources=[dict(r) for r in resources],
                       order=list(parsed.order), raw=dict(parsed.raw))
        use = fmt or _default_fmt(kind)
        env, body = envelope.split(text, use)
        return cls(kind=kind, env=env, body=body, fmt=use, version=version,
                   resources=[dict(r) for r in resources])

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "Item":
        """A bundle row (§2.6) → an `Item`. `body` is the file verbatim, so
        this is a parse and never a reconstruction."""
        kind = str(row.get("kind") or "")
        if not kind:
            raise InstallRefused("an item with no `kind` cannot be placed")
        fmt = _PACK_TO_FMT.get(str(row.get("format") or ""))
        try:
            return cls.from_text(kind, str(row.get("body") or ""), fmt=fmt,
                                 version=str(row.get("version") or ""),
                                 resources=row.get("resources") or ())
        except ext_index.UnknownKind as e:
            raise InstallRefused(str(e))
        except (ValueError, yaml.YAMLError) as e:
            ref = f"{kind}:{row.get('slug') or '?'}"
            raise InstallRefused(f"{ref} could not be read as an item: {e}")

    def to_row(self) -> dict[str, Any]:
        """The bundle row for this item (§2.6). Task 30 owns the format;
        this is the shape `export()` needs to produce bytes today."""
        row: dict[str, Any] = {
            "kind": self.kind,
            "slug": self.slug,
            "name": self.name,
            "schema_version": int(self.common.get("schema_version", EXT_SCHEMA)),
            "version": self.version or str(self.common.get("version") or ""),
            "format": _FMT_TO_PACK.get(self.fmt, self.fmt),
            "body": self.text,
            "hash": self.hash,
        }
        if self.kind == "skill":
            row["resources"] = [dict(r) for r in self.resources]
        return row


def _common(kind: str, env: Mapping[str, Any]) -> dict[str, Any]:
    """The common envelope inside a parsed top-level map. The read-only
    twin of `Item.common`, for the places that hold a bare dict."""
    if kind == "skill":
        block = env.get("vori")
        return block if isinstance(block, dict) else {}
    return env  # type: ignore[return-value]


def _hash(kind: str, env: Mapping[str, Any], body: str) -> str:
    """`envelope.hash_pair`, with a skill's nested provenance stripped
    first. `hash_pair` already drops `source`/`created`/`updated` at the
    top level; for a skill they are one level down, so it would otherwise
    hash provenance and make a re-install of an untouched skill read as
    `differs`."""
    if kind != "skill":
        return envelope.hash_pair(dict(env), body)
    clean = copy.deepcopy(dict(env))
    block = clean.get("vori")
    if isinstance(block, dict):
        for f in ("source", "created", "updated"):
            block.pop(f, None)
    return envelope.hash_pair(clean, body)


def _is_modified(kind: str, env: Mapping[str, Any], body: str) -> bool | None:
    """`envelope.is_modified`'s rule, read through `_common` so it holds
    for a skill too. `None` means nothing to compare against and is never
    the same fact as `False` (SR-5, SR-8, SR-9)."""
    src = _common(kind, env).get("source")
    if not isinstance(src, dict):
        return None
    origin = src.get("origin_hash")
    if not isinstance(origin, str) or not origin:
        return None
    return _hash(kind, env, body) != origin


def _migrate_forward(kind: str, env: dict[str, Any],
                     body: str) -> tuple[dict[str, Any], str]:
    """Task 2's runner, applied to whichever level holds the envelope.
    Raises `EnvelopeRefused` for a newer item — the caller turns that into
    a refused row rather than letting it kill the plan.

    For a skill the runner sees the nested block and the body, not the
    native frontmatter. No migration step needs a skill's native keys
    today (vori never authors them); when one does, this is where it
    plugs in.
    """
    if kind != "skill":
        return migrations.migrate_item(kind, env, body, to_schema=EXT_SCHEMA)
    out = copy.deepcopy(env)
    block = out.get("vori")
    block = dict(block) if isinstance(block, dict) else {}
    migrated, new_body = migrations.migrate_item(kind, block, body,
                                                 to_schema=EXT_SCHEMA)
    out["vori"] = migrated
    return out, new_body


# ── the area seams ───────────────────────────────────────────────────────

@dataclass
class AreaHooks:
    """What one kind contributes to install and export.

    `dependencies` is the §2.6 rule-2 seam: what else has to travel for
    this item to make sense on another machine. Every kind that exists
    today returns `[]`; tasks 30 and later replace one entry each without
    touching this module.

    `references` maps a field on this kind's envelope to the kind of item
    whose *bare slug* it holds — what "install alongside" has to re-point.
    A `<kind>:<slug>` reference anywhere in a body or a string field is
    re-pointed too, and needs no registration because it names its own
    kind (§2.1.3).

    `clamp` is the area's own tighten-only rule (§5.4). The agent rule is
    the only one anybody has written down, and it lives here.
    """
    dependencies: Callable[[Item], list[tuple[str, str]]]
    references: dict[str, str] = field(default_factory=dict)
    clamp: Callable[[Item, Mapping[str, Any]], list[str]] | None = None


def _no_dependencies(item: Item) -> list[tuple[str, str]]:
    return []


#: The two fields an agent names that must travel with it for the agent to
#: make sense on another machine (§2.6 rule 2, task 30). `output_surface`
#: is a cross-area reference too (§2.1.3) and is re-pointed on an
#: "install alongside" the same as these, but it is not bundled as a
#: dependency here — the task that owns this seam names only skills and
#: integrations, and a surface an agent renders through is something the
#: receiving machine may already have or may want to author itself.
_AGENT_DEPENDENCY_FIELDS: dict[str, str] = {"integrations": "integration",
                                             "skills": "skill"}


def _agent_dependencies(item: Item) -> list[tuple[str, str]]:
    """The skills and integrations an agent names, transitively bundled
    with it. An integration named here travels as a `requires` row
    (`_requires_row`), never as a credential; a skill named here travels
    as a full `items` row, the same as if it had been selected directly."""
    common = item.common
    out: list[tuple[str, str]] = []
    for fname, kind in _AGENT_DEPENDENCY_FIELDS.items():
        value = common.get(fname)
        if isinstance(value, list):
            out.extend((kind, str(s)) for s in value if s)
        elif isinstance(value, str) and value:
            out.append((kind, value))
    return out


#: Fields that hold a bare slug, per owning kind. `agents.py` states the
#: same table for its own unknown-reference warnings
#: (`_REF_LIST_FIELDS`, `_REF_SCALAR_FIELDS`); the two agreeing is checked
#: by `scripts/test_extensions_install.py`, so a drift is a test failure
#: rather than a silently un-re-pointed import.
_AGENT_REFERENCES: dict[str, str] = {
    "integrations": "integration",
    "skills": "skill",
    "output_surface": "surface",
}

_AREAS: dict[str, AreaHooks] = {}


def register_area_hooks(kind: str, *,
                        dependencies: Callable[[Item], list[tuple[str, str]]] | None = None,
                        references: Mapping[str, str] | None = None,
                        clamp: Callable[[Item, Mapping[str, Any]], list[str]] | None = None,
                        ) -> None:
    """An area declares what install and export need from it. Registering
    a kind twice replaces it — this is a table of behaviour, not a state
    pen, and the closed set of kinds means there is no second-claim to
    catch."""
    prev = _AREAS.get(kind)
    _AREAS[kind] = AreaHooks(
        dependencies=dependencies or (prev.dependencies if prev else _no_dependencies),
        references=dict(references if references is not None
                        else (prev.references if prev else {})),
        clamp=clamp if clamp is not None else (prev.clamp if prev else None),
    )


def _seed_areas() -> None:
    """Every kind that exists today, wired to an empty dependency list.

    This is the honest state of §2.6 rule 2 right now: nothing declares a
    dependency yet, so a bundle is exactly what was selected. Task 30
    replaces the agent entry (skills and integrations it names), workflows
    replace theirs; skills' and surfaces' are `[]` by construction and
    stay that way.
    """
    _AREAS.clear()
    for kind in sorted(envelope.KINDS):
        if kind == "pack":          # a receipt is not an item
            continue
        register_area_hooks(kind)
    register_area_hooks("agent", references=_AGENT_REFERENCES,
                        dependencies=_agent_dependencies,
                        clamp=_clamp_agent)
    register_area_hooks("trigger", clamp=_clamp_trigger)
    register_area_hooks("workflow", clamp=_clamp_workflow)


def dependencies(item: Item) -> list[tuple[str, str]]:
    """What else must travel with `item`. `[]` for every kind today."""
    hooks = _AREAS.get(item.kind)
    if hooks is None:
        return []
    try:
        out = hooks.dependencies(item)
    except Exception:
        return []
    return [(str(k), str(s)) for k, s in (out or [])]


def reference_fields(kind: str) -> dict[str, str]:
    hooks = _AREAS.get(kind)
    return dict(hooks.references) if hooks else {}


# ── what is already installed ────────────────────────────────────────────

@dataclass
class LocalItem:
    kind: str
    slug: str
    name: str
    path: Path
    rel: str
    item: Item | None       # None when the file is on disk but unreadable
    unreadable: str = ""

    @property
    def hash(self) -> str:
        return self.item.hash if self.item else ""

    @property
    def modified(self) -> bool | None:
        if self.item is None:
            return None
        return _is_modified(self.kind, self.item.env, self.item.body)


def _kind_home(kind: str) -> tuple[Path, str]:
    """`(directory, suffix)` for a kind, derived from `index.path_for` so
    §2.3's layout is stated in exactly one place. A skill is a directory
    per slug, so its "suffix" is the file inside it."""
    probe = ext_index.path_for(kind, "probe")
    if kind == "skill":
        return probe.parent.parent, _SKILL_FILE
    return probe.parent, probe.suffix


def _read_local(kind: str, path: Path, slug: str) -> LocalItem:
    rel = str(path.relative_to(storage_paths.vault())).replace("\\", "/")
    try:
        text = path.read_text(encoding="utf-8")
        item = Item.from_text(kind, text)
        env, body = _migrate_forward(kind, item.env, item.body)
        item.env, item.body = env, body
    except (envelope.EnvelopeRefused, migrations.MigrationFailed,
            OSError, ValueError, yaml.YAMLError) as e:
        return LocalItem(kind=kind, slug=slug, name="", path=path, rel=rel,
                         item=None, unreadable=str(e))
    return LocalItem(kind=kind, slug=item.slug or slug, name=item.name,
                     path=path, rel=rel, item=item)


def local_items(kind: str) -> list[LocalItem]:
    """Everything of one kind installed in this vault right now.

    Read off disk rather than off the shared index: the index only shows
    kinds whose area has registered, and an item nobody is currently
    rendering is still an item that would be overwritten.
    """
    try:
        home, suffix = _kind_home(kind)
    except (ext_index.UnknownKind, ValueError):
        return []
    if not home.is_dir():
        return []
    out: list[LocalItem] = []
    if kind == "skill":
        for f in sorted(home.glob(f"*/{_SKILL_FILE}")):
            out.append(_read_local(kind, f, f.parent.name))
        return out
    for f in sorted(home.glob(f"*{suffix}")):
        if f.is_file():
            out.append(_read_local(kind, f, f.stem))
    return out


LocalLookup = Callable[[str], list[LocalItem]]


# ── plan ─────────────────────────────────────────────────────────────────

@dataclass
class PlanRow:
    """One incoming item's verdict, and everything the ask needs."""
    kind: str
    slug: str
    name: str
    verdict: str
    item: Item | None = None            # migrated to EXT_SCHEMA; None if refused
    local: LocalItem | None = None
    match_by: str = ""                  # "slug" | "name" | ""
    reason: str = ""
    diff: str = ""
    show_diff: bool = False             # true whenever the diff is mandatory
    incoming_hash: str = ""
    local_hash: str = ""
    modified: bool | None = None

    @property
    def ref(self) -> str:
        return f"{self.kind}:{self.slug}"

    @property
    def asks(self) -> bool:
        return self.verdict in ASK_VERDICTS

    def options(self) -> list[dict[str, str]]:
        """The three answers, in the words the ask uses. `bulk` is added
        by `Plan.ask()` for the first collision of a multi-item install."""
        local_name = self.local.name if self.local else self.name
        return [
            {"id": REPLACE, "label": "replace",
             "detail": f"overwrite your {local_name} with the incoming one"},
            {"id": KEEP, "label": "keep mine",
             "detail": f"leave {local_name} exactly as it is; nothing is written"},
            {"id": ALONGSIDE, "label": "install alongside",
             "detail": f"install it as {alongside_name(self.name)}, with the "
                       f"rest of the bundle pointed at the new copy"},
        ]


@dataclass
class Plan:
    """Verdicts for a whole incoming set. Nothing here has touched disk."""
    rows: list[PlanRow] = field(default_factory=list)

    @property
    def questions(self) -> list[PlanRow]:
        return [r for r in self.rows if r.asks]

    @property
    def refusals(self) -> list[PlanRow]:
        return [r for r in self.rows if r.verdict == REFUSED]

    @property
    def writes(self) -> list[PlanRow]:
        """Rows that will put bytes on disk if every question is answered
        with something other than `keep`."""
        return [r for r in self.rows if r.verdict in (NEW, DIFFERS, DIFFERS_MODIFIED)]

    @property
    def bulk_offer(self) -> bool:
        """"…and do the same for the rest" is offered on the *first*
        collision of a multi-item install, and only when there is a rest
        to do it to."""
        return len(self.questions) > 1

    @property
    def skills(self) -> list[PlanRow]:
        return [r for r in self.writes if r.kind == "skill"]

    def ask(self) -> dict[str, Any] | None:
        """The first unanswered question, in the shape the choice surface
        (task 32) renders: the item, why it is being asked, the diff when
        the diff is mandatory, the three options, and the bulk option when
        there is a rest."""
        qs = self.questions
        if not qs:
            return None
        first = qs[0]
        out: dict[str, Any] = {
            "ref": first.ref,
            "kind": first.kind,
            "name": first.name,
            "verdict": first.verdict,
            "matched_by": first.match_by,
            "options": first.options(),
            "diff": first.diff if first.show_diff else "",
            "remaining": len(qs) - 1,
        }
        if self.bulk_offer:
            out["bulk"] = {"id": ALL,
                           "label": "and do the same for the rest",
                           "detail": f"apply this answer to the other "
                                     f"{len(qs) - 1} colliding item(s) too"}
        return out

    @property
    def summary(self) -> str:
        """What applying this plan will do, in one line — including the
        commit-plus-directories shape, before anyone finds it out during a
        revert (PK-9)."""
        counts: dict[str, int] = {}
        for r in self.rows:
            counts[r.verdict] = counts.get(r.verdict, 0) + 1
        parts = [f"{n} {v}" for v, n in sorted(counts.items())]
        if not parts:
            return "nothing to install"
        head = f"{len(self.rows)} item(s): " + ", ".join(parts)
        tail = "; applying writes one vault commit"
        n_skills = len(self.skills)
        if n_skills:
            tail += (f" plus {n_skills} skill director"
                     f"{'y' if n_skills == 1 else 'ies'} written outside git "
                     f"— reverting the commit will not undo those")
        return head + tail


def _match(item: Item, locals_: list[LocalItem]) -> tuple[LocalItem | None, str]:
    """`(kind, slug)` first, then `name` within the kind (§2.8). Name
    matching is case-insensitive, the same way `agents.py` enforces name
    uniqueness."""
    slug = item.slug
    for cand in locals_:
        if cand.slug == slug:
            return cand, "slug"
    name = item.name.strip().lower()
    if name:
        for cand in locals_:
            if cand.name.strip().lower() == name:
                return cand, "name"
    return None, ""


def _diff(local: LocalItem, incoming: Item) -> str:
    left = (local.item.text if local.item else "").splitlines(keepends=True)
    right = incoming.text.splitlines(keepends=True)
    return "".join(difflib.unified_diff(
        left, right, fromfile=f"mine/{local.rel}",
        tofile=f"incoming/{incoming.kind}:{incoming.slug}"))


def plan(items: Iterable[Any], *, local: LocalLookup | None = None) -> Plan:
    """Verdicts for a set of incoming items. Writes nothing.

    `items` are bundle rows (§2.6) or `Item`s. `local` is a test seam; by
    default the vault is read.

    **The migration runs before the comparison.** An item declaring a
    newer `schema_version` refuses here, named, and never gets a verdict;
    an older one is walked forward to `EXT_SCHEMA` first, so the hash it
    is judged on is at the same format as the local copy's.
    """
    lookup = local or local_items
    cache: dict[str, list[LocalItem]] = {}
    seen: set[str] = set()
    rows: list[PlanRow] = []

    for raw in items:
        try:
            item = raw if isinstance(raw, Item) else Item.from_row(raw)
        except HandlerError as e:
            named = raw.get("kind", "") if isinstance(raw, Mapping) else ""
            rows.append(PlanRow(kind=str(named), slug="", name="",
                                verdict=REFUSED, reason=e.message))
            continue

        kind, slug, name = item.kind, item.slug, item.name

        # ①  migrate the incoming side, before anything is compared
        try:
            env, body = _migrate_forward(kind, item.env, item.body)
        except (envelope.EnvelopeRefused, migrations.MigrationFailed) as e:
            rows.append(PlanRow(kind=kind, slug=slug, name=name,
                                verdict=REFUSED, reason=str(e)))
            continue
        item = item.copy()
        item.env, item.body = env, body
        slug, name = item.slug or slug, item.name or name

        if not slug:
            rows.append(PlanRow(kind=kind, slug="", name=name, verdict=REFUSED,
                                reason=f"an incoming {kind} has no slug, so there "
                                       f"is nothing to match it against"))
            continue

        ref = f"{kind}:{slug}"
        if ref in seen:
            rows.append(PlanRow(kind=kind, slug=slug, name=name, verdict=REFUSED,
                                reason=f"{ref} appears twice in this bundle; the "
                                       f"second copy was not read"))
            continue
        seen.add(ref)

        if kind not in cache:
            cache[kind] = lookup(kind)
        match, how = _match(item, cache[kind])

        # ②  only now is a hash worth comparing
        incoming_hash = item.hash
        if match is None:
            rows.append(PlanRow(kind=kind, slug=slug, name=name, verdict=NEW,
                                item=item, incoming_hash=incoming_hash))
            continue
        if match.item is None:
            rows.append(PlanRow(
                kind=kind, slug=slug, name=name, verdict=REFUSED, item=item,
                local=match, match_by=how,
                reason=f"{match.rel} is already there and cannot be read "
                       f"({match.unreadable}); nothing was written over it"))
            continue

        local_hash = match.hash
        if local_hash == incoming_hash:
            rows.append(PlanRow(kind=kind, slug=slug, name=name,
                                verdict=IDENTICAL, item=item, local=match,
                                match_by=how, incoming_hash=incoming_hash,
                                local_hash=local_hash, modified=match.modified))
            continue

        modified = match.modified
        verdict = DIFFERS_MODIFIED if modified else DIFFERS
        rows.append(PlanRow(
            kind=kind, slug=slug, name=name, verdict=verdict, item=item,
            local=match, match_by=how, incoming_hash=incoming_hash,
            local_hash=local_hash, modified=modified,
            diff=_diff(match, item),
            # A modified local copy always shows its diff, whatever
            # `auto_update` says — the modified rule, enforced in exactly
            # one place (§2.8, SR-5).
            show_diff=verdict == DIFFERS_MODIFIED))
    return Plan(rows=rows)


# ── install alongside: the rename and the re-point ───────────────────────

_SUFFIX_RE = re.compile(r"-(\d+)$")


def alongside_name(name: str, n: int = 2) -> str:
    return f"{name} ({n})"


def _alongside_slug(slug: str, n: int) -> str:
    base = _SUFFIX_RE.sub("", slug)
    suffix = f"-{n}"
    return base[:envelope.SLUG_MAX - len(suffix)].rstrip("-") + suffix


def _pick_alongside(slug: str, name: str, taken: set[str]) -> tuple[str, str, int]:
    """`<name> (2)` / `<slug>-2`, stepping to 3, 4, … only if that is also
    taken. The design names `-2`; the step is what keeps a third install
    of the same thing from colliding with the second."""
    n = 2
    while True:
        cand = _alongside_slug(slug, n)
        if cand not in taken:
            return cand, alongside_name(name, n), n
        n += 1


def _repoint_text(text: str, renames: Mapping[tuple[str, str], str]) -> str:
    """`<kind>:<slug>` references (§2.1.3), anywhere in a body or a string
    field."""
    for (kind, old), new in renames.items():
        text = re.sub(rf"(?<![\w:-]){re.escape(kind)}:{re.escape(old)}(?![\w-])",
                      f"{kind}:{new}", text)
    return text


def _repoint_value(value: Any, renames: Mapping[tuple[str, str], str]) -> Any:
    if isinstance(value, str):
        return _repoint_text(value, renames)
    if isinstance(value, list):
        return [_repoint_value(v, renames) for v in value]
    if isinstance(value, dict):
        return {k: _repoint_value(v, renames) for k, v in value.items()}
    return value


def _repoint(item: Item, renames: Mapping[tuple[str, str], str]) -> None:
    """Point this item at the renamed copies, in place.

    Two forms, both real: a typed field holding a **bare slug** of a known
    kind (an agent's `skills: [raise-review]`), and a `<kind>:<slug>`
    reference anywhere in a string or a body. The first needs the area's
    registered table to know which kind a bare slug belongs to; the second
    names its own kind and needs nothing.

    It walks `common`, not `env`: for every kind but `skill` those are the
    same map, and for a skill the difference matters — the native
    frontmatter is copied out of `raw` verbatim on render, so an edit made
    there would be silently dropped. A skill has no references anyway
    (§2.6 rule 2), so nothing is missed.
    """
    if not renames:
        return
    common = item.common
    fields = reference_fields(item.kind)
    for fname, fkind in fields.items():
        if fname not in common:
            continue
        value = common[fname]
        if isinstance(value, str):
            common[fname] = renames.get((fkind, value), value)
        elif isinstance(value, list):
            common[fname] = [renames.get((fkind, v), v) if isinstance(v, str) else v
                             for v in value]
    for key, value in list(common.items()):
        if key in fields:
            continue
        common[key] = _repoint_value(value, renames)
    item.body = _repoint_text(item.body, renames)


# ── clamp (§5.4, PR-21, GA-2) ────────────────────────────────────────────

def baseline() -> dict[str, Any]:
    """`permissions/baseline.yaml`.

    **It is `{}` today** — the vault skeleton writes it that way
    (`vori/storage/vault.py:44`) and nothing has ever filled it, because
    how the baseline is set, by whom, and what goes in it was never
    decided (GA-2). So `clamp()` below is a *seam*, not enforcement: it
    runs on every installed item, it finds nothing to tighten against, and
    it changes nothing. That is the honest state of PR-21 and this comment
    exists so nobody reads the code and concludes otherwise.

    The shape read here — `{"mandate": <name>, "tools": [<name>, …]}` — is
    this module's reading, not a settled decision. Whoever fills the
    baseline settles it, and only these few lines change.
    """
    p = storage_paths.vault() / BASELINE_PATH
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def _clamp_agent(item: Item, base: Mapping[str, Any]) -> list[str]:
    """The agent rule. `mandate` may only move toward `read_only`; `tools`
    may only shrink to the intersection with the baseline.

    **`tier` is never clamped** — tier is cost, not permission (AG-11), and
    a pack that asks for a `deep` agent is asking to spend money, not to
    be trusted. Widening cost is a different conversation and it is not
    this function's.
    """
    changes: list[str] = []

    want = base.get("mandate")
    if isinstance(want, str) and want in _MANDATE_ORDER:
        have = str(item.env.get("mandate") or "")
        if have in _MANDATE_ORDER and _MANDATE_ORDER.index(have) < _MANDATE_ORDER.index(want):
            item.env["mandate"] = want
            changes.append(
                f"{item.kind}:{item.slug} asked for mandate {have!r}; this "
                f"machine's baseline is {want!r}, so it was tightened to that")

    allowed = base.get("tools")
    if isinstance(allowed, list):
        allowed_set = {str(t) for t in allowed}
        have_tools = item.env.get("tools")
        if isinstance(have_tools, list):
            kept = [t for t in have_tools if str(t) in allowed_set]
            dropped = [str(t) for t in have_tools if str(t) not in allowed_set]
            if dropped:
                item.env["tools"] = kept
                changes.append(
                    f"{item.kind}:{item.slug} asked for tools this machine's "
                    f"baseline does not allow ({', '.join(sorted(dropped))}); "
                    f"they were dropped")
    return changes


def commands(item: Item) -> list[str]:
    """Every shell command in a definition, as it would be run: what the
    install preview shows before anything is written."""
    out: list[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, Mapping):
            for key in ("run", "command"):
                cmd = value.get(key)
                if isinstance(cmd, str) and cmd.strip():
                    args = value.get("args")
                    out.append(shlex.join([cmd, *map(str, args)])
                               if key == "command" and isinstance(args, list)
                               else cmd)
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)

    walk(item.env)
    return out


#: What acts by itself from the moment it is on: a trigger runs a command on
#: a clock, an integration's command is run at every start or handed to every
#: task. (A workflow has its own clamp.)
_STARTS_OFF = frozenset({"trigger", "integration"})


def _switch_off(item: Item) -> list[str]:
    """An installed definition that starts by itself starts switched off:
    turning it on is the user's own act, after seeing what it runs. Said
    aloud when it was on."""
    if item.kind not in _STARTS_OFF:
        return []
    was_on = item.common.get("enabled", True) is not False
    item.common["enabled"] = False
    if not was_on:
        return []
    runs = commands(item)
    what = f" and runs `{'`, `'.join(runs)}`" if runs else ""
    return [f"{item.kind}:{item.slug} arrived switched on{what}; it was "
            f"turned off — turn it on yourself once you have read what it does"]


def _clamp_trigger(item: Item, base: Mapping[str, Any]) -> list[str]:
    """The hook rule, and the fourth gate on the `change` verdict (task 44,
    design §3.4.5 rule 2).
    `may_change: true` lets a hook rewrite a tool call before it runs. That
    is defensible for a hook *the user wrote*, on their machine, having decided it:
    it is said aloud every time and diffed into the run record. It is not
    defensible for a definition that arrived inside somebody else's pack,
    because the decision was never the user's to begin with — an installed pack
    that could quietly rewrite commands is precisely the thing this whole
    lane must never become. So it is forced false on the way in, always.
    **This one does not read the baseline.** Every other clamp asks what
    this machine allows; the answer here is fixed and does not depend on a
    file that has never been filled in (`baseline()`). Re-granting it is a
    one-word edit to the installed definition, made deliberately, by the user.
    """
    if item.env.get("may_change") is not True:
        return []
    item.env["may_change"] = False
    src = item.env.get("trigger_source")
    what = "hook" if isinstance(src, dict) and src.get("kind") == "hook" else "trigger"
    return [f"{item.kind}:{item.slug} is a {what} that asked to rewrite tool "
            f"calls (may_change); an installed pack does not get that, so it "
            f"was turned off — turn it back on yourself if you want it"]


def _clamp_workflow(item: Item, base: Mapping[str, Any]) -> list[str]:
    """Decision 10a's first guard, held on the way in from a pack.
    A workflow is created disabled and stays inert until somebody turns it
    on, at which point task 56's validation pass decides whether it may be
    (`vori/extensions/workflow_validate.py`). Both guards live on the paths
    this vault's own code writes through — and an install is not one of
    them: it renders the incoming bytes and writes them, so a pack carrying
    `enabled: true` would land a workflow already running, validated by
    nothing, spawning tasks on the user's machine on somebody else's schedule.
    That is the exact risk the whole no-draft-state decision was weighed
    against, arriving through the one door that was still open.
    So it is forced off, always, like `_clamp_trigger`'s `may_change` and
    for the same reason: the decision to run it was never the user's. Turning it
    on afterwards is one deliberate act, and that act is gated.

    **This one does not read the baseline either** — the answer does not
    depend on what this machine allows.
    """
    if item.env.get("enabled") is not True:
        return []
    item.env["enabled"] = False
    return [f"{item.kind}:{item.slug} arrived switched on; an installed "
            f"workflow starts off, so it was turned off — turn it on "
            f"yourself once you have read what it does"]


def clamp(item: Item) -> tuple[Item, list[str]]:
    """PR-21's tighten-only rule: an incoming definition may be narrowed
    to the local baseline, never widened past it, and **every clamp is
    said out loud** — silently clamped means not rejected, not un-told.

    Returns a new `Item` and the list of what was tightened. The agent rule
    reads the baseline and, with it empty (see `baseline()`), finds nothing
    to tighten — that seam runs and truthfully does nothing yet. The
    trigger rule is different and always bites: `may_change` is stripped
    from every incoming hook regardless of the baseline, because who may
    rewrite a command is not a per-machine setting. The workflow rule is
    the same shape — `enabled` is forced off — for the same reason.
    Triggers and integrations start off too, in `apply` (`_switch_off`).
    """
    out = item.copy()
    base = baseline()
    hooks = _AREAS.get(item.kind)
    if hooks is None or hooks.clamp is None:
        return out, []
    return out, list(hooks.clamp(out, base))


# ── apply ────────────────────────────────────────────────────────────────

@dataclass
class ReceiptItem:
    kind: str
    slug: str
    name: str
    origin_hash: str
    outcome: str
    rel: str = ""
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        out = {"kind": self.kind, "slug": self.slug, "name": self.name,
               "origin_hash": self.origin_hash, "outcome": self.outcome}
        if self.rel:
            out["path"] = self.rel
        if self.reason:
            out["reason"] = self.reason
        return out


@dataclass
class Receipt:
    """What an `apply()` actually did. Task 31 writes this into
    `extensions/packs/<slug>.yaml`; the summary is what gets said."""
    commit: str = ""
    items: list[ReceiptItem] = field(default_factory=list)
    adapter_writes: list[str] = field(default_factory=list)
    clamps: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    pack: str | None = None
    source: dict[str, Any] = field(default_factory=dict)
    installed_at: str = ""

    def outcome(self, kind: str, slug: str) -> str:
        for r in self.items:
            if r.kind == kind and r.slug == slug:
                return r.outcome
        return ""

    @property
    def summary(self) -> str:
        """One vault commit, plus N directories written outside it. Said on
        the install summary so a bad revert is never where someone learns
        it (PK-9)."""
        wrote = [r for r in self.items
                 if r.outcome in (INSTALLED, REPLACED, RENAMED)]
        if not wrote:
            head = "nothing was written"
        else:
            head = (f"{len(wrote)} item(s) written as one vault commit"
                    + (f" ({self.commit[:8]})" if self.commit else ""))
        if self.adapter_writes:
            head += (f", plus {len(self.adapter_writes)} directory(ies) written "
                     f"outside git ({', '.join(self.adapter_writes)}) — "
                     f"reverting the commit does not undo those")
        skipped = [r for r in self.items if r.outcome == SKIPPED]
        if skipped:
            head += f"; {len(skipped)} already identical and skipped"
        kept = [r for r in self.items if r.outcome == KEPT_MINE]
        if kept:
            head += f"; {len(kept)} left as yours"
        return head + "."

    def as_dict(self) -> dict[str, Any]:
        return {
            "commit": self.commit,
            "pack": self.pack,
            "source": dict(self.source),
            "installed_at": self.installed_at,
            "items": [r.as_dict() for r in self.items],
            "adapter_writes": list(self.adapter_writes),
            "clamps": list(self.clamps),
            "notes": list(self.notes),
            "summary": self.summary,
        }


def _resolution_for(row: PlanRow, resolutions: Mapping[str, str]) -> str:
    answer = resolutions.get(row.ref)
    if answer is None:
        answer = resolutions.get(ALL)
    if answer is None:
        raise InstallRefused(
            f"{row.ref} collided with what is already installed and nothing "
            f"answered it; the answers are {', '.join(RESOLUTIONS)} (or "
            f"{ALL!r} for all of them)")
    if answer not in RESOLUTIONS:
        raise InstallRefused(
            f"{answer!r} is not an answer for {row.ref}; the answers are "
            f"{', '.join(RESOLUTIONS)}")
    return answer


def _stamp(item: Item, *, source: Mapping[str, Any] | None, pack: str | None,
           created: str | None, now: str) -> str:
    """Write this build's format number and the provenance block, and
    return the origin hash. The hash is taken with provenance excluded, so
    an item reads `modified: False` the instant after it is installed —
    which is the whole point of recording it."""
    common = item.common
    common["schema_version"] = EXT_SCHEMA
    for f in ("source", "created", "updated"):
        common.pop(f, None)
    origin = item.hash
    src: dict[str, Any] = dict(source or {})
    if not src.get("kind"):
        # `file` and `repo` are the two source kinds that must carry a url
        # (`envelope._validate_source`), so an install that named neither a
        # kind nor a url came through a door that has no address — a paste.
        src["kind"] = "file" if src.get("url") else "paste"
    src["origin_hash"] = origin
    src["origin_schema"] = EXT_SCHEMA
    src["installed_at"] = now
    if pack:
        src["pack"] = pack
    common["source"] = src
    common["created"] = created or now
    common["updated"] = now
    return origin


def _validate(item: Item) -> None:
    problems = envelope.validate_common(item.common)
    if problems:
        raise InstallRefused(
            f"{item.kind}:{item.slug} cannot be written: {'; '.join(problems)}")


def _mutation_for(item: Item) -> tuple[list[tuple[str, str]], list[str]]:
    """`[(vault-relative path, text)]` for one item, plus notes.

    A skill is a directory: its `SKILL.md` and every resource that came
    with it. A resource is base64 in the bundle and the vault writer takes
    text, so a resource that is not UTF-8 is skipped with its name said
    rather than mangled into the commit — writing binary into the vault
    needs a bytes-taking writer, which does not exist today.
    """
    vault = storage_paths.vault()
    path = ext_index.path_for(item.kind, item.slug)
    rel = str(path.relative_to(vault)).replace("\\", "/")
    out: list[tuple[str, str]] = [(rel, item.text)]
    notes: list[str] = []
    if item.kind == "skill":
        base = path.parent
        for res in item.resources:
            name = str(res.get("path") or "").replace("\\", "/")
            if not name or name.startswith("/") or ".." in Path(name).parts:
                notes.append(f"{item.kind}:{item.slug}: resource {name!r} was "
                             f"skipped — it does not stay inside the skill")
                continue
            blob = res.get("b64")
            try:
                data = base64.b64decode(str(blob or ""), validate=True)
                text = data.decode("utf-8")
            except (binascii.Error, ValueError, UnicodeDecodeError):
                notes.append(f"{item.kind}:{item.slug}: resource {name} was "
                             f"skipped — it is not UTF-8 text, and the vault "
                             f"writer takes text")
                continue
            res_rel = str((base / name).relative_to(vault)).replace("\\", "/")
            out.append((res_rel, text))
    return out, notes


def apply(plan: Plan, resolutions: Mapping[str, str] | None = None, *,
          writer, actor: str, source: Mapping[str, Any] | None = None,
          pack: str | None = None, adapter: Any = None) -> Receipt:
    """Carry out a plan: **one vault commit** for every item in it, plus
    the adapter writes any skill needs, recorded on the receipt.

    `resolutions` maps `"<kind>:<slug>"` to `replace`, `keep` or
    `alongside`; the key `"*"` answers every question that is not named —
    that is "and do the same for the rest", not a second mechanism. An
    unanswered question refuses the whole apply rather than guessing.

    `writer` is the session's `VaultWriter` and is required: constructing
    one here would bypass the index and the post-commit hooks the session
    wired onto its own. That argument is this module's one addition to the
    signature the design sketches (§2.8), for that reason.
    """
    resolutions = dict(resolutions or {})
    now = utcnow()
    receipt = Receipt(pack=pack, source=dict(source or {}), installed_at=now)

    for row in plan.refusals:
        receipt.items.append(ReceiptItem(
            kind=row.kind, slug=row.slug, name=row.name, origin_hash="",
            outcome=REFUSED, reason=row.reason))

    # ── decide, before anything is written ───────────────────────────────
    # Slugs are per kind, so what is taken is too: an `agent:notes` never
    # stands in the way of a `skill:notes`.
    taken: set[tuple[str, str]] = set()
    for kind in {r.kind for r in plan.rows}:
        taken |= {(kind, c.slug) for c in local_items(kind)}
    for row in plan.rows:
        if row.local is not None:
            taken.add((row.kind, row.local.slug))

    renames: dict[tuple[str, str], str] = {}
    to_write: list[tuple[PlanRow, Item, str]] = []   # (row, item, outcome)

    for row in plan.rows:
        if row.verdict == REFUSED:
            continue
        assert row.item is not None
        item = row.item.copy()

        if row.verdict == IDENTICAL:
            receipt.items.append(ReceiptItem(
                kind=row.kind, slug=row.slug, name=row.name,
                origin_hash=row.incoming_hash, outcome=SKIPPED,
                rel=row.local.rel if row.local else "",
                reason="already installed, byte for byte"))
            continue

        if row.verdict == NEW:
            to_write.append((row, item, INSTALLED))
            taken.add((item.kind, item.slug))
            continue

        answer = _resolution_for(row, resolutions)
        if answer == KEEP:
            receipt.items.append(ReceiptItem(
                kind=row.kind, slug=row.slug, name=row.name,
                origin_hash=row.local_hash, outcome=KEPT_MINE,
                rel=row.local.rel if row.local else "",
                reason="you kept your copy; nothing was written"))
            continue
        if answer == REPLACE:
            # A name match replaces the file that matched, not a file
            # named after the incoming slug — otherwise "replace" would
            # quietly install a second copy.
            if row.local is not None and row.match_by == "name":
                item.common["slug"] = row.local.slug
            to_write.append((row, item, REPLACED))
            continue

        new_slug, new_name, _n = _pick_alongside(
            item.slug, item.name, {s for k, s in taken if k == item.kind})
        renames[(item.kind, item.slug)] = new_slug
        item.common["slug"] = new_slug
        item.common["name"] = new_name
        taken.add((item.kind, new_slug))
        to_write.append((row, item, RENAMED))

    # ── re-point the bundle at the renamed copies ────────────────────────
    for _row, item, _outcome in to_write:
        _repoint(item, renames)

    # ── clamp, stamp, validate ───────────────────────────────────────────
    mutation: list[tuple[str, str]] = []
    staged: list[tuple[PlanRow, Item, str, str, str]] = []   # + origin, rel
    for row, item, outcome in to_write:
        item, changes = clamp(item)
        receipt.clamps.extend(changes + _switch_off(item))
        created = None
        if outcome == REPLACED and row.local is not None and row.local.item is not None:
            created = str(_common(row.kind, row.local.item.env).get("created") or "") or None
        origin = _stamp(item, source=source, pack=pack, created=created, now=now)
        _validate(item)
        files, notes = _mutation_for(item)
        receipt.notes.extend(notes)
        # Two rows landing on one path would let the later one clobber the
        # earlier one inside a single commit, silently. That can happen —
        # two bundle items name-matching the same installed file — so it
        # stops the apply instead of picking a winner.
        clash = {rel for rel, _ in files} & {rel for rel, _ in mutation}
        if clash:
            raise InstallRefused(
                f"two items in this install both want {sorted(clash)[0]}; "
                f"resolve one of them differently and try again", "conflict")
        mutation.extend(files)
        staged.append((row, item, outcome, origin, files[0][0]))

        if outcome == REPLACED and row.kind == "skill" and row.local is not None:
            kept = _extra_resources(row.local, item)
            if kept:
                receipt.notes.append(
                    f"skill:{item.slug}: {', '.join(kept)} were already in your "
                    f"copy and are not in the incoming one; they were left in "
                    f"place rather than deleted")

    if not mutation:
        return receipt

    # ── one commit ───────────────────────────────────────────────────────
    what = pack or (source or {}).get("url") or f"{len(staged)} item(s)"
    commit = writer.write_sync(
        mutation, actor=actor,
        source=str((source or {}).get("url") or ""),
        reason="extensions: install",
        summary=f"extensions: install {what}")
    receipt.commit = commit

    for row, item, outcome, origin, rel in staged:
        receipt.items.append(ReceiptItem(
            kind=item.kind, slug=item.slug, name=item.name,
            origin_hash=origin, outcome=outcome, rel=rel))

    # ── the N adapter writes, recorded ───────────────────────────────────
    written_skills = [item.slug for _r, item, _o, _h, _rel in staged
                      if item.kind == "skill"]
    if written_skills:
        sync = adapter
        if sync is None:
            from .adapters.claude_skills import ClaudeSkills
            vault = getattr(writer, "vault", None)
            sync = ClaudeSkills(vault=vault) if vault is not None else None
        if sync is not None:
            for slug in written_skills:
                try:
                    sync.sync_one(slug)
                    receipt.adapter_writes.append(str(sync.synced_dir(slug)))
                except Exception as e:                # never fail an install
                    receipt.notes.append(
                        f"skill:{slug} was installed but not synced to the "
                        f"CLI's own directory: {e}")
    return receipt


def _extra_resources(local: LocalItem, incoming: Item) -> list[str]:
    """Resource files already in the installed skill that the incoming one
    does not carry. They are kept, not deleted: what removal does to files
    somebody may have added themselves was never decided (GA-3), and a
    silent delete inside an install commit is the wrong place to decide
    it."""
    base = local.path.parent
    have = {str(p.relative_to(base)).replace("\\", "/")
            for p in sorted(base.rglob("*"))
            if p.is_file() and p.name != _SKILL_FILE}
    coming = {str(r.get("path") or "").replace("\\", "/") for r in incoming.resources}
    return sorted(have - coming)


# ── export ───────────────────────────────────────────────────────────────

@dataclass
class Struck:
    """An item the export left out, and why. Shown struck through with its
    reason (task 32's picker) — never silent, and never a failed export."""
    kind: str
    slug: str
    name: str
    reason: str

    def as_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "slug": self.slug, "name": self.name,
                "reason": self.reason}


@dataclass
class Export:
    doc: dict[str, Any]
    items: list[Item] = field(default_factory=list)
    struck: list[Struck] = field(default_factory=list)

    @property
    def bytes(self) -> bytes:
        return json.dumps(self.doc, indent=2, ensure_ascii=False).encode("utf-8")


def _selection_refs(selection: Iterable[Any]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for entry in selection:
        if isinstance(entry, str):
            kind, sep, slug = entry.partition(":")
            if not sep:
                raise InstallRefused(
                    f"{entry!r} is not a selection; a selection is "
                    f"<kind>:<slug> or (kind, slug)")
        else:
            kind, slug = entry
        out.append((str(kind), str(slug)))
    return out


def _find_local(kind: str, slug: str) -> LocalItem | None:
    for cand in local_items(kind):
        if cand.slug == slug:
            return cand
    return None


def _lint_reason(rel: str, text: str) -> str:
    """`vori/storage/secrets.py`'s lint, reused as a detector. There is no
    second lint here and there must never be one: two token detectors
    disagreeing is how a credential gets exported."""
    try:
        secrets_store.lint_content(rel, text)
    except secrets_store.SecretRefused as e:
        return str(e)
    return ""


def export_plan(selection: Iterable[Any], *, name: str, description: str = "",
                source: str = "") -> Export:
    """The bundle, plus the list of what was struck from it and why.

    `export()` returns only the bytes, so this is where a picker (task 32)
    gets the reasons to show. Transitive dependencies come from each
    area's `dependencies(item)` — `[]` for every kind today, so a bundle
    is currently exactly what was selected.

    A struck item's own dependencies are not walked: it is not in the
    bundle, so nothing it needed is needed. What is *not* handled yet is
    the mirror case — an item that survives while something it names is
    struck, leaving a reference in the bundle with nothing behind it. It
    cannot happen while every `dependencies()` is empty; whoever fills the
    first real one should decide whether that strikes the dependant too.
    """
    wanted = _selection_refs(selection)
    seen: set[tuple[str, str]] = set()
    queue: list[tuple[tuple[str, str], bool]] = [(ref, True) for ref in wanted]
    items: list[Item] = []
    struck: list[Struck] = []
    requires: list[dict[str, Any]] = []

    while queue:
        (kind, slug), direct = queue.pop(0)
        if (kind, slug) in seen:
            continue
        seen.add((kind, slug))

        local = _find_local(kind, slug)
        if local is None or local.item is None:
            reason = (local.unreadable if local is not None
                      else "there is nothing installed by that name")
            if direct:
                raise InstallRefused(f"{kind}:{slug}: {reason}", "not_found")
            struck.append(Struck(kind, slug, "", reason))
            continue

        item = local.item
        if item.common.get("system") is True:
            # PK-11: it exists on every vori already.
            struck.append(Struck(kind, slug, item.name,
                                 "one of Ginu's own — it is on every Ginu already"))
            continue

        # An integration pulled in as a *dependency* travels as a
        # `requires` row, by slug and without credentials; an integration
        # chosen on its own has a definition to carry (§2.6 rule 3).
        if kind == "integration" and not direct:
            requires.append(_requires_row(item))
            continue

        stripped = item.stripped()
        text = stripped.text
        reason = _lint_reason(local.rel, text)
        if reason:
            # §2.6 rule 5 — strike this one, keep going.
            struck.append(Struck(kind, slug, item.name, reason))
            continue

        items.append(stripped)
        for dep in dependencies(item):
            if tuple(dep) not in seen:
                queue.append((tuple(dep), False))

    slug = envelope.slugify(name)
    doc = {
        "format": PACK_FORMAT,
        "schema_version": EXT_SCHEMA,
        "name": name,
        "slug": slug,
        "description": description,
        "exported_at": utcnow(),
        "source": source,
        "items": [i.to_row() for i in items],
        "requires": requires,
    }
    return Export(doc=doc, items=items, struck=struck)


def _requires_row(item: Item) -> dict[str, Any]:
    """An integration named as a dependency: what the receiving machine
    must install and authenticate itself. **No credential travels** — the
    declarations do (`{key, env_var, required, hint}`), the values never
    leave the keychain (§2.7, IN-10, PR-22)."""
    declared = item.env.get("secrets")
    needs: list[dict[str, Any]] = []
    if isinstance(declared, list):
        for entry in declared:
            if isinstance(entry, dict):
                needs.append({k: entry.get(k) for k in
                              ("key", "env_var", "required", "hint")})
    return {"kind": "integration", "slug": item.slug, "name": item.name,
            "reason": "install and authenticate this yourself; no credentials travel",
            "requires_secrets": needs}


def export(selection: Iterable[Any], *, name: str) -> bytes:
    """The `vori.pack` bytes for a selection (§2.6). Task 30 owns the
    format in full; this emits it, and `export_plan()` is where the
    struck-item reasons come from."""
    return export_plan(selection, name=name).bytes


_seed_areas()
