#!/usr/bin/env python3
"""The memory funnel: chunk instead of truncate, and never advance the
read offsets past material no model saw.
Before this, `_window_logs` kept the TAIL
of each kind and dropped the rest — most of the lines offered, oldest-first and
silently — and `runner._pass` then wrote
`log_offsets` and `status: "ok"` regardless, so the dropped material was
permanently behind the pointer. Roughly 4% of what was said ever reached
the model that decides what is worth remembering.

Guards, one per assertion that has to hold for that to be fixed:

  1. a window larger than one call's worth produces MORE THAN ONE call,
     every line of the window appears in exactly one of the prompts, and
     the candidates from every chunk survive into the result
  2. `_chunk_logs` drops no line — counted, including a kind nobody
     named in `_KIND_ORDER`
  3. a chunk whose reply does not parse leaves that kind's offset
     UNMOVED, the pass reads `degraded` not `ok`, and the next pass is
     re-offered the material (the refusal side: the one that was
     actually costing weeks)
  4. the call budget is enforced — a window too big for it stops, says
     it stopped, and holds back the offsets for what it never reached

Every model call is a stub. Nothing here spends a real one.

Run:  .venv/bin/python scripts/test_memory_chunking.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import oneshot
from vori.memory import model
from vori.storage import logs

FAILED = 0


def _as_call(fn):
    """A text stub as `oneshot.call` — the seam the extractor uses, and the
    one `oneshot.run` (the classifier's) goes through too."""
    return lambda prompt, **k: oneshot.Reply(fn(prompt, **k))


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail else ""))
    if not ok:
        FAILED += 1


def session_line(i: int, pad: int = 400) -> str:
    """A line shaped like a real session turn — the real ones average 502
    characters (measured over 11,018 of them)."""
    return json.dumps({"at": "2026-09-14T09:00:00Z", "who": "user",
                       "text": f"turn {i} " + "x" * pad})


# ── 1. a big window is chunked, and every chunk's candidates survive ──

