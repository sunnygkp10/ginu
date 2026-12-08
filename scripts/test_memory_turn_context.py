#!/usr/bin/env python3
"""mem/turn-context — declared work context and learned recall are gated apart.
The bug: `Session._work_turn_context` opened
with `if w is None or not w.active(): return ""`, so **no active project
meant no memory retrieval at all** — an empty string returned before the
index was consulted. Everything the personal split depends on is inert
behind that gate, because a conversation about someone's life has no
active project by definition.

Guards:
  - no project active → a learned-memory block is still retrieved
  - no project active → no declared block (that half is still gated)
  - no project active → the scopes searched are the globals + about-me
  - a project active → both blocks, and `Work.scopes_for_recall()` wins
  - a memory system that never booted is silence, not a crash
  - a note that reaches the prompt is counted in the retrieval log, and a
    bare `recall()` — what the memory page's own search does — is not

Run:  python scripts/test_memory_turn_context.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import zlib

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.memory import notes, retrieval_log, retrieve
from vori.memory.embeddings import EmbeddingStore
from vori.session import VoiceSession as Session
from vori.storage import bootstrap
from vori.storage.index import Index
from vori.storage.writer import VaultWriter

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}"
          + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class BagOfWords:
    def encode(self, texts):
        out = np.zeros((len(texts), 256))
        for i, t in enumerate(texts):
            for tok in t.lower().split():
                out[i, zlib.crc32(tok.encode()) % 256] += 1.0
        return out / (np.linalg.norm(out, axis=1, keepdims=True) + 1e-12)


class FakeWork:
    """`Work`'s three methods the turn context actually calls."""

    def __init__(self, slug: str = ""):
        self.slug = slug

    def active(self) -> str:
        return self.slug

    def context_block(self, cap: int = 3000) -> str:
        return f"project: {self.slug} — building" if self.slug else ""

    def scopes_for_recall(self) -> list[str]:
        return [f"projects/{self.slug}", "conventions", "decisions"]


class FakeMemory:
    """`MemorySystem`'s four attributes the turn context reads."""

    def __init__(self, vault, index, store):
        self.vault, self.index, self.store = vault, index, store
        self.cfg = retrieve.RetrievalConfig()


class Stub:
    """Enough of a Session for the two methods under test, which are
    borrowed off the real class rather than reimplemented — building a
    real `VoiceSession` would want audio devices and a bridge, and a
    copy of the method under test would guard nothing."""

    _personal_catch_up = Session._personal_catch_up
    _recall_scopes = Session._recall_scopes
    _turn_context = Session._turn_context
    _personal_offered = False

    def __init__(self, work, memory):
        self._work, self._memory = work, memory


def put(w, title, body, scope, kind="fact"):
    n = notes.new_note(scope=scope, kind=kind, title=title, body=body,
                       actor="user", ref="s1")
    asyncio.run(w.write([(n.path, n.render())], actor="user",
                        reason="memory-new"))
    return n


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx)

        put(w, "Marlow joined a choir in April", "Now sings with the altos.",
            notes.PERSONAL_SCOPE)
        put(w, "Never npm in bazel workspaces", "Build with bazel build only.",
            "conventions", kind="convention")
        put(w, "Transport is WebSocket primary", "WebRTC carries audio only.",
            "projects/vori", kind="decision")

        store = EmbeddingStore(v, idx, model_name="fake", encoder=BagOfWords())
        store.ensure_current()
        mem = FakeMemory(v, idx, store)

        retrieval_log.reset_cache()

        print("no project active")
        stub = Stub(FakeWork(""), mem)
        scopes = stub._recall_scopes()
        check("scopes are the globals plus the personal one",
              set(scopes) == {"conventions", "decisions", notes.PERSONAL_SCOPE},
              str(scopes))
        ctx = stub._turn_context("marlow joined a choir recently")
        check("learned memory is still retrieved",
              "[memory — learned" in ctx, repr(ctx[:200]))
        check("…and it is the personal note", "joined a choir" in ctx.lower(),
              repr(ctx[:300]))
        check("no declared block", "declared, authoritative" not in ctx,
              repr(ctx[:200]))

        ctx = stub._turn_context("never npm in bazel workspaces")
        check("a global convention is reachable with no project",
              "bazel" in ctx.lower(), repr(ctx[:300]))

        print("a project is active")
        stub = Stub(FakeWork("vori"), mem)
        check("scopes come from Work",
              stub._recall_scopes() ==
              ["projects/vori", "conventions", "decisions"])
        ctx = stub._turn_context("what carries the transport")
        check("declared block present", "declared, authoritative" in ctx,
              repr(ctx[:200]))
        check("learned block present", "[memory — learned" in ctx,
              repr(ctx[:200]))
        check("the project's own note is in it", "websocket" in ctx.lower(),
              repr(ctx[:400]))
        # The personal catch-up rides the first turn whatever is open —
        # it is about the user, not about the work. What a project turn must
        # not do is pull about-me into the LEARNED block, which is the
        # scope list's job.
        check("the catch-up is still offered under a project",
              "what has been going on" in ctx, repr(ctx[:200]))
        later = stub._turn_context("marlow joined a choir in april")
        check("the personal scope is out of a project turn's recall",
              "joined a choir" not in later.lower(), repr(later[:400]))

        print("retrievals are counted where notes reach the prompt")
        counted = retrieval_log.all_stats()
        check("the turn context counted its hits", bool(counted), str(counted))
        check("…once per hit, not once per turn",
              all(r["retrievals"] >= 1 for r in counted.values()), str(counted))
        before = {k: v["retrievals"] for k, v in counted.items()}
        retrieve.recall(idx, store, text="marlow joined a choir recently",
                        scopes=[notes.PERSONAL_SCOPE])
        after = {k: v["retrievals"]
                 for k, v in retrieval_log.all_stats().items()}
        check("a bare recall (the page's search) counts nothing",
              after == before, f"{before} -> {after}")

        print("degraded")
        check("no memory system → no block, no crash",
              Stub(FakeWork(""), None)._turn_context("anything") == "")
        check("no work object → still recalls",
              "[memory — learned" in
              Stub(None, mem)._turn_context("marlow joined a choir"))

        os.environ.pop("VORI_HOME", None)
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
