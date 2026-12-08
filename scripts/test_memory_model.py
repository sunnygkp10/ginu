#!/usr/bin/env python3
"""memory/2 — `vori/memory/model.py`: `classifier()`, `extractor()`,
`CallBudget`, log windowing, `extract.jsonl` (memory design §1.3).

Guards:
  - `classifier()`: a model that raises degrades to "", never propagates
  - `classifier()`: a `CallBudget` exhausted before the call returns "",
    without spawning a process
  - `extractor()`: garbage model output degrades to [] candidates, not a
    raised exception — and reports itself incomplete
  - `extractor()`: a candidate missing `scope` or `title` is dropped
  - `_chunk_logs`: a window is mapped into per-call excerpts with no line
    dropped and no chunk over the limit
  - `extract.jsonl` gets one row per pass, with `parse_ok`

The chunking and offset-holding guards proper are in
`scripts/test_memory_chunking.py`.

Tests inject a fake `oneshot.call` — no real model call.

Run:  .venv/bin/python scripts/test_memory_model.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import oneshot
from vori.memory import model
from vori.storage import logs as logs_mod

FAILED = 0


def _as_call(fn):
    """A text stub as `oneshot.call` — the seam the extractor uses, and the
    one `oneshot.run` (the classifier's) goes through too."""
    return lambda prompt, **k: oneshot.Reply(fn(prompt, **k))


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    real_run = oneshot.call

    print("classifier(): a raising model degrades to ''")

    def raising(*a, **k):
        raise RuntimeError("boom")
    oneshot.call = _as_call(raising)
    try:
        clf = model.classifier()
        check("returns '', not raises", clf("prompt") == "")
    finally:
        oneshot.call = real_run

    print("\nclassifier(): budget exhausted -> '' without spawning")

    spawned = []
    def counting(*a, **k):
        spawned.append(1)
        return "ok"
    oneshot.call = _as_call(counting)
    try:
        budget = model.CallBudget(remaining=2)
        clf = model.classifier(budget=budget)
        r1, r2, r3 = clf("p"), clf("p"), clf("p")
        check("first two calls spend the budget", (r1, r2) == ("ok", "ok"))
        check("third call is refused, budget at zero", r3 == "" and budget.remaining == 0)
        check("no process spawned for the refused call", len(spawned) == 2, str(spawned))
    finally:
        oneshot.call = real_run

    print("\nclassifier(): a healthy call passes through")
    oneshot.call = _as_call(lambda prompt, **k: '{"verdict": "new"}')
    try:
        clf = model.classifier()
        check("passthrough", clf("p") == '{"verdict": "new"}')
    finally:
        oneshot.call = real_run

    print("\nextractor(): garbage model output -> []")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        try:
            oneshot.call = _as_call(lambda prompt, **k: "not json at all, sorry")
            try:
                ext = model.extractor()
                out = ext({"sessions": ["we always use pnpm, never npm"]})
                check("garbage -> no candidates", out.candidates == [], str(out))
                check("...and it admits it, so the offsets can be held",
                      out.complete is False and "parse-failed" in out.reason,
                      str(out))
            finally:
                oneshot.call = real_run

            rows = logs_mod.tail("dreamer/extract.jsonl", 1)
            check("one extract.jsonl row written", len(rows) == 1)
            row = json.loads(rows[0]) if rows else {}
            check("parse_ok is False for garbage", row.get("parse_ok") is False, str(row))
            check("candidates counted as 0", row.get("candidates") == 0, str(row))

            print("\nextractor(): candidates missing scope/title are dropped")
            oneshot.call = _as_call(lambda prompt, **k: json.dumps([
                {"scope": "conventions", "title": "pnpm, never npm", "body": "b"},
                {"scope": "conventions", "body": "missing a title"},
                {"title": "missing a scope", "body": "b"},
                "not even a dict",
            ]))
            try:
                ext = model.extractor()
                out = ext({"sessions": ["line"]})
                check("only the well-formed candidate survives",
                      len(out.candidates) == 1
                      and out.candidates[0]["title"] == "pnpm, never npm", str(out))
            finally:
                oneshot.call = real_run

            rows = logs_mod.tail("dreamer/extract.jsonl", 1)
            row = json.loads(rows[0])
            check("parse_ok True, candidates counted post-filter",
                  row.get("parse_ok") is True and row.get("candidates") == 1, str(row))
        finally:
            os.environ.pop("VORI_HOME", None)

    print("\n_chunk_logs: a big window becomes several per-call excerpts")
    big = {"sessions": [f"line {i}" * 50 for i in range(2000)],
          "agents": [], "awareness": []}
    chunks = model._chunk_logs(big, max_chars=1000)
    out = [ln for c in chunks for ln in c.get("sessions", [])]
    check("no chunk exceeds the per-call limit",
          all(sum(len(ln) + 1 for v in c.values() for ln in v) <= 1000
              for c in chunks))
    check("every line kept, oldest first — the head is no longer eaten",
          out == big["sessions"], f"{len(out)}/{len(big['sessions'])}")

    print("\n_chunk_logs: kinds are packed in order, all of them")
    lopsided = {"sessions": [f"s{i}" * 100 for i in range(50)],
               "agents": ["one short agent line"], "awareness": []}
    chunks2 = model._chunk_logs(lopsided, max_chars=1000)
    check("the short kind is not crowded out by the long one",
          [ln for c in chunks2 for ln in c.get("agents", [])]
          == lopsided["agents"])
    check("sessions intact too",
          [ln for c in chunks2 for ln in c.get("sessions", [])]
          == lopsided["sessions"])

    print("\n_chunk_logs: a single oversized line is truncated, not dropped whole")
    huge = model._chunk_logs({"sessions": ["x" * 5000], "agents": [],
                              "awareness": []})
    kept3 = [ln for c in huge for ln in c.get("sessions", [])]
    check("line truncated to the line cap",
          len(kept3) == 1 and len(kept3[0]) == 2000,
          str(len(kept3[0]) if kept3 else -1))

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
