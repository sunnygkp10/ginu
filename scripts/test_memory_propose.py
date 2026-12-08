#!/usr/bin/env python3
"""mem/5 — the reconcile pipeline end to end.

Guards (memory spec §12 test 1, full path):
  - new → one file lands, one commit, memory-new trailers
  - duplicate → no body change, confirmations +1, last_confirmed moves,
    created unchanged, one commit
  - refinement → body replaced with merged_body
  - contradiction → two files in one commit, pointers both ways
  - empty scope → new with zero model calls
  - every reconcile appends a record to logs/memory/reconcile.jsonl
  - vectors track: the touched note is re-embedded

Run:  .venv/bin/python scripts/test_memory_propose.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import zlib

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.memory import notes
from vori.memory.embeddings import EmbeddingStore
from vori.memory.propose import propose
from vori.storage import bootstrap, git, logs
from vori.storage.index import Index
from vori.storage.schema import parse_frontmatter
from vori.storage.writer import Conflict, VaultWriter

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


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx)
        store = EmbeddingStore(v, idx, model_name="fake", encoder=BagOfWords())
        store.ensure_current()
        model_calls = {"n": 0}
        script = {"verdict": "new"}

        def model(prompt):
            model_calls["n"] += 1
            return json.dumps(script)

        def run(title, body, scope="about-me"):
            cand = notes.new_note(scope=scope, kind="fact", title=title,
                                  body=body, actor="user", ref="s1")
            return propose(cand, vault=v, index=idx, writer=w, store=store,
                           model=model)

        print("new in an empty scope")
        r = run("Moved to Valencia", "The user lives in Valencia now.")
        check("no model call", model_calls["n"] == 0)
        check("file landed", v.exists(r.primary_path) and r.verdict == "new")
        check("trailer", "Vori-Reason: memory-new" in git.log(v.path, max_count=1))
        first_path = r.primary_path
        meta0, _ = parse_frontmatter(v.read(first_path))

        print("duplicate")
        script = {"verdict": "duplicate", "target": meta0["id"]}
        n0 = git.log(v.path).count("\x1e")
        r = run("Lives in Valencia", "The user lives in Valencia Spain.")
        meta1, body1 = parse_frontmatter(v.read(first_path))
        check("model called once", model_calls["n"] == 1)
        check("touch not rewrite", meta1["confirmations"] == 2
              and meta1["created"] == meta0["created"]
              and meta1["last_confirmed"] >= meta0["last_confirmed"]
              and "Spain" not in body1)
        check("one commit", git.log(v.path).count("\x1e") == n0 + 1
              and r.verdict == "duplicate")
        check("vector tracks", store.hashes[store.paths_.index(first_path)]
              == idx.get(first_path)["content_hash"])

        print("refinement")
        meta1, _ = parse_frontmatter(v.read(first_path))
        script = {"verdict": "refinement", "target": meta1["id"],
                  "merged_body": "Lives in Valencia, Spain (moved March 2026)."}
        r = run("Valencia is in Spain", "Valencia Spain March 2026.")
        meta2, body2 = parse_frontmatter(v.read(first_path))
        check("body replaced", "moved March 2026" in body2
              and meta2["confirmations"] == 3 and r.verdict == "refinement")

        print("contradiction")
        meta2, _ = parse_frontmatter(v.read(first_path))
        script = {"verdict": "contradiction", "target": meta2["id"]}
        n0 = git.log(v.path).count("\x1e")
        r = run("Moved to Malaga", "The user moved to Malaga.")
        check("one commit two files", git.log(v.path).count("\x1e") == n0 + 1)
        old_meta, _ = parse_frontmatter(v.read(first_path))
        new_meta, _ = parse_frontmatter(v.read(r.primary_path))
        check("pointers", old_meta["status"] == "superseded"
              and old_meta["superseded_by"] == new_meta["id"]
              and new_meta["supersedes"] == old_meta["id"])
        check("supersede trailer", "memory-supersede" in git.log(v.path, max_count=1))

        print("reconcile log")
        rows = [json.loads(x) for x in logs.tail("memory/reconcile.jsonl", 10)]
        check("four records", len(rows) == 4, str(len(rows)))
        check("record shape", rows[-1]["verdict"] == "contradiction"
              and rows[-1]["commit"] and "neighbour_ids" in rows[-1])

        print("title collision refused, not overwritten (M1)")
        script = {"verdict": "new"}
        r = run("Owns a bike", "The user owns a bike.")
        check("first note landed", v.exists(r.primary_path) and r.verdict == "new")
        bike_path = r.primary_path
        before = v.read(bike_path)

        try:
            run("Owns a bike!", "A completely different note.")
            check("second call refused as a Conflict", False,
                  "propose() did not raise Conflict")
        except Conflict:
            check("second call refused as a Conflict", True)

        check("first note's content untouched on disk", v.read(bike_path) == before)

        os.environ.pop("VORI_HOME", None)
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
