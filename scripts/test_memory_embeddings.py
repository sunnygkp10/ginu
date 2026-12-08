#!/usr/bin/env python3
"""mem/2 — the embedding store.

Guards (memory spec §12 tests 4/5, §6):
  - full build embeds every memory note; query ranks a related text above
    an unrelated one (fake bag-of-words encoder)
  - incremental: after three note writes only three vectors change;
    manifest head equals HEAD; delete cache/embeddings → identical top-k
    after rebuild
  - the belt-and-braces hash check re-embeds a note the diff missed
  - a model switch writes a new directory, leaves the old untouched, and
    never mixes vectors (manifest model checked on load)
  - deletes drop vectors

Run:  .venv/bin/python scripts/test_memory_embeddings.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import zlib

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.memory import notes
from vori.memory.embeddings import EmbeddingStore
from vori.storage import bootstrap, cache, logs, paths
from vori.storage.index import Index
from vori.storage.writer import VaultWriter

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class BagOfWords:
    """Deterministic fake encoder: overlapping vocabulary → high cosine."""
    calls: list[list[str]]

    def __init__(self):
        self.calls = []

    def encode(self, texts):
        self.calls.append(list(texts))
        out = np.zeros((len(texts), 256))
        for i, t in enumerate(texts):
            for tok in t.lower().split():
                out[i, zlib.crc32(tok.encode()) % 256] += 1.0
        norms = np.linalg.norm(out, axis=1, keepdims=True) + 1e-12
        return out / norms


def make_note(w, title, body, scope="decisions"):
    n = notes.new_note(scope=scope, kind="decision", title=title, body=body,
                       actor="user", ref="s1")
    asyncio.run(w.write([(n.path, n.render())], actor="user", reason="memory-new"))
    return n


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx)

        make_note(w, "Moved to Valencia", "The user moved to Valencia in Spain.")
        make_note(w, "Retry wrapper reuse", "The auth token path uses the ingest retry wrapper.")
        make_note(w, "Worktree per agent", "Each agent runs in its own git worktree.")

        enc = BagOfWords()
        store = EmbeddingStore(v, idx, model_name="fake-mini", encoder=enc)
        store.ensure_current()

        print("full build + query")
        check("three vectors", len(store.ids) == 3, str(len(store.ids)))
        hits = store.query("lives in Spain Valencia", k=2)
        check("related ranks first", hits and "moved-to-valencia" in hits[0][0], str(hits))

        print("incremental")
        n_calls = len(enc.calls)
        make_note(w, "Ingest lag alarm", "Add an alarm when ingest lag grows.")
        make_note(w, "Beta stage tests", "Integration tests hit the beta stage.")
        make_note(w, "One retry policy", "One retry policy one place to tune it.")
        store2 = EmbeddingStore(v, idx, model_name="fake-mini", encoder=enc)
        store2.ensure_current()
        new_texts = [t for call in enc.calls[n_calls:] for t in call]
        check("only three embedded", len(new_texts) == 3, str(len(new_texts)))
        check("manifest head == HEAD",
              cache.manifest("embeddings/fake-mini")["built_from_head"] == v.head())
        check("six vectors", len(store2.ids) == 6)

        print("delete cache → identical top-k")
        # Captured over the SAME six-note corpus `hits3` below queries — not
        # the three-note `hits` above. That mismatch (M3)
        # made this compare across two different corpora and pass only
        # because none of the three later notes usually outranked it.
        base_top = store2.query("lives in Spain Valencia", k=2)[0]
        cache.invalidate("embeddings/fake-mini")
        store3 = EmbeddingStore(v, idx, model_name="fake-mini", encoder=enc)
        store3.ensure_current()
        hits3 = store3.query("lives in Spain Valencia", k=2)
        check("rebuild identical", hits3[0][0] == base_top[0]
              and abs(hits3[0][1] - base_top[1]) < 1e-9, str(hits3))

        print("belt and braces")
        rel = "memory/decisions/worktree-per-agent.md"
        content = v.read(rel).replace("its own git worktree",
                                      "a dedicated git worktree checkout")
        # write around the store's hook: writer without post_commit
        asyncio.run(w.write([(rel, content)], actor="user", reason="memory-refine"))
        store4 = EmbeddingStore(v, idx, model_name="fake-mini", encoder=enc)
        store4.ensure_current()
        i = store4.paths_.index(rel)
        check("stale hash re-embedded",
              store4.hashes[i] == idx.get(rel)["content_hash"])

        print("model switch")
        enc2 = BagOfWords()
        other = EmbeddingStore(v, idx, model_name="fake-gemma", encoder=enc2)
        other.ensure_current()
        check("new directory", cache.manifest("embeddings/fake-gemma") is not None)
        check("old untouched", cache.manifest("embeddings/fake-mini")["model"] == "fake-mini")
        check("no mixing on load",
              all(m["model"] == name for name, m in
                  [("fake-mini", cache.manifest("embeddings/fake-mini")),
                   ("fake-gemma", cache.manifest("embeddings/fake-gemma"))]))

        print("reembed hook + drop")
        store4.reembed([rel])
        check("hook re-embeds touched", store4.hashes[store4.paths_.index(rel)]
              == idx.get(rel)["content_hash"])
        check("last_reembed records success",
              store4.last_reembed.get("ok") is True
              and store4.last_reembed.get("paths") == [rel])
        asyncio.run(w.write([(rel, None)], actor="user", reason="forget"))
        store4.reembed([rel])
        check("hook drops deleted", rel not in store4.paths_)

        print("re-index observability (§8 step 5)")
        check("stale_count is zero on a current store", store4.stale_count() == 0)
        rel2 = "memory/decisions/one-retry-policy.md"
        content2 = v.read(rel2).replace("one place to tune it",
                                        "one place, never two, to tune it")
        # write around the store's hook, like the belt-and-braces case above
        asyncio.run(w.write([(rel2, content2)], actor="user", reason="memory-refine"))
        check("a write the hook never saw shows up as stale",
              store4.stale_count() == 1, str(store4.stale_count()))

        before = len(logs.tail("memory/reindex.jsonl", 100))
        store5 = EmbeddingStore(v, idx, model_name="fake-mini", encoder=enc)
        store5.reembed([rel2])          # not loaded — skips, logs, never raises
        check("an unloaded store skips and records it",
              store5.last_reembed.get("skipped") is True
              and store5.last_reembed.get("ok") is False)
        after = logs.tail("memory/reindex.jsonl", 100)
        check("the skip is logged to reindex.jsonl", len(after) == before + 1)

        class BoomEncoder:
            def encode(self, texts):
                raise RuntimeError("encoder is down")

        store4.encoder = BoomEncoder()
        store4.reembed([rel2])
        check("a failed reembed is recorded, not raised",
              store4.last_reembed.get("ok") is False
              and "encoder is down" in store4.last_reembed.get("error", ""))
        after2 = logs.tail("memory/reindex.jsonl", 100)
        check("the failure is logged too", len(after2) == len(after) + 1)

        os.environ.pop("VORI_HOME", None)
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
