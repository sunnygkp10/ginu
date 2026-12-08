"""The Skills area module (Extensions design §3.2, implementation task 15
`skilldef`).

A skill is stored where every other kind is: the vault, one file per item
at `extensions/skills/<slug>/SKILL.md`, plus whatever resource files sit
alongside it. That is the opposite of the design's own original
recommendation (`~/.claude/skills`, dropped from the vault) — decision 4
overrules it: vori's data never lives inside a vendor's directory, and the
CLI-visible copy is an adapter's job (`vori/extensions/adapters/
claude_skills.py`, task 16), never this module's.

**Three things share one `SKILL.md` frontmatter block, and this module's
whole job is to keep them apart:**

1. **Native Claude Code frontmatter** — `name`, `description`, and
   whatever else the CLI itself reads. `description` *is* the use-when
   (SK-10): there is no second field, so index rows read it directly and
   an edit to the use-when is an edit to this one native key.
2. **The common envelope**, nested one level down under a `vori:` key —
   `schema_version`, `kind`, `slug`, `name` (vori's own display name,
   independent of the native one above), `enabled`, `system`, `products`,
   `source`, `auto_update`, `created`, `updated`.
3. **Passthrough** — anything else a third party's frontmatter carries
   (`argument-hint`, `metadata`, `license`, etc). vori never authors these,
   never validates them, and preserves them byte-for-byte on every write
   it makes.

That byte-for-byte guarantee is structural, not just tested for: `parse()`
never round-trips the frontmatter through a single `yaml.safe_load` +
`yaml.safe_dump` pass (which would be free to re-quote, reorder or
re-wrap anything it touches). Instead it slices the raw frontmatter text
into one span per top-level key, and `render()` copies every span whose
key is not being changed verbatim, untouched by any parser. Only the
`vori:` block is always freshly rendered — it is the one block vori
fully owns.

Per SK-9, skills are **never** fed into the shared `EXTENSIONS_MODE`
prompt block (`vori/extensions/index.py`): the CLI already lists every
`SKILL.md` in every prompt it builds, so restating them there would cost
~720 tokens for zero new information. This module still registers with
the shared index (task 5) for vori's own internal views — `ext list
--kind skill`, the landing page's count, a future Skills screen — it
just never declares any `actions`, and its rows are simply absent from
the three headed sections (`index.NOT_IN_BLOCK` already says why).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from ..storage.schema import utcnow
from ..storage.vault import Vault
from ..storage.writer import VaultWriter
from . import envelope
from . import index as ext_index
from . import last_used
from . import register_area

KIND = "skill"

#: The nested envelope's fields, in the order they are written — the same
#: discipline as `envelope.COMMON_FIELDS`, minus `use_when` (SK-10: the
#: native `description` is the only use-when there is) and `version`
#: (not something this area tracks yet).
_VORI_FIELDS: tuple[str, ...] = (
    "schema_version", "kind", "slug", "name", "enabled", "system",
    "products", "source", "auto_update", "created", "updated",
)


class SkillRefused(ValueError):
    """`create`/`update` was handed data that fails validation. `problems`
    is the same `field: what is wrong` list `envelope.validate_common`
    returns, so a caller can show it the same way any other kind's does."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


# ── the parser: native, vori:, and passthrough, kept apart ─────────────────

@dataclass
class ParsedSkill:
    """One `SKILL.md`, already taken apart.

    `native` is every top-level frontmatter key except `vori` — the CLI's
    own fields and any third-party passthrough, indistinguishable to this
    module because it treats them identically (it authors `description`
    on request and nothing else). `order` and `raw` are what make
    `render()`'s byte-for-byte guarantee possible: `raw[key]` is that
    key's exact original text span, and `order` is the sequence they came
    in, so a key nobody asked to change is copied, never re-emitted.
    """
    native: dict[str, Any]
    vori: dict[str, Any]
    body: str
    order: list[str]
    raw: dict[str, str]


