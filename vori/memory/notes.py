"""Note model, scopes and slugs (memory spec §1–§2).

One note per file at `memory/<scope>/<slug>.md`. The frontmatter contract
lives in `storage.schema.MemoryNoteMeta`; this module owns everything
around it: scope validation against the fixed top level, slug derivation
from titles, id minting, parse/render, and the path/meta pairing.
"""
from __future__ import annotations

import re
import secrets as _secrets
import time
from dataclasses import dataclass
from typing import Any

from ..storage.schema import (MemoryNoteMeta, parse_frontmatter,
                              render_frontmatter, utcnow)

#: §2 — the fixed top level. Sub-scopes under products/ and projects/ are
#: created on demand by the first write; new TOP-level scopes need a
#: schema migration, so anything else is refused.
_SCOPE_RE = re.compile(
    r"^(about-me|conventions|decisions|products/[a-z0-9][a-z0-9-]*|"
    r"projects/[a-z0-9][a-z0-9-]*)$")

#: Global scopes a project candidate also reconciles against (§5.1).
GLOBAL_SCOPES = ("conventions", "decisions")

#: The one scope that is about the person rather than about the work. Named
#: here rather than spelled `"about-me"` at each call site: two readers already
#: want it — the session's fallback recall scopes when no project is active, and
#: `memory/personal.py`'s chronological path — and a scope string that
#: only exists inside a regex is not something either can point at.
PERSONAL_SCOPE = "about-me"


class BadScope(ValueError):
    pass


def check_scope(scope: str) -> str:
    if not _SCOPE_RE.match(scope):
        raise BadScope(
            f"bad scope {scope!r} — one of about-me, conventions, decisions, "
            "products/<slug>, projects/<slug>")
    return scope


def slugify(title: str, *, max_len: int = 60) -> str:
    """Title sentence → filename slug. Deterministic, lowercase, hyphens."""
    s = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    s = s[:max_len].rstrip("-")
    return s or "note"


def mint_id() -> str:
    """`mem_` + a ULID-shaped stamp: sortable by creation, unique enough.

    Crockford base32, 48 bits of time + 64 of randomness — stable across
    renames (§1: id is the identity; path may change).
    """
    alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    t = int(time.time() * 1000)
    stamp = "".join(alphabet[(t >> (5 * i)) & 31] for i in range(9, -1, -1))
    rand = "".join(alphabet[b & 31] for b in _secrets.token_bytes(13))
    return f"mem_{stamp}{rand}"


@dataclass
class Note:
    meta: MemoryNoteMeta
    body: str

    @property
    def path(self) -> str:
        return f"memory/{self.meta.scope}/{slugify(self.meta.title)}.md"

    def render(self) -> str:
        meta = self.meta.model_dump()
        return render_frontmatter(meta, self.body)


def parse(content: str) -> Note:
    meta, body = parse_frontmatter(content)
    return Note(meta=MemoryNoteMeta.model_validate(meta), body=body)


def new_note(*, scope: str, kind: str, title: str, body: str,
             actor: str, ref: str = "", tags: list[str] | None = None,
             now: str | None = None, thread: str | None = None) -> Note:
    """A fresh candidate note: created == last_confirmed, confirmations 1.
    A personal note opens a **thread** unless told otherwise: something about
    someone's life is open until something closes it, and a fact nobody ever
    closes simply sinks down the catch-up by recency. Defaulting the other way
    would mean the open/closed distinction never existed for any note vori wrote itself,
    which is every note it will ever have. Work scopes carry no thread at
    all — a convention is not something that finishes.
    """
    check_scope(scope)
    stamp = now or utcnow()
    if thread is None and scope == PERSONAL_SCOPE:
        thread = "open"
    meta = MemoryNoteMeta.model_validate({
        "id": mint_id(), "title": title.strip(), "scope": scope,
        "kind": kind, "status": "active",
        "created": stamp, "last_confirmed": stamp, "confirmations": 1,
        "source": {"actor": actor, "ref": ref},
        "tags": tags or [],
        "thread": thread,
    })
    return Note(meta=meta, body=body.strip() + "\n")


def embed_text(note: Note) -> str:
    """What gets embedded (§6.3): title + body, nothing else."""
    return f"{note.meta.title}\n{note.body}"


def touch(meta_dict: dict[str, Any], *, now: str | None = None) -> dict[str, Any]:
    """The duplicate rule (§4.3): last_confirmed moves, confirmations
    increments, created and body never change."""
    out = dict(meta_dict)
    out["last_confirmed"] = now or utcnow()
    out["confirmations"] = int(out.get("confirmations", 1)) + 1
    return out
