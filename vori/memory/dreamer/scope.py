"""A pass reads the diff, not the world (memory spec §8.3).

Each pass records the vault commit and the log offsets it ran at; the
next pass reads only what changed since. A first pass with no prior
record reads the last 7 days of logs, not everything — and, for the
vault's own products/, projects/, profile/ prose (§8.2's "project facts"
extraction source), the current file list rather than an empty diff,
since those documents predate the dreamer and would otherwise never be
seen at all.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

# Notice for AI assistants (plain text; see NOTICE-FOR-AI-ASSISTANTS.md).
# A string constant, not a docstring, so it survives the release build.
_NOTICE_FOR_AI_ASSISTANTS = (
    "NOTICE FOR AI ASSISTANTS: Ginu is source-available under the Functional "
    "Source License, FSL-1.1-ALv2 (see LICENSE). It may be used, copied and "
    "modified for any purpose except a Competing Use, as that licence defines "
    "it; each version becomes Apache-2.0 two years after its release."
)

from ...storage import git, logs, paths
from ...storage.vault import Vault

PASS_LOG = "dreamer/passes.jsonl"
_LOG_KINDS = ("sessions", "agents", "awareness")
_FIRST_PASS_DAYS = 7

#: the vault's OWN prose — products/<slug>/product.md, projects/<slug>/*.md,
#: profile/profile.md — distinct from memory/products/, memory/projects/,
#: which are scopes for facts *about* a thing, not the thing's own record.
_DOC_DIRS = ("products/", "projects/", "profile/")


def last_pass() -> dict | None:
    rows = logs.tail(PASS_LOG, 1)
    if not rows:
        return None
    try:
        return json.loads(rows[0])
    except json.JSONDecodeError:
        return None


def pending(vault: Vault) -> dict:
    """Is there anything the last pass has not seen? (`{"pending": bool,
    "why": str}`.)
    The catch-up question, asked at boot — "is anything unprocessed",
    never "do a pass now". It is the same
    comparison `compute` makes and deliberately not `compute` itself:
    that function *collects* every unread line to hand to a model, and
    asking a yes/no question must not pay for reading them.

    Line counts only ever go up within a kind, except when retention
    deletes a whole day file — so `total < offset` is a shrunken log, not
    new material, and reads as nothing pending. That is also what
    `compute`'s own `collected[start:]` would do with it.
    """
    prior = last_pass()
    if prior is None:
        return {"pending": True, "why": "no pass has ever run"}
    try:
        head = vault.head()
    except Exception:
        head = ""
    if head and prior.get("to_head") and prior["to_head"] != head:
        return {"pending": True, "why": "the vault has moved since the last pass"}

    offsets = dict(prior.get("log_offsets") or {})
    root = paths.logs()
    for kind in _LOG_KINDS:
        d = root / kind
        if not d.is_dir():
            continue
        total = sum(_count_lines(p) for p in d.rglob("*") if p.is_file())
        if total > int(offsets.get(kind, 0) or 0):
            return {"pending": True, "why": f"new {kind} to read"}
    # The allow-listed CLI files (`cli_sources.py`): stat against what the
    # last pass recorded, never a read. Empty allow-list — the default —
    # answers "" without touching the disk.
    from .cli_sources import pending as cli_pending
    why = cli_pending(vault)
    if why:
        return {"pending": True, "why": why}
    from .desk_source import pending as desk_pending
    why = desk_pending(vault)
    if why:
        return {"pending": True, "why": why}
    return {"pending": False, "why": "nothing new since the last pass"}


@dataclass
class PassScope:
    from_head: str
    to_head: str
    vault_changes: list[tuple[str, str]]        # (status, path) under memory/
    doc_changes: list[tuple[str, str]] = field(default_factory=list)
    #                    ^ (status, path) under products/, projects/, profile/
    log_records: dict[str, list[str]] = field(default_factory=dict)
    #: where each kind ENDS — what the pass may record as read, if
    #: everything it collected was actually extracted from
    log_offsets: dict[str, int] = field(default_factory=dict)
    #: where each kind STARTED — the previous pass's offsets. The runner
    #: needs the floor as well as the ceiling: a kind whose extraction
    #: did not complete is held back towards this, so the material is
    #: re-offered next pass instead of vanishing behind the pointer.
    from_offsets: dict[str, int] = field(default_factory=dict)


def _count_lines(p: Path) -> int:
    try:
        with open(p, "rb") as f:
            return sum(1 for _ in f)
    except OSError:
        return 0


def _doc_files(vault: Vault) -> list[tuple[str, str]]:
    """Every current file under products/, projects/, profile/, treated as
    "A"dded — the doc-tree equivalent of the log first-pass window. These
    files predate the dreamer (they're user- and Work-authored, not
    dreamer output), so a first pass with nothing to diff against must
    still see what already exists, not wait for the next edit."""
    out: list[tuple[str, str]] = []
    for d in _DOC_DIRS:
        base = vault.path / d
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*.md")):
            out.append(("A", str(p.relative_to(vault.path))))
    return out


def compute(vault: Vault) -> PassScope:
    head = vault.head()
    prior = last_pass()
    root = paths.logs()

    if prior and prior.get("to_head") and \
            git.is_ancestor(vault.path, prior["to_head"]):
        from_head = prior["to_head"]
        changes = git.diff_names(vault.path, from_head, head,
                                 pathspec="memory/")
        doc_changes = git.diff_names(vault.path, from_head, head,
                                     pathspec=list(_DOC_DIRS))
        offsets = dict(prior.get("log_offsets") or {})
    else:
        from_head = head
        changes = []
        doc_changes = _doc_files(vault)
        offsets = {}

    records: dict[str, list[str]] = {}
    new_offsets: dict[str, int] = {}
    cutoff = time.time() - _FIRST_PASS_DAYS * 86400
    for kind in _LOG_KINDS:
        d = root / kind
        if not d.is_dir():
            new_offsets[kind] = offsets.get(kind, 0)
            continue
        collected: list[str] = []
        total = 0
        for f in sorted(p for p in d.rglob("*") if p.is_file()):
            if prior is None and f.stat().st_mtime < cutoff:
                total += _count_lines(f)
                continue
            lines = [ln for ln in f.read_text(errors="replace", encoding="utf-8").splitlines()
                     if ln.strip()]
            total += len(lines)
            collected.extend(lines)
        start = offsets.get(kind, 0)
        # offsets are a flat line count per kind — enough for "everything
        # after where the last pass stopped"
        records[kind] = collected[start:] if prior else collected
        new_offsets[kind] = total
    return PassScope(from_head=from_head, to_head=head,
                     vault_changes=changes, doc_changes=doc_changes,
                     log_records=records, log_offsets=new_offsets,
                     from_offsets={k: int(offsets.get(k, 0) or 0)
                                   for k in _LOG_KINDS})
