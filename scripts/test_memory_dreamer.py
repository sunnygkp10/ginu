#!/usr/bin/env python3
"""mem/8 — the dreamer.

Guards (memory spec §12 tests 6/7/8/9 + §8):
  - never deletes: a pass over a vault with obvious duplicates produces
    supersessions but the file count never decreases
  - queues config changes: a job whose "right fix" touches project.yaml
    yields an attention item, not a commit to that file
  - verdict derivation: zero attention items → routine; any →
    wants-a-look
  - forget then dream: a forgotten fact re-appearing in logs is not
    re-extracted
  - one pass at a time: run() during a pass acks None
  - pass record: from/to heads, offsets, counts, commits; second pass
    reads only the diff (no re-extraction of already-seen log lines)
  - a well-confirmed merged-away note queues instead of superseding

Run:  .venv/bin/python scripts/test_memory_dreamer.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import zlib

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.memory import forget as forget_mod, notes
from vori.memory.dreamer import Dreamer
from vori.memory.embeddings import EmbeddingStore
from vori.storage import bootstrap, logs
from vori.storage.index import Index
from vori.storage.schema import parse_frontmatter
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


def note_count(v) -> int:
    return sum(1 for p in (v.path / "memory").rglob("*.md"))


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx)
        store = EmbeddingStore(v, idx, model_name="fake", encoder=BagOfWords())

        def put(title, body, scope="decisions", **meta):
            n = notes.new_note(scope=scope, kind="decision", title=title,
                               body=body, actor="user", ref="s1")
            if meta:
                from vori.storage.schema import MemoryNoteMeta
                d = n.meta.model_dump(); d.update(meta)
                n.meta = MemoryNoteMeta.model_validate(d)
            w.write_sync([(n.path, n.render())], actor="user", reason="memory-new")
            return n

        # two notes saying the same thing (high bag-of-words overlap)
        a = put("Retry wrapper is reused for auth",
                "The auth token path uses the ingest retry wrapper policy.",
                confirmations=2)
        b = put("Auth reuses the ingest retry wrapper",
                "The auth token path uses the ingest retry wrapper policy.")
        put("Worktree per agent", "Each agent gets its own git worktree.")
        store.ensure_current()

        # the classifier: recognise the duplicate pair, everything else new
        def model(prompt):
            if "retry wrapper" in prompt.lower():
                # target must be the survivor (a: 2 confirmations)
                return json.dumps({"verdict": "duplicate", "target": a.meta.id})
            return json.dumps({"verdict": "new"})

        attention_log = []
        def attention(d):
            attention_log.append(d)
            return f"att_{len(attention_log)}"

        # extraction: one honest candidate, one forgotten one, and a
        # proposal whose fix would touch project.yaml (unsafe → queued)
        def extractor(records):
            out = [{"scope": "conventions", "kind": "convention",
                    "title": "Tests run before every push",
                    "body": "Seen across sessions."}]
            out.append({"scope": "conventions", "kind": "convention",
                        "title": "Forgotten convention",
                        "body": "Should never come back."})
            return out

        forgotten = put("Forgotten convention", "To be removed.",
                        scope="conventions")
        store.ensure_current()
        forget_mod.forget(vault=v, index=idx, writer=w, store=store,
                          note_id=forgotten.meta.id)

        logs.append("sessions/s1.jsonl", {"turn": "we push after tests"})

        d = Dreamer(vault=v, index=idx, writer=w, store=store, model=model,
                    extractor=extractor, attention=attention)

        print("first pass")
        n_before = note_count(v)
        pid = d.run()
        rec = d.recent(1)[0]
        check("pass recorded", rec["id"] == pid and rec["status"] == "ok", str(rec))
        check("never deletes", note_count(v) >= n_before,
              f"{n_before} → {note_count(v)}")
        bm, _ = parse_frontmatter(v.read(b.path))
        check("duplicate superseded, pointing at survivor",
              bm["status"] == "superseded" and bm["superseded_by"] == a.meta.id,
              str(bm.get("status")))
        check("merged counted", rec["counts"]["merged"] >= 1, str(rec["counts"]))
        check("extraction landed",
              v.exists("memory/conventions/tests-run-before-every-push.md"))
        check("forgotten not re-extracted",
              not v.exists("memory/conventions/forgotten-convention.md"))
        check("routine when nothing queued",
              rec["verdict"] == "routine" if not rec["attention_items"]
              else rec["verdict"] == "wants-a-look")

        print("unsafe mutation queues")
        d2 = Dreamer(vault=v, index=idx, writer=w, store=store, model=model,
                     attention=attention)
        d2._apply(("mutation",
                   [("projects/vori/project.yaml", "name: vori\n")],
                   "fix-project", "dreamer: edit project.yaml"),
                  "pass_x", rec["to_head"], {"merged": 0, "superseded": 0,
                  "extracted": 0, "retired": 0, "proposed": 0,
                  "reprocessed": 0}, [], lambda p: attention_log.append(p))
        check("project.yaml queued not committed",
              any("project.yaml" in json.dumps(p) for p in attention_log)
              and not v.exists("projects/vori/project.yaml"))

        print("verdict derivation + second pass reads the diff")
        def extractor2(records):
            lines = [ln for rows in records.values() for ln in rows]
            return [{"scope": "conventions", "kind": "convention",
                     "title": f"From line {i}", "body": ln}
                    for i, ln in enumerate(lines)]
        d3 = Dreamer(vault=v, index=idx, writer=w, store=store, model=model,
                     extractor=extractor2, attention=attention)
        pid3 = d3.run()
        rec3 = d3.recent(1)[0]
        check("second pass sees no old log lines",
              rec3["counts"]["extracted"] == 0, str(rec3["counts"]))
        logs.append("sessions/s1.jsonl", {"turn": "new line after pass"})
        pid4 = d3.run()
        rec4 = d3.recent(1)[0]
        check("only the new line extracts", rec4["counts"]["extracted"] == 1,
              str(rec4["counts"]))

        stale = put("Probably a night owl", "Inferred.", scope="about-me",
                    kind="assumption", last_confirmed="2026-01-01T00:00:00Z",
                    created="2026-01-01T00:00:00Z")
        store.ensure_current()
        d4 = Dreamer(vault=v, index=idx, writer=w, store=store, model=model,
                     attention=attention)
        d4.run()
        rec5 = d4.recent(1)[0]
        check("stale assumption → wants-a-look",
              rec5["verdict"] == "wants-a-look" and rec5["attention_items"],
              str(rec5))

        print("one at a time")
        import threading
        d5 = Dreamer(vault=v, index=idx, writer=w, store=store, model=model)
        started = threading.Event()
        def slow_extractor(records):
            started.set()
            import time; time.sleep(0.5)
            return []
        d5.extractor = slow_extractor
        p1 = d5.run(block=False)
        started.wait(2)
        check("second run acks None", d5.run(block=False) is None)
        import time
        for _ in range(50):
            if d5.status == "idle":
                break
            time.sleep(0.1)
        check("returns to idle", d5.status == "idle")

        print("on_change: the browser must see running before the first commit")
        seen: list[tuple[str, str | None]] = []

        def on_change():
            seen.append((d6.status, (d6.current or {}).get("stage")))

        d6 = Dreamer(vault=v, index=idx, writer=w, store=store, model=model,
                    extractor=extractor2, attention=attention,
                    on_change=on_change)
        d6.run()
        check("on_change fired at least at start, a stage, and finish",
              len(seen) >= 3, str(seen))
        check("the very first call already reads running, not idle",
              seen[0][0] == "running", str(seen[0]))
        check("a real stage name was seen mid-pass, not just start/finish",
              any(s == "consolidation" for _, s in seen), str(seen))
        check("the last call reads idle with no current stage",
              seen[-1] == ("idle", None), str(seen[-1]))

        print("on_change: a raising callback must not take the pass down with it")
        d7 = Dreamer(vault=v, index=idx, writer=w, store=store, model=model,
                    on_change=lambda: (_ for _ in ()).throw(RuntimeError("boom")))
        d7.run()
        check("the pass still completes", d7.recent(1)[0]["status"] in ("ok", "degraded"),
              str(d7.recent(1)[0]))

        os.environ.pop("VORI_HOME", None)
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
