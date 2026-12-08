#!/usr/bin/env python3
"""The one-line verdict and its tags (workflow redesign plan E3, D5),
tabled over the step results of the catalogue-rebuild run (the logs
in `scripts/fixtures/workflow_runs/`), plus the step news line using the
same rule.

Run:  python scripts/test_workflow_verdict.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

FIXTURES = os.path.join(HERE, "fixtures", "workflow_runs")
FAILED = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def events(run_ms: str) -> list[dict]:
    path = os.path.join(FIXTURES, f"catalogue-rebuild@{run_ms}.jsonl")
    with open(path, encoding="utf-8") as f:
        return [json.loads(ln) for ln in f if ln.strip()]


def main() -> int:
    from vori.extensions.workflow_runview import tags_of, verdict_of

    real = {e["step"]: e for e in events("1768780276277") if e["ev"] == "step_ok"}

    print("\nverdicts over the sample catalogue-rebuild results")
    table = [
        # step, expected verdict (prefix), expected tags
        ("v_p2", "All phase 2 tests pass individually and every guard",
         [{"key": "pass", "value": "yes"}]),
        ("v_p3", "All phase 3 tests pass, tsc is clean",
         [{"key": "pass", "value": "yes"}]),
        ("b_p2", "Good start. Now 2.1: shelves.py and the label text.",
         [{"key": "branch", "value": "task/wf-catalogue-rebuild-b-p2-catalogue-rebuild-1768780276277"},
          {"key": "done", "value": "yes"}]),
        ("v_p01", "Cause found: both the width and height limits",
         [{"key": "pass", "value": "yes"}]),
        ("v_p4", "Tests first. Install the packages for the worktree.", []),
        ("fail_p4", "The catalogue build stopped at p4:", []),
        ("g_p01", "", []),
    ]
    for step, want_verdict, want_tags in table:
        result = real[step]["result"]
        got = verdict_of({"kind": "agent"}, result)
        check(f"{step}: verdict", got.startswith(want_verdict) if want_verdict else got == "",
              got)
        check(f"{step}: tags", tags_of(result) == want_tags, tags_of(result))

    print("\nthe json why wins over the text; the error is the last resort")
    check("why beats text",
          verdict_of({}, {"text": "chatter", "json": {"why": "the reason"}}) == "the reason")
    check("summary when there is no why",
          verdict_of({}, {"text": "chatter", "json": {"summary": "short"}}) == "short")
    check("first non-blank line of text",
          verdict_of({}, {"text": "\n\n  first  \nsecond"}) == "first")
    failed = next(e for e in events("1768779846166") if e["ev"] == "step_error")
    check("a failed step's verdict is its error",
          verdict_of({}, {"error": failed["error"]}) == "Which repo should this go in?")
    check("a branch step names where it went",
          verdict_of({"kind": "branch"}, {"text": "", "next": "b_p2"}) == "went to b_p2")
    check("nested values and empty strings are not tags",
          tags_of({"json": {"branch": {"x": 1}, "sha": "", "ok": True, "pass": 0}})
          == [{"key": "pass", "value": "0"}, {"key": "ok", "value": "yes"}],
          tags_of({"json": {"branch": {"x": 1}, "sha": "", "ok": True, "pass": 0}}))
    check("a long verdict is cut to one screen line",
          len(verdict_of({}, {"text": "x" * 1000})) <= 240)

    print("\nthe step news line uses the same rule")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ["VORI_HOME"] = tmp
        import test_extensions_workflow_runner as t
        from vori.extensions import workflow_runner as wf

        wf._register_step_runners()
        t.write_workflow("news", start="a", steps=[
            {"id": "a", "kind": "agent", "agent": "builder", "prompt": "go",
             "output": True},
        ])
        pool, out = t.FakePool(), t.FakeOutbound()
        r = wf.WorkflowRunner(pool=pool, outbound=out, now=t.FakeClock())
        r.begin("news")
        pool.finish(pool.spawned[0][0],
                    "Reading files first.\nDone.\n" + json.dumps(
                        {"done": "yes", "why": "built and committed as abc123"}))
        r.tick()
        lines = [p[0] for p in out.pushed if "step a ok" in p[0]]
        check("the news line carries the verdict, not the first chatter line",
              lines and lines[0].endswith("built and committed as abc123"), lines)

    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