def test_chunked_not_truncated() -> None:
    print("\n1. a window larger than one call is chunked, not truncated")
    # ~150k chars against a 60k per-call limit: three calls, not one.
    lines = [session_line(i) for i in range(350)]
    total_chars = sum(len(ln) + 1 for ln in lines)

    prompts: list[str] = []

    def stub(prompt, **k):
        prompts.append(prompt)
        # one candidate per call, named after the call, so the result
        # proves which chunks actually contributed
        return json.dumps([{"scope": "conventions", "kind": "convention",
                            "title": f"from call {len(prompts)}",
                            "body": "b"}])

    real = oneshot.call
    oneshot.call = _as_call(stub)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["VORI_HOME"] = tmp
            try:
                result = model.extractor()({"sessions": lines})
            finally:
                os.environ.pop("VORI_HOME", None)
    finally:
        oneshot.call = real

    expected_calls = -(-total_chars // model._MAX_PROMPT_CHARS)   # ceil
    check("more than one model call", len(prompts) > 1,
          f"{total_chars:,} chars → {len(prompts)} calls")
    check("one call per chunk, no more", result.calls == len(prompts)
          == result.chunks == expected_calls,
          f"calls={result.calls} chunks={result.chunks} "
          f"prompts={len(prompts)} expected={expected_calls}")

    # The assertion that matters is about LINES REACHING THE MODEL, not
    # the call count: a chunked extractor that still dropped the head
    # would pass a call-count check.
    seen = sum(1 for ln in lines if any(ln in p for p in prompts))
    check("every line of the window reached the model",
          seen == len(lines), f"{seen}/{len(lines)}")
    once = sum(1 for ln in lines if sum(ln in p for p in prompts) == 1)
    check("each line in exactly one prompt (no silent re-send)",
          once == len(lines), f"{once}/{len(lines)}")
    check("the OLDEST line survived — the one the tail-keeper ate first",
          any(lines[0] in p for p in prompts))

    titles = {c["title"] for c in result.candidates}
    check("candidates from every chunk survive into the result",
          titles == {f"from call {i}" for i in range(1, len(prompts) + 1)},
          str(sorted(titles)))
    check("complete, nothing held back", result.complete and result.reason == "")
    check("lines_done covers the whole window",
          result.lines_done == {"sessions": len(lines)}, str(result.lines_done))


# ── 2. no line is dropped ────────────────────────────────────────────

def test_no_line_dropped() -> None:
    print("\n2. _chunk_logs drops no line")
    records = {
        "sessions": [session_line(i) for i in range(200)],
        "docs": [f"doc line {i} " + "y" * 300 for i in range(50)],
        # a kind nobody named in _KIND_ORDER: still read, never dropped
        "machine": [f"machine line {i}" for i in range(30)],
    }
    chunks = model._chunk_logs(records, max_chars=20_000)
    check("more than one chunk", len(chunks) > 1, str(len(chunks)))
    for kind, lines in records.items():
        out = [ln for c in chunks for ln in c.get(kind, [])]
        check(f"{kind}: every line kept, in order",
              out == [ln[:model._MAX_LINE_CHARS] for ln in lines],
              f"{len(out)}/{len(lines)}")
    check("no chunk exceeds the per-call limit",
          all(sum(len(ln) + 1 for v in c.values() for ln in v) <= 20_000
              for c in chunks),
          str([sum(len(ln) + 1 for v in c.values() for ln in v) for c in chunks]))

    print("   …and an oversized line is shortened, never dropped")
    huge = model._chunk_logs({"sessions": ["x" * 5000, "short"]})
    kept = [ln for c in huge for ln in c.get("sessions", [])]
    check("both lines present, the long one capped",
          len(kept) == 2 and len(kept[0]) == model._MAX_LINE_CHARS
          and kept[1] == "short", str([len(k) for k in kept]))

    print("   …and an empty window makes no calls at all")
    check("no chunks for an empty window",
          model._chunk_logs({"sessions": [], "docs": []}) == [])


# ── 3. a failed chunk holds the offset back and degrades the pass ────

def _dreamer(tmp, extractor):
    from vori.memory.dreamer import Dreamer
    from vori.storage import bootstrap
    from vori.storage.index import Index
    from vori.storage.writer import VaultWriter
    v = bootstrap.start(skip_lock=True).vault
    idx = Index.load_or_rebuild(v)
    return Dreamer(vault=v, index=idx, writer=VaultWriter(v, index=idx),
                   store=None, model=lambda p: json.dumps({"verdict": "new"}),
                   extractor=extractor)


def test_failed_chunk_holds_the_offset() -> None:
    print("\n3. a chunk whose reply does not parse holds its kind's offset")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        try:
            n = 12
            for i in range(n):
                # POISON sits in the last third, so the chunks before it
                # complete and the ones from it on do not
                text = ("POISON " if i == 8 else "") + f"turn {i} " + "x" * 300
                logs.append("sessions/s1.jsonl", {"who": "user", "text": text})

            calls = {"n": 0, "poisoned": 0}

            def stub(prompt, **k):
                calls["n"] += 1
                if "POISON" in prompt:
                    calls["poisoned"] += 1
                    return "I'm sorry, I can't produce that."   # unparseable
                return json.dumps([{"scope": "conventions",
                                    "kind": "convention",
                                    "title": f"ok {calls['n']}", "body": "b"}])

            real = oneshot.call
            oneshot.call = _as_call(stub)
            try:
                # ~350 chars a line, 4 chunks of 3 lines: the poisoned
                # line lands in chunk 3
                d = _dreamer(tmp, model.extractor(max_chars=1200))
                d.run()
            finally:
                oneshot.call = real

            rec = d.recent(1)[0]
            # 12 lines of ~350 chars at max_chars=1200 is 3 lines an
            # excerpt: the poisoned line 8 lands in excerpt 3, so excerpts
            # 1–2 complete and lines 0–5 — and ONLY those — may be marked
            # read. Pinned to 6 rather than derived from the offset the
            # code produced, which would agree with itself.
            expected_read = 6
            check("the model was actually given the poisoned line",
                  calls["poisoned"] >= 1, str(calls))
            check("pass status is degraded, not ok",
                  rec["status"] == "degraded", str(rec.get("status")))
            check("the reason is on the record, not swallowed",
                  "parse-failed" in rec.get("error", ""), str(rec.get("error")))
            read = rec["log_offsets"].get("sessions", 0)
            check("the offset stopped at the first excerpt that failed",
                  read == expected_read, f"offset {read}, expected {expected_read}")
            check("the held lines are named on the record",
                  rec.get("held_offsets", {}).get("sessions") == n - expected_read,
                  str(rec.get("held_offsets")))
            check("the candidates from the chunks that parsed were kept",
                  rec["counts"]["extracted"] > 0, str(rec["counts"]))

            print("   …and the next pass is re-offered exactly that material")
            offered: list[int] = []

            def counting(records):
                offered.append(len(records.get("sessions", [])))
                return []
            d2 = _dreamer(tmp, counting)
            d2.run()
            check("the withheld lines come back, none of them lost",
                  offered == [n - expected_read],
                  f"{offered}, expected [{n - expected_read}]")
            rec2 = d2.recent(1)[0]
            check("a clean pass advances to the end again",
                  rec2["status"] == "ok"
                  and rec2["log_offsets"]["sessions"] == n, str(rec2.get("log_offsets")))
        finally:
            os.environ.pop("VORI_HOME", None)


def test_crashed_pass_holds_everything() -> None:
    print("\n3b. a pass that throws trusts nothing and advances nothing")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        try:
            for i in range(5):
                logs.append("sessions/s1.jsonl", {"who": "user", "text": f"t{i}"})

            def exploding(records):
                raise RuntimeError("boom")
            d = _dreamer(tmp, exploding)
            d.run()
            rec = d.recent(1)[0]
            check("status failed", rec["status"] == "failed", str(rec.get("status")))
            check("no offset advanced", rec["log_offsets"].get("sessions") == 0,
                  str(rec.get("log_offsets")))
        finally:
            os.environ.pop("VORI_HOME", None)


# ── 4. the call budget is enforced and says so ───────────────────────

def test_call_budget() -> None:
    print("\n4. the call budget stops the pass and says it stopped")
    lines = [session_line(i, pad=200) for i in range(40)]

    calls = []

    def stub(prompt, **k):
        calls.append(prompt)
        return json.dumps([{"scope": "conventions", "kind": "convention",
                            "title": f"c{len(calls)}", "body": "b"}])

    real = oneshot.call
    oneshot.call = _as_call(stub)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["VORI_HOME"] = tmp
            try:
                result = model.extractor(max_calls=2, max_chars=1000)(
                    {"sessions": lines})
                row = json.loads(logs.tail("dreamer/extract.jsonl", 1)[0])
            finally:
                os.environ.pop("VORI_HOME", None)
    finally:
        oneshot.call = real

    check("the window needed more calls than the budget allowed",
          result.chunks > 2, f"{result.chunks} chunks")
    check("exactly the budget was spent, no more",
          len(calls) == 2 and result.calls == 2,
          f"{len(calls)} calls for {result.chunks} chunks")
    check("it says it stopped", not result.complete
          and "budget-exhausted" in result.reason, str(result.reason))
    check("lines_done stops at the last chunk it paid for",
          0 < result.lines_done["sessions"] < len(lines),
          f"{result.lines_done} of {len(lines)}")
    check("candidates from the chunks it did read are kept",
          len(result.candidates) == 2, str(len(result.candidates)))
    check("extract.jsonl records the stop",
          row.get("complete") is False and row.get("calls") == 2
          and row.get("chunks") == result.chunks, str(row))
    check("nothing was dropped at the prompt boundary — only deferred",
          row.get("dropped_lines") == 0, str(row.get("dropped_lines")))


def main() -> int:
    test_chunked_not_truncated()
    test_no_line_dropped()
    test_failed_chunk_holds_the_offset()
    test_crashed_pass_holds_everything()
    test_call_budget()
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
