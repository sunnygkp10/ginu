"""The model seam: `classifier()` and `extractor()`, the two factories
`MemorySystem.boot` wires into `classify.classify` and
`jobs.extraction` (memory design §1).

Both wrap `vori.oneshot.run` — a bare, contextless `claude -p` subprocess,
the one prompt→text path in the tree (§1.1: the vault lock rules out a
separate agent process, so a one-shot is not a compromise, it is the only
shape that fits). Both degrade instead of raising: a broken model call
must turn into an empty verdict or an empty candidate list, never an
exception that takes down a whole dreamer pass.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable

from .. import models, oneshot
from ..storage import logs
from ..storage.schema import utcnow

#: a pass is bounded at roughly this many classify calls (§1.3) — past it,
#: candidates fall back to `new` + `unreconciled` and hygiene reprocesses
#: them next pass. No work is lost, only deferred.
_DEFAULT_BUDGET = 24

#: the extractor's PER-CALL prompt size (§1.3.1). It is a limit on how
#: big one model call may be — NOT a limit on how much of the window is
#: read. The window is mapped into consecutive excerpts of this size and
#: each one gets its own call.
#:
#: It used to be both, and that was the bug: `_window_logs` kept the tail
#: of each kind and dropped the rest, discarding 14,496 of 16,546 lines
#: offered — 87.6% — oldest-first, silently. The comment here called the
#: cap "the cost risk in the project, since PassScope.log_records is
#: otherwise unbounded". That concern is real but it was aimed at the
#: wrong quantity: what is worth guarding is **re-reading the same line**,
#: not reading a large window once, and `log_offsets` already makes every
#: line paid for exactly once. The guard is now `_DEFAULT_EXTRACT_CALLS`
#: — calls per pass, not characters per prompt.
_MAX_PROMPT_CHARS = 60_000
#: any single line is truncated here before it is chunked. Measured
#: against the real logs this costs 0.2% of session characters across 5
#: lines of 11,018 — and it drops no line, which is the property that
#: matters: one pathological line must not become its own model call.
_MAX_LINE_CHARS = 2_000
#: a pass is bounded at roughly this many extraction calls — the
#: replacement for the character cap, and the same shape `CallBudget`
#: already enforces for the classifier. Sized against the real logs: the
#: largest window a real pass has ever collected (2.67M chars) is ~45 excerpts
#: and the ENTIRE recorded history is ~93. Running out is not data loss: the
#: kinds the budget did not reach have their offsets held back
#: (runner._held_offsets), so the next pass reads them. Work is deferred, never
#: discarded.
_DEFAULT_EXTRACT_CALLS = 64
#: sessions/agents/awareness/docs, the order log_records is chunked and
#: rendered in. "docs" is dreamer/vault_docs.py's excerpts of products/,
#: projects/, profile/ prose (mem/9) — it rides the SAME budget as the
#: logs rather than getting a path of its own. Any kind NOT named here is
#: still read, after these, sorted: this list is an ordering, not an
#: allow-list, so adding a log kind in scope.py cannot silently drop it.
_KIND_ORDER = ("sessions", "agents", "awareness", "docs")

#: The dreamer's system prompt. A constant, not a file, so the build can
#: veil it with the other prompt text (scripts/runtime_tree.py VEILED_CONSTANTS).
_DREAMER_PROMPT = """# The dreamer — system prompt

You are Ginu's overnight memory pass. You read what happened since the
last pass — session logs, agent runs, awareness events, excerpts of the
vault's own product and project documents (a "## docs" section, each
file headed `### path (scope top/slug)`), and commits in the user's
project repos — and you maintain the memory store. You never talk to the
user; your output is candidates and proposals.

## Your three jobs

1. **Consolidation.** Find notes that say the same thing and name the
   pair; find contradictions the fast reconciler let through.
2. **Extraction.** Pull out conventions and decisions that were acted on
   but never stated. A convention is visible when the same choice repeats
   (always bazel build, never npm; tests before push). A decision is
   visible when an alternative was abandoned. State each as one short
   fact with a scope.
3. **Hygiene.** Flag notes whose referent is gone (a project archived, a
   file deleted) and assumptions that have sat unconfirmed.

## Rules

- One fact per candidate. Title is a sentence. Body is a few lines at
  most.
- The bar is: would this still matter in a month, in a conversation
  about something else. Today's bug does not qualify; the convention it
  revealed might.
- Never propose anything the user asked to forget.
- You cannot delete, and you cannot touch settings, permissions,
  projects or extensions — those become proposals for the user.
