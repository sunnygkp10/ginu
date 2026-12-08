#!/usr/bin/env python3
"""mem/4 — the caged classify call and the deterministic plan.

Guards (memory spec §12 tests 1-shape/2 + §4.2–§4.3):
  - classify: strict JSON only; a verdict naming a non-neighbour target
    retries then falls back to new+unreconciled; same candidate + same
    neighbours twice → cache hit, identical verdict, no second model call
  - the prompt carries candidate + neighbours and nothing about who is
    talking (no session/actor text)
  - plan: duplicate → body unchanged, confirmations+1, last_confirmed
    moves, created untouched; refinement → body replaced, source moves;
    contradiction → two files in one mutation with both pointers set

Run:  .venv/bin/python scripts/test_memory_classify_plan.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.memory import notes
from vori.memory.classify import NeighbourDoc, Verdict, build_prompt, classify
from vori.memory.plan import plan
from vori.storage import bootstrap
from vori.storage.schema import content_hash, parse_frontmatter
from vori.storage.writer import Conflict, VaultWriter

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def neighbour(nid: str, title: str, body: str) -> NeighbourDoc:
    return NeighbourDoc(id=nid, title=title, kind="fact", status="active",
                        last_confirmed="2026-08-01T00:00:00Z", confirmations=2,
                        body=body, content_hash=content_hash(body))


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        cand = notes.new_note(scope="about-me", kind="fact",
                              title="Lives in Valencia",
                              body="The user lives in Valencia.",
                              actor="user", ref="session_9")
        ns = [neighbour("mem_A", "Moved to Valencia", "Moved to Valencia in March."),
              neighbour("mem_B", "Coffee order", "Flat white.")]

        print("prompt cage")
        p = build_prompt(cand, ns)
        check("candidate present", "Lives in Valencia" in p)
        check("neighbours present", "mem_A" in p and "Flat white." in p)
        check("no session context", "session_9" not in p and "user_name" not in p)

        print("classify + cache")
        calls = {"n": 0}
        def model_dup(prompt):
            calls["n"] += 1
            return json.dumps({"verdict": "duplicate", "target": "mem_A"})
        r1 = classify(cand, ns, model=model_dup)
        check("verdict", r1.verdict.verdict == "duplicate" and r1.verdict.target == "mem_A")
        check("first call not cached", not r1.cache_hit and calls["n"] == 1)
        r2 = classify(cand, ns, model=model_dup)
        check("second is a cache hit, no model call",
              r2.cache_hit and calls["n"] == 1 and r2.verdict == r1.verdict)

        cand2 = notes.new_note(scope="about-me", kind="fact",
                               title="Prefers tea", body="Tea over coffee.",
                               actor="user", ref="s")
        def model_bad(prompt):
            return json.dumps({"verdict": "duplicate", "target": "mem_NOPE"})
        r3 = classify(cand2, ns, model=model_bad)
        check("bad target falls back to new+unreconciled",
              r3.verdict.verdict == "new" and r3.fell_back)

        cand3 = notes.new_note(scope="about-me", kind="fact",
                               title="Types fast", body="Types fast.",
                               actor="user", ref="s")
        attempts = {"n": 0}
        def model_flaky(prompt):
            attempts["n"] += 1
            if attempts["n"] == 1:
                return "not json at all"
            return json.dumps({"verdict": "new"})
        r4 = classify(cand3, ns, model=model_flaky)
        check("retry once then succeed", r4.verdict.verdict == "new"
              and not r4.fell_back and attempts["n"] == 2)

        print("plan")
        target_content = notes.new_note(
            scope="about-me", kind="fact", title="Moved to Valencia",
            body="Moved to Valencia in March.", actor="user", ref="s0").render()
        targets = {"mem_A": ("memory/about-me/moved-to-valencia.md", target_content)}
        old_meta, old_body = parse_frontmatter(target_content)

        pr = plan(cand, Verdict(verdict="duplicate", target="mem_A"),
                  targets=targets, now="2026-12-01T00:00:00Z")
        m, b = parse_frontmatter(pr.mutation[0][1])
        check("duplicate touches, body unchanged",
              b.strip() == old_body.strip() and m["confirmations"] == 2
              and m["last_confirmed"] == "2026-12-01T00:00:00Z"
              and m["created"] == old_meta["created"]
              and pr.reason == "memory-confirm")

        pr = plan(cand, Verdict(verdict="refinement", target="mem_A",
                                merged_body="Moved to Valencia in March; lives there now.\n"),
                  targets=targets, now="2026-12-01T00:00:00Z")
        m, b = parse_frontmatter(pr.mutation[0][1])
        check("refinement replaces body, moves source",
              "lives there now" in b and m["source"]["ref"] == "session_9"
              and m["confirmations"] == 2 and pr.reason == "memory-refine")

        pr = plan(cand, Verdict(verdict="contradiction", target="mem_A"),
                  targets=targets, now="2026-12-01T00:00:00Z")
        check("two files one mutation", len(pr.mutation) == 2
              and pr.reason == "memory-supersede")
        m_old, _ = parse_frontmatter(pr.mutation[0][1])
        m_new, _ = parse_frontmatter(pr.mutation[1][1])
        check("pointers both ways",
              m_old["status"] == "superseded"
              and m_old["superseded_by"] == m_new["id"]
              and m_new["supersedes"] == m_old["id"], str((m_old, m_new)))

        pr = plan(cand2, Verdict(verdict="new"), targets={}, unreconciled=True)
        m, _ = parse_frontmatter(pr.mutation[0][1])
        check("fallback tags unreconciled", "unreconciled" in m["tags"])

        os.environ.pop("VORI_HOME", None)

        print("plan expect refuses a title collision (M1)")
        with tempfile.TemporaryDirectory() as tmp2:
            os.environ["VORI_HOME"] = tmp2
            v = bootstrap.start(skip_lock=True).vault
            w = VaultWriter(v)

            cand4 = notes.new_note(scope="about-me", kind="fact",
                                   title="Owns a bike", body="The user owns a bike.",
                                   actor="user", ref="s")
            pr4 = plan(cand4, Verdict(verdict="new"), targets={})
            check("new plan's expect requires absence", pr4.expect == {cand4.path: None})
            w.write_sync(pr4.mutation, actor="user", reason=pr4.reason,
                        summary=pr4.summary, expect=pr4.expect)

            cand5 = notes.new_note(scope="about-me", kind="fact",
                                   title="Owns a bike!", body="A different note entirely.",
                                   actor="user", ref="s")
            check("second title slugifies to the same path", cand5.path == cand4.path)
            pr5 = plan(cand5, Verdict(verdict="new"), targets={})
            try:
                w.write_sync(pr5.mutation, actor="user", reason=pr5.reason,
                            summary=pr5.summary, expect=pr5.expect)
                check("collision refused, not silently overwritten", False,
                      "write_sync did not raise Conflict")
            except Conflict:
                check("collision refused, not silently overwritten", True)
            on_disk = v.read(cand4.path)
            check("first note's content untouched",
                  "owns a bike" in on_disk.lower() and "different note" not in on_disk.lower())
            os.environ.pop("VORI_HOME", None)
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
