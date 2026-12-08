"""Storage-layer queries and commands (storage spec §13, memory spec §9.6).

File bodies are never in state: `vault.read` is the query that fetches
one, `vault.write` the command that edits one — with `expected_hash` so a
stale Monaco buffer cannot clobber an edit that landed while it was open.
"""
from __future__ import annotations

from pydantic import BaseModel

from ..state.registry import HandlerError, Registry
from .index import Index
from .schema import content_hash, parse_frontmatter
from .vault import Vault
from .writer import Conflict, VaultWriter, WriteRefused


class VaultReadParams(BaseModel):
    path: str


class VaultWriteParams(BaseModel):
    path: str
    content: str
    expected_hash: str | None = None   # None = the file must not exist yet


def register(reg: Registry, *, vault: Vault, writer: VaultWriter,
             index: Index | None = None) -> None:

    @reg.query("vault.read", params=VaultReadParams)
    def vault_read(p: VaultReadParams):
        try:
            content = vault.read(p.path)
        except (OSError, UnicodeDecodeError):
            raise HandlerError("not_found", f"{p.path} does not exist")
        meta, _ = parse_frontmatter(content) if p.path.endswith(".md") else ({}, "")
        return {
            "path": p.path,
            "content": content,
            "frontmatter": meta,
            "content_hash": content_hash(content),
            "head": vault.head(),
        }

    @reg.command("vault.write", params=VaultWriteParams)
    def vault_write(p: VaultWriteParams):
        try:
            commit = writer.write_sync(
                [(p.path, p.content)], actor="user", reason="ui-edit",
                expect={p.path: p.expected_hash})
        except Conflict as e:
            raise HandlerError("conflict", str(e))
        except WriteRefused as e:
            raise HandlerError("invalid", str(e))
        except Exception as e:  # validation, lint
            raise HandlerError("invalid", f"{e.__class__.__name__}: {e}")
        return {"commit": commit, "content_hash": content_hash(p.content)}
