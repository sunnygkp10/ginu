"""Turning scanned files into memory notes (onboarding design §9.3–§9.6).

An imported item is a memory note like any other. There is no new scope,
no new top-level directory and no ledger file: the only thing that marks
a note as imported is its `source`, and the only record of an import is
the git commit that made it. That is what lets §9.5's revert be a
deletion and nothing more — a ledger beside the notes would be a second
thing to keep true, and the first time it disagreed with the notes
nobody would know which one was lying.

Two rules this module exists to keep:

- **One commit per CLI group, never one per note.** The writer's own rule
  (storage spec §3.3) is that a logical change is one call however many
  files it touches. Forty notes from one `~/.claude` is one change.
- **What lands is what was previewed.** Every selected item is re-read
  and re-hashed; anything that moved between the scan and the button is
  skipped and named, not imported under an old description.
"""
from __future__ import annotations

import os
import secrets as _secrets
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import yaml

from ..memory import notes
from ..storage import schema
from . import scan

#: `progress(done, total, errors)` — called after each group lands.
Progress = Callable[[int, int, list], None]


@dataclass
class Result:
    import_id: str = ""
    ref: str = ""
    done: int = 0
    total: int = 0
    errors: list = field(default_factory=list)
    written: list = field(default_factory=list)
    commits: list = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"import_id": self.import_id, "ref": self.ref,
                "done": self.done, "total": self.total,
                "errors": list(self.errors), "written": list(self.written)}


def mint_import_id() -> str:
    """`imp_` + the same ULID-shaped stamp `notes.mint_id` uses, so
    imports sort by when they happened like everything else does."""
    alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    t = int(time.time() * 1000)
    stamp = "".join(alphabet[(t >> (5 * i)) & 31] for i in range(9, -1, -1))
    rand = "".join(alphabet[b & 31] for b in _secrets.token_bytes(8))
    return f"imp_{stamp}{rand}"


# ── what the vault already knows ─────────────────────────────────────────

def known_from_index(index: Any) -> dict[str, str]:
    """`{source path: content hash at import}` for every active imported
    note — the input `scan()` needs to tell `imported` from `changed`.

    Index entries, not files: the whole reason `source` is extracted
    (§9.3.2) is so that answering this does not mean opening every note
    in the vault on the way to a screen.
    """
    out: dict[str, str] = {}
    if index is None:
        return out
    try:
        rows = index.list(source_actor="import", status="active")
    except Exception:       # noqa: BLE001
        return out
    for _rel, entry in rows:
        src = entry.get("source") or {}
        path, sha = str(src.get("path") or ""), str(src.get("sha256") or "")
        if path and sha:
            out[path] = sha
    return out


def _existing_by_source_path(index: Any) -> dict[str, tuple[str, dict]]:
    if index is None:
        return {}
    try:
        rows = index.list(source_actor="import", status="active")
    except Exception:       # noqa: BLE001
        return {}
    return {str((e.get("source") or {}).get("path") or ""): (rel, e)
            for rel, e in rows}


# ── project slugs (§9.3.1) ───────────────────────────────────────────────

def slug_for_work(work: Any) -> scan.SlugFor:
    """A slug resolver backed by the Work projects.

    A project-scoped item lands under the slug of the Work project whose
    `repos:` contains the folder it came from, so imported conventions
    sit with the project they are about. With no match it falls back to
    the folder's own name — an orphan `memory/projects/<slug>/` is legal
    (memory spec §2 creates sub-scopes on demand) and shows in the Memory
    tree; refusing the item instead would make "I have not defined this
    project in vori yet" a reason not to import what the project knows.
    """
    repos: list[tuple[str, str]] = []
    try:
        from .. import work as work_mod
        root = work.vault.path / "projects"
        for d in sorted(p for p in root.iterdir() if p.is_dir()):
            rel = work_mod.project_path(d.name)
            if not work.vault.exists(rel):
                continue
            meta, _ = schema.parse_frontmatter(work.vault.read(rel))
            for repo in (meta.get("repos") or []):
                real = os.path.realpath(os.path.expanduser(str(repo)))
                if real:
                    repos.append((real, d.name))
    except Exception:       # noqa: BLE001 — a Work section that is not up
        repos = []           # is a fallback, never a failed import
    # Longest repo path first: a nested repo is more specific than its parent.
    repos.sort(key=lambda r: -len(r[0]))

    def resolve(folder: str) -> str:
        real = os.path.realpath(os.path.expanduser(folder or ""))
        for repo, slug in repos:
            if real == repo or real.startswith(repo.rstrip("/") + "/"):
                return slug
        return scan._default_slug_for(folder)

    return resolve


