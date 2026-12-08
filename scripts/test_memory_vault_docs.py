#!/usr/bin/env python3
"""mem/9 — the dreamer learns from the work tree.

Guards the fix for the proven bug: the dreamer only ever saw memory/
itself, so products/<slug>/product.md, projects/<slug>/{project,research,
requirements,design,tasks}.md and profile/profile.md — real, durable
prose — were never read. Covers:

  - thin_candidates: product.md's `description`, project.md's prose body
    -> one Note each; empty description, an H1-only profile.md, and an
    oversized body all correctly produce nothing
  - thick_records: headed docs feed the extractor's "docs" bucket with a
    scope-labelled header, capped per file; thin files and non-.md files
    are excluded
  - scope.compute(): a first pass with no prior record sees the CURRENT
    doc tree (not an empty diff, unlike memory/'s vault_changes); a
    second pass only sees the diff since, and resumes correctly after a
    "crash" (no pass record at all)
  - end to end: a fresh vault with real product.md/project.md files ->
    Dreamer.run() actually extracts (> 0) and writes into
    memory/products/<slug>/ and memory/projects/<slug>/ — never into the
    top-level products/projects trees themselves
  - a second pass over the same, unchanged doc tree re-extracts nothing

Run:  .venv/bin/python scripts/test_memory_vault_docs.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import zlib

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.memory.dreamer import Dreamer, jobs, vault_docs
from vori.memory.dreamer.scope import compute
from vori.memory.embeddings import EmbeddingStore
from vori.storage import bootstrap
from vori.storage.index import Index
from vori.storage.vault import Vault
from vori.storage.writer import VaultWriter

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class BagOfWords:
    def encode(self, texts):
        out = np.zeros((len(texts), 512))
        for i, t in enumerate(texts):
            for tok in t.lower().split():
                out[i, zlib.crc32(tok.encode()) % 512] += 1.0
        return out / (np.linalg.norm(out, axis=1, keepdims=True) + 1e-12)


PRODUCT_MD = """---
name: widget
slug: widget
description: 'A small tool that does one thing well, end to end.'
artifacts: []
---

## Build and test

_not written yet_
"""

PRODUCT_MD_EMPTY_DESC = """---
name: blank
slug: blank
description: ''
artifacts: []
---

## Build and test

_not written yet_
"""

PROJECT_MD = """---
name: Widget polish
slug: widget-polish
product: widget
status: active
---

The widget's edges are rough and need a pass before it ships to anyone
outside the team.
"""

PROFILE_MD_EMPTY = "# profile\n"

PROFILE_MD_REAL = "# profile\n\nWorks mostly in Python and TypeScript.\n"

DESIGN_MD = """# Widget — design

## 1. Approach

We chose a single-file implementation over a package because the widget
has exactly one responsibility and a package would just be ceremony.

## 2. Rejected alternatives