def _split_fence(text: str) -> tuple[str, str]:
    """Text → (raw frontmatter, body). Mirrors the fence rule
    `storage/schema.py:parse_frontmatter` uses, but returns the raw
    frontmatter text rather than a parsed dict — `parse()` needs both."""
    if not text.startswith("---\n"):
        raise ValueError("a SKILL.md with no frontmatter fence has no envelope to read")
    end = text.find("\n---", 4)
    if end < 0:
        raise ValueError("this SKILL.md's frontmatter fence is never closed")
    return text[4:end], text[end + 4:].lstrip("\n")


#: A top-level YAML block-mapping key: starts at column 0, not indented,
#: `key:` followed by a space or end of line. Every real `SKILL.md` this
#: module has to deal with is a flat block-style mapping — no flow style,
#: no document markers, no anchors — so this is a deliberately narrow
#: reader rather than a general YAML tokenizer.
_TOP_KEY_RE = re.compile(r"^([^\s:][^:]*):(?:\s|$)")


def _split_entries(fm_text: str) -> tuple[list[str], dict[str, str]]:
    """Raw frontmatter text → (key order, key -> exact raw span). A span
    runs from its `key:` line up to (not including) the next top-level
    key, so an indented block scalar or nested mapping stays part of its
    own key's span rather than being mistaken for a new one."""
    order: list[str] = []
    spans: dict[str, list[str]] = {}
    cur: str | None = None
    for line in fm_text.splitlines(keepends=True):
        m = None if line[:1].isspace() else _TOP_KEY_RE.match(line)
        if m:
            cur = m.group(1)
            order.append(cur)
            spans[cur] = [line]
        elif cur is not None:
            spans[cur].append(line)
    return order, {k: "".join(v) for k, v in spans.items()}


def parse(text: str) -> ParsedSkill:
    """The three-way split `write()` and `render()` both build on."""
    fm_text, body = _split_fence(text)
    full = yaml.safe_load(fm_text) or {}
    if not isinstance(full, dict):
        raise ValueError("a SKILL.md whose frontmatter is not a mapping has no envelope to read")
    vori = full.get("vori") or {}
    if not isinstance(vori, dict):
        raise ValueError("this SKILL.md's `vori:` block is not a mapping")
    native = {k: v for k, v in full.items() if k != "vori"}
    order, raw = _split_entries(fm_text + "\n")
    order = [k for k in order if k != "vori"]
    raw.pop("vori", None)
    return ParsedSkill(native=native, vori=vori, body=body, order=order, raw=raw)


def _mtime(path: Path) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def _dump_entry(key: str, value: Any) -> str:
    return yaml.safe_dump({key: value}, sort_keys=False, allow_unicode=True,
                          default_flow_style=False)


def render(*, order: list[str], raw: dict[str, str],
           native_updates: dict[str, Any], vori: dict[str, Any],
           body: str) -> str:
    """The bytes for one `SKILL.md`. Every key in `order` is copied from
    `raw` verbatim unless `native_updates` also names it, in which case
    it is freshly rendered instead; a `native_updates` key not already in
    `order` is a new key and is appended. `vori` is always freshly
    rendered last — that block is never passthrough."""
    lines: list[str] = []
    seen: set[str] = set()
    for key in order:
        lines.append(_dump_entry(key, native_updates[key]) if key in native_updates
                     else raw[key])
        seen.add(key)
    for key, value in native_updates.items():
        if key not in seen:
            lines.append(_dump_entry(key, value))
    lines.append(_dump_entry("vori", vori))
    fm = "".join(lines).rstrip("\n")
    return f"---\n{fm}\n---\n\n{body.rstrip()}\n"


def _ordered_vori(env: dict[str, Any]) -> dict[str, Any]:
    out = {k: env[k] for k in _VORI_FIELDS if k in env}
    for k, v in env.items():
        if k not in out:
            out[k] = v
    return out


