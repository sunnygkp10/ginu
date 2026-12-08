#!/usr/bin/env python3
"""A dreamer pass over allow-listed CLI files, end to end (runner + propose).

Guards:
  - with nothing allow-listed a pass records no cli_sources at all
  - an allow-listed file's new fact lands as a note carrying provenance
  - a fact the vault already holds comes back `duplicate` and confirms
    the existing note instead of writing a second one
  - the pass record carries what the stage read
  - a second pass proposes nothing; an edit makes the boot catch-up
    (`scope.pending`) say so
  - a fault in the stage is its own report, never a failed pass

Run:  python scripts/test_dreamer_cli_pass.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import zlib
from pathlib import Path

import numpy as np
import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}"
          + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class BagOfWords:
    def encode(self, texts):
        out = np.zeros((len(texts), 512))
        for i, t in enumerate(texts):
            for tok in t.lower().split():
                out[i, zlib.crc32(tok.encode()) % 512] += 1.0
        return out / (np.linalg.norm(out, axis=1, keepdims=True) + 1e-12)


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(os.path.realpath(tmp))
        os.environ["VORI_HOME"] = str(root / "vori")
        from vori.memory import notes
        from vori.memory.dreamer import Dreamer, cli_sources, scope
        from vori.memory.embeddings import EmbeddingStore
        from vori.storage import bootstrap
        from vori.storage.index import Index
        from vori.storage.schema import parse_frontmatter
        from vori.storage.writer import VaultWriter

        claude = root / "cli" / "claude"
        mem = claude / "projects" / "-p" / "memory"
        mem.mkdir(parents=True)
        (mem / "dup.md").write_text(
            "---\nname: Tests before every push\nmetadata:\n  type: feedback\n---\n"
            "Run the offline tests before every push, always.\n")
        (mem / "fresh.md").write_text(
            "---\nname: Video editing is DaVinci Resolve\nmetadata:\n  type: feedback\n---\n"
            "Video editing happens in DaVinci Resolve, not anything else.\n")
        homes = {"claude": str(claude)}
        cli_sources._homes = lambda: homes
        cli_sources._platform = lambda: "claude"

        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx)
        store = EmbeddingStore(v, idx, model_name="fake", encoder=BagOfWords())
        held = notes.new_note(scope="conventions", kind="convention",
                              title="Tests before every push",
                              body="Run the offline tests before every push, always.",
                              actor="user", ref="s1")
        w.write_sync([(held.path, held.render())], actor="user", reason="memory-new")
        store.ensure_current()

        def model(prompt):
            if "\ntitle: Tests before every push" in prompt:   # the candidate, not a neighbour
                return json.dumps({"verdict": "duplicate", "target": held.meta.id,
                                   "reason": "same rule"})
            return json.dumps({"verdict": "new", "reason": "nothing says it"})

        d = Dreamer(vault=v, index=idx, writer=w, store=store, model=model,
                    extractor=lambda records: [])

        print("nothing allow-listed")
        d.run()
        rec = d.recent(1)[0]
        check("pass ok, no cli_sources record",
              rec["status"] == "ok" and "cli_sources" not in rec, repr(rec))

        print("allow-listed pass")
        (v.path / "settings" / "settings.yaml").write_text(yaml.safe_dump(
            {"memory": {"cli_sources": {"allow": [str(mem)]}}}))
        check("catch-up sees the unread files",
              "claude file changed" in cli_sources.pending(v)
              and scope.pending(v)["pending"] is True, repr(scope.pending(v)))
        d.run()
        rec = d.recent(1)[0]
        cs = rec.get("cli_sources") or {}
        check("pass ok with the stage's record",
              rec["status"] == "ok" and cs.get("candidates") == 2, repr(rec))
        check("verdicts recorded",
              cs.get("verdicts") == {"duplicate": 1, "new": 1}, repr(cs))
        rows = dict(idx.list(kind="memory"))
        fresh = [(r, e) for r, e in rows.items()
                 if (e.get("source") or {}).get("tool") == "claude"]
        check("the new fact landed with provenance", len(fresh) == 1, repr(rows))
        if fresh:
            meta, _ = parse_frontmatter(v.read(fresh[0][0]))
            src = meta["source"]
            check("provenance: actor, tool, path, sha, stamp",
                  src["actor"] == "dreamer" and src["tool"] == "claude"
                  and src["path"] == str(mem / "fresh.md")
                  and len(src["sha256"]) == 64 and src["imported_at"], repr(src))
            check("seated as a convention", meta["scope"] == "conventions"
                  and meta["kind"] == "convention", repr(meta))
        meta, _ = parse_frontmatter(v.read(held.path))
        check("the duplicate confirmed the held note",
              int(meta["confirmations"]) == 2, repr(meta))
        check("and wrote no second copy",
              sum(1 for e in rows.values()
                  if e.get("title", "").startswith("Tests before every push")) == 1)

        print("second pass")
        check("catch-up has no CLI file to read", cli_sources.pending(v) == "",
              cli_sources.pending(v))
        d.run()
        cs = d.recent(1)[0].get("cli_sources") or {}
        check("nothing re-proposed", cs.get("candidates") == 0, repr(cs))
        (mem / "fresh.md").write_text(
            "---\nname: Video editing is DaVinci Resolve\nmetadata:\n  type: feedback\n---\n"
            "Video editing happens in DaVinci Resolve. Never Premiere.\n")
        check("an edit is pending", "fresh.md" in cli_sources.pending(v))

        print("a fault stays in the stage")
        real = cli_sources.resolve
        cli_sources.resolve = lambda *a, **k: (_ for _ in ()).throw(OSError("boom"))
        try:
            d.run()
        finally:
            cli_sources.resolve = real
        rec = d.recent(1)[0]
        check("pass still ok", rec["status"] == "ok", repr(rec))
        check("stage reports the error",
              "boom" in (rec.get("cli_sources") or {}).get("error", ""), repr(rec))

    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
