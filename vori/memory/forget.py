"""Deletion — the user can, the dreamer cannot (memory spec §10).

`forget()` removes the file in one commit, drops the vector, and appends
the note's id and title hash to `logs/memory/forgotten.jsonl`. If the
note superseded another, the older note stays superseded — the user
asked to forget, not to revert. Git history retains the content; that is
accepted for v1 (docs/questions.md carries the purge-from-history note).

The shield: extraction checks every candidate against the forgotten log
before proposing, so a forgotten fact re-appearing in logs is not
re-extracted the next morning — the failure mode this file exists to
prevent.
"""
from __future__ import annotations

import hashlib
import json

from ..storage import logs
from ..storage.index import Index
from ..storage.schema import parse_frontmatter, utcnow
from ..storage.vault import Vault
from ..storage.writer import VaultWriter
from .embeddings import EmbeddingStore

_LOG = "memory/forgotten.jsonl"


class NotFound(KeyError):
    pass


def _title_hash(title: str) -> str:
    norm = " ".join(title.lower().split())
    return hashlib.sha256(norm.encode()).hexdigest()[:16]


def resolve(index: Index, *, note_id: str | None = None,
            path: str | None = None) -> str:
    """id or path → vault path."""
    if path is not None:
        if index.get(path) is None:
            raise NotFound(path)
        return path
    for rel, e in index.list(kind="memory"):
        if e.get("id") == note_id:
            return rel
    raise NotFound(note_id or "")


def forget(*, vault: Vault, index: Index, writer: VaultWriter,
           store: EmbeddingStore | None = None,
           note_id: str | None = None, path: str | None = None) -> str:
    rel = resolve(index, note_id=note_id, path=path)
    meta, _ = parse_frontmatter(vault.read(rel))
    commit = writer.write_sync([(rel, None)], actor="user", reason="forget",
                               summary=f"user: forget {rel}")
    if store is not None:
        try:
            store.drop(rel)
        except Exception:
            pass
    logs.append(_LOG, {"id": str(meta.get("id", "")),
                       "title_hash": _title_hash(str(meta.get("title", ""))),
                       "at": utcnow()})
    return commit


def is_forgotten(title: str) -> bool:
    """The extraction shield (§10): a candidate whose normalised title
    matches a forgotten note's is skipped, never re-proposed."""
    want = _title_hash(title)
    for line in logs.tail(_LOG, 10000):
        try:
            if json.loads(line).get("title_hash") == want:
                return True
        except json.JSONDecodeError:
            continue
    return False
