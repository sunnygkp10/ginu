"""Vault file schemas (storage spec §2.2, §4.2; memory spec §1).

`CURRENT_SCHEMA` is the integer in `vault/.vori-schema`. Each vault kind
has a pydantic model for the fields the layer actually depends on — the
memory note frontmatter is pinned tightly (the reconciler's contract);
the rest are permissive (`extra="allow"`) because their v1 shapes are
still moving and the migrations directory is where shape changes get
recorded, not here.

One extractor per kind feeds the index (§4.2): which frontmatter/top-level
fields a file exposes to `index.list()` without anyone reading the body.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any, Literal

import yaml
from pydantic import (BaseModel, ConfigDict, Field, field_validator,
                      model_serializer, model_validator)

#: Development schema — squash to 1 at first release (§8).
#: 2: the declared settings defaults are written into the vault
#: (`migrations/0002_settings_defaults.py`, onboarding design §10.1).
CURRENT_SCHEMA = 2


# ── frontmatter ──────────────────────────────────────────────────────────

def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Markdown with a leading `---` YAML block → (meta, body).

    A file without a frontmatter fence is (({}), whole text) — legal for
    plain documents like `knowledge.md`.
    """
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---", 4)
    if end < 0:
        return {}, text
    meta = yaml.safe_load(text[4:end]) or {}
    if not isinstance(meta, dict):
        return {}, text
    body = text[end + 4:]
    return meta, body.lstrip("\n")


def render_frontmatter(meta: dict[str, Any], body: str) -> str:
    fm = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True,
                        default_flow_style=False).strip()
    return f"---\n{fm}\n---\n\n{body.rstrip()}\n"


def content_hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ── per-kind models ──────────────────────────────────────────────────────

class NoteSource(BaseModel):
    """Provenance of a note's *current* content (memory spec §1).

    `import` is the fourth actor (onboarding design §9.3.2): a note whose
    content came from a file another CLI already had. The five fields
    below it are that actor's provenance — which tool, which file, the
    hash of the bytes at the moment they were read, and when. They are
    defaulted, so every note written before this existed parses
    unchanged, and `MemoryNoteMeta`'s `extra="forbid"` applies to the
    outer model only.

    They are here rather than in a ledger for one reason: reverting an
    import must revert the notes, and a ledger beside the notes is a
    second thing to keep true. The vault is git; the commit is the audit.
    """
    actor: Literal["user", "vori", "dreamer", "import"]
    ref: str = ""            # for an import: "import:<import_id>"
    tool: str = ""           # "claude" | "codex" | "kiro"
    path: str = ""           # the absolute source path, as read
    sha256: str = ""         # the content hash at import
    imported_at: str = ""    # UTC Z

    @field_validator("imported_at", mode="before")
    @classmethod
    def _stamp_to_str(cls, v: Any) -> Any:
        # Same coercion MemoryNoteMeta makes for its own stamps: an
        # unquoted ISO stamp comes back from yaml as a datetime, and the
        # contract is the UTC Z string.
        if isinstance(v, datetime):
            return v.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return v

    @model_serializer
    def _dump(self) -> dict[str, Any]:
        """`actor` and `ref` always; the import fields only when they say
        something. A note that was not imported renders exactly the two
        lines it rendered before this model grew — four empty keys in the
        frontmatter of every note vori has ever written is a worse price
        than one serializer."""
        out: dict[str, Any] = {"actor": self.actor, "ref": self.ref}
        for f in ("tool", "path", "sha256", "imported_at"):
            value = getattr(self, f)
            if value:
                out[f] = value
        return out


