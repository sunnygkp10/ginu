#!/usr/bin/env python3
"""What `CFG.MEMORY_ATTRIBUTION_FLOOR` and `_MARGIN` should be, measured.

The memory design leaves one thing unresolved: constant attribution gets noisy.
It needs a threshold — attribute when a memory genuinely changed the answer,
not on every hit of every turn.

A threshold picked by feel is a threshold nobody can argue with. This runs
the real `recall()` with the real encoder over a COPY of the live vault
(never the vault itself — this only ever reads) and prints what the two
conditions would actually do, over three kinds of turn:

  RIGHT     a note exists and the turn is about it → should attribute
  NO-NOTE   a plausible technical turn with no matching note → must not
  CHATTER   ordinary conversation → must not

NO-NOTE is the category that earns its keep. A margin-only rule passes it
badly: when every candidate is noise one of them still wins by a wide
margin, and the reply then credits a memory that had nothing to do with
it. Attributing the WRONG note is the worst outcome available here —
worse than attributing a weak one, and much worse than silence.

Run:  python scripts/measure_memory_attribution.py
      python scripts/measure_memory_attribution.py --vault ~/.vori/vault

The turn texts below are hand-written against one person's vault and will
go stale as it grows. Re-word them before trusting a re-run; the shape of
the output is the durable part, not these twenty-five sentences.
"""
from __future__ import annotations

import argparse
import os
import shutil
import statistics
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

#: Turns that a note in the vault genuinely answers.
RIGHT = [
    "does the entity binding store the name or the id",
    "when does the dreamer memory pass actually run",
    "can a subagent lane run python for me",
    "is the echo canceller the browser one now or ours",
    "is the speaker mute the master switch over the mic",
    "do tooltips move sideways on a phone",
    "should I measure the live page or read the diff",
    "is there a manual approval gate in the cdk pipeline",
    "do we use a motion library for animations",
    "do test fixtures have to match production shape",
]

#: Turns that sound exactly like the ones above and have no answer in the
#: vault at all. The whole point of the floor.
NO_NOTE = [
    "should I use npm to install this or something else",
    "what is the retry policy on the http client",
    "how big should the thread pool be",
    "which json library do we use for parsing",
    "is the database index on the created column",
]

#: What most turns actually are.
CHATTER = [
    "morning",
    "ok let's keep going",
    "what should I do next",
    "yeah that sounds right",
    "hang on a second",
    "can you have a look at that file",
    "I think we're nearly there",
    "right, where were we",
    "thanks, that's helpful",
    "let's wrap up for tonight",
]

FLOORS = (0.00, 0.35, 0.45, 0.50, 0.60)
MARGINS = (0.15, 0.25, 0.35, 0.50)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--vault", default="~/.vori/vault")
    ap.add_argument("--scopes", default="")
    args = ap.parse_args()

    src = os.path.expanduser(args.vault)
    if not os.path.isdir(src):
        print(f"no vault at {src}", file=sys.stderr)
        return 2

    tmp = tempfile.mkdtemp(prefix="memattr-")
    try:
        # A copy, always. This measures a live vault and must not be able
        # to write to one — `Index.load_or_rebuild` and `ensure_current`
        # both write, and VORI_HOME is what decides where.
        shutil.copytree(src, os.path.join(tmp, "vault"))
        os.environ["VORI_HOME"] = tmp

        from vori.memory import notes, retrieve
        from vori.memory.embeddings import EmbeddingStore
        from vori.storage import bootstrap
        from vori.storage.index import Index

        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        store = EmbeddingStore(v, idx)
        store.ensure_current()
        if store.status != "ready":
            print(f"encoder not ready ({store.status}) — recall would fall "
                  f"back to lexical and these numbers would mean nothing",
                  file=sys.stderr)
            return 2

        rows = list(idx.list(kind="memory", status="active"))
        if args.scopes:
            scopes = [s.strip() for s in args.scopes.split(",") if s.strip()]
        else:
            scopes = sorted({str(e.get("scope", "")) for _, e in rows
                             if e.get("scope")})
        print(f"{len(rows)} active notes, {len(scopes)} scopes, "
              f"encoder {store.model_name}\n")

        def probe(text):
            hs = retrieve.recall(idx, store, text=text, scopes=scopes)
            if not hs:
                return None
            second = hs[1].score if len(hs) > 1 else 0.0
            margin = (hs[0].score / second - 1.0) if second > 0 else float("inf")
            return hs[0].score, second, margin, str(hs[0].entry.get("title", ""))

        data = {}
        for label, texts in (("RIGHT", RIGHT), ("NO-NOTE", NO_NOTE),
                             ("CHATTER", CHATTER)):
            data[label] = [(t, probe(t)) for t in texts]
            print(f"== {label} ==")
            ms = []
            for t, p in data[label]:
                if p is None:
                    print(f"  (no hits)  {t}")
                    continue
                top, sec, m, title = p
                ms.append(m)
                print(f"  top={top:6.3f} 2nd={sec:6.3f} margin={m:6.3f}  "
                      f"{t[:40]:40s} -> {title[:38]}")
            if ms:
                fin = [m for m in ms if m != float("inf")]
                print(f"  min={min(ms):.3f} "
                      f"median={statistics.median(fin or ms):.3f} "
                      f"max={max(fin or ms):.3f}\n")

        print("== fires = (top >= floor) and (margin >= cut) ==")
        print(f"{'floor':>6} {'cut':>5} |{'RIGHT':>8}{'NO-NOTE':>9}"
              f"{'CHATTER':>9}   verdict")
        for floor in FLOORS:
            for cut in MARGINS:
                n = {}
                for label in data:
                    n[label] = sum(1 for _, p in data[label] if p
                                   and p[0] >= floor and p[2] >= cut)
                bad = n["NO-NOTE"] + n["CHATTER"]
                verdict = ("noisy" if bad else
                           "silent" if n["RIGHT"] <= len(RIGHT) // 2 else
                           "clean")
                print(f"{floor:6.2f} {cut:5.2f} |"
                      f"{n['RIGHT']:>5}/{len(RIGHT):<2}"
                      f"{n['NO-NOTE']:>6}/{len(NO_NOTE):<2}"
                      f"{n['CHATTER']:>6}/{len(CHATTER):<2}   {verdict}")
        print("\nPick the cheapest 'clean' row — the lowest floor and the "
              "highest margin that still fires on turns with a real answer. "
              "A row is only clean if BOTH wrong columns are zero.")
        from vori.config import CFG
        print(f"\nshipped: floor {CFG.MEMORY_ATTRIBUTION_FLOOR} "
              f"margin {CFG.MEMORY_ATTRIBUTION_MARGIN}")
        return 0
    finally:
        os.environ.pop("VORI_HOME", None)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
