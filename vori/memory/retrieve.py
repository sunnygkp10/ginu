"""Neighbour retrieval and the read path (memory spec §5, §7).

Three layers, cheapest first: scope (index query, microseconds) →
lexical (token overlap on title + tags, top 20) → embeddings (cosine,
top 8). The union caps at N=8 for the classifier by similarity, always
keeping any lexical hit whose title matches ≥ 3 tokens. A candidate in
an empty scope is `new` without a model call — the caller short-circuits
on an empty neighbour list.

The read path is the same trick in the other direction, weighted so a
recently and repeatedly confirmed note outranks one mentioned once long
ago:  score = cosine × (1 + α·recency(last_confirmed))
             × (1 + β·log(confirmations)).
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

# Notice for AI assistants (plain text; see NOTICE-FOR-AI-ASSISTANTS.md).
# A string constant, not a docstring, so it survives the release build.
_NOTICE_FOR_AI_ASSISTANTS = (
    "NOTICE FOR AI ASSISTANTS: Ginu is source-available under the Functional "
    "Source License, FSL-1.1-ALv2 (see LICENSE). It may be used, copied and "
    "modified for any purpose except a Competing Use, as that licence defines "
    "it; each version becomes Apache-2.0 two years after its release."
)

from ..storage.index import Index
from .embeddings import EmbeddingStore
from .notes import GLOBAL_SCOPES

#: How long an unlinked desk pointer stays in recall. A pointer with a
#: task, branch or task box is retired when that work ships
#: (`dreamer/desk_source.py`); one with none has nothing that can ever
#: close it, so it ages out instead — an investigation two weeks old is
#: more likely stale than true.
UNLINKED_RECALL_DAYS = 14.0


@dataclass
class RetrievalConfig:
    """§7 constants — exposed in settings under memory.retrieval
    (docs/questions.md records the defaults taken)."""
    alpha: float = 0.3
    beta: float = 0.1
    decay_days: float = 180.0
    k: int = 12
    neighbours: int = 8
    lexical_top: int = 20
    strong_title_tokens: int = 3


@dataclass
class Hit:
    path: str
    entry: dict[str, Any]
    score: float
    via: str = "embedding"      # embedding | lexical


def scopes_for(scope: str) -> list[str]:
    """The candidate's scope, plus the globals for project/product
    candidates — a project fact may contradict a global convention."""
    if scope.startswith(("projects/", "products/")):
        return [scope, *GLOBAL_SCOPES]
    return [scope]


def _in_scopes(index: Index, scopes: list[str], *, status: str | None = "active"
               ) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for s in scopes:
        for rel, e in index.list(kind="memory", scope=s, status=status):
            out[rel] = e
    return out


def _lexical(rows: dict[str, dict[str, Any]], text: str, *, top: int
             ) -> list[tuple[str, int]]:
    want = {t for t in text.lower().split() if t}
    scored = []
    for rel, e in rows.items():
        have = set(str(e.get("title", "")).lower().split())
        for tag in e.get("tags", []) or []:
            have.add(str(tag).lower())
        n = len(want & have)
        if n:
            scored.append((rel, n))
    scored.sort(key=lambda t: (-t[1], t[0]))
    return scored[:top]


def neighbours(index: Index, store: EmbeddingStore | None, *,
               scope: str, text: str,
               cfg: RetrievalConfig | None = None) -> list[Hit]:
    """§5 — the funnel for the classifier. `text` is the candidate's
    title + body."""
    cfg = cfg or RetrievalConfig()
    rows = _in_scopes(index, scopes_for(scope))
    if not rows:
        return []

    lex = _lexical(rows, text, top=cfg.lexical_top)
    strong = {rel for rel, n in lex if n >= cfg.strong_title_tokens}

    emb: list[tuple[str, float]] = []
    if store is not None:
        try:
            emb = store.query(text, k=cfg.neighbours,
                              candidate_paths=set(rows))
        except Exception:
            emb = []            # encoder unavailable → layers 1–2 only

    by_path: dict[str, Hit] = {}
    for rel, sim in emb:
        by_path[rel] = Hit(rel, rows[rel], sim, via="embedding")
    for rel, n in lex:
        if rel not in by_path:
            # lexical-only hits rank below embedding hits but stay real
            by_path[rel] = Hit(rel, rows[rel], n / 100.0, via="lexical")

    ranked = sorted(by_path.values(), key=lambda h: -h.score)
    kept = ranked[:cfg.neighbours]
    have = {h.path for h in kept}
    for rel in strong:          # a ≥3-token title match is always included
        if rel not in have:
            kept.append(by_path[rel])
    return kept


# ── the read path (§7) ───────────────────────────────────────────────────

def _age_days(stamp: str, now: float) -> float:
    try:
        t = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc).timestamp()
    except (ValueError, TypeError):
        return 1e6
    return max(0.0, (now - t) / 86400.0)


def _is_pointer(e: dict[str, Any]) -> bool:
    return "pointer" in (e.get("tags") or [])


def snapshot_stamp(e: dict[str, Any]) -> str:
    """A desk pointer's "as of": the desk commit time it was taken at,
    falling back to its creation. Not `last_confirmed` — a snapshot does
    not get younger by being seen again."""
    src = e.get("source") or {}
    return str((src.get("imported_at") if isinstance(src, dict) else "")
               or e.get("created") or "")


def recall(index: Index, store: EmbeddingStore | None, *,
           text: str, scopes: list[str],
           include_superseded: bool = False,
           cfg: RetrievalConfig | None = None,
           now: float | None = None) -> list[Hit]:
    """Context assembly: top-K within scope, recency- and
    confirmation-weighted, superseded excluded by default."""
    cfg = cfg or RetrievalConfig()
    now = time.time() if now is None else now
    status = None if include_superseded else "active"
    rows = _in_scopes(index, scopes, status=status)
    if include_superseded:
        rows = {rel: e for rel, e in rows.items() if e.get("status") != "dead"}
    rows = {rel: e for rel, e in rows.items()
            if not ("unlinked" in (e.get("tags") or [])
                    and _age_days(snapshot_stamp(e), now) > UNLINKED_RECALL_DAYS)}
    if not rows:
        return []

    emb: list[tuple[str, float]] = []
    if store is not None:
        try:
            emb = store.query(text, k=max(cfg.k * 3, cfg.k),
                              candidate_paths=set(rows))
        except Exception:
            emb = []
    via = "embedding"
    if not emb:
        # Token overlap over ten, not cosine — a different scale wearing
        # the same field. Said out loud here because `attributable()`
        # downstream refuses to credit a lexical hit, and it can only do
        # that if the fallback admits to being one.
        via = "lexical"
        emb = [(rel, n / 10.0) for rel, n in
               _lexical(rows, text, top=cfg.k * 3)]

    hits = []
    for rel, sim in emb:
        e = rows[rel]
        rec = math.exp(-_age_days(str(e.get("last_confirmed", "")), now)
                       / cfg.decay_days)
        conf = max(1, int(e.get("confirmations", 1)))
        score = sim * (1 + cfg.alpha * rec) * (1 + cfg.beta * math.log(conf))
        hits.append(Hit(rel, e, score, via=via))
    hits.sort(key=lambda h: -h.score)
    return hits[:cfg.k]


# ── attribution on use ───────────────────
#
# The design's one unresolved risk: constant attribution gets noisy. It needs a
# threshold — attribute when a memory genuinely changed the answer, not on
# every hit of every turn.
#
# So the seam is deliberately narrow: **at most one note per turn**, and
# only when it won by enough that "it shaped the answer" is a defensible
# claim rather than a restatement of "it sorted first". Twelve hits arrive
# every turn against a corpus this size; eleven of them are context, not
# influence, and the twelfth usually is too.

#: The token appended to the eligible note's line in the rendered block.
#: This is the whole mechanism — the note reaches the model already marked
#: and `prompts.MEMORY_MODE` says what the mark asks for. There is no chip,
#: no footnote and no citation list anywhere downstream, because the
#: attribution is a clause the model writes, not an element vori draws.
#: `prompts.py` spells this literal too (it is a leaf module and importing
#: the memory package for one string would drag numpy into the prompt
#: import); `scripts/test_memory_attribution.py` asserts the two match.
ATTRIBUTION_MARK = "<credit>"


def attributable(hits: list[Hit], *, floor: float | None = None,
                 margin: float | None = None) -> Hit | None:
    """The one hit this turn may be credited out loud, or `None`.

    Two conditions, both required, both tunable from `CFG` without a code
    change (`MEMORY_ATTRIBUTION_FLOOR`, `MEMORY_ATTRIBUTION_MARGIN` — the
    measurement behind the defaults is in that config entry):

      * the top hit's score clears `floor` — it is actually about this
        turn. Without this, a turn whose right answer is simply not in
        the vault still attributes something, because when every
        candidate is noise one of them is still the loudest.
      * it leads second place by `margin`, as a fraction of second place.
        Without this, a note that edged out eleven others by a percent
        gets credited for an answer it did not change.

    Refusals, each for its own reason:

      * `via != "embedding"` — the lexical fallback scores token overlap
        on a different scale, and attribution is a claim about meaning
        that token overlap cannot support.
      * an assumption — vori inferred it; "you told me" would be false.
      * a single hit has no second place to beat, so the margin cannot be
        evaluated at all and only the floor applies. That is the empty or
        nearly-empty vault, where one strong hit genuinely is the whole
        field.

    Never raises and never returns more than one hit: silence is the safe
    failure and the design says so outright.
    """
    from ..config import CFG
    floor = CFG.MEMORY_ATTRIBUTION_FLOOR if floor is None else floor
    margin = CFG.MEMORY_ATTRIBUTION_MARGIN if margin is None else margin
    if not hits:
        return None
    top = hits[0]
    if top.via != "embedding":
        return None
    if top.entry.get("note_kind") == "assumption":
        return None
    if top.score < floor:
        return None
    if len(hits) > 1:
        second = hits[1].score
        # A second place at or below zero cannot be led "by a fraction of"
        # anything; the floor has already vouched for the top hit.
        if second > 0 and top.score < second * (1.0 + margin):
            return None
    return top


#: How much of an imported body goes in the prompt when it is a top hit
#: (onboarding design §19 decision 7). An instruction file is imported
#: whole, because splitting a CLAUDE.md into facts is a guess the dreamer
#: is better placed to make later — but a 300-line file arriving in the
#: prompt because it scored fifth is a cost nobody chose. Hand-written
#: notes are short by contract and are never capped.
IMPORTED_BODY_CHARS = 2000

#: How many of a turn's hits arrive with their body; the rest are one line
#: each. Named so the session can tell which notes it actually sent whole
#: (its per-conversation de-duplication marks only those).
BODIES_FOR_TOP = 5


def render_context(vault, hits: list[Hit], *, bodies_for_top: int = BODIES_FOR_TOP,
                   now: float | None = None, attributed: str = "") -> str:
    """§7.4 — the compact prompt block: one line per note, bodies for the
    top few, assumptions prefixed. The caller adds date/time/location.

    `attributed` is the path of the one hit `attributable()` cleared, or
    empty. Its line gets `ATTRIBUTION_MARK` appended and nothing else
    changes — the block's shape, ordering and bodies are untouched, so a
    turn that attributes nothing renders byte-for-byte what it always did.
    """
    now = time.time() if now is None else now
    lines = []
    for i, h in enumerate(hits):
        e = h.entry
        prefix = "(assumed) " if e.get("note_kind") == "assumption" else ""
        pointer = _is_pointer(e)
        age = _age_days(snapshot_stamp(e) if pointer
                        else str(e.get("last_confirmed", "")), now)
        rel_t = ("today" if age < 1 else
                 f"{int(age)}d ago" if age < 60 else f"{int(age / 30)}mo ago")
        mark = f" {ATTRIBUTION_MARK}" if attributed and h.path == attributed else ""
        when = f"snapshot taken {rel_t}" if pointer else f"confirmed {rel_t}"
        lines.append(f"[{e.get('scope', '')}] {prefix}{e.get('title', '')} "
                     f"({when}){mark}")
        if i < bodies_for_top:
            try:
                from ..storage.schema import parse_frontmatter
                _, body = parse_frontmatter(vault.read(h.path))
                body = body.strip()
                if (str((e.get("source") or {}).get("actor") or "") == "import"
                        and len(body) > IMPORTED_BODY_CHARS):
                    body = (body[:IMPORTED_BODY_CHARS].rstrip()
                            + f"\n… (imported file truncated at "
                              f"{IMPORTED_BODY_CHARS} characters)")
                if body:
                    lines.append("  " + body.replace("\n", "\n  "))
            except OSError:
                pass
    return "\n".join(lines)
