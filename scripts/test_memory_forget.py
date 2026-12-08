#!/usr/bin/env python3
"""mem/6 — forget and the re-extraction shield.

Guards (memory spec §10, §12 test 9 shield half):
  - forget by id: one commit (Vori-Reason: forget), file gone, vector
    gone, index entry gone
  - a note that superseded another leaves the older note superseded —
    forgetting is not reverting
  - forgotten.jsonl records id + title hash; is_forgotten matches the
    same fact re-phrased only when the normalised title matches (case
    and spacing insensitive)
  - unknown id → NotFound

Run:  .venv/bin/python scripts/test_memory_forget.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import zlib

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.memory import forget as forget_mod, notes
from vori.memory.embeddings import EmbeddingStore
from vori.storage import bootstrap, git
from vori.storage.index import Index
from vori.storage.schema import MemoryNoteMeta, parse_frontmatter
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


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx)
        store = EmbeddingStore(v, idx, model_name="fake", encoder=BagOfWords())

        older = notes.new_note(scope="decisions", kind="decision",
                               title="Use HTTP long-poll", body="Old way.",
                               actor="user", ref="s0")
        newer = notes.new_note(scope="decisions", kind="decision",
                               title="Use WebSocket transport", body="New way.",
                               actor="user", ref="s1")
        om = older.meta.model_dump(); om["status"] = "superseded"
        om["superseded_by"] = newer.meta.id
        older.meta = MemoryNoteMeta.model_validate(om)
        nm = newer.meta.model_dump(); nm["supersedes"] = older.meta.id
        newer.meta = MemoryNoteMeta.model_validate(nm)
        w.write_sync([(older.path, older.render()), (newer.path, newer.render())],
                     actor="user")
        store.ensure_current()

        print("forget by id")
        n0 = git.log(v.path).count("\x1e")
        forget_mod.forget(vault=v, index=idx, writer=w, store=store,
                          note_id=newer.meta.id)
        check("one commit", git.log(v.path).count("\x1e") == n0 + 1)
        check("reason trailer", "Vori-Reason: forget" in git.log(v.path, max_count=1))
        check("file gone", not v.exists(newer.path))
        check("index gone", idx.get(newer.path) is None)
        check("vector gone", newer.path not in store.paths_)

        print("no resurrection")
        om2, _ = parse_frontmatter(v.read(older.path))
        check("older stays superseded", om2["status"] == "superseded"
              and om2["superseded_by"] == newer.meta.id)

        print("shield")
        check("forgotten by title", forget_mod.is_forgotten("Use WebSocket transport"))
        check("case/space insensitive",
              forget_mod.is_forgotten("  use   WEBSOCKET transport "))
        check("other titles unaffected", not forget_mod.is_forgotten("Use HTTP long-poll"))

        print("unknown id")
        try:
            forget_mod.forget(vault=v, index=idx, writer=w, note_id="mem_NOPE")
            check("NotFound", False)
        except forget_mod.NotFound:
            check("NotFound", True)

        os.environ.pop("VORI_HOME", None)
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
