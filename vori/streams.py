"""Stream records — the register of owned work.

Each stream is a one-line markdown file under ~/.vori/vault/streams/<slug>.md
with frontmatter: name, slug, kind, project, state, owned_at, parked_at,
done_at, done_when, touched_at.
WHAT THIS IS FOR. A stream is anything the user asked to be worked on, written
somewhere that survives a restart. It exists because intentions agreed in
conversation died with the session and the user became the reminder system —
work stalled until they asked about it. The register takes that job off the user,
so the reader of it is THE SESSION, not them.

THREE FIELDS, and one deliberately not.
`done_when` is the resolution test, in the user's words or the model's, recorded
when it is known. It is never required: the session asks when it is
genuinely unclear, infers it when it is obvious, and records it either way
(answers Q3). A commitment with no stated test is still a commitment.

`touched_at` is the last explicit touch, which is one of several inputs to
whether a stream is moving — the rest are computed, never stored
(`nightwatch.movement_for`).

`done_at` is set by `stream done`, and `state` now accepts `done` beside
`owned` and `parked`. A closed stream KEEPS its file and its slug — the
tier-1 immutable id of decision 0035 — so a judgement call that turns out
to be wrong is visible and reversible rather than a gap where work used to
be.

NOT added: a per-entry reminder period. The nudge is event-driven — boot,
the conversation going idle, a lane finishing — not a cadence (answers
Q2). A field for "how often should this nag" would be a second, slower
definition of when to care.

Flat scalars only, all of them. `nightwatch.py` reads these files with a
25-line stdlib frontmatter reader and must never grow a yaml dependency;
a nested key here would make it skip the file.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .storage import paths as storage_paths, vault
from .storage.schema import parse_frontmatter, render_frontmatter


OWNED, PARKED, DONE = "owned", "parked", "done"
STATES = (OWNED, PARKED, DONE)


@dataclass
class Stream:
    """A single stream record, parsed from vault."""
    name: str
    slug: str
    kind: str  # "project" or "loose"
    project: str
    state: str  # "owned" | "parked" | "done"
    owned_at: float
    parked_at: float
    body: str  # one-line description
    # Defaulted, so a file written before this change parses unchanged and a
    # caller that does not care never has to mention them.
    done_at: float = 0.0
    done_when: str = ""
    touched_at: float = 0.0


def _streams_dir() -> Path:
    """Return the vault's streams directory."""
    return storage_paths.vault() / "streams"


def all() -> list[Stream]:
    """Parse and return every stream record from the vault."""
    streams_dir = _streams_dir()
    results = []

    if not streams_dir.exists():
        return results

    for f in sorted(streams_dir.glob("*.md")):
        try:
            content = f.read_text(encoding="utf-8")
            meta, body = parse_frontmatter(content)

            stream = Stream(
                name=meta.get("name", ""),
                slug=meta.get("slug", ""),
                kind=meta.get("kind", ""),
                project=meta.get("project", ""),
                state=meta.get("state", ""),
                owned_at=float(meta.get("owned_at", 0.0)),
                parked_at=float(meta.get("parked_at", 0.0)),
                body=body.strip(),
                done_at=float(meta.get("done_at", 0.0) or 0.0),
                done_when=str(meta.get("done_when", "") or ""),
                # A record written before this field existed has never been
                # touched since; `owned_at` is the honest fallback, and
                # zero would read as "quiet since the epoch" to every
                # movement calculation downstream.
                touched_at=float(meta.get("touched_at", 0.0)
                                 or meta.get("owned_at", 0.0) or 0.0),
            )
            results.append(stream)
        except Exception:
            pass

    return results


def find(name: str, all_streams: list[Stream]) -> Stream | None:
    """Resolve a stream by slug or by name, case-insensitive — the one
    resolution rule callers reach through: `work stream own/park/promote`
    (`session.py`) and spawn's `--stream` (`workers.py`) both want the same
    answer to "which stream is this?"."""
    from . import work as work_mod
    slug = work_mod.slugify(name)
    wanted = name.strip().lower()
    for s in all_streams:
        if s.slug == slug or s.name.lower() == wanted:
            return s
    return None


def write(stream: Stream, writer, *, actor: str,
          source: str = "", reason: str = "") -> str:
    """Write a stream record to the vault via VaultWriter.write_sync.

    Returns the commit hash.
    """
    meta = {
        "name": stream.name,
        "slug": stream.slug,
        "kind": stream.kind,
        "project": stream.project,
        "state": stream.state,
        "owned_at": stream.owned_at,
        "parked_at": stream.parked_at,
        "done_at": stream.done_at,
        "done_when": stream.done_when,
        "touched_at": stream.touched_at,
    }

    body = stream.body if stream.body else ""
    content = render_frontmatter(meta, body)

    path = f"streams/{stream.slug}.md"
    mutation = [(path, content)]

    return writer.write_sync(
        mutation,
        actor=actor,
        source=source,
        reason=reason,
        summary=f"stream: {stream.name}",
    )
