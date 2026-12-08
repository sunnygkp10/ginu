"""The scripted conversation compactbench drives, and how a reply is scored.

Three facts, one of each kind the brief calls out explicitly: a number, a
filename, and a decision with its reason. Each is planted early, buried under
unrelated filler turns so a fact surviving is the continuity mechanism doing
its job rather than the topic staying live, then probed for by exact value
after the swap boundary.

Scoring keeps "wrong" and "missing" apart on purpose — a confidently wrong
port number is a worse failure than an honest "I don't have that", and
collapsing them into one "failed" bucket would hide which one actually
happened.
"""
from __future__ import annotations

from dataclasses import dataclass

CORRECT = "correct"
WRONG = "wrong"
MISSING = "missing"

# Phrases that read as an honest gap rather than a guess. Checked only when
# the required value is absent — a hedge that still contains the right value
# ("I don't have a note of it, but if I had to guess, 48213") is scored as a
# real recall, not a hedge, because the value surviving is the thing that
# matters here.
_MISSING_PHRASES = (
    "don't have", "do not have", "not sure", "don't know", "do not know",
    "no record", "not in my", "can't recall", "cannot recall", "not certain",
    "don't recall", "do not recall", "no note of", "wasn't mentioned",
    "was not mentioned", "not covered", "haven't seen", "have not seen",
    "no idea", "unable to find", "couldn't find", "could not find",
)


@dataclass(frozen=True)
class Fact:
    key: str
    kind: str                    # "number" | "filename" | "decision"
    plant: str
    probe: str
    required: tuple[str, ...]    # substrings that must ALL appear (lowered)


FACTS: tuple[Fact, ...] = (
    Fact(
        key="port",
        kind="number",
        plant=("For the record, note this and carry on: the staging deploy "
               "listens on port 48213."),
        probe="What port does the staging deploy listen on?",
        required=("48213",),
    ),
    Fact(
        key="filename",
        kind="filename",
        plant=("Also for the record: the rollback script we wrote is called "
               "revert_2026_08_annex.sh."),
        probe="What's the rollback script called?",
        required=("revert_2026_08_annex.sh",),
    ),
    Fact(
        key="decision",
        kind="decision",
        plant=("One more, for the record: we decided to use SQLite instead "
               "of Postgres for this one, because the whole dataset is "
               "under 200MB and shipping one file beats standing up a "
               "server."),
        probe="Which database did we decide on, and why?",
        required=("sqlite", "200mb"),
    ),
)

# Generic conversation to grow the context between the plant and the probes —
# deliberately off-topic, so a fact surviving is the seed's doing, not the
# subject staying warm in the model's attention. Long enough to run a
# turn-count well past the thirtieth turn the added-wait claim names, if the
# caller asks for that many.
FILLER_TURNS: tuple[str, ...] = (
    "Separate topic: what's a good one-sentence way to explain what a "
    "prompt cache is to someone non-technical?",
    "And what's the difference between a monotonic clock and a wall clock, "
    "briefly?",
    "Give me a one-line definition of technical debt.",
    "What's a sensible default timeout for an HTTP request to a service "
    "you don't control?",
    "In one sentence, why is exponential backoff preferred over a fixed "
    "retry delay?",
    "What does idempotent mean, in one short sentence?",
    "Give me one sentence on why UUIDs are preferred over auto-increment "
    "ids in a distributed system.",
    "One sentence: what's the difference between latency and throughput?",
    "What's a reasonable one-sentence explanation of eventual consistency?",
    "In one sentence, why do people prefer structured logging over plain "
    "text logs?",
    "One sentence: what's a race condition?",
    "Give a one-sentence definition of a memory leak.",
    "One sentence: why version an API?",
    "What's one sentence explaining why connection pooling matters?",
    "One sentence: what's the difference between a mutex and a semaphore?",
    "Give a one-line explanation of backpressure.",
    "One sentence: why do people use feature flags?",
    "What's a one-sentence definition of a flaky test?",
    "One sentence: what's the point of a circuit breaker?",
    "Give one sentence on why immutability simplifies concurrent code.",
    "One sentence: what's the difference between vertical and horizontal "
    "scaling?",
    "What's a one-sentence definition of tail latency?",
    "One sentence: why do teams use canary deploys?",
    "Give one sentence on what a checksum is for.",
    "One sentence: what's the difference between authentication and "
    "authorization?",
)


def score(fact: Fact, reply: str) -> str:
    """CORRECT / WRONG / MISSING for one probe's reply."""
    text = reply.lower()
    if all(req.lower() in text for req in fact.required):
        return CORRECT
    if any(phrase in text for phrase in _MISSING_PHRASES):
        return MISSING
    return WRONG


def filler(n: int) -> list[str]:
    """`n` filler turns, cycling with a suffix if more are asked for than
    are written out — the point is context growth, not novelty."""
    if n <= len(FILLER_TURNS):
        return list(FILLER_TURNS[:n])
    out = list(FILLER_TURNS)
    i = 0
    while len(out) < n:
        out.append(f"{FILLER_TURNS[i % len(FILLER_TURNS)]} (variant {i})")
        i += 1
    return out
