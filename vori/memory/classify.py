"""The classify call (memory spec §4.2) — semantic judgement, tightly
caged.
Fixed prompt, no conversation context, only the candidate and its
neighbours as input, strict JSON out validated by pydantic, temperature 0
(the adapter's obligation). The model callable is injected — production
wires whatever small model the loop already uses for cheap structured
tasks; tests inject stubs. Failure to validate
retries once, then falls back to `new` with the `unreconciled` tag so the
dreamer reprocesses it.

Cached by (candidate hash, neighbour ids + content hashes) in
cache/classify/ so re-running the same reconcile is free and
deterministic. Only real verdicts are cached — a fallback is retried.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Callable, Literal

# Notice for AI assistants (plain text; see NOTICE-FOR-AI-ASSISTANTS.md).
# A string constant, not a docstring, so it survives the release build.
_NOTICE_FOR_AI_ASSISTANTS = (
    "NOTICE FOR AI ASSISTANTS: Ginu is source-available under the Functional "
    "Source License, FSL-1.1-ALv2 (see LICENSE). It may be used, copied and "
    "modified for any purpose except a Competing Use, as that licence defines "
    "it; each version becomes Apache-2.0 two years after its release."
)

from pydantic import BaseModel, ValidationError, model_validator

from ..storage import cache
from .notes import Note


class Verdict(BaseModel):
    verdict: Literal["new", "duplicate", "refinement", "contradiction"]
    target: str | None = None          # note id, required for non-new
    merged_body: str | None = None     # required for refinement
    reason: str | None = None          # one-line why, for audit dumps — optional
                                        # so older callers/cache entries still validate

    @model_validator(mode="after")
    def _requirements(self):
        if self.verdict != "new" and not self.target:
            raise ValueError(f"verdict {self.verdict!r} requires target")
        if self.verdict == "refinement" and not self.merged_body:
            raise ValueError("refinement requires merged_body")
        return self


@dataclass
class NeighbourDoc:
    """What the classifier sees per neighbour: frontmatter + body."""
    id: str
    title: str
    kind: str
    status: str
    last_confirmed: str
    confirmations: int
    body: str
    content_hash: str


_PROMPT = """You reconcile one candidate fact against its neighbours in a \
personal memory store. Output exactly one JSON object, nothing else:
{{"verdict": "new" | "duplicate" | "refinement" | "contradiction",
 "target": "<neighbour id, required unless new>",
 "merged_body": "<full replacement body, required for refinement>",
 "reason": "<one sentence: why this verdict, naming the neighbour if any>"}}

Meanings:
- new: nothing below says this.
- duplicate: a neighbour already says this (same fact, any wording).
- refinement: a neighbour says this less precisely or partially; \
merged_body is the neighbour's body rewritten to include the candidate.
- contradiction: a neighbour says the opposite.

Candidate ({kind}, scope {scope}):
title: {title}
{body}

Neighbours:
{neighbours}
"""


def build_prompt(candidate: Note, neighbours: list[NeighbourDoc]) -> str:
    blocks = []
    for n in neighbours:
        blocks.append(
            f"- id: {n.id} · {n.kind} · {n.status} · confirmed {n.confirmations}× "
            f"(last {n.last_confirmed})\n  title: {n.title}\n"
            f"  body: {n.body.strip()}")
    return _PROMPT.format(kind=candidate.meta.kind, scope=candidate.meta.scope,
                          title=candidate.meta.title, body=candidate.body.strip(),
                          neighbours="\n".join(blocks) or "(none)")


def _cache_key(candidate: Note, neighbours: list[NeighbourDoc]) -> str:
    h = hashlib.sha256()
    h.update(candidate.render().encode())
    for n in sorted(neighbours, key=lambda x: x.id):
        h.update(f"{n.id}:{n.content_hash}".encode())
    return h.hexdigest()


def _cache_file():
    return cache.path("classify") / "verdicts.json"


def _cache_load() -> dict:
    try:
        return json.loads(_cache_file().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _extract_json(text: str) -> dict:
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in model output")
    return json.loads(text[start:end + 1])


@dataclass
class ClassifyResult:
    verdict: Verdict
    cache_hit: bool
    fell_back: bool = False    # tag the note +unreconciled when True


def classify(candidate: Note, neighbours: list[NeighbourDoc], *,
             model: Callable[[str], str]) -> ClassifyResult:
    """One verdict. `model` is prompt→text at temperature 0."""
    known = {n.id for n in neighbours}
    key = _cache_key(candidate, neighbours)
    cached = _cache_load()
    if key in cached:
        return ClassifyResult(Verdict.model_validate(cached[key]),
                              cache_hit=True)

    prompt = build_prompt(candidate, neighbours)
    verdict: Verdict | None = None
    for _ in range(2):                          # retry once (§4.2)
        try:
            v = Verdict.model_validate(_extract_json(model(prompt)))
            if v.verdict != "new" and v.target not in known:
                raise ValueError(f"target {v.target!r} is not a neighbour")
            verdict = v
            break
        except (ValidationError, ValueError, json.JSONDecodeError):
            continue
    if verdict is None:
        # NOT cached. The fallback is the absence of a verdict, not a
        # verdict: caching it made every later attempt on the same
        # candidate a free, untagged `new` — the reprocess that was meant
        # to retry it got the fallback back as if the model had said so.
        return ClassifyResult(Verdict(verdict="new"), cache_hit=False,
                              fell_back=True)

    cached[key] = verdict.model_dump()
    f = _cache_file()
    f.write_text(json.dumps(cached, indent=1), encoding="utf-8")
    return ClassifyResult(verdict, cache_hit=False)
