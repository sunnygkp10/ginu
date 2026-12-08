#!/usr/bin/env python3
"""Ghost index rows must not wedge the embedding store.

A note moved by hand leaves an index row whose file no longer exists. That
once crashed `EmbeddingStore.ensure_current()` on every boot (FileNotFoundError
in `_embed_rows`), so `_loaded` never became True, `vectors.npz` was never
saved and every `reembed()` was skipped.

Guards:
  - ensure_current completes over a ghost row, saves vectors.npz, sets loaded
  - a following reembed() is not skipped and embeds the new note
  - the ghost gets no vector and is dropped from the index
  - Index.load_or_rebuild drops cached rows whose file is gone
  - the model-present check looks at the HF cache directory name

Run:  python scripts/test_memory_ghost_rows.py   (temp VORI_HOME only)
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import zlib
from pathlib import Path

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from vori.memory import notes
from vori.memory.embeddings import EmbeddingStore
from vori.storage import bootstrap, cache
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
        out = np.zeros((len(texts), 64))
        for i, t in enumerate(texts):
            for tok in t.lower().split():
                out[i, zlib.crc32(tok.encode()) % 64] += 1.0
        return out / (np.linalg.norm(out, axis=1, keepdims=True) + 1e-12)


def make_note(w, title, body):
    n = notes.new_note(scope="decisions", kind="decision", title=title,
                       body=body, actor="user", ref="s1")
    asyncio.run(w.write([(n.path, n.render())], actor="user", reason="memory-new"))
    return n


def main() -> int:
    check("tests import this worktree's vori",
          os.path.realpath(sys.modules["vori"].__file__).startswith(os.path.realpath(ROOT)),
          sys.modules["vori"].__file__)
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx)
        a = make_note(w, "Alpha", "alpha bravo charlie")
        make_note(w, "Delta", "delta echo foxtrot")

        ghost = "memory/about-me/moved-by-hand.md"
        idx.entries[ghost] = dict(idx.entries[a.path], id="mem_GHOST",
                                  content_hash="deadbeef")
        idx.save()
        check("ghost file really absent", not (v.path / ghost).exists())

        store = EmbeddingStore(v, idx, model_name="fake", encoder=BagOfWords())
        try:
            store.ensure_current()
            raised = ""
        except Exception as e:  # noqa: BLE001
            raised = repr(e)
        check("ensure_current completes", raised == "", raised)
        check("store marked loaded", store._loaded)
        check("vectors.npz saved", (cache.path(store._area) / "vectors.npz").exists())
        check("ghost has no vector", ghost not in store.paths_)
        check("real notes embedded", len(store.ids) == 2, str(len(store.ids)))
        check("ghost dropped from index", ghost not in idx.entries)

        c = make_note(w, "Golf", "golf hotel india")
        store.reembed([c.path])
        check("reembed not skipped",
              store.last_reembed.get("ok") is True and not store.last_reembed.get("skipped"),
              str(getattr(store, "last_reembed", None)))
        check("new note has a vector", c.path in store.paths_)

        print("index self-heal on load")
        idx.entries[ghost] = dict(idx.entries[a.path], id="mem_GHOST2")
        idx.save()
        idx2 = Index.load_or_rebuild(v)
        check("load_or_rebuild drops missing-file rows", ghost not in idx2.entries)
        check("real rows kept", a.path in idx2.entries)

        print("model-present check")
        from vori.inference.backends import embed_minilm_torch as m
        src = Path(m.__file__).read_text()
        check("checks models-- HF dir", "models--" in src)
    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