# ── the import ───────────────────────────────────────────────────────────

def _body(item: scan.Item, raw: str) -> str:
    """The note's body: the file, verbatim.

    Claude's auto-memory files carry frontmatter that is *about* the note
    (`type`, `name`), and that has already been turned into scope, kind
    and tags — repeating it in the body would be the same fact twice. An
    instruction file's frontmatter is content, so it is kept, fenced, at
    the top: nothing a person wrote is dropped on the way in.
    """
    meta, body = schema.parse_frontmatter(raw)
    if item.kind == "memory" and item.cli == "claude":
        return body
    if meta:
        fm = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).strip()
        return f"```yaml\n{fm}\n```\n\n{body}"
    return raw


def run(items: list[scan.Item], *, writer: Any, index: Any = None,
        work: Any = None, progress: Progress | None = None,
        import_id: str = "") -> Result:
    """Import the selected items, one commit per CLI group (§9.4).

    Returns a `Result` whose `errors` name every item that did not land
    and why. A group refused by the write-side secret lint fails that
    group alone; the others still land.
    """
    result = Result(import_id=import_id or mint_import_id(), total=len(items))
    result.ref = f"import:{result.import_id}"
    if not items:
        return result

    slug_for = slug_for_work(work) if work is not None else None
    existing = _existing_by_source_path(index)
    taken = {rel for rel, _ in (index.list(kind="memory") if index else [])}
    stamp = schema.utcnow()

    by_cli: dict[str, list[scan.Item]] = {}
    for item in items:
        by_cli.setdefault(item.cli, []).append(item)

    for cli, group in by_cli.items():
        mutation: list[tuple[str, str | None]] = []
        landing: list[str] = []      # the new notes this group writes
        unchanged = 0                # items already in the vault, untouched
        for item in group:
            built = _build(item, writer.vault, existing, taken, slug_for,
                           result, stamp)
            if built is None:
                continue
            if not built.entries:
                unchanged += 1
                continue
            mutation.extend(built.entries)
            landing.append(built.path)

        if not mutation:
            # Either nothing was importable or everything already was.
            # `done` counts items settled, not files written: an item that
            # is already in the vault is as imported as one that just
            # landed, and reporting it as a failure would be a lie.
            result.done += unchanged
            _report(progress, result)
            continue
        try:
            commit = writer.write_sync(
                mutation, actor="import", source=result.import_id,
                reason="context-import",
                summary=f"import {len(landing)} items from {cli}")
        except Exception as e:      # noqa: BLE001 — a refused group is one
            # group's failure, named; the others have already landed or
            # are still to come.
            result.errors.append(
                {"id": cli, "why": f"{cli}: {_one_line(e)}"})
            for rel in landing:
                taken.discard(rel)
            _report(progress, result)
            continue
        result.commits.append(commit)
        result.written.extend(landing)
        result.done += len(landing) + unchanged
        _report(progress, result)

    return result


@dataclass
class _Built:
    """One item's contribution: the note's path, and every file the group's
    mutation must carry for it (the note, and the note it supersedes)."""
    path: str = ""
    entries: list = field(default_factory=list)


