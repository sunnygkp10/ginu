"""Verdict → mutation (memory spec §4.3) — the deterministic part.

Given a verdict, the mutation is fixed code, no judgement. vori decides
*what* to remember; this table decides *where it goes and what it
displaces*. The loop never edits an existing note directly.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..storage.schema import (MemoryNoteMeta, content_hash, parse_frontmatter,
                              render_frontmatter, utcnow)
from .classify import Verdict
from .notes import Note, touch


@dataclass
class PlanResult:
    mutation: list[tuple[str, str | None]]
    reason: str                 # the Vori-Reason code
    summary: str
    primary_path: str           # the note the caller points at afterwards
    expect: dict[str, str | None] = field(default_factory=dict)  # write_sync precondition (M1)
    unreconciled: bool = False


def plan(candidate: Note, verdict: Verdict, *,
         targets: dict[str, tuple[str, str]],
         now: str | None = None,
         unreconciled: bool = False) -> PlanResult:
    """`targets` maps note id → (vault path, raw content) for every
    neighbour the verdict may name."""
    stamp = now or utcnow()

    if verdict.verdict == "new":
        note = candidate
        if unreconciled and "unreconciled" not in note.meta.tags:
            meta = note.meta.model_dump()
            meta["tags"] = [*meta["tags"], "unreconciled"]
            note = Note(meta=MemoryNoteMeta.model_validate(meta), body=note.body)
        return PlanResult(
            mutation=[(note.path, note.render())],
            reason="memory-new",
            summary=f"{note.meta.source.actor}: remember {note.path}",
            primary_path=note.path,
            expect={note.path: None},
            unreconciled=unreconciled)

    path, content = targets[verdict.target or ""]
    meta_d, body = parse_frontmatter(content)

    if verdict.verdict == "duplicate":
        # do not drop it: the re-assertion is signal (§4.3)
        meta_d = touch(meta_d, now=stamp)
        return PlanResult(
            mutation=[(path, render_frontmatter(meta_d, body))],
            reason="memory-confirm",
            summary=f"{candidate.meta.source.actor}: confirm {path}",
            primary_path=path,
            expect={path: content_hash(content)})

    if verdict.verdict == "refinement":
        meta_d = touch(meta_d, now=stamp)
        meta_d["source"] = candidate.meta.source.model_dump()
        return PlanResult(
            mutation=[(path, render_frontmatter(meta_d, verdict.merged_body or body))],
            reason="memory-refine",
            summary=f"{candidate.meta.source.actor}: refine {path}",
            primary_path=path,
            expect={path: content_hash(content)})

    # contradiction — supersede with pointers both ways, one commit (§4.3)
    new_meta = candidate.meta.model_dump()
    new_meta["supersedes"] = meta_d.get("id")
    new_meta["created"] = new_meta["last_confirmed"] = stamp
    new_note = Note(meta=MemoryNoteMeta.model_validate(new_meta),
                    body=candidate.body)
    meta_d = dict(meta_d)
    meta_d["status"] = "superseded"
    meta_d["superseded_by"] = new_note.meta.id
    return PlanResult(
        mutation=[(path, render_frontmatter(meta_d, body)),
                  (new_note.path, new_note.render())],
        reason="memory-supersede",
        summary=f"{candidate.meta.source.actor}: supersede {path} with {new_note.path}",
        primary_path=new_note.path,
        expect={path: content_hash(content), new_note.path: None})
