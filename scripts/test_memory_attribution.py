#!/usr/bin/env python3
"""mem/attribution — memory becomes visible in the conversation (§4).

Both halves of memory attribution, which the design calls
"the main idea":

  1. **Attribution on use** — a retrieved note reaches the model already
     marked, and the prompt asks for the mention in the sentence.
  2. **Notification on write** — a memory created during a turn shows
     itself then, in one quiet line.

**What this file can and cannot assert.** The attribution itself is a
clause the MODEL writes; no unit test can check a string for it. What is
testable — and what the design's open risk actually lives in — is the
SEAM: how many notes are marked attributable, and when. So every guard
here counts marks in the block that reaches the prompt:

  - a turn where nothing clears the margin marks exactly ZERO
  - a turn where something does marks exactly ONE
  - a turn with twelve hits never marks more than one
  - a turn that marks nothing renders byte-for-byte what it always did

**The red proof runs every time.** A guard nobody has watched fail is not
evidence, so `--quiet` aside this script always installs three deliberately
broken rules — margin dropped, floor dropped, everything marked — and fails
unless each guard catches its own break. Nothing on disk is edited to do
it: the broken rule is passed in, which is also why the guards take the
rule as an argument rather than reaching for it.

Run:  python scripts/test_memory_attribution.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import zlib

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import prompts
from vori.config import CFG
from vori.memory import announce, notes, retrieve
from vori.memory.embeddings import EmbeddingStore
from vori.memory.retrieve import Hit
from vori.storage import bootstrap
from vori.storage.index import Index
from vori.storage.writer import VaultWriter

FAILED = 0
#: The guard arithmetic is pinned to explicit numbers, not to the shipped
#: defaults — retuning `CFG.MEMORY_ATTRIBUTION_*` is a config change and
#: must not turn this file red. The defaults get one guard of their own.
FLOOR, MARGIN = 0.45, 0.35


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


def hits(*scores: float, via: str = "embedding",
         kind: str = "fact") -> list[Hit]:
    """A ranked hit list with exactly these scores. Paths are distinct so
    a mark can be traced back to the note that earned it."""
    return [Hit(f"memory/conventions/n{i}.md",
                {"id": f"mem_{i}", "title": f"note {i}",
                 "scope": "conventions", "note_kind": kind,
                 "last_confirmed": "", "confirmations": 1},
                s, via=via)
            for i, s in enumerate(scores)]


TWELVE = tuple([0.30] * 11)          # eleven also-rans, for the k=12 shape


def marks(rule, hs: list[Hit], *, render=None) -> list[str]:
    """The lines of the rendered block that carry the attribution mark.

    This — not `attributable()`'s return value — is the invariant that
    matters: what reaches the model. A rule and a renderer that disagreed
    would still be caught here.
    """
    render = render or retrieve.render_context
    credit = rule(hs)
    block = render(None, hs, bodies_for_top=0,
                   attributed=credit.path if credit else "")
    return [ln for ln in block.splitlines()
            if retrieve.ATTRIBUTION_MARK in ln]


# ── the guards, evaluated against whatever rule is handed in ─────────────

def guards(rule) -> list[tuple[str, bool, str]]:
    """Every assertion about the seam. Returns (name, ok, detail) rather
    than printing, so the red proof can run the same list against a broken
    rule and require each one to fail."""
    g: list[tuple[str, bool, str]] = []

    def add(name, ok, detail=""):
        g.append((name, bool(ok), str(detail)))

    # 1. nothing clears the margin → zero marked, on a full twelve
    near = hits(0.50, 0.48, *TWELVE)
    add("twelve hits, top barely ahead → nothing marked",
        len(marks(rule, near)) == 0, f"{len(marks(rule, near))} marked")

    # 2. something does → exactly one, and it is the top hit
    clear = hits(0.90, 0.40, *TWELVE)
    m = marks(rule, clear)
    add("twelve hits, top well ahead → exactly one marked", len(m) == 1,
        f"{len(m)} marked")
    add("…and it is the top hit", len(m) == 1 and "note 0" in m[0],
        str(m))

    # 3. the floor bites independently of the margin: a runaway leader that
    #    is still noise. This is the case a margin-only rule gets wrong —
    #    when every candidate is irrelevant, one of them still wins.
    noise = hits(0.30, 0.10, *TWELVE)
    add("a runaway leader below the floor → nothing marked",
        len(marks(rule, noise)) == 0, f"top 0.30 floor {FLOOR}")

    # 4. the margin bites independently of the floor: two strong, close
    #    notes. "It was just nearest", not "it shaped the answer".
    tie = hits(0.90, 0.80, *TWELVE)
    add("two strong hits, neck and neck → nothing marked",
        len(marks(rule, tie)) == 0, "0.90 vs 0.80")

    # 5. boundaries, both inclusive
    add("exactly at the margin → marked",
        len(marks(rule, hits(0.5 * (1 + MARGIN), 0.5, *TWELVE))) == 1)
    add("a hair under the margin → not marked",
        len(marks(rule, hits(0.5 * (1 + MARGIN) - 1e-9, 0.5, *TWELVE))) == 0)
    add("exactly at the floor → marked",
        len(marks(rule, hits(FLOOR, 0.01, *TWELVE))) == 1)
    add("a hair under the floor → not marked",
        len(marks(rule, hits(FLOOR - 1e-9, 0.01, *TWELVE))) == 0)

    # 6. the lexical fallback scores token overlap on a different scale;
    #    attribution is a claim about meaning it cannot support
    add("a lexical-fallback hit is never credited",
        len(marks(rule, hits(0.90, 0.10, *TWELVE, via="lexical"))) == 0)

    # 7. an assumption was inferred by vori, so "you told me" is false
    add("an assumption is never credited",
        len(marks(rule, hits(0.90, 0.10, *TWELVE, kind="assumption"))) == 0)

    # 8. degenerate shapes
    add("one hit, above the floor → marked (it is the whole field)",
        len(marks(rule, hits(0.90))) == 1)
    add("one hit, below the floor → not marked",
        len(marks(rule, hits(0.10))) == 0)
    add("no hits → nothing marked, no crash", len(marks(rule, [])) == 0)
    add("a zero-scored second place does not divide by zero",
        len(marks(rule, hits(0.90, 0.0))) == 1)

    return g


def main() -> int:
    print("the seam: how many notes reach the model marked")
    for name, ok, detail in guards(
            lambda hs: retrieve.attributable(hs, floor=FLOOR, margin=MARGIN)):
        check(name, ok, detail)

    print("\nthe rendered block is otherwise untouched")
    hs = hits(0.90, 0.40, *TWELVE)
    plain = retrieve.render_context(None, hs, bodies_for_top=0)
    same = retrieve.render_context(None, hs, bodies_for_top=0, attributed="")
    check("a turn that credits nothing renders exactly as before",
          plain == same, repr(plain[:80]))
    credited = retrieve.render_context(None, hs, bodies_for_top=0,
                                       attributed=hs[0].path)
    check("crediting changes one line and adds nothing else",
          len(credited.splitlines()) == len(plain.splitlines())
          and credited.replace(" " + retrieve.ATTRIBUTION_MARK, "") == plain,
          repr(credited.splitlines()[0]))
    check("a path that is not in the hits marks nothing",
          retrieve.render_context(None, hs, bodies_for_top=0,
                                  attributed="memory/nowhere.md") == plain)

    print("\nthe shipped defaults are on the quiet side of the risk")
    # §4's open risk is one-directional: "get this wrong in the noisy
    # direction and it is worse than silence". These bounds are not the
    # measured values, they are the line past which the default would be
    # noisy — tuning inside them is fine, tuning past them is a decision.
    check("CFG.MEMORY_ATTRIBUTION_FLOOR is a real floor",
          CFG.MEMORY_ATTRIBUTION_FLOOR >= 0.30,
          str(CFG.MEMORY_ATTRIBUTION_FLOOR))
    check("CFG.MEMORY_ATTRIBUTION_MARGIN is a real margin",
          CFG.MEMORY_ATTRIBUTION_MARGIN >= 0.20,
          str(CFG.MEMORY_ATTRIBUTION_MARGIN))
    check("the defaults mark nothing on a neck-and-neck twelve",
          retrieve.attributable(hits(0.90, 0.80, *TWELVE)) is None)
    check("the defaults mark nothing on an all-noise twelve",
          retrieve.attributable(hits(0.30, 0.10, *TWELVE)) is None)

    print("\nthe mark the prompt describes is the mark the code writes")
    check("prompts.MEMORY_MODE spells retrieve.ATTRIBUTION_MARK",
          retrieve.ATTRIBUTION_MARK in prompts.MEMORY_MODE,
          retrieve.ATTRIBUTION_MARK)
    check("…and tells the model never to say it out loud",
          "Never say the word" in prompts.MEMORY_MODE)

    print("\nRED PROOF — each break must be caught by the guard it breaks")
    broken = [
        ("no margin rule (floor only)",
         lambda hs: (hs[0] if hs and hs[0].via == "embedding"
                     and hs[0].score >= FLOOR else None),
         "twelve hits, top barely ahead → nothing marked"),
        ("no floor rule (margin only)",
         lambda hs: (hs[0] if hs and hs[0].via == "embedding"
                     and (len(hs) < 2 or hs[1].score <= 0
                          or hs[0].score >= hs[1].score * (1 + MARGIN))
                     else None),
         "a runaway leader below the floor → nothing marked"),
        ("no rule at all (always the top hit)",
         lambda hs: hs[0] if hs else None,
         "twelve hits, top barely ahead → nothing marked"),
    ]
    for label, rule, must_fail in broken:
        rows = {n: ok for n, ok, _ in guards(rule)}
        caught = rows.get(must_fail) is False
        check(f"{label} → '{must_fail}' goes red", caught,
              f"guard reported {rows.get(must_fail)}")

    # The "never more than one" guard has to be shown to be capable of
    # counting past one, or it is asserting the return type rather than
    # the behaviour. A renderer that marks every hit is the break.
    def mark_every(vault, hs, *, bodies_for_top=0, attributed=""):
        return retrieve.render_context(
            vault, hs, bodies_for_top=bodies_for_top,
            attributed=hs[0].path if hs else "").replace(
                "(confirmed ", retrieve.ATTRIBUTION_MARK + " (confirmed ")

    over = marks(lambda hs: retrieve.attributable(hs, floor=FLOOR,
                                                  margin=MARGIN),
                 hits(0.90, 0.40, *TWELVE), render=mark_every)
    check("a renderer that marks twelve is counted as twelve",
          len(over) == 13, f"{len(over)} marked")

    print("\nnotification on write")
    seen: list[str] = []
    announce.set_sink(seen.append)
    line = announce.written(verdict="new", title="Never npm in bazel "
                            "workspaces", actor="user")
    check("a note the user created during a turn shows a line", bool(line), line)
    check("…on the sink, once", seen == [line], str(seen))
    check("…naming the note, not a path or an id",
          "Never npm in bazel workspaces" in line and "/" not in line, line)
    seen.clear()
    check("a dreamer write says nothing",
          announce.written(verdict="new", title="t", actor="dreamer") == ""
          and seen == [])
    check("a confirmation creates nothing, so it says nothing",
          announce.written(verdict="duplicate", title="t") == "")
    check("an unknown verdict says nothing rather than guessing",
          announce.written(verdict="reticulated", title="t") == "")
    check("an empty title says nothing",
          announce.written(verdict="new", title="   ") == "")
    seen.clear()
    check("a refinement says it updated, not that it remembered",
          announce.written(verdict="refinement", title="t")
          .startswith("   ✎ updated what I remember"))
    check("a contradiction says it changed what it remembers",
          "changed what I remember" in
          announce.written(verdict="contradiction", title="t"))
    long = announce.written(verdict="new", title="x " * 200)
    check("a long title is cut, not wrapped",
          len(long) < announce.TITLE_CHARS + 40 and long.endswith("…"),
          repr(long))
    check("it is one line", "\n" not in long)

    def boom(_line):
        raise RuntimeError("the terminal went away")

    announce.set_sink(boom)
    check("a sink that raises never costs the write",
          announce.written(verdict="new", title="t") == "")
    announce.set_sink(None)
    seen.clear()
    check("no sink installed → a line is still composed, nothing shown",
          announce.written(verdict="new", title="t").endswith("— t")
          and seen == [])

    print("\nend to end, over a real vault")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx)
        muts = []
        for i in range(14):
            n = notes.new_note(
                scope="conventions", kind="convention",
                title=f"Convention {i} about widgets and gadgets",
                body=f"Widget rule number {i}.", actor="user", ref="s1")
            muts.append((n.path, n.render()))
        # The one note a turn can actually be about, worded so nothing
        # else in the scope comes near it.
        target = notes.new_note(
            scope="conventions", kind="convention",
            title="Kokoro synthesises every spoken sentence",
            body="Kokoro synthesises. Kokoro synthesises. Kokoro.",
            actor="user", ref="s1")
        muts.append((target.path, target.render()))
        asyncio.run(w.write(muts, actor="user", reason="memory-new"))

        store = EmbeddingStore(v, idx, model_name="fake", encoder=BagOfWords())
        store.ensure_current()

        hs = retrieve.recall(idx, store, text="kokoro kokoro kokoro synthesises",
                             scopes=["conventions"])
        check("a real recall returns the full k", len(hs) == 12, str(len(hs)))
        credit = retrieve.attributable(hs, floor=FLOOR, margin=MARGIN)
        block = retrieve.render_context(
            v, hs, attributed=credit.path if credit else "")
        n_marks = sum(1 for ln in block.splitlines()
                      if retrieve.ATTRIBUTION_MARK in ln)
        check("twelve real hits mark at most one", n_marks <= 1, str(n_marks))
        check("a turn that is squarely about one note marks it",
              n_marks == 1 and credit is not None
              and "Kokoro" in credit.entry.get("title", ""),
              f"{n_marks} marks, credit={credit and credit.entry.get('title')}")

        vague = retrieve.recall(idx, store, text="widgets gadgets convention",
                                scopes=["conventions"])
        c2 = retrieve.attributable(vague, floor=FLOOR, margin=MARGIN)
        check("a turn that fifteen notes answer equally well marks nothing",
              c2 is None,
              f"{c2 and c2.entry.get('title')} "
              f"{[round(h.score, 3) for h in vague[:3]]}")
        os.environ.pop("VORI_HOME", None)

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
