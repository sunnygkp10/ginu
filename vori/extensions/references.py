"""A small cross-area "what references this" registry (Extensions
implementation task 14 `agentswrite`), built as a seam for task 33
(triggers) and task 58 (workflow steps) to register their own scanners
into, without this file changing shape when they do.

`register_referrer(kind, scanner_fn)`: an area that can point AT another
kind (e.g. a trigger naming an agent it fires) registers a function here —
`scanner_fn(kind, slug) -> list[str]`, the referring items' own
identifiers, or `[]` when none of its own items reference that slug.
`kind` is the same value the scanner was registered under, handed back
rather than re-derived: a scanner registered once may need to answer for
several target kinds (a trigger's action can name an agent, an
integration or a workflow) and would otherwise have no way to tell which
one a given call is asking about. `what_references(kind, slug)` runs
every scanner registered for `kind` and flattens the results.

Both triggers (`triggers.py`) and workflow steps (`workflow_step_agent.py`,
`workflow_step_subflow.py`) register scanners here, each keyed by the
target kind it can answer for — not by its own kind. `what_references`
is what the Agents delete flow calls before its confirmation; the answer
is only honest if every area that can point at an agent is registered
under `"agent"`.
"""
from __future__ import annotations

from typing import Callable

ScannerFn = Callable[[str, str], list[str]]

_REFERRERS: dict[str, list[ScannerFn]] = {}


def register_referrer(kind: str, scanner_fn: ScannerFn) -> None:
    """Register `scanner_fn` against `kind` (e.g. `"agent"`). More than one
    area may register against the same kind — a trigger scanner and a
    workflow-step scanner both checking for references to an agent, say —
    and `what_references` runs all of them."""
    _REFERRERS.setdefault(kind, []).append(scanner_fn)


def what_references(kind: str, slug: str) -> list[str]:
    """Every referrer of `kind:slug`, across every scanner registered for
    `kind`, each named once, in the order the scanners found them. `[]`
    when `kind` has no registered scanner at all.

    Named once because `register_referrer` appends and an area's
    `register()` may run more than once in a process — `boot.wire()` is
    called twice by an e2e test that boots a session, tears it down and
    boots another, and each pass hands over a freshly built closure that
    no `is` check could recognise as the one already there. Two copies of
    the same scanner is a harmless thing to be carrying; *"used by
    workflow:oncall-sweep, workflow:oncall-sweep"* in front of a person
    about to delete an agent is not."""
    out: list[str] = []
    for scanner_fn in _REFERRERS.get(kind, []):
        for ref in scanner_fn(kind, slug):
            if ref not in out:
                out.append(ref)
    return out
