#!/usr/bin/env python3
"""extensions/38 — the shared run-record format (`vori/extensions/runs.py`,
implementation task 38 `triggerrun`). Built generically now so task 65
(Workflows) reuses it without touching this module again.

Guards, the task's own list first:
  - a trigger fire writes the correct three-event shape (`run_started`,
    one `step_ok`/`step_error`, `run_finished`) to
    `~/.vori/logs/triggers/<slug>/<run_id>.jsonl`, `run_id =
    <slug>@<started_at_ms>`
  - `ext.runs`/`ext.run` read it back correctly — list ordering, `before`
    paging, and a truncated-body case (`stdout_head` over `MAX_BODY_BYTES`
    comes back with `truncated: true` and still under the cap)
  - retention (`vori/storage/logs.py`'s `RETENTION["triggers"]`, 30 days)
    is applied by the janitor

Run:  python scripts/test_extensions_trigger_runs.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def refused(fn, code: str | None = None) -> str:
    from vori.state.registry import HandlerError

    try:
        fn()
    except HandlerError as e:
        if code is not None and e.code != code:
            return f"__WRONG_CODE__ got {e.code!r}, wanted {code!r}: {e.message}"
        return e.message
    return ""


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori.extensions import runs
        from vori.state.registry import Registry
        from vori.storage import logs, paths

        reg = Registry()
        runs.register(reg)

        # ── a trigger fire: the three-event shape ────────────────────────
        print("a trigger fire writes run_started, one step, run_finished")
        run_id = runs.start_run("trigger", "nightly-digest", by="schedule tick")
        check("run_id is <slug>@<started_at_ms>",
              run_id.startswith("nightly-digest@") and run_id.rsplit("@", 1)[1].isdigit(),
              run_id)

        rel = f"triggers/nightly-digest/{run_id}.jsonl"
        raw_lines = (paths.logs() / rel).read_text().strip().splitlines()
        check("run_started written immediately, alone", len(raw_lines) == 1, raw_lines)
        first = json.loads(raw_lines[0])
        check("…is run_started", first["event"] == "run_started", first)
        check("…carries by", first["by"] == "schedule tick", first)

        runs.record_step("trigger", "nightly-digest", run_id, ok=True,
                          condition_detail="commit moved", condition_ms=4.2,
                          stdout_head="HEAD is now abc123")
        runs.finish_run("trigger", "nightly-digest", run_id, outcome="filed",
                         ref="task:label@123", backoff_s=None)

        raw_lines = (paths.logs() / rel).read_text().strip().splitlines()
        check("exactly three events", len(raw_lines) == 3, raw_lines)
        events = [json.loads(ln) for ln in raw_lines]
        check("event order is run_started, step_ok, run_finished",
              [e["event"] for e in events] == ["run_started", "step_ok", "run_finished"],
              [e["event"] for e in events])
        check("step carries condition_detail/condition_ms/stdout_head",
              events[1]["condition_detail"] == "commit moved"
              and events[1]["condition_ms"] == 4.2
              and events[1]["stdout_head"] == "HEAD is now abc123", events[1])
        check("run_finished carries outcome/ref, no backoff_s (None dropped)",
              events[2]["outcome"] == "filed" and events[2]["ref"] == "task:label@123"
              and "backoff_s" not in events[2], events[2])

        msg = refused(lambda: runs.finish_run(
            "trigger", "nightly-digest", run_id, outcome="not-a-real-outcome"), "invalid")
        check("an unknown outcome is refused", msg != "" and "outcome" in msg, msg)

        # ── the workflow-terminal vocabulary is its own, equally guarded ──
        print("\na workflow run's terminal word is a separate, validated vocabulary")
        check("WORKFLOW_TERMINALS is done/failed/cancelled/needs-human, disjoint from OUTCOMES",
              runs.WORKFLOW_TERMINALS == ("done", "failed", "cancelled", "needs-human")
              and not set(runs.WORKFLOW_TERMINALS) & set(runs.OUTCOMES),
              (runs.WORKFLOW_TERMINALS, runs.OUTCOMES))
        for word in runs.WORKFLOW_TERMINALS:
            check(f"validate_workflow_terminal accepts {word!r}",
                  runs.validate_workflow_terminal(word) == word)
        msg = refused(lambda: runs.validate_workflow_terminal("not-a-real-terminal"), "invalid")
        check("an unknown terminal word is refused by name, not stored",
              msg != "" and "terminal" in msg, msg)

        # ── a failing run: step_error, suppressed outcome, backoff ──────
        print("\na failing run: step_error and a backoff on run_finished")
        # run ids are <slug>@<started_at_ms>; a fast host reaches here inside
        # the first run's millisecond and the two runs would share one log.
        time.sleep(0.002)
        run_id_2 = runs.start_run("trigger", "nightly-digest", by="schedule tick")
        time.sleep(0.002)
        runs.record_step("trigger", "nightly-digest", run_id_2, ok=False,
                          condition_detail="script exited 1")
        runs.finish_run("trigger", "nightly-digest", run_id_2, outcome="error",
                         backoff_s=120.0)
        events_2 = [json.loads(ln) for ln in
                    (paths.logs() / f"triggers/nightly-digest/{run_id_2}.jsonl").read_text().strip().splitlines()]
        check("second run's step is step_error", events_2[1]["event"] == "step_error", events_2[1])
        check("second run's outcome/backoff_s", events_2[2]["outcome"] == "error"
              and events_2[2]["backoff_s"] == 120.0, events_2[2])

        # ── ext.runs / ext.run read it back ──────────────────────────────
        print("\next.runs / ext.run read the two runs back correctly")
        result = reg.run_query("ext.runs", {"kind": "trigger", "slug": "nightly-digest"})
        rows = result["runs"]
        check("two runs listed", len(rows) == 2, rows)
        check("newest first", rows[0]["run_id"] == run_id_2, rows)
        check("first run's summary: condition_ok, outcome, ref",
              rows[1]["run_id"] == run_id and rows[1]["condition_ok"] is True
              and rows[1]["outcome"] == "filed" and rows[1]["ref"] == "task:label@123", rows[1])
        check("second run's summary: condition_ok False, outcome error, backoff",
              rows[0]["condition_ok"] is False and rows[0]["outcome"] == "error"
              and rows[0]["backoff_s"] == 120.0, rows[0])

        paged = reg.run_query(
            "ext.runs", {"kind": "trigger", "slug": "nightly-digest", "before": run_id_2})
        check("before excludes the cursor run and anything at/after it",
              [r["run_id"] for r in paged["runs"]] == [run_id], paged)

        limited = reg.run_query(
            "ext.runs", {"kind": "trigger", "slug": "nightly-digest", "limit": 1})
        check("limit is respected", len(limited["runs"]) == 1
              and limited["runs"][0]["run_id"] == run_id_2, limited)

        full = reg.run_query(
            "ext.run", {"kind": "trigger", "slug": "nightly-digest", "run_id": run_id})
        check("ext.run returns the full ordered event stream",
              [e["event"] for e in full["events"]] == ["run_started", "step_ok", "run_finished"],
              full["events"])
        check("ext.run also carries the summary fields",
              full["outcome"] == "filed" and full["run_id"] == run_id, full)

        msg = refused(lambda: reg.run_query(
            "ext.run", {"kind": "trigger", "slug": "nightly-digest", "run_id": "no-such-run@1"}),
            "not_found")
        check("ext.run on a missing run_id is not_found", msg != "", msg)

        check("a slug with no runs at all lists cleanly empty",
              reg.run_query("ext.runs", {"kind": "trigger", "slug": "never-fired"})["runs"] == [])

        # ── truncated body case ──────────────────────────────────────────
        print("\na result body over MAX_BODY_BYTES truncates and marks truncated: true")
        run_id_3 = runs.start_run("trigger", "nightly-digest", by="run now")
        huge = "x" * (runs.MAX_BODY_BYTES * 3)
        runs.record_step("trigger", "nightly-digest", run_id_3, ok=True,
                          condition_detail="fine", stdout_head=huge)
        runs.finish_run("trigger", "nightly-digest", run_id_3, outcome="spawned")

        raw3 = [json.loads(ln) for ln in
                (paths.logs() / f"triggers/nightly-digest/{run_id_3}.jsonl").read_text().strip().splitlines()]
        step3 = raw3[1]
        check("the written step event stays under MAX_BODY_BYTES",
              len(json.dumps(step3, separators=(",", ":")).encode()) <= runs.MAX_BODY_BYTES + 64,
              len(json.dumps(step3).encode()))
        check("…and is marked truncated", step3.get("truncated") is True, step3)
        check("…stdout_head shrank, condition_detail untouched",
              len(step3["stdout_head"]) < len(huge) and step3["condition_detail"] == "fine", step3)

        fetched3 = reg.run_query(
            "ext.run", {"kind": "trigger", "slug": "nightly-digest", "run_id": run_id_3})
        step3_read_back = next(e for e in fetched3["events"] if e["event"] == "step_ok")
        check("ext.run reads the truncated event back the same way",
              step3_read_back.get("truncated") is True, step3_read_back)

        # ── retention ─────────────────────────────────────────────────────
        print("\nretention: RETENTION['triggers'] is 30 days, and the janitor applies it")
        check("RETENTION declares triggers at 30 days",
              logs.RETENTION.get("triggers") == ("age", 30 * 86400), logs.RETENTION.get("triggers"))
        check("workflows is pre-declared too, for task 65 to reuse untouched",
              logs.RETENTION.get("workflows") == ("age", 30 * 86400), logs.RETENTION.get("workflows"))

        stale_id = "old-run@1000000000000"
        stale_path = paths.logs() / f"triggers/nightly-digest/{stale_id}.jsonl"
        stale_path.parent.mkdir(parents=True, exist_ok=True)
        stale_path.write_text('{"event":"run_started","ts":"2020-01-01T00:00:00Z","by":"test"}\n')
        old_mtime = time.time() - 40 * 86400
        os.utime(stale_path, (old_mtime, old_mtime))

        removed = logs.janitor()
        check("the janitor removed the stale run file",
              f"triggers/nightly-digest/{stale_id}.jsonl" in removed, removed)
        check("…and left the fresh runs alone",
              (paths.logs() / rel).exists() and
              (paths.logs() / f"triggers/nightly-digest/{run_id_2}.jsonl").exists())

    print(f"\n{'FAILED' if FAILED else 'passed'} ({FAILED} failing check{'s' if FAILED != 1 else ''})")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