class MemoryNoteMeta(BaseModel):
    """The memory-note frontmatter contract — pinned, not permissive."""
    model_config = ConfigDict(extra="forbid")

    id: str
    title: str
    scope: str
    kind: Literal["fact", "decision", "convention", "assumption", "preference"]
    status: Literal["active", "superseded", "dead"] = "active"
    created: str
    last_confirmed: str
    confirmations: int = 1
    source: NoteSource
    supersedes: str | None = None
    superseded_by: str | None = None
    tags: list[str] = Field(default_factory=list)
    #: Open or closed, for a note that is a *thread* rather than a
    #: standing fact. "The user switched team" is
    #: open until something closes it; "the user's coffee order is a flat white"
    #: is neither. Only `about-me` notes carry it today — the personal
    #: catch-up is the one reader — but it is on the shared model rather
    #: than a scope-specific one because the frontmatter contract is
    #: pinned (`extra="forbid"`) and a per-scope field would have to be
    #: refused everywhere else.
    thread: Literal["open", "closed"] | None = None
    #: When the thread closed. Its own stamp rather than `last_confirmed`
    #: because the two are different events and the catch-up needs both:
    #: closing a thread is not confirming the fact in it, so
    #: `last_confirmed` must not move — and a thread last confirmed three
    #: weeks ago but closed this morning has to stay visible for the week
    #: after it ended, which only this stamp can say.
    closed_at: str = ""

    @model_serializer
    def _dump(self) -> dict[str, Any]:
        """Every field as before, and `thread` only when it says
        something. `NoteSource._dump`'s reason, applied one level up: a
        `thread: null` line in the frontmatter of every convention and
        decision vori has ever written is a worse price than one
        serializer, and rendering is what this dict is for."""
        out: dict[str, Any] = {
            "id": self.id, "title": self.title, "scope": self.scope,
            "kind": self.kind, "status": self.status,
            "created": self.created, "last_confirmed": self.last_confirmed,
            "confirmations": self.confirmations,
            "source": self.source.model_dump(),
            "supersedes": self.supersedes,
            "superseded_by": self.superseded_by,
            "tags": list(self.tags),
        }
        if self.thread:
            out["thread"] = self.thread
        if self.closed_at:
            out["closed_at"] = self.closed_at
        return out

    @field_validator("created", "last_confirmed", "closed_at", mode="before")
    @classmethod
    def _stamp_to_str(cls, v: Any) -> Any:
        # yaml.safe_load turns ISO stamps into datetimes; the contract is
        # the UTC Z string (memory spec §1), so coerce rather than reject
        if isinstance(v, datetime):
            return v.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return v


class SettingsFile(BaseModel):
    model_config = ConfigDict(extra="allow")


class ProfileMeta(BaseModel):
    model_config = ConfigDict(extra="allow")


