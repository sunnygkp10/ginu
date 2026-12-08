#!/usr/bin/env python3
"""storage/5 — the derived index.

Guards (storage spec §14 tests 5/10 + queries):
  - after a writer mutation, index head == vault HEAD and touched entries
    are current; a delete drops its entry
  - reload with matching head loads without extraction
  - an out-of-band commit (direct git, simulating another writer bug or a
    test) → load_or_rebuild goes incremental: only changed paths
    re-extracted, deleted paths dropped
  - unknown/absent stored head → full walk; dotfiles and .git excluded
  - list(kind/scope/status), get, search_titles behave

Run:  .venv/bin/python scripts/test_storage_index.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.storage import bootstrap, git, paths
from vori.storage.index import Index
from vori.storage.writer import VaultWriter

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def note(nid: str, title: str, scope: str = "decisions", tags: str = "[]") -> str:
    return f"""---
id: {nid}
title: {title}
scope: {scope}
kind: decision
status: active
created: 2026-09-01T00:00:00Z
last_confirmed: 2026-09-01T00:00:00Z
confirmations: 1
source: {{actor: user, ref: s1}}
tags: {tags}
---

Body of {nid}.
"""


async def run() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        v = bootstrap.start(skip_lock=True).vault

        print("build + writer maintenance")
        idx = Index.load_or_rebuild(v)
        check("full walk excludes dotfiles",
              ".vori-schema" not in idx.entries and ".gitignore" not in idx.entries)
        check("skeleton indexed", "settings/settings.yaml" in idx.entries)
        check("head matches", idx.head == v.head())

        w = VaultWriter(v, index=idx)
        await w.write([("memory/decisions/one.md", note("mem_1", "Retry wrapper reused", tags="[retry]")),
                       ("memory/decisions/two.md", note("mem_2", "Worktree per agent"))],
                      actor="vori")
        check("entries current", idx.get("memory/decisions/one.md")["title"] == "Retry wrapper reused")
        check("head tracks writer", idx.head == v.head())

        await w.write([("memory/decisions/two.md", None)], actor="user", reason="forget")
        check("delete drops entry", idx.get("memory/decisions/two.md") is None)

        print("reload paths")
        idx2 = Index.load_or_rebuild(v)
        check("clean reload", idx2.entries == idx.entries and idx2.head == idx.head)

        # out-of-band commit: simulate a change the index never saw
        (v.path / "memory/decisions/three.md").write_text(note("mem_3", "Out of band note"))
        (v.path / "memory/decisions/one.md").unlink()
        git.add(v.path)
        git.commit(v.path, "test: out-of-band")
        idx3 = Index.load_or_rebuild(v)
        check("incremental adds", idx3.get("memory/decisions/three.md") is not None)
        check("incremental drops", idx3.get("memory/decisions/one.md") is None)
        check("head advanced", idx3.head == v.head())

        # unusable stored head → full walk
        paths.index_path().write_text('{"head": "ffffffff", "entries": {}}')
        idx4 = Index.load_or_rebuild(v)
        check("full rebuild on unknown head",
              idx4.get("memory/decisions/three.md") is not None and idx4.head == v.head())

        print("queries")
        rows = idx4.list(kind="memory", status="active")
        check("list filters", all(e["kind"] == "memory" for _, e in rows) and rows)
        hits = idx4.search_titles("out of band")
        check("search hits title", hits and hits[0][0] == "memory/decisions/three.md", str(hits))
        check("search empty text", idx4.search_titles("") == [])

        # onboarding 3.4 — provenance is an index question
        print("source in the index")
        w4 = VaultWriter(v, index=idx4)
        imported = note("mem_4", "Imported convention", scope="conventions")
        imported = imported.replace(
            "source: {actor: user, ref: s1}",
            "source: {actor: import, ref: 'import:imp_1', tool: claude, "
            "path: /tmp/CLAUDE.md, sha256: abc, imported_at: 2026-09-16T00:00:00Z}")
        await w4.write([("memory/conventions/imported.md", imported)],
                       actor="import", source="imp_1")
        entry = idx4.get("memory/conventions/imported.md")
        check("source extracted", (entry or {}).get("source", {}).get("tool") == "claude",
              str(entry))
        rows = idx4.list(source_ref="import:imp_1")
        check("list(source_ref=) finds the import's notes",
              [r for r, _ in rows] == ["memory/conventions/imported.md"], str(rows))
        check("list(source_actor=) excludes hand-written notes",
              all(e["source"]["actor"] == "import"
                  for _, e in idx4.list(source_actor="import")))
        check("a ref nobody wrote finds nothing", idx4.list(source_ref="import:nope") == [])

        # an index written before the extractor knew about `source` is
        # thrown away even though its head is perfectly current
        import json as _json
        stale = _json.loads(paths.index_path().read_text())
        stale["index_schema"] = 1
        for e in stale["entries"].values():
            e.pop("source", None)
        paths.index_path().write_text(_json.dumps(stale))
        idx5 = Index.load_or_rebuild(v)
        check("an older index schema forces a full walk",
              idx5.get("memory/conventions/imported.md", ).get("source", {}).get("ref")
              == "import:imp_1")

        os.environ.pop("VORI_HOME", None)


def main() -> int:
    asyncio.run(run())
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
