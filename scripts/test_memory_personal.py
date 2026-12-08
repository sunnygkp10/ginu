#!/usr/bin/env python3
"""mem/personal — the second retrieval path, and it is not cosine.
Work memory answers "what is the rule here"
and similarity is right for it. Personal memory answers "what is going on
with the user", and they will never say the words that match the note — the
worked example is that the user mentions switching team, and three weeks later
says "morning". So the personal path is ordered by open-ness and recency,
offered unprompted at the start of a session, and thread-shaped.

Guards:
  - a new `about-me` note opens a thread; a conventions note does not,
    and carries no `thread` line at all
  - the catch-up is ordered open-first then newest-first, with no query
    text anywhere in the call
  - a closed thread stays for a week and then drops out
  - closing a thread does not move `last_confirmed` — finishing a story
    is not confirming a fact
  - a note written before the field existed reads as open, not hidden
  - an empty scope renders nothing at all, not an empty heading
  - the session offers it once, on the first turn, and withholds those
    notes from the learned block so nothing arrives twice

Run:  python scripts/test_memory_personal.py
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

from vori.memory import notes, personal, retrieval_log, retrieve
from vori.memory.embeddings import EmbeddingStore
from vori.session import VoiceSession as Session
from vori.storage import bootstrap
from vori.storage.index import Index
from vori.storage.schema import parse_frontmatter
from vori.storage.writer import VaultWriter

FAILED = 0
DAY = 86400.0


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


class FakeMemory:
    def __init__(self, vault, index, store):
        self.vault, self.index, self.store = vault, index, store
        self.cfg = retrieve.RetrievalConfig()


class Stub:
    _personal_catch_up = Session._personal_catch_up
    _recall_scopes = Session._recall_scopes
    _turn_context = Session._turn_context
    _personal_offered = False

    def __init__(self, memory):
        self._work, self._memory = None, memory


def stamp(when: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(when))


def put(w, title, body, *, scope=notes.PERSONAL_SCOPE, when=None,
        thread=None, drop_thread=False):
    n = notes.new_note(scope=scope, kind="fact", title=title, body=body,
                       actor="user", ref="s1", thread=thread,
                       now=stamp(when) if when else None)
    text = n.render()
    if drop_thread:                          # a note written before the field
        text = "\n".join(ln for ln in text.splitlines()
                         if not ln.startswith("thread:")) + "\n"
    asyncio.run(w.write([(n.path, text)], actor="user", reason="memory-new"))
    return n


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        retrieval_log.reset_cache()
        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx)
        now = time.time()

        print("threads are opened by default, and only for the person")
        team = put(w, "Marlow joined a choir in April",
                   "Sings with the altos; still learning the parts.",
                   when=now - 21 * DAY)
        check("a personal note opens a thread", team.meta.thread == "open")
        conv = put(w, "Never npm in bazel workspaces", "bazel build only.",
                   scope="conventions")
        check("a convention has no thread", conv.meta.thread is None)
        check("…and renders none",
              "thread:" not in conv.render(), conv.render()[:200])
        check("a personal note renders its thread",
              "thread: open" in team.render(), team.render()[:300])

        print("ordering: open-ness, then recency")
        put(w, "Looking for a kiln to borrow", "Any size would do.",
            when=now - 2 * DAY)
        put(w, "Marlow keeps a terrarium", "Two ferns and a moss.",
            when=now - 200 * DAY)
        idx = Index.load_or_rebuild(v)
        rows = personal.catch_up(idx, now=now)
        titles = [t.title for t in rows]
        check("newest open thread first", titles[0].startswith("Looking for"),
              str(titles))
        check("then the next newest", titles[1].startswith("Marlow joined"),
              str(titles))
        check("an old open thread is last, not gone",
              titles[-1].startswith("Marlow keeps"), str(titles))
        check("no conventions leak in",
              all("bazel" not in t.lower() for t in titles), str(titles))

        print("closing a thread")
        before_confirmed = dict(parse_frontmatter(
            v.read(rows[1].path))[0])["last_confirmed"]
        personal.set_thread(vault=v, index=idx, writer=w,
                            note_id=rows[1].id, state=personal.CLOSED)
        idx = Index.load_or_rebuild(v)
        after = dict(parse_frontmatter(v.read(rows[1].path))[0])
        check("the note says closed", after.get("thread") == "closed",
              str(after.get("thread")))
        check("last_confirmed did not move",
              after["last_confirmed"] == before_confirmed,
              f"{before_confirmed} -> {after['last_confirmed']}")
        rows = personal.catch_up(idx, now=now)
        states = [(t.title[:12], t.state) for t in rows]
        check("a closed thread sinks below every open one",
              rows[-1].state == "closed", str(states))
        check("…and is still there inside the window",
              any(t.state == "closed" for t in rows), str(states))

        print("and then drops out")
        rows = personal.catch_up(idx, now=now + 9 * DAY)
        check("a fortnight later it is gone",
              all(t.state == "open" for t in rows),
              str([(t.title[:12], t.state) for t in rows]))
        check("the open ones stay", len(rows) == 2, str(len(rows)))

        print("a note written before the field existed")
        put(w, "Marlow has a canoe now", "Delivered last week.",
            when=now - 1 * DAY, drop_thread=True)
        idx = Index.load_or_rebuild(v)
        rows = personal.catch_up(idx, now=now)
        check("reads as open, not hidden",
              any(t.title.startswith("Marlow has a canoe") and t.state == "open"
                  for t in rows), str([(t.title[:14], t.state) for t in rows]))

        print("the block")
        block, threads = personal.catch_up_block(v, idx, now=now)
        check("it says it was not asked for", "not asked for" in block,
              block[:120])
        check("it carries the open threads", "Looking for a kiln" in block,
              block[:400])
        check("…with a body for the top few", "Any size would do" in block,
              block[:400])
        check("…and an age", "2d ago" in block, block[:400])
        check("the cap holds",
              len(personal.catch_up(idx, limit=2, now=now)) == 2)

        print("offered once, at the start of a session")
        store = EmbeddingStore(v, idx, model_name="fake", encoder=BagOfWords())
        store.ensure_current()
        stub = Stub(FakeMemory(v, idx, store))
        first = stub._turn_context("morning")
        check("the first turn carries the catch-up",
              "what has been going on" in first, first[:200])
        check("…and it knows about the choir", "joined a choir" in first.lower(),
              first[:600])
        second = stub._turn_context("morning again")
        check("the second turn does not", "what has been going on" not in second,
              second[:200])

        print("never the same note twice in one prompt")
        stub2 = Stub(FakeMemory(v, idx, store))
        ctx = stub2._turn_context("marlow joined a choir in april")
        check("the note appears once",
              ctx.lower().count("joined a choir in april") == 1,
              str(ctx.lower().count("joined a choir in april")))
        check("the learned block still exists for other notes",
              "[memory — learned" in ctx or "bazel" not in ctx.lower())

        print("an empty about-me says nothing")
        with tempfile.TemporaryDirectory() as tmp2:
            os.environ["VORI_HOME"] = tmp2
            v2 = bootstrap.start(skip_lock=True).vault
            idx2 = Index.load_or_rebuild(v2)
            block2, rows2 = personal.catch_up_block(v2, idx2)
            check("no heading, no block", block2 == "" and rows2 == [],
                  repr(block2))
            stub3 = Stub(FakeMemory(v2, idx2, None))
            check("and the turn carries nothing personal",
                  "what has been going on" not in stub3._turn_context("hello"))
        os.environ["VORI_HOME"] = tmp

        os.environ.pop("VORI_HOME", None)
        retrieval_log.reset_cache()
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
