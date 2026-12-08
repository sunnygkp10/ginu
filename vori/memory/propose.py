"""propose() — the §4.1 write path: reconcile, not write.

    propose(candidate) → neighbours → classify → plan → VaultWriter
    → re-embed touched notes → reconcile record → announce

Runs in tens of milliseconds excluding the classify call; an empty scope
skips the model entirely. Every reconcile appends one line to
`logs/memory/reconcile.jsonl` — that is how drift gets debugged.
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from typing import Callable

from ..storage import logs
from ..storage.index import Index
from ..storage.schema import parse_frontmatter
from ..storage.vault import Vault
from ..storage.writer import VaultWriter
from . import announce
from .classify import ClassifyResult, NeighbourDoc, Verdict, classify
from .embeddings import EmbeddingStore
from .notes import Note, embed_text
from .plan import plan
from .retrieve import RetrievalConfig, neighbours as find_neighbours


@dataclass
class ProposeResult:
    verdict: str
    target: str | None
    commit: str
    primary_path: str
    cache_hit: bool
    unreconciled: bool
    reason: str | None = None


def neighbour_docs(candidate: Note, *, vault: Vault, index: Index,
                   store: EmbeddingStore | None,
                   cfg: RetrievalConfig | None = None,
                   exclude: str = "",
                   ) -> tuple[list[NeighbourDoc], dict[str, tuple[str, str]]]:
    """`(docs, targets)` — what the classifier sees for `candidate`, and
    note id → (path, raw content) for every neighbour a verdict may name.

    `exclude` is a note id left out: a note already in the vault being
    reclassified (dreamer hygiene) is always its own nearest neighbour,
    and "a duplicate of itself" is not a verdict.
    """
    hits = find_neighbours(index, store, scope=candidate.meta.scope,
                           text=embed_text(candidate), cfg=cfg)

    docs: list[NeighbourDoc] = []
    targets: dict[str, tuple[str, str]] = {}
    for h in hits:
        try:
            content = vault.read(h.path)
        except OSError:
            continue
        meta, body = parse_frontmatter(content)
        nid = str(meta.get("id", ""))
        if not nid or nid == exclude:
            continue
        docs.append(NeighbourDoc(
            id=nid, title=str(meta.get("title", "")),
            kind=str(meta.get("kind", "fact")),
            status=str(meta.get("status", "active")),
            last_confirmed=str(meta.get("last_confirmed", "")),
            confirmations=int(meta.get("confirmations", 1)),
            body=body, content_hash=str(h.entry.get("content_hash", ""))))
        targets[nid] = (h.path, content)
    return docs, targets


def propose(candidate: Note, *, vault: Vault, index: Index,
            writer: VaultWriter, store: EmbeddingStore | None,
            model: Callable[[str], str],
            cfg: RetrievalConfig | None = None) -> ProposeResult:
    t0 = time.monotonic()

    docs, targets = neighbour_docs(candidate, vault=vault, index=index,
                                   store=store, cfg=cfg)

    if not docs:
        # zero notes in scope → new, no model call (§5)
        result = ClassifyResult(Verdict(verdict="new"), cache_hit=False)
    else:
        result = classify(candidate, docs, model=model)

    pr = plan(candidate, result.verdict, targets=targets,
              unreconciled=result.fell_back)
    commit = writer.write_sync(pr.mutation,
                               actor=candidate.meta.source.actor,
                               source=candidate.meta.source.ref,
                               reason=pr.reason, summary=pr.summary,
                               expect=pr.expect)
    touched = [p for p, _ in pr.mutation]
    if store is not None:
        try:
            store.reembed(touched)
        except Exception:
            pass                # the startup sweep catches a failed hook

    logs.append("memory/reconcile.jsonl", {
        "candidate_hash": hashlib.sha256(candidate.render().encode()).hexdigest()[:16],
        "neighbour_ids": [d.id for d in docs],
        "verdict": result.verdict.verdict,
        "target": result.verdict.target,
        "commit": commit,
        "classify_ms": round((time.monotonic() - t0) * 1000, 1),
        "cache_hit": result.cache_hit,
        #: the classifier never answered; `verdict` is the stand-in `new`
        "fell_back": result.fell_back,
    })
    # §4.2 — the write becomes visible here, at the one chokepoint every
    # write already passes through, rather than at each of the callers.
    # A refinement's title is the note that was refined, not the candidate
    # that refined it: what the user is being shown is which memory moved.
    title = candidate.meta.title
    if result.verdict.verdict == "refinement":
        for d in docs:
            if d.id == result.verdict.target:
                title = d.title
                break
    announce.written(verdict=result.verdict.verdict, title=title,
                     actor=candidate.meta.source.actor)
    return ProposeResult(verdict=result.verdict.verdict,
                         target=result.verdict.target,
                         commit=commit, primary_path=pr.primary_path,
                         cache_hit=result.cache_hit,
                         unreconciled=pr.unreconciled,
                         reason=result.verdict.reason)