class ProductFile(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str = ""


class ProjectFile(BaseModel):
    """Thin by design (§2.2): metadata and pointers, never code."""
    model_config = ConfigDict(extra="allow")
    name: str = ""
    repos: list[str] = Field(default_factory=list)


class AgentDef(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str = ""
    enabled: bool = True


class TriggerDef(BaseModel):
    """`trigger_source`/`condition`/`action` are maps (task 33
    `triggerdef`, `vori/extensions/triggers.py`) — this pin only keeps the
    shape a map rather than the placeholder string that predated that
    task; the area module does the real field-by-field validation."""
    model_config = ConfigDict(extra="allow")
    name: str = ""
    enabled: bool = True
    trigger_source: dict[str, Any] | None = None
    condition: dict[str, Any] | None = None
    action: dict[str, Any] | None = None


class SurfaceDef(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str = ""
    enabled: bool = True


class IntegrationDef(BaseModel):
    """MCP config references; secret values are keychain refs only (§7)."""
    model_config = ConfigDict(extra="allow")
    name: str = ""
    enabled: bool = True


class PermissionsBaseline(BaseModel):
    model_config = ConfigDict(extra="allow")


class ExtensionEnvelopeModel(BaseModel):
    """Envelope-only: no area fields of its own, just the common checks
    from `vori/extensions/envelope.py`'s `validate_common` (task 1), against
    that module's own `KINDS` — one list, not a second copy here. An area's
    own module (built in a later task) validates its own fields on top of
    this."""
    model_config = ConfigDict(extra="allow")

    @model_validator(mode="before")
    @classmethod
    def _check_common_envelope(cls, data: Any) -> Any:
        from ..extensions.envelope import validate_common  # lazy: avoids the
        # extensions <-> storage.schema import cycle (envelope.py imports
        # parse_frontmatter/render_frontmatter/utcnow from this module).
        if isinstance(data, dict):
            problems = validate_common(data)
            if problems:
                raise ValueError("; ".join(problems))
        return data


class WorkflowDef(ExtensionEnvelopeModel):
    pass


class VocabularyEntry(ExtensionEnvelopeModel):
    pass


class PackReceipt(ExtensionEnvelopeModel):
    pass


# ── kind resolution + index extraction (§4.2) ────────────────────────────

def kind_for_path(path: str) -> str:
    """Vault-relative path → kind key. Unknown paths are 'other'."""
    parts = path.split("/")
    head = parts[0]
    if head == "memory":
        return "memory"
    if head == "settings":
        return "settings"
    if head == "profile":
        return "profile"
    if head == "products":
        return "product"
    if head == "projects":
        return "project"
    if head == "permissions":
        return "permissions"
    if head == "extensions" and len(parts) > 1:
        return {"agents": "agent", "skills": "skill", "triggers": "trigger",
                "surfaces": "surface", "integrations": "integration",
                "workflows": "workflow", "vocabulary": "vocab",
                "packs": "pack"}.get(parts[1], "other")
    return "other"


_YAML_KINDS = {"settings", "product", "project", "agent", "trigger",
               "surface", "integration", "permissions",
               "workflow", "vocab", "pack"}

_MODELS: dict[str, type[BaseModel]] = {
    "settings": SettingsFile,
    "product": ProductFile,
    "project": ProjectFile,
    "agent": AgentDef,
    "trigger": TriggerDef,
    "surface": SurfaceDef,
    "integration": IntegrationDef,
    "permissions": PermissionsBaseline,
    "profile": ProfileMeta,
    "workflow": WorkflowDef,
    "vocab": VocabularyEntry,
    "pack": PackReceipt,
}


def validate_file(path: str, content: str) -> None:
    """Raise pydantic ValidationError (naming the field) for a vault file
    that does not meet its kind's schema. Kinds without a pinned model
    accept anything parseable."""
    kind = kind_for_path(path)
    if kind == "memory":
        if path.endswith(".md"):
            meta, _ = parse_frontmatter(content)
            MemoryNoteMeta.model_validate(meta)
        return
    if kind == "skill":
        # A skill's envelope is nested under a `vori:` frontmatter key,
        # not at the top level (decision 4, §3.2.1) — the top level is
        # native Claude Code frontmatter plus third-party passthrough,
        # which this build must never author or validate. Only the
        # SKILL.md itself carries an envelope; a resource file alongside
        # it is arbitrary and passes through untouched.
        if path.rsplit("/", 1)[-1] == "SKILL.md":
            meta, _ = parse_frontmatter(content)
            vori_block = meta.get("vori") if isinstance(meta, dict) else None
            ExtensionEnvelopeModel.model_validate(vori_block or {})
        return
    if path.startswith("extensions/") and path.endswith((".md", ".markdown")):
        meta, _ = parse_frontmatter(content)
        ExtensionEnvelopeModel.model_validate(meta)
        return
    if kind in _YAML_KINDS:
        if path.endswith((".yaml", ".yml")):
            data = yaml.safe_load(content) or {}
            _MODELS[kind].model_validate(data)
        return
    if kind == "profile" and path.endswith(".md"):
        meta, _ = parse_frontmatter(content)
        ProfileMeta.model_validate(meta)


def _jsonable(value: Any) -> Any:
    """The index is a JSON file, and yaml hands back datetimes for
    anything ISO-shaped. Coerce the whole shape, not just the top level —
    `source.imported_at` is one level down and would otherwise fail the
    index's `json.dumps` on the way out, long after the write succeeded.
    """
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def extract_index_fields(path: str, content: str) -> dict[str, Any]:
    """The fields this file exposes to the index (§4.2). Always includes
    `kind` and `content_hash`; per-kind fields come from frontmatter
    (Markdown) or top-level keys (YAML)."""
    kind = kind_for_path(path)
    entry: dict[str, Any] = {"kind": kind, "content_hash": content_hash(content)}

    if kind == "memory" and path.endswith(".md"):
        meta, _ = parse_frontmatter(content)
        # `source` is here so "which notes came from import X" and "is
        # this note imported" are index questions rather than a walk that
        # opens every note in the vault (onboarding design §9.3.2).
        for f in ("id", "scope", "title", "status", "tags",
                  "created", "last_confirmed", "confirmations",
                  "superseded_by", "supersedes", "source", "kind",
                  # `thread` is here so the personal catch-up can order
                  # open threads ahead of closed ones from the index
                  # alone — it runs at the start of every session, and
                  # opening every about-me note to read one field is the
                  # walk the index exists to prevent.
                  "thread", "closed_at"):
            if f in meta:
                # yaml parses ISO stamps into datetimes; the index is JSON
                val = _jsonable(meta[f])
                # the note's own kind (fact/decision/…) must not clobber
                # the index entry kind — expose it as note_kind
                entry["note_kind" if f == "kind" else f] = val
        return entry

    if path.startswith("extensions/") and path.endswith((".md", ".markdown")):
        from ..extensions.envelope import COMMON_FIELDS  # lazy: see
        # ExtensionEnvelopeModel above for why this isn't a module import.
        meta, _ = parse_frontmatter(content)
        if isinstance(meta, dict):
            for f in COMMON_FIELDS:
                if f in meta:
                    val = meta[f]
                    if isinstance(val, datetime):
                        val = val.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                    entry[f] = val
            if "title" not in entry and entry.get("name"):
                entry["title"] = entry["name"]
        return entry

    if kind in _YAML_KINDS and path.endswith((".yaml", ".yml")):
        try:
            data = yaml.safe_load(content) or {}
        except yaml.YAMLError:
            return entry
        if isinstance(data, dict):
            for f in ("name", "title", "enabled", "action"):
                if f in data:
                    entry[f] = data[f]
            if "title" not in entry and entry.get("name"):
                entry["title"] = entry["name"]
        return entry

    if path.endswith(".md"):
        meta, _ = parse_frontmatter(content)
        if isinstance(meta, dict) and meta.get("title"):
            entry["title"] = meta["title"]
        return entry

    return entry
