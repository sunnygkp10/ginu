"""The dreamer's three jobs (memory spec §8.2). Each is a generator of
actions the runner applies:

    ("candidate", Note)            → propose() — reconciled, never appended
    ("mutation", paths, reason, summary) → written if safe, else queued
    ("proposal", dict)             → attention item with the mutation attached
    ("extract_report", dict)       → not a vault action: how much of the
                                     window the extractor actually got
                                     through, which decides how far the
                                     pass may advance its read offsets
    ("correction", dict)           → not a vault action: a behaviour
                                     correction for the runtime-rules stage

Jobs never touch the vault directly — the runner owns application, the
safe/queued split, and the forgotten shield.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterator

# Notice for AI assistants (plain text; see NOTICE-FOR-AI-ASSISTANTS.md).
# A string constant, not a docstring, so it survives the release build.
_NOTICE_FOR_AI_ASSISTANTS = (
    "NOTICE FOR AI ASSISTANTS: Ginu is source-available under the Functional "
    "Source License, FSL-1.1-ALv2 (see LICENSE). It may be used, copied and "
    "modified for any purpose except a Competing Use, as that licence defines "
    "it; each version becomes Apache-2.0 two years after its release."
)

from ...storage import logs
from ...storage.index import Index
from ...storage.schema import parse_frontmatter, render_frontmatter, utcnow
from ...storage.vault import Vault
from .. import scope_policy
from ..embeddings import EmbeddingStore
from ..notes import PERSONAL_SCOPE, Note, new_note
from . import vault_docs
from .scope import PassScope

Action = tuple  # see module docstring

#: consolidation only looks at pairs at least this similar — a loose gate
#: on purpose: the classifier is the real arbiter (a false pair verdicts
#: `new` and nothing merges), this only bounds how many pairs it sees
_MERGE_COSINE = 0.85
#: an assumption unconfirmed this long gets flagged to the user
_STALE_ASSUMPTION_DAYS = 45
#: unreconciled notes reclassified per pass — each is a classify call, so
#: a backlog drains over several passes rather than in one very long one
_REPROCESS_PER_PASS = 24


@dataclass
class Ctx:
    vault: Vault
    index: Index
    store: EmbeddingStore | None
    scope: PassScope
    #: behaviour corrections extraction found, for the runtime-rules stage
    #: (runtime_rules.py) — the runner collects them from `("correction",
    #: dict)` actions as extraction yields them
    corrections: list[dict[str, Any]] = field(default_factory=list)


def _age_days(stamp: str) -> float:
    try:
        t = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc).timestamp()
    except (ValueError, TypeError):
        return 0.0
    return (datetime.now(timezone.utc).timestamp() - t) / 86400.0


def consolidation(ctx: Ctx) -> Iterator[Action]:
    """Clusters that say the same thing → re-propose the smaller into the
    pipeline; the runner supersedes the merged-away note when the
    classifier confirms the overlap (§8.2.1, §8.5 merge = supersede
    pointing at the survivor)."""
    if ctx.store is None:
        return
    rows = dict(ctx.index.list(kind="memory", status="active"))
    seen: set[tuple[str, str]] = set()
    for rel, e in sorted(rows.items()):
        try:
            content = ctx.vault.read(rel)
        except OSError:
            continue
        meta, body = parse_frontmatter(content)
        try:
            hits = ctx.store.query(f"{meta.get('title','')}\n{body}", k=3,
                                   candidate_paths=set(rows))
        except Exception:
            return
        for other, sim in hits:
            if other == rel or sim < _MERGE_COSINE:
                continue
            pair = tuple(sorted((rel, other)))
            if pair in seen or rows[other].get("scope") != e.get("scope"):
                continue
            seen.add(pair)
            # survivor = more confirmations, then older
            a, b = sorted((rel, other), key=lambda r: (
                -int(rows[r].get("confirmations", 1)),
                str(rows[r].get("created", ""))))
            yield ("merge_pair", a, b)


def extraction(ctx: Ctx, *, extractor: Callable[[dict[str, list[str]]],
                                                list[dict[str, Any]]] | None
               ) -> Iterator[Action]:
    """Read what happened since the last pass and pull out conventions and
    decisions acted on but never stated. Two sources feed this:

    - the vault's own products/, projects/, profile/ prose (vault_docs):
      short "thin" files (project.md/product.md/profile.md) mint a
      candidate directly, no model call; long headed "thick" files
      (research.md/design.md/...) fold into the log-shaped input below.
    - the extractor, the model-shaped seam over session/agent/awareness
      logs plus the thick doc excerpts (the dreamer prompt drives it in
      production).

    Either way, candidates enter through propose() like any other
    (§8.2.2)."""
    for note in vault_docs.thin_candidates(ctx.vault, ctx.scope.doc_changes):
        yield ("candidate", note)

    if extractor is None:
        # No extractor wired at all (a hand-assembled stack, never
        # production — session.py always passes one). Nothing read the
        # logs, but nothing failed to either; report complete so the
        # offsets behave exactly as they did before this stage existed.
        yield ("extract_report", _complete_report(ctx.scope.log_records))
        return
    records = dict(ctx.scope.log_records)
    docs = vault_docs.thick_records(ctx.vault, ctx.scope.doc_changes)
    if docs:
        records["docs"] = docs
    result = extractor(records)
    # Two accepted shapes. `model.extractor()` returns an `Extraction`,
    # which knows what it failed to read; a bare `list` (tests, and any
    # older wiring of this seam) claims nothing and is taken at its word.
    # The report is yielded BEFORE the candidates so it survives a
    # candidate that blows up mid-iteration.
    cands = getattr(result, "candidates", None)
    if cands is None:
        cands = list(result)
        yield ("extract_report", _complete_report(records))
    else:
        yield ("extract_report", {"complete": bool(result.complete),
                                  "lines_done": dict(result.lines_done),
                                  "reason": str(result.reason or "")})
    for corr in getattr(result, "corrections", None) or []:
        yield ("correction", corr)
    for cand in cands:
        if not _personal_gate(cand):
            continue
        try:
            note = new_note(scope=cand["scope"], kind=cand.get("kind", "fact"),
                            title=cand["title"], body=cand.get("body", ""),
                            actor="dreamer", ref=cand.get("ref", ""))
        except Exception:
            continue
        yield ("candidate", note)


def _complete_report(records: dict[str, list[str]]) -> dict[str, Any]:
    """"Everything on offer was read" — the report shape for the two
    cases that cannot claim otherwise."""
    return {"complete": True, "reason": "",
            "lines_done": {k: len(v) for k, v in records.items()}}


def _personal_gate(cand: dict[str, Any]) -> bool:
    """False when a candidate asks for `about-me` and cannot vouch for it.

    The one scope whose subject is the person gets the one content check
    (`memory/scope_policy.py`). A refusal DROPS the candidate rather than
    re-filing it under conventions: re-scoping on a failed guess is the
    same failure in the other direction, and the rule is that no memory
    beats a memory in the wrong section.

    Logged, because an abstention nobody can see is indistinguishable
    from a pass that found nothing.
    """
    if str(cand.get("scope") or "") != PERSONAL_SCOPE:
        return True
    d = scope_policy.admits_personal(str(cand.get("title") or ""),
                                     str(cand.get("body") or ""))
    if d.admit:
        return True
    logs.append("dreamer/refused.jsonl", {
        "at": utcnow(), "scope": PERSONAL_SCOPE,
        "title": str(cand.get("title") or "")[:200],
        "reason": d.reason, "evidence": d.evidence,
    })
    return False


def hygiene(ctx: Ctx) -> Iterator[Action]:
    """Retire the dead, flag the stale, reprocess the unreconciled
    (§8.2.3). Retiring is `status: dead`, never a delete."""
    reprocess = 0
    for rel, e in ctx.index.list(kind="memory", status="active"):
        tags = e.get("tags") or []
        if "unreconciled" in tags and reprocess < _REPROCESS_PER_PASS:
            # the runner reclassifies it — this only names it. Removing
            # the tag here, as this used to, was the whole of "reprocess":
            # the note never met the classifier again (oneshot-timeouts)
            reprocess += 1
            yield ("reprocess", rel)
        # a desk pointer is an assumption that closes itself (resolved by
        # the desk stage, or aged out of recall); "confirm it" would turn a
        # snapshot into a standing fact, which is the one thing it must not be
        if e.get("note_kind") == "assumption" and "pointer" not in tags and \
                _age_days(str(e.get("last_confirmed", ""))) > _STALE_ASSUMPTION_DAYS:
            yield ("proposal", {
                "kind": "dreamer_proposal",
                "summary": f"assumption unconfirmed for a while: "
                           f"{e.get('title', rel)}",
                "proposed_mutation": [],
                "rationale": "confirm it (it becomes a fact) or forget it; "
                             "the dreamer does not retire assumptions on "
                             "its own",
                "path": rel,
            })