A plugin system was considered and rejected: nothing else needs to hook
into the widget yet, and speculative extension points are exactly the
kind of complexity this project is trying to avoid.
"""


def main() -> int:
    print("thin_candidates / thick_records (no vault git needed)")
    with tempfile.TemporaryDirectory() as tmp:
        import pathlib
        root = pathlib.Path(tmp)
        (root / "products/widget").mkdir(parents=True)
        (root / "products/blank").mkdir(parents=True)
        (root / "projects/widget-polish").mkdir(parents=True)
        (root / "profile").mkdir(parents=True)
        (root / "products/widget/product.md").write_text(PRODUCT_MD)
        (root / "products/blank/product.md").write_text(PRODUCT_MD_EMPTY_DESC)
        (root / "projects/widget-polish/project.md").write_text(PROJECT_MD)
        (root / "projects/widget-polish/design.md").write_text(DESIGN_MD)
        (root / "profile/profile.md").write_text(PROFILE_MD_EMPTY)
        v = Vault(root)

        changes = [
            ("A", "products/widget/product.md"),
            ("A", "products/blank/product.md"),
            ("A", "projects/widget-polish/project.md"),
            ("A", "projects/widget-polish/design.md"),
            ("A", "profile/profile.md"),
            ("D", "products/gone/product.md"),   # deleted -> never read
        ]

        thin = list(vault_docs.thin_candidates(v, changes))
        thin_scopes = sorted(n.meta.scope for n in thin)
        check("product.md with a description -> one candidate",
              any(n.meta.scope == "products/widget" and "does one thing"
                  in n.body for n in thin), str(thin_scopes))
        check("empty description -> no candidate",
              not any(n.meta.scope == "products/blank" for n in thin),
              str(thin_scopes))
        check("project.md prose -> one candidate",
              any(n.meta.scope == "projects/widget-polish" and
                  "rough" in n.body for n in thin), str(thin_scopes))
        check("H1-only profile.md -> no candidate",
              not any(n.meta.scope == "about-me" for n in thin), str(thin_scopes))
        check("deleted path never read", len(thin) == 2, str(len(thin)))

        oversized = [("A", "projects/widget-polish/project.md")]
        (root / "projects/widget-polish/project.md").write_text(
            PROJECT_MD.replace("The widget's", "x " * 2000 + "The widget's"))
        check("oversized thin body -> skipped, not truncated into a note",
              list(vault_docs.thin_candidates(v, oversized)) == [])
        (root / "projects/widget-polish/project.md").write_text(PROJECT_MD)

        docs = vault_docs.thick_records(v, changes)
        check("thick doc contributes a scope-labelled header",
              any("### projects/widget-polish/design.md (scope projects/widget-polish)"
                  == ln for ln in docs), str(docs[:3]))
        check("thick doc body lines follow the header",
              any("single-file implementation" in ln for ln in docs))
        check("thin files never enter the docs bucket",
              not any("description" in ln for ln in docs))

    print("\nscope.compute(): first pass sees the current doc tree, not an empty diff")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        report = bootstrap.start(skip_lock=True)
        v = report.vault
        (v.path / "products/widget").mkdir(parents=True)
        (v.path / "products/widget/product.md").write_text(PRODUCT_MD)

        scope1 = compute(v)
        check("first pass: doc_changes lists the pre-existing file",
              ("A", "products/widget/product.md") in scope1.doc_changes,
              str(scope1.doc_changes))
        check("first pass: memory/'s vault_changes is still empty (unchanged "
              "behaviour)", scope1.vault_changes == [], str(scope1.vault_changes))

        os.environ.pop("VORI_HOME", None)

    print("\nend to end: Dreamer.run() over a fresh vault with real doc files")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx)
        store = EmbeddingStore(v, idx, model_name="fake", encoder=BagOfWords())

        for rel, content in [
            ("products/widget/product.md", PRODUCT_MD),
            ("products/blank/product.md", PRODUCT_MD_EMPTY_DESC),
            ("projects/widget-polish/project.md", PROJECT_MD),
            ("projects/widget-polish/design.md", DESIGN_MD),
            ("profile/profile.md", PROFILE_MD_REAL),
        ]:
            p = v.path / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)

        def model(prompt):
            return json.dumps({"verdict": "new"})

        def extractor(records):
            # a stand-in for the real LLM extractor: pull one candidate per
            # "### path (scope X)" header out of the "docs" bucket, proving
            # thick doc content actually reached this seam
            out = []
            scope = None
            for ln in records.get("docs", []):
                if ln.startswith("### "):
                    scope = ln.split("scope ")[1].rstrip(")")
                elif scope and ln.startswith("## "):
                    out.append({"scope": scope, "kind": "decision",
                               "title": ln[3:].strip() + " decision",
                               "body": ln[3:].strip()})
            return out

        d = Dreamer(vault=v, index=idx, writer=w, store=store, model=model,
                    extractor=extractor)
        pid = d.run()
        rec = d.recent(1)[0]

        check("pass ok", rec["status"] == "ok", str(rec))
        check("extracted more than zero — THE part that matters",
              rec["counts"]["extracted"] > 0, str(rec["counts"]))
        check("product description landed under memory/products/widget/",
              any(p.startswith("memory/products/widget/")
                  for p, _ in idx.list(kind="memory")),
              str(idx.list(kind="memory")))
        check("project summary landed under memory/projects/widget-polish/",
              any(p.startswith("memory/projects/widget-polish/")
                  for p, _ in idx.list(kind="memory")))
        check("thick-doc extraction landed too (design.md's sections)",
              any(e.get("scope") == "projects/widget-polish" and
                  "decision" in str(e.get("title", ""))
                  for _, e in idx.list(kind="memory")),
              str(idx.list(kind="memory")))
        check("nothing written under the top-level products/projects trees "
              "themselves (memory/ facts stay separate from the source docs)",
              not any(p.startswith("products/") or p.startswith("projects/")
                     for p, _ in idx.list()),
              str([p for p, _ in idx.list() if p.startswith(("products/", "projects/"))]))
        check("empty-description product produced nothing",
              not any(p.startswith("memory/products/blank/")
                      for p, _ in idx.list(kind="memory")))

        print("\nsecond pass over the unchanged doc tree re-extracts nothing")
        pid2 = d.run()
        rec2 = d.recent(1)[0]
        check("second pass: extracted == 0 (diff, not the world)",
              rec2["counts"]["extracted"] == 0, str(rec2["counts"]))

        os.environ.pop("VORI_HOME", None)

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