def _build(item: scan.Item, vault: Any, existing: dict[str, tuple[str, dict]],
           taken: set[str], slug_for: scan.SlugFor | None,
           result: Result, stamp: str) -> "_Built | None":
    """This item's contribution to its group's mutation.

    `None` when it is not importable — the reason is already on `result`.
    A `_Built` with no entries when the vault already holds this exact
    file at this exact hash: ON-22's idempotence is that running the same
    import twice writes nothing, and the cheapest way to mean that is to
    write nothing."""
    if item.status == "blocked":
        result.errors.append({"id": item.id,
                              "why": item.blocked_reason or "blocked"})
        return None

    raw = scan._read(item.path)
    if raw is None:
        result.errors.append({"id": item.id, "why": "unreadable"})
        return None
    sha = scan.content_sha256(raw)
    if item.sha256 and sha != item.sha256:
        # The binding-to-what-was-previewed rule (§9.4 step 2): the user
        # approved a file they read a description of. A file that moved
        # since then is a different file.
        result.errors.append({"id": item.id, "why": "changed since scan"})
        return None

    place = scan.placement(item, slug_for=slug_for)
    prior = existing.get(item.path)
    prior_rel = prior[0] if prior else ""
    if prior and str((prior[1].get("source") or {}).get("sha256") or "") == sha:
        return _Built()

    # The superseded note keeps its path, so the replacement needs a free
    # one — "… (2)". A superseded note is hidden from the Memory tree and
    # from retrieval, so the suffix is on the note anyone actually reads,
    # which is the cost of superseding by lineage rather than by
    # overwrite. The alternative — archive the old note under a path its
    # title does not derive from — buys a tidier title by breaking the
    # one invariant every other writer here keeps.
    title = scan.unique_title(place.title, place.scope, taken)
    note = notes.new_note(scope=place.scope, kind=place.kind, title=title,
                          body=_body(item, raw), actor="import",
                          ref=result.ref, tags=list(place.tags), now=stamp)
    note.meta.source.tool = item.cli
    note.meta.source.path = item.path
    note.meta.source.sha256 = sha
    note.meta.source.imported_at = stamp

    out: list[tuple[str, str | None]] = []
    if prior:
        # §9.4 step 3 — lineage, not replacement. The note that was there
        # keeps its id and its history and is marked superseded in the
        # same commit, which is what makes a revert able to put it back.
        marked = _mark_superseded(vault, prior_rel, note.meta.id)
        if marked is not None:
            note.meta.supersedes = str(prior[1].get("id") or "") or None
            out.append((prior_rel, marked))

    taken.add(note.path)
    out.append((note.path, note.render()))
    return _Built(path=note.path, entries=out)


def _mark_superseded(vault: Any, rel: str, by_id: str) -> str | None:
    """The prior note, rendered with `status: superseded` and a pointer
    to what replaced it. None when it cannot be read — in which case the
    new note simply lands beside it rather than the import failing."""
    try:
        note = notes.parse(vault.read(rel))
    except Exception:       # noqa: BLE001
        return None
    note.meta.status = "superseded"
    note.meta.superseded_by = by_id
    return note.render()


# ── revert as a unit (§9.5, ON-25) ───────────────────────────────────────

def revert(ref: str, *, writer: Any, index: Any) -> tuple[int, str]:
    """Undo one import: delete every note it wrote, restore every note it
    superseded. Returns `(notes removed, reason)`.

    Deliberately **not** `memory.forget`. Forget records a content-matched
    shield so the dreamer never proposes the fact again; a reverted
    import must stay re-importable, so there is no shield here. The vault
    is git and the commit is the audit — there is nothing else to undo.
    """
    ref = (ref or "").strip()
    if not ref:
        return 0, "no import named"
    rows = index.list(source_ref=ref) if index is not None else []
    if not rows:
        return 0, f"nothing in the vault came from {ref}"

    by_id = {}
    for rel, entry in (index.list(kind="memory") or []):
        note_id = str(entry.get("id") or "")
        if note_id:
            by_id[note_id] = rel

    mutation: list[tuple[str, str | None]] = []
    restored = 0
    for rel, entry in rows:
        mutation.append((rel, None))
        prior_rel = by_id.get(str(entry.get("supersedes") or ""))
        if not prior_rel or prior_rel == rel:
            continue
        back = _restore(writer.vault, prior_rel)
        if back is not None:
            mutation.append((prior_rel, back))
            restored += 1

    removed = sum(1 for _, c in mutation if c is None)
    summary = f"revert import of {removed} notes"
    if restored:
        summary += f", restoring {restored}"
    try:
        writer.write_sync(mutation, actor="import", source=ref,
                          reason="context-import-revert", summary=summary)
    except Exception as e:      # noqa: BLE001
        return 0, f"the revert failed — {_one_line(e)}"
    return removed, summary


def _restore(vault: Any, rel: str) -> str | None:
    """A superseded note, rendered active again with its pointer cleared."""
    try:
        note = notes.parse(vault.read(rel))
    except Exception:       # noqa: BLE001
        return None
    note.meta.status = "active"
    note.meta.superseded_by = None
    return note.render()


def _report(progress: Progress | None, result: Result) -> None:
    if progress is None:
        return
    try:
        progress(result.done, result.total, list(result.errors))
    except Exception:       # noqa: BLE001
        pass


def _one_line(e: Exception) -> str:
    return " ".join(str(e).split())[:200]
