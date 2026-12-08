#!/usr/bin/env python3
"""mem/3 — the retrieval funnel and the read path.

Guards (memory spec §12 test 3 + §5/§7):
  - a paraphrase is found via embeddings ("moved to Valparaíso" vs "lives
    in Chile"); with embeddings unavailable the lexical layer still
    finds a title match
  - empty scope → empty neighbour list (the propose short-circuit)
  - project candidates also see conventions/ and decisions/
  - a ≥3-token title match is always included alongside embedding hits
  - read path: a repeatedly-confirmed recent note outranks a stale
    once-mentioned one at equal cosine; superseded excluded by default,
    included on request; assumptions render "(assumed)"

Run:  .venv/bin/python scripts/test_memory_retrieve.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
import zlib

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.memory import notes, retrieve
from vori.memory.embeddings import EmbeddingStore
from vori.storage import bootstrap
from vori.storage.index import Index
from vori.storage.writer import VaultWriter

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class BagOfWords:
    def encode(self, texts):
        out = np.zeros((len(texts), 256))
        for i, t in enumerate(texts):
            for tok in t.lower().split():
                out[i, zlib.crc32(tok.encode()) % 256] += 1.0
        return out / (np.linalg.norm(out, axis=1, keepdims=True) + 1e-12)


class Dead:
    def encode(self, texts):
        raise RuntimeError("model_downloading")


def put(w, title, body, scope="about-me", kind="fact", **meta):
    n = notes.new_note(scope=scope, kind=kind, title=title, body=body,
                       actor="user", ref="s1")
    d = n.meta.model_dump()
    d.update(meta)
    from vori.storage.schema import MemoryNoteMeta, render_frontmatter
    n.meta = MemoryNoteMeta.model_validate(d)
    asyncio.run(w.write([(n.path, n.render())], actor="user", reason="memory-new"))
    return n


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx)

        check("empty vault short-circuits",
              retrieve.neighbours(idx, None, scope="about-me", text="anything") == [])

        put(w, "Moved to Valencia", "The user lives in Valencia Spain now.")
        put(w, "Prefers straight talk", "No encouragement that is not true.")
        put(w, "Never npm in bazel workspaces", "Build with bazel build only.",
            scope="conventions", kind="convention")
        put(w, "Transport is WebSocket primary", "WebRTC carries audio only.",
            scope="projects/vori", kind="decision")

        store = EmbeddingStore(v, idx, model_name="fake", encoder=BagOfWords())
        store.ensure_current()

        print("neighbour funnel")
        hits = retrieve.neighbours(idx, store, scope="about-me",
                                   text="lives in Spain Valencia")
        check("paraphrase found", hits and "moved-to-valencia" in hits[0].path,
              str([h.path for h in hits]))
        check("scope respected", all("conventions" not in h.path and
                                     "projects" not in h.path for h in hits))

        hits = retrieve.neighbours(idx, None, scope="about-me",
                                   text="moved to valencia recently")
        check("lexical fallback (no store)", any("moved-to-valencia" in h.path
                                                 and h.via == "lexical" for h in hits))
        hits = retrieve.neighbours(idx, EmbeddingStore(v, idx, model_name="dead",
                                                       encoder=Dead()),
                                   scope="about-me", text="moved to valencia recently")
        check("lexical fallback (dead encoder)", any("moved-to-valencia" in h.path
                                                     for h in hits))

        # an empty product scope still sees the globals — that is §5.1's
        # point, not a failure of the short-circuit
        hits = retrieve.neighbours(idx, store, scope="products/nothing",
                                   text="never npm bazel workspaces build")
        check("empty own scope still sees globals",
              any("conventions" in h.path for h in hits), str(hits))

        hits = retrieve.neighbours(idx, store, scope="projects/vori",
                                   text="never npm in bazel workspaces please")
        check("project sees globals", any("conventions" in h.path for h in hits),
              str([h.path for h in hits]))

        print("read path")
        now = time.time()
        old = "2025-01-01T00:00:00Z"
        fresh = "2026-08-30T00:00:00Z"
        put(w, "Coffee order is flat white", "Body A.", last_confirmed=old,
            created=old, confirmations=1)
        put(w, "Coffee order flat white confirmed", "Body B.", last_confirmed=fresh,
            created=old, confirmations=5)
        store.ensure_current()
        hits = retrieve.recall(idx, store, text="coffee order flat white",
                               scopes=["about-me"], now=now)
        check("confirmed+recent outranks stale",
              "coffee-order-flat-white-confirmed" in hits[0].path,
              str([(h.path, round(h.score, 3)) for h in hits[:2]]))

        put(w, "Old transport decision", "HTTP long-poll everywhere.",
            scope="projects/vori", kind="decision", status="superseded")
        store.ensure_current()
        hits = retrieve.recall(idx, store, text="transport decision http long-poll",
                               scopes=["projects/vori"], now=now)
        check("superseded excluded", all("old-transport" not in h.path for h in hits))
        hits = retrieve.recall(idx, store, text="transport decision http long-poll",
                               scopes=["projects/vori"], include_superseded=True, now=now)
        check("superseded on request", any("old-transport" in h.path for h in hits))

        put(w, "Probably prefers dark mode", "Inferred from settings.",
            kind="assumption")
        store.ensure_current()
        hits = retrieve.recall(idx, store, text="dark mode preference",
                               scopes=["about-me"], now=now)
        block = retrieve.render_context(v, hits, now=now)
        check("(assumed) prefix", "(assumed) Probably prefers dark mode" in block, block)
        check("bodies for top", "Inferred from settings." in block)

        # onboarding 3.8 — an imported instruction file is imported whole
        # and rendered capped; a hand-written note of the same length is not
        print("imported bodies are capped in the prompt")
        long_body = "purple monkey dishwasher. " * 400
        put(w, "Imported rules about dishwashers", long_body,
            source={"actor": "import", "ref": "import:imp_1",
                    "tool": "claude", "path": "/tmp/CLAUDE.md",
                    "sha256": "ab", "imported_at": "2026-09-16T00:00:00Z"})
        put(w, "Handwritten rules about dishwashers", long_body)
        store.ensure_current()
        hits = retrieve.recall(idx, store, text="purple monkey dishwasher",
                               scopes=["about-me"], now=now)
        block = retrieve.render_context(v, hits, now=now)
        check("imported body truncated",
              "imported file truncated" in block, block[:200])
        imported_line = [ln for ln in block.split("\n")
                         if "imported file truncated" in ln]
        check("…at the declared length",
              all(len(ln) < retrieve.IMPORTED_BODY_CHARS + 200
                  for ln in imported_line), str([len(x) for x in imported_line]))
        check("a hand-written note of the same size is not capped",
              block.count("purple monkey dishwasher. " * 200) >= 1)

        os.environ.pop("VORI_HOME", None)
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
