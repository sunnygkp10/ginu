#!/usr/bin/env python3
"""workspace-boundaries T21 — the dreamer reads the desk (desk_source.py).

Guards:
  - a pass over a desk with a committed research note yields a memory note
    that cites `desk/<path>@<blob>` and does not carry the note's body
  - content only in the desk's working tree (a new file, or an edit to a
    committed one) is never read
  - the next pass proposes nothing; a new commit makes `scope.pending` say so
  - `memory.desk_source.enabled: false` switches it off
  - the dreamer package imports no desk write API

Run:  python scripts/test_dreamer_desk_source.py
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

import numpy as np
import yaml

ROOT = Path(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, str(ROOT))

FAILED = 0
BODY = "the secret finding about quokka migration"
EDIT = "an unmerged edit nobody committed"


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
        from vori import desk
        from vori.memory.dreamer import Dreamer, desk_source, scope
        from vori.memory.embeddings import EmbeddingStore
        from vori.storage import bootstrap
        from vori.storage.index import Index
        from vori.storage.schema import parse_frontmatter
        from vori.storage.writer import VaultWriter

        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx)
        store = EmbeddingStore(v, idx, model_name="fake", encoder=BagOfWords())
        d = Dreamer(vault=v, index=idx, writer=w, store=store,
                    model=lambda p: json.dumps({"verdict": "new", "reason": "x"}),
                    extractor=lambda records: [])

        print("no desk")
        d.run()
        rec = d.recent(1)[0]
        check("a missing desk is an empty desk", rec["status"] == "ok"
              and "desk_source" not in rec, repr(rec))

        print("a committed research note")
        desk.write("projects/quokka/research.md",
                   f"# Quokka migration\n\n{BODY}\n", actor="lane",
                   subject="research")
        desk.write("loose/stray.md", "# Stray\n\nnot filed under a scope\n",
                   actor="lane", subject="stray")
        check("catch-up sees it", "research.md" in desk_source.pending(v)
              and scope.pending(v)["pending"] is True, repr(scope.pending(v)))
        d.run()
        rec = d.recent(1)[0]
        ds = rec.get("desk_source") or {}
        check("pass ok, one candidate", rec["status"] == "ok"
              and ds.get("candidates") == 1, repr(rec))
        rows = dict(idx.list(kind="memory"))
        got = [r for r, e in rows.items()
               if (e.get("source") or {}).get("tool") == "desk"]
        check("one memory note from the desk", len(got) == 1, repr(rows))
        if got:
            meta, body = parse_frontmatter(v.read(got[0]))
            src = meta["source"]
            check("it cites desk/<path>@<sha>",
                  re.fullmatch(r"desk/projects/quokka/research\.md@[0-9a-f]{12}",
                               src["path"]) is not None, repr(src))
            check("filed under the project's scope",
                  meta["scope"] == "projects/quokka", repr(meta))
            check("it names the path", "projects/quokka/research.md" in body)
            check("it does not carry the body", BODY not in v.read(got[0]))

        print("the working tree is not read")
        wt = desk.ensure()
        (wt / "projects/quokka/research.md").write_text(
            f"# Edited heading\n\n{EDIT}\n")
        (wt / "projects/quokka/draft.md").write_text("# Uncommitted draft\n")
        check("catch-up sees nothing", desk_source.pending(v) == "",
              desk_source.pending(v))
        before = len(dict(idx.list(kind="memory")))
        d.run()
        rec = d.recent(1)[0]
        check("a second pass proposes nothing",
              (rec.get("desk_source") or {}).get("candidates", 0) == 0
              and len(dict(idx.list(kind="memory"))) == before, repr(rec))
        check("nothing from the working tree reached memory",
              not any(EDIT in v.read(r) or "Uncommitted draft" in v.read(r)
                     or "Edited heading" in v.read(r)
                      for r in dict(idx.list(kind="memory"))))

        print("a new commit is picked up; the switch works")
        desk.write("projects/quokka/more.md", "# More\n\nanother\n",
                   actor="lane", subject="more")
        check("catch-up sees the commit", "more.md" in desk_source.pending(v))
        (v.path / "settings" / "settings.yaml").write_text(yaml.safe_dump(
            {"memory": {"desk_source": {"enabled": False}}}))
        check("switched off: nothing pending", desk_source.pending(v) == "")
        (v.path / "settings" / "settings.yaml").write_text(yaml.safe_dump(
            {"memory": {"desk_source": {"enabled": True}}}))
        d.run()
        check("switched on: the commit lands",
              (d.recent(1)[0].get("desk_source") or {}).get("candidates") == 1)

    print("no desk write API in the dreamer")
    bad = []
    for p in sorted((ROOT / "vori/memory/dreamer").glob("*.py")):
        src = p.read_text(encoding="utf-8")
        if re.search(r"^\s*(from\s+\.+\s+import\s+[^\n]*\bdesk\b"
                     r"|from\s+(vori|\.+)\.?desk\b|import\s+vori\.desk\b)",
                     src, re.M) or re.search(r"\bDeskWriteRefused\b|desk\.write\(",
                                             src):
            bad.append(p.name)
    check("no module imports vori.desk", not bad, repr(bad))

    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
