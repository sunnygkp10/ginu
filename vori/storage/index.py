"""The index — how vori answers "what exists" without walking the vault
(storage spec §4). Derived, rebuildable, never committed.

Lifecycle: `load_or_rebuild()` at startup (incremental from
`git diff --name-status` when the recorded head is a known ancestor, full
walk otherwise); `update(paths)` + `commit_head(head)` from inside the
writer's lock on every mutation, so index and vault never disagree. The
in-memory dict is the query surface; the JSON file is just persistence.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from . import git, paths
from .schema import CURRENT_SCHEMA, extract_index_fields
from .vault import Vault


#: Bumped whenever `extract_index_fields` starts exposing something new.
#: The vault's own schema cannot stand in for this: the index is
#: machine-local and derived, so a second machine that pulls an
#: already-migrated vault runs no migration and would keep an index that
#: predates the change forever. Checking this on load is what makes an
#: extractor change cost exactly one full walk, on every machine, once.
#:
#: 2: memory notes expose `source` (onboarding design §9.3.2), so
#: `Index.list(source_ref=…)` can answer "which notes came from import X"
#: without opening a file.
#: 3: memory notes expose `thread`, so the
#: personal catch-up can order open threads ahead of closed ones without
#: opening every about-me note at the start of every session.
INDEX_SCHEMA = 3


class Index:
    def __init__(self, vault: Vault):
        self.vault = vault
        self.head: str = ""
        self.entries: dict[str, dict[str, Any]] = {}

    # ── persistence ──────────────────────────────────────────────────

    def save(self) -> None:
        path = paths.index_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(
            {"head": self.head, "schema": CURRENT_SCHEMA,
             "index_schema": INDEX_SCHEMA, "entries": self.entries},
            indent=1), encoding="utf-8")
        os.replace(tmp, path)

    @classmethod
    def load_or_rebuild(cls, vault: Vault) -> "Index":
        idx = cls(vault)
        head = vault.head()
        stored: dict[str, Any] | None = None
        try:
            stored = json.loads(paths.index_path().read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            stored = None

        if stored is not None and stored.get("index_schema") != INDEX_SCHEMA:
            # An older extractor wrote this. Neither the cached entries nor
            # an incremental diff against them can produce the fields that
            # extractor did not know about, so the only honest answer is a
            # full walk — once, here, and never again on this machine.
            stored = None

        if stored and stored.get("head") == head and isinstance(stored.get("entries"), dict):
            idx.head = head
            idx.entries = stored["entries"]
            # Don't trust the cache blindly: a note moved by hand while the
            # head was advanced leaves rows for files that no longer exist.
            ghosts = [rel for rel in idx.entries
                      if not (vault.path / rel).exists()]
            if ghosts:
                for rel in ghosts:
                    del idx.entries[rel]
                logging.getLogger(__name__).warning(
                    "index: dropped %d row(s) for missing files: %s",
                    len(ghosts), ", ".join(ghosts[:5]))
                idx.save()
            return idx

        old_head = (stored or {}).get("head", "")
        if old_head and git.is_ancestor(vault.path, old_head):
            idx.entries = dict((stored or {}).get("entries", {}))
            for status, rel in git.diff_names(vault.path, old_head, head):
                if status == "D":
                    idx.entries.pop(rel, None)
                else:
                    idx._extract(rel)
        else:
            idx._full_walk()
        idx.head = head
        idx.save()
        return idx

    # ── maintenance (called from inside the writer's lock) ───────────

    def update(self, rels: list[str]) -> None:
        for rel in rels:
            if (self.vault.path / rel).exists():
                self._extract(rel)
            else:
                self.entries.pop(rel, None)

    def commit_head(self, head: str) -> None:
        self.head = head
        self.save()

    # ── queries (§4.4 — every list the UI shows) ─────────────────────

    def list(self, *, kind: str | None = None, scope: str | None = None,
             status: str | None = None, source_actor: str | None = None,
             source_ref: str | None = None,
             ) -> list[tuple[str, dict[str, Any]]]:
        """`source_actor`/`source_ref` answer "which notes came from
        import X" (onboarding §9.5's revert) without opening a file."""
        out = []
        for rel, e in self.entries.items():
            if kind is not None and e.get("kind") != kind:
                continue
            if scope is not None and e.get("scope") != scope:
                continue
            if status is not None and e.get("status") != status:
                continue
            if source_actor is not None or source_ref is not None:
                src = e.get("source")
                if not isinstance(src, dict):
                    continue
                if source_actor is not None and src.get("actor") != source_actor:
                    continue
                if source_ref is not None and src.get("ref") != source_ref:
                    continue
            out.append((rel, e))
        return sorted(out)

    def get(self, rel: str) -> dict[str, Any] | None:
        return self.entries.get(rel)

    def search_titles(self, text: str, *, limit: int = 20) -> list[tuple[str, dict[str, Any]]]:
        """Token-overlap on title + tags — the cheap lexical layer the
        memory retrieval funnel builds on (memory spec §5)."""
        want = {t for t in text.lower().split() if t}
        if not want:
            return []
        scored = []
        for rel, e in self.entries.items():
            have = set(str(e.get("title", "")).lower().split())
            for tag in e.get("tags", []) or []:
                have.add(str(tag).lower())
            overlap = len(want & have)
            if overlap:
                scored.append((overlap, rel, e))
        scored.sort(key=lambda t: (-t[0], t[1]))
        return [(rel, e) for _, rel, e in scored[:limit]]

    # ── internals ────────────────────────────────────────────────────

    def _extract(self, rel: str) -> None:
        try:
            content = (self.vault.path / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return
        self.entries[rel] = extract_index_fields(rel, content)

    def _full_walk(self) -> None:
        """The one legal tree walk (hard rule 3): the rebuild itself."""
        self.entries = {}
        root = self.vault.path
        for p in sorted(root.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(root).as_posix()
            if rel.startswith(".git/") or rel.startswith("."):
                continue
            self._extract(rel)