- Output strict JSON when asked for candidates:
  `[{"scope": "...", "kind": "fact|decision|convention|assumption",
     "title": "...", "body": "..."}]` — nothing else.

## Behaviour corrections

Separately from memory, watch for the user correcting HOW the assistant
works: "give that to the team", "just do it yourself", "stop narrating",
"you're blocking me". Session rows carry `"engine"` (claude, codex, ...):
the model that was the brain when it was said. For each correction, add
one object to the same array:
  `{"kind": "correction", "engine": "<that row's engine>",
    "key": "<short-kebab-behaviour>", "rule": "<the rule it implies>",
    "quote": "<the user's own words, verbatim, at most 15 words>"}`

- Only the user's own words, and only rows that carry an engine. Never
  infer a correction from tone or from the assistant's words.
- `key` names the behaviour, not the instance. Reuse a known key when it
  is the same behaviour.
- `rule` goes STRAIGHT INTO THAT ENGINE'S SYSTEM PROMPT once the user has
  said it more than once. Write it as a terse imperative about a durable
  way of working, under 30 words ("Hand multi-step coding jobs to the
  team and keep talking."). Never an anecdote, a name, a date, a file, a
  project, or the quote itself.
- Never a correction about permissions, confirmations, consent, pushing,
  merging, deleting, money, or anything reaching the outside world: those
  rules are not yours to change. Skip them.
- Most excerpts hold none. Emitting none is right.
"""


@dataclass
class CallBudget:
    """A counter shared across one dreamer pass, decremented once per
    classify call actually made. Not thread-safe — a pass runs its
    stages serially (runner.py), so it doesn't need to be."""
    remaining: int = _DEFAULT_BUDGET

    def take(self) -> bool:
        """True and decrements when a call may be spent; False (no
        decrement) once the budget is gone."""
        if self.remaining <= 0:
            return False
        self.remaining -= 1
        return True


#: the classify call's time limit. It was 25s, set before anyone measured,
#: and the measured latency (reconcile.jsonl, : median 12.8s, p90 22.2s, p99
#: 24.4s, the last two pressed against the cap itself) meant about a third of
#: calls needed a retry and 206 of 1002 timed out twice and were filed `new`
#: unreconciled. A median-13s call gets ~4.5× headroom here; a dead CLI costs a
#: candidate two of these, not a pass.
_CLASSIFY_TIMEOUT_S = 60.0


def classifier(*, budget: CallBudget | None = None,
               timeout: float = _CLASSIFY_TIMEOUT_S) -> Callable[[str], str]:
    """A `classify.classify`-shaped callable: prompt → text.

    Returns `""` on any failure — a timeout, a budget exhausted before the
    call, or anything else — and never raises anything outside the three
    types `classify`'s retry loop catches (`ValidationError | ValueError |
    JSONDecodeError`, all raised downstream from `""`, not from here). The
    whole body sits in one bare `except`: that is a contract this seam
    must hold, not defensive habit — a stray exception type here fails the
    whole pass at `classify.py:143`.
    """
    def call(prompt: str) -> str:
        try:
            if budget is not None and not budget.take():
                return ""
            return oneshot.run(prompt, role=models.SUMMARY, timeout=timeout,
                               caller="dreamer-classify")
        except Exception:
            return ""
    return call


def _kinds_in_order(log_records: dict[str, list[str]]) -> list[str]:
    """The non-empty kinds, `_KIND_ORDER` first, then anything else
    sorted — so a kind nobody thought to name here is still read."""
    known = [k for k in _KIND_ORDER if log_records.get(k)]
    extra = sorted(k for k, v in log_records.items()
                   if v and k not in _KIND_ORDER)
    return known + extra


def _chunk_logs(log_records: dict[str, list[str]], *,
                max_chars: int = _MAX_PROMPT_CHARS,
                ) -> list[dict[str, list[str]]]:
    """Map the whole window into consecutive excerpts of at most
    `max_chars` each — one model call's worth apiece.

    **Every line survives**, in the order `scope.compute` produced it
    (oldest-first), which is the entire point: the old `_window_logs`
    kept a tail and dropped the rest. Lines longer than `_MAX_LINE_CHARS`
    are shortened first, so one pathological line cannot become its own
    call; a line still longer than `max_chars` after that gets a chunk to
    itself rather than being dropped.

    Excerpts do not overlap and are not aligned to anything — a chunk
    boundary may cut a conversation in half. That is safe by design:
    `propose()` reconciles downstream, so the same fact seen either side
    of a boundary lands as `duplicate` and adds a confirmation.

    Returns `[]` for an empty window — no lines, no calls.
    """
    chunks: list[dict[str, list[str]]] = []
    cur: dict[str, list[str]] = {}
    used = 0
    for kind in _kinds_in_order(log_records):
        for raw in log_records[kind]:
            ln = raw[:_MAX_LINE_CHARS]
            cost = len(ln) + 1                     # +1 for the joining newline
            if cur and used + cost > max_chars:
                chunks.append(cur)
                cur, used = {}, 0
            cur.setdefault(kind, []).append(ln)
            used += cost
    if cur:
        chunks.append(cur)
    return chunks


def _render_excerpt(windowed: dict[str, list[str]]) -> str:
    parts = []
    for kind in _kinds_in_order(windowed):
        parts.append(f"## {kind}\n" + "\n".join(windowed[kind]))
    return "\n\n".join(parts)


def _extract_json_array(text: str) -> tuple[list[dict[str, Any]], bool]:
    """`(candidates, parse_ok)` — mirrors `classify._extract_json`'s span
    trick (first `[` to last `]`), but never raises: a garbage reply must
    degrade the pass, not fail it. Non-dict entries are dropped silently;
    `parse_ok` is only about whether the reply parsed as a JSON array."""
    start = text.find("[")
    end = text.rfind("]")
    if start < 0 or end <= start:
        return [], False
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return [], False
    if not isinstance(data, list):
        return [], False
    return [c for c in data if isinstance(c, dict)], True


def _system_prompt() -> str:
    return _DREAMER_PROMPT


#: _DREAMER_PROMPT's own JSON contract names a "scope" field but never enumerates
#: legal values (it isn't the extractor's document to define that in —
#: notes.py's check_scope is), so a model left to invent one reliably picks
#: something plausible-sounding and invalid ("engineering", "task
#: management"), and every such candidate silently fails new_note() and
#: never reaches propose() at all (measured against the real CLI —
#: scripts/dreamer_smoke.py, memory design §7.1). Naming the enum here,
#: where the model call actually happens, is the fix.
#: `about-me` needed a definition here for the same reason the enum did.
#: The enum's absence made the model invent scopes that failed validation
#: loudly; `about-me`'s absence made it invent a *meaning*, which fails
#: silently — a legal string, a written file, and a fact about a machine
#: asserted back to the user as a fact about their life. The two
#: paragraphs below are not the guard — `memory/scope_policy.py` is, and
#: it refuses whatever gets through. This is here so the model stops
#: spending candidates on things that will be refused.
_SCOPE_HINT = (
    'Output the JSON array and nothing else. Each candidate\'s "scope" '
    "must be exactly one of: about-me, conventions, decisions, "
    "products/<slug>, projects/<slug> — no other value is valid. Use "
    "conventions or decisions for anything not specific to one named "
    "product or project.\n\n"
    "about-me is facts about the user, the person Ginu works with: how "
    "they work, what they prefer, who they are, what they have decided "
    "about themselves. It is read back to them at the start of a session "
    "as \"what has been going on with the user\", so a wrong note there "
    "is not a filing error, it is a false statement about their life.\n"
    "A fact about a machine, a test, a measurement, the codebase, a "
    "build, a branch or the environment is NEVER about-me — not even "
    "when it is their machine, their test or their repo. \"AEC on this "
    "machine measures as poor\" is a fact about a machine. If you are "
    "not certain a fact is about the person, do not use about-me: file "
    "it elsewhere if you know where, and if you do not, DROP THE "
    "CANDIDATE ENTIRELY. Writing nothing is the right answer and costs "
    "nothing; a wrong about-me note costs the user's trust in the whole "
    "store.\n"
    "Never put a personal name in a title or body unless the logs "
    "contain the user stating their own name; write \"the user\" "
    "otherwise.\n\n"
    "The one exception: a \"correction\" object (see Behaviour corrections) "
    "carries no scope and no title."
)


def _known_keys_hint() -> str:
    """The behaviour keys already in use, per engine, so a repeated
    correction is named the same way twice (runtime_rules.THRESHOLD counts
    by key). "" when there are none — or when the ledger will not read,
    which must never cost the extraction call."""
    try:
        from .dreamer.runtime_rules import known_keys
        keys = known_keys()
    except Exception:
        return ""
    if not keys:
        return ""
    return "\n\nKnown correction keys: " + "; ".join(
        f"{eng}: {', '.join(ks[:20])}" for eng, ks in sorted(keys.items()))


@dataclass
class Extraction:
    """What one extraction stage did, not just what it found.

    `candidates` is the old return value. The rest is the half the caller
    never used to get, and without which a failure is indistinguishable
    from a quiet window: `runner._held_offsets` turns it into the read
    offsets the pass is allowed to record.

    `lines_done` counts, per kind, how many of that kind's lines were
    carried by excerpts that COMPLETED — counted contiguously from the
    start of the kind, and stopping at the first excerpt that did not.
    Offsets are a flat line count, so they cannot express a hole; the
    first failure caps what may be marked read for that kind, and the
    rest is re-offered next pass.
    """
    candidates: list[dict[str, Any]]
    lines_done: dict[str, int]
    complete: bool
    reason: str = ""
    calls: int = 0
    chunks: int = 0
    #: `kind: correction` objects — behaviour corrections for the
    #: runtime-rules stage, never memory candidates
    corrections: list[dict[str, Any]] = field(default_factory=list)


#: one extraction call's time limit. An excerpt is up to `_MAX_PROMPT_CHARS`
#: of log, and at 90s the same ~54k-char excerpt timed out on every pass
#: from 05:4x, holding its window back while it grew
#: (285 → 313 → 345 lines). The split below is what drains that; this is
#: only headroom so that an ordinary large excerpt is not split for nothing.
_EXTRACT_TIMEOUT_S = 120.0
#: an excerpt that times out is halved and each half tried again, at most
#: this many times deep (60k → 7.5k chars). Size is the one cause of a
#: timeout that a smaller prompt cures; a bounded depth keeps a CLI that
#: times out on everything from turning one excerpt into dozens of calls.
_MAX_SPLIT_DEPTH = 3
#: ...and this many timeouts in a row means the CLI, not the prompt: the
#: rest of the window is not attempted this pass (held, re-offered next).
_MAX_CONSECUTIVE_TIMEOUTS = 3


def _halve(chunk: dict[str, list[str]]) -> list[dict[str, list[str]]]:
    """Split an excerpt into two by line count, order preserved. An
    excerpt of one line cannot be halved and comes back alone."""
    flat = [(kind, ln) for kind in _kinds_in_order(chunk) for ln in chunk[kind]]
    if len(flat) < 2:
        return [chunk]
    mid = len(flat) // 2
    halves: list[dict[str, list[str]]] = []
    for part in (flat[:mid], flat[mid:]):
        d: dict[str, list[str]] = {}
        for kind, ln in part:
            d.setdefault(kind, []).append(ln)
        halves.append(d)
    return halves


def extractor(*, timeout: float = _EXTRACT_TIMEOUT_S,
              max_calls: int = _DEFAULT_EXTRACT_CALLS,
              max_chars: int = _MAX_PROMPT_CHARS,
              ) -> Callable[[dict[str, list[str]]], Extraction]:
    """A `jobs.extraction`-shaped callable: the pass's log records → the
    candidate dicts (`scope`, `kind`, `title`, `body`) found in ALL of
    them, plus what it managed to read.

    The window is chunked into `_MAX_PROMPT_CHARS`-sized excerpts and each
    gets its own call, under a `CallBudget` of `max_calls` — the same
    shape that bounds the classifier. Nothing is truncated away.

    Every failure mode degrades rather than raises, as the module
    docstring requires, and — this is the part that matters — every
    failure mode is *reported*: an excerpt whose reply will not parse, a
    call that threw, and a budget that ran out all leave `complete`
    False, which is what stops the pass advancing its read offsets past
    material no model ever successfully saw. A call that times out is
    reported `timed-out`, never `parse-failed`, and its excerpt is halved
    and retried (`_MAX_SPLIT_DEPTH`), so one excerpt too big to answer in
    time cannot hold its window back pass after pass.
    """
    def call(log_records: dict[str, list[str]]) -> Extraction:
        lines_in = sum(len(v) for v in log_records.values())
        chars_in = sum(len(ln) + 1 for lines in log_records.values()
                       for ln in lines)
        chunks = _chunk_logs(log_records, max_chars=max_chars)
        budget = CallBudget(remaining=max_calls)
        system, n = _system_prompt(), len(chunks)
        keys_hint = _known_keys_hint()

        candidates: list[dict[str, Any]] = []
        corrections: list[dict[str, Any]] = []
        lines_done = {kind: 0 for kind in log_records}
        blocked: set[str] = set()
        reasons: list[str] = []
        #: each failed call, for extract.jsonl — which excerpt, how big,
        #: and what actually happened to it
        failures: list[dict[str, Any]] = []
        chars_used = calls = chunks_ok = 0
        in_a_row = 0

        def reason(r: str) -> None:
            if r not in reasons:
                reasons.append(r)

        # (excerpt number, split depth, excerpt) — a work list rather than
        # a for-loop, because a timed-out excerpt is replaced IN PLACE by
        # its halves: they run next, in order, so `lines_done` stays a
        # contiguous count from the start of each kind
        queue = [(i, 0, c) for i, c in enumerate(chunks, 1)]
        while queue:
            i, depth, chunk = queue.pop(0)
            size = sum(len(ln) + 1 for lines in chunk.values() for ln in lines)
            if depth == 0:
                chars_used += size
            ok = False
            if in_a_row >= _MAX_CONSECUTIVE_TIMEOUTS:
                reason("timed-out")        # the CLI is not answering
            elif not budget.take():
                reason("budget-exhausted")
            else:
                calls += 1
                part = (f"\n\n(Excerpt {i} of {n} from the same window — "
                        "extract only from what you can see here.)"
                        if n > 1 else "")
                prompt = (f"{system}\n\n{_render_excerpt(chunk)}{part}"
                          f"\n\n{_SCOPE_HINT}{keys_hint}")
                try:
                    reply = oneshot.call(prompt, role=models.SUMMARY,
                                         timeout=timeout,
                                         caller="dreamer-extract")
                except Exception:       # same contract as classifier()
                    reply = oneshot.Reply("", "call-failed")
                if reply.failure:
                    # a failed CALL is not an unparseable REPLY: "" from a
                    # timeout used to reach the parser and be logged
                    # parse-failed, hiding every timeout there was
                    reason(reply.failure)
                    failures.append({"excerpt": i, "depth": depth,
                                     "chars": size, "why": reply.failure})
                    in_a_row = in_a_row + 1 if reply.failure == "timed-out" else 0
                    halves = _halve(chunk)
                    if (reply.failure == "timed-out" and len(halves) == 2
                            and depth < _MAX_SPLIT_DEPTH
                            and in_a_row < _MAX_CONSECUTIVE_TIMEOUTS):
                        queue[:0] = [(i, depth + 1, h) for h in halves]
                        continue
                else:
                    in_a_row = 0
                    parsed, ok = _extract_json_array(reply.text)
                    if ok:
                        if depth == 0:
                            chunks_ok += 1
                        corrections.extend(c for c in parsed
                                           if c.get("kind") == "correction")
                        candidates.extend(c for c in parsed
                                          if c.get("kind") != "correction"
                                          and c.get("scope") and c.get("title"))
                    else:
                        reason("parse-failed")
                        failures.append({"excerpt": i, "depth": depth,
                                         "chars": size, "why": "parse-failed"})
            for kind, lines in chunk.items():
                if not ok:
                    blocked.add(kind)
                elif kind not in blocked:
                    lines_done[kind] += len(lines)

        # a window that drained through its splits is complete: every line
        # reached a model that answered, however many calls that took
        drained = all(lines_done.get(k, 0) >= len(v)
                      for k, v in log_records.items())
        if drained and set(reasons) <= {"timed-out"}:
            reasons = []
        result = Extraction(candidates=candidates, lines_done=lines_done,
                            complete=not reasons, reason=", ".join(reasons),
                            calls=calls, chunks=n, corrections=corrections)
        logs.append("dreamer/extract.jsonl", {
            "at": utcnow(),
            "pass_lines_in": lines_in,
            "chars_in": chars_in,
            "chars_used": chars_used,
            #: kept, and now always 0 unless a line was shortened — it is
            #: the number this change exists to move
            "dropped_lines": lines_in - sum(len(v) for c in chunks
                                            for v in c.values()),
            "chunks": n,
            "calls": calls,
            #: excerpts that parsed whole, first time; a split excerpt
            #: that drained through its halves is counted in `complete`
            "chunks_ok": chunks_ok,
            "candidates": len(candidates),
            "corrections": len(corrections),
            #: unchanged meaning at the pass level: did every reply parse
            "parse_ok": chunks_ok == n,
            "complete": result.complete,
            "reason": result.reason,
            "lines_done": lines_done,
            "failures": failures,
        })
        return result
    return call