def validate(native: dict[str, Any], vori: dict[str, Any]) -> list[str]:
    """Field problems as `field: what is wrong` strings, never raised —
    the common envelope checks (task 1) against the nested block, plus
    the one field this area adds on top: `description` is required
    because it is the only use-when there is (SK-10)."""
    problems = envelope.validate_common(vori, kinds=envelope.KINDS)
    description = native.get("description")
    if description is None or (isinstance(description, str) and not description.strip()):
        problems.append(
            "description: required — it is this skill's use-when (SK-10), not a separate field")
    elif not isinstance(description, str):
        problems.append("description: must be text")
    return problems


# ── CRUD through VaultWriter ────────────────────────────────────────────

class Skills:
    """CRUD for the Skills area, through `VaultWriter.write` like every
    other kind (storage spec §3). A skill's file lives at whatever
    `index.path_for("skill", slug)` says (decision 4's vault path), so
    this class never hard-codes the layout twice.
    """

    def __init__(self, *, vault: Vault, writer: VaultWriter):
        self.vault = vault
        self.writer = writer

    def _path(self, slug: str) -> Path:
        return ext_index.path_for(KIND, slug)

    def _rel(self, slug: str) -> str:
        return str(self._path(slug).relative_to(self.vault.path))

    def get(self, slug: str) -> ParsedSkill | None:
        rel = self._rel(slug)
        if not self.vault.exists(rel):
            return None
        return parse(self.vault.read(rel))

    def list_slugs(self) -> list[str]:
        base = self.vault.path / "extensions" / "skills"
        if not base.is_dir():
            return []
        return sorted(p.parent.name for p in base.glob("*/SKILL.md"))

    def rows(self) -> list[dict[str, Any]]:
        """`index_lines()`-shaped rows for vori's own internal views —
        `ext list --kind skill`, the landing page's count, the Skills
        screen — and the façade's `view()` below, which is the same shape
        (§2.9's twelve required keys, `agents.py`/`surfaces.py`'s pattern).
        Per SK-9 these are never fed into `EXTENSIONS_MODE`; the caller
        that wants that block simply never asks the index to render this
        kind (`index.NOT_IN_BLOCK`)."""
        out: list[dict[str, Any]] = []
        for slug in self.list_slugs():
            parsed = self.get(slug)
            if parsed is None:
                continue
            row = dict(parsed.vori)
            row["slug"] = slug
            row["name"] = parsed.vori.get("name") or parsed.native.get("name") or slug
            row["use_when"] = str(parsed.native.get("description") or "")
            row["modified"] = envelope.is_modified(
                {**parsed.native, **parsed.vori}, parsed.body)
            row["update_available"] = False  # no update machinery yet (task 44+)
            row["updated_at"] = _mtime(self._path(slug))
            row["last_used_at"] = last_used.get(KIND, slug)
            out.append(row)
        return out

    def view(self) -> dict[str, Any]:
        """The façade's `view()` contribution (task 4): `extensions.skills`
        and this area's slice of `extensions.counts`, the same shape
        `agents.py`/`surfaces.py` already contribute."""
        facade_rows = self.rows()
        return {"extensions": {"skills": facade_rows, "counts": {KIND: len(facade_rows)}}}

    def register(self) -> None:
        """`ext skill create|edit|delete|enable|disable|install|export|
        scan|adopt` is task 17's `SkillVerbs`, wired onto the socket by
        `verbs.py`'s `_skill_action` — advertised here now that it is
        actually reachable, the same way `surfaces.py` waited for task 24
        before naming its own. Until that wiring landed this area had no
        door of any kind: not this one, not the screen.

        The action names come from `verbs.SKILL_SUBS` rather than a second
        literal list — a grammar line that has drifted from the dispatch
        is a verb the model calls and fails, which is `index.py`'s own
        rule for why an unwired action is never listed."""
        from .verbs import SKILL_SUBS

        ext_index.register_kind(KIND, self.rows, actions=SKILL_SUBS)
        register_area("skills", self.view)

    # ── the verbs ────────────────────────────────────────────────────

    def create(self, *, name: str, use_when: str, body: str = "",
               native_name: str | None = None,
               native_extra: dict[str, Any] | None = None,
               products: list[str] | None = None,
               enabled: bool = True, system: bool = False,
               source: dict[str, Any] | None = None,
               actor: str = "user") -> tuple[bool, str]:
        name = (name or "").strip()
        if not name:
            return False, "a skill needs a name"
        slug = envelope.new_slug(name, self.list_slugs())

        native: dict[str, Any] = {"name": native_name or slug,
                                  "description": (use_when or "").strip()}
        for k, v in (native_extra or {}).items():
            native.setdefault(k, v)

        now = utcnow()
        vori = _ordered_vori({
            "schema_version": envelope.EXT_SCHEMA, "kind": KIND, "slug": slug,
            "name": name, "enabled": enabled, "system": system,
            "products": list(products or []), "source": source,
            "auto_update": "inherit", "created": now, "updated": now,
        })

        problems = validate(native, vori)
        if problems:
            raise SkillRefused(problems)

        text = render(order=[], raw={}, native_updates=native, vori=vori, body=body)
        self.writer.write_sync(
            [(self._rel(slug), text)], actor=actor, reason="skill-create",
            summary=f"{actor}: create skill {slug}")
        return True, slug

    def update(self, slug: str, *, name: str | None = None,
               use_when: str | None = None, body: str | None = None,
               native_updates: dict[str, Any] | None = None,
               products: list[str] | None = None,
               enabled: bool | None = None,
               actor: str = "user") -> tuple[bool, str]:
        parsed = self.get(slug)
        if parsed is None:
            return False, f"no skill {slug!r}"

        vori = dict(parsed.vori)
        if name is not None:
            vori["name"] = name
        if products is not None:
            vori["products"] = list(products)
        if enabled is not None:
            vori["enabled"] = enabled
        vori["updated"] = utcnow()
        vori = _ordered_vori(vori)

        native_updates = dict(native_updates or {})
        if use_when is not None:
            native_updates["description"] = use_when.strip()

        merged_native = dict(parsed.native)
        merged_native.update(native_updates)
        problems = validate(merged_native, vori)
        if problems:
            raise SkillRefused(problems)

        new_body = parsed.body if body is None else body
        text = render(order=parsed.order, raw=parsed.raw,
                      native_updates=native_updates, vori=vori, body=new_body)
        self.writer.write_sync(
            [(self._rel(slug), text)], actor=actor, reason="skill-update",
            summary=f"{actor}: edit skill {slug}")
        return True, slug

    def enable(self, slug: str, *, actor: str = "user") -> tuple[bool, str]:
        return self.update(slug, enabled=True, actor=actor)

    def disable(self, slug: str, *, actor: str = "user") -> tuple[bool, str]:
        return self.update(slug, enabled=False, actor=actor)

    def delete(self, slug: str, *, actor: str = "user") -> tuple[bool, str]:
        """Removes the whole directory — `SKILL.md` and every resource
        file beside it — as one commit (storage spec §3.3: one logical
        change, however many files it touches)."""
        base = self._path(slug).parent
        if not base.is_dir():
            return False, f"no skill {slug!r}"
        rel_base = base.relative_to(self.vault.path)
        items = [(str((rel_base / p.relative_to(base))), None)
                 for p in sorted(base.rglob("*")) if p.is_file()]
        if not items:
            return False, f"no skill {slug!r}"
        self.writer.write_sync(
            items, actor=actor, reason="skill-delete",
            summary=f"{actor}: delete skill {slug}")
        last_used.clear(KIND, slug)
        return True, slug
