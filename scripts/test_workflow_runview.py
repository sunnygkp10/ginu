#!/usr/bin/env python3
"""The workflow run read model (`vori/extensions/workflow_runview.py`,
workflow redesign plan §5.1, tasks E4-E6), over the five real
catalogue-rebuild run logs in `scripts/fixtures/workflow_runs/`.

  E4  the timeline: step attempts with real durations (step_started to the
      closing event, never `ms`), run-level rows, and `got_going`
  E5  the `ext.workflow_runs` / `ext.workflow_run` queries
  E6  status reconciliation: state file, else the log's end row, else
      "ended, no record"

Run:  python scripts/test_workflow_runview.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

FIXTURES = os.path.join(HERE, "fixtures", "workflow_runs")
FAILED = 0

R1, R2, R3, R4, R5 = ("1768779846166", "1768779882174", "1768779903816",
                      "1768780036791", "1768780276277")


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def events(run_ms: str) -> list[dict]:
    with open(os.path.join(FIXTURES, f"catalogue-rebuild@{run_ms}.jsonl"), encoding="utf-8") as f:
        return [json.loads(ln) for ln in f if ln.strip()]


def brief(rows: list[dict]) -> list[tuple]:
    """The parts of each row a person reads, for a written-out comparison."""
    out = []
    for r in rows:
        if r["type"] == "step":
            out.append(("step", r["step"], r["kind"], r["state"], r["duration_s"]))
        else:
            out.append(("event", r["event"], r["text"]))
    return out


def test_timeline() -> None:
    from vori.extensions import workflow_runview as rv

    print("\nE4 · the three starts that died on their first step")
    want_1 = [
        ("event", "run_started", "Started by voice"),
        ("step", "b_p01", "agent", "failed", 0.02),
        ("event", "run_finished", "Failed: Which repo should this go in?"),
    ]
    rows = rv.timeline(events(R1))
    check("run 1: started, one failed step, failed", brief(rows) == want_1, brief(rows))
    step = rows[1]
    check("run 1: the failed step carries its reason as verdict and error",
          step["verdict"] == "Which repo should this go in?"
          and step["error"] == "Which repo should this go in?"
          and step["next_action"] == "notify-and-stop", step)
    for ms in (R2, R3):
        rows = rv.timeline(events(ms))
        check(f"run {ms[-4:]}: one failed step whose verdict names the repo choice",
              [r["state"] for r in rows if r["type"] == "step"] == ["failed"]
              and rows[1]["verdict"].startswith("Which repo for catalogue-panel-site?"),
              brief(rows))

    print("\nE4 · the start that was cancelled four minutes in")
    rows = rv.timeline(events(R4))
    check("run 4: its open step takes the run's end as cancelled, with the real length",
          brief(rows) == [
              ("event", "run_started", "Started by voice"),
              ("step", "b_p01", "agent", "cancelled", 234.276),
              ("event", "run_finished", "Cancelled: cancelled"),
          ], brief(rows))
    check("run 4: the step names the task it spawned",
          rows[1]["task"] == "wf-catalogue-rebuild-b_p01-catalogue-rebuild@1768780036791",
          rows[1]["task"])

    print("\nE4 · the real run, 77 minutes")
    rows = rv.timeline(events(R5))
    want_5 = [
        ("event", "run_started", "Started by voice"),
        ("step", "b_p01", "agent", "ok", 291.069),
        ("step", "v_p01", "agent", "ok", 1040.543),
        ("step", "g_p01", "branch", "ok", 0.0),
        ("step", "b_p2", "agent", "ok", 721.868),
        ("step", "v_p2", "agent", "ok", 340.407),
        ("step", "g_p2", "branch", "ok", 0.001),
        ("step", "b_p3", "agent", "ok", 340.921),
        ("step", "v_p3", "agent", "ok", 470.016),
        ("step", "g_p3", "branch", "ok", 19.59),
        ("step", "b_p4", "agent", "ok", 1018.577),
        ("step", "v_p4", "agent", "ok", 220.598),
        ("step", "g_p4", "branch", "ok", 0.0),
        ("step", "fail_p4", "notify", "ok", 0.0),
        ("step", "halt", "stop", "ok", 0.0),
        ("event", "run_finished", "Done"),
    ]
    check("run 5: every step in order with its real duration", brief(rows) == want_5,
          brief(rows))
    by_step = {r["step"]: r for r in rows if r["type"] == "step"}
    check("no duration comes from the `ms: 0` a worker step reports",
          all(by_step[s]["duration_s"] > 200 for s in ("b_p01", "v_p01", "b_p2", "b_p4")))
    check("a branch step's verdict says where it sent the run",
          by_step["g_p01"]["verdict"] == "went to b_p2"
          and by_step["g_p4"]["verdict"] == "went to fail_p4",
          (by_step["g_p01"]["verdict"], by_step["g_p4"]["verdict"]))
    check("a verify step's verdict is its JSON why",
          by_step["v_p3"]["verdict"].startswith("All phase 3 tests pass"),
          by_step["v_p3"]["verdict"])
    check("…and its pass shows as a tag",
          by_step["v_p3"]["tags"] == [{"key": "pass", "value": "yes"}], by_step["v_p3"]["tags"])
    check("every row's times are epoch seconds",
          all(r["started_at"] is None or 1.7e9 < r["started_at"] < 2e9 for r in rows))

    print("\nE4 · titles and phases come from the definition")
    defn = {"steps": [{"id": "b_p01", "kind": "agent", "agent": "build",
                       "title": "Build phase 1", "phase": "Phase 1"}]}
    rows = rv.timeline(events(R5), definition=defn)
    first = next(r for r in rows if r["type"] == "step")
    check("title, agent and phase are read off the step",
          (first["title"], first["agent"], first["phase"]) == ("Build phase 1", "build", "Phase 1"),
          first)

    print("\nE4 · got_going")
    check("the three one-second failures never got going",
          [rv.got_going(events(m), "failed") for m in (R1, R2, R3)] == [False] * 3)
    check("the four-minute cancel did (it ran past a minute)",
          rv.got_going(events(R4), "cancelled") is True)
    check("the real run did", rv.got_going(events(R5), "done") is True)
    check("a live run is going, whatever its age",
          rv.got_going(events(R1)[:2], "running") is True)

    print("\nE4 · an attempt that failed and was retried is two rows")
    evs = [
        {"ts": 100.0, "ev": "run_started", "by": "voice"},
        {"ts": 101.0, "ev": "step_started", "step": "a", "kind": "call", "attempt": 1},
        {"ts": 103.0, "ev": "step_error", "step": "a", "attempt": 1, "error": "exit 1",
         "action": "retry"},
        {"ts": 110.0, "ev": "step_started", "step": "a", "kind": "call", "attempt": 2},
        {"ts": 111.5, "ev": "step_ok", "step": "a", "ms": 1500,
         "result": {"text": "fine", "json": None}},
        {"ts": 112.0, "ev": "run_finished", "status": "done", "terminal": "done"},
    ]
    steps = [r for r in rv.timeline(evs) if r["type"] == "step"]
    check("two attempts, each with its own length and state",
          [(s["attempt"], s["state"], s["duration_s"], s["next_action"]) for s in steps]
          == [(1, "failed", 2.0, "retry"), (2, "ok", 1.5, "")],
          [(s["attempt"], s["state"], s["duration_s"], s["next_action"]) for s in steps])

    print("\nE4 · a step that failed without being seen to start")
    evs = [
        {"ts": 100.0, "ev": "run_started", "by": "voice"},
        {"ts": 200.0, "ev": "run_resumed", "step": "a",
         "error": "the task this step spawned (x) is gone"},
        {"ts": 200.0, "ev": "step_error", "step": "a", "attempt": 1,
         "error": "the task this step spawned (x) is gone", "action": "notify-and-stop"},
    ]
    rows = rv.timeline(evs)
    check("it still gets a row, with no start and no duration",
          rows[2]["type"] == "step" and rows[2]["started_at"] is None
          and rows[2]["duration_s"] is None and rows[2]["state"] == "failed", rows[2])
    check("…and the restart line reads in words", rows[1]["text"].startswith("the task"),
          rows[1])


def _seed(tmp: str) -> None:
    """The five sample logs where the runner writes them, under a fresh home."""
    from vori.storage import paths as storage_paths

    dest = storage_paths.logs() / "workflows" / "catalogue-rebuild"
    dest.mkdir(parents=True, exist_ok=True)
    for name in os.listdir(FIXTURES):
        if not name.startswith("catalogue-rebuild@"):
            continue
        shutil.copy(os.path.join(FIXTURES, name), dest / name)


def test_queries(tmp: str) -> None:
    from vori.extensions import workflow_runner as wf
    from vori.extensions import workflow_runview as rv
    from vori.state.registry import HandlerError, Registry

    _seed(tmp)
    reg = Registry()
    rv.register(reg)

    print("\nE5 · ext.workflow_runs")
    got = reg.run_query("ext.workflow_runs", {"slug": "catalogue-rebuild"})
    runs = got["runs"]
    check("five runs, one row per run id, newest first",
          [r["run_id"][-4:] for r in runs] == ["6277", "6791", "3816", "2174", "6166"],
          [r["run_id"] for r in runs])
    check("no state files, so status is the log's end row — nobody says running",
          [r["status"] for r in runs] == ["done", "cancelled", "failed", "failed", "failed"],
          [r["status"] for r in runs])
    check("the three one-second failures did not get going; the other two did",
          [r["got_going"] for r in runs] == [True, True, False, False, False],
          [r["got_going"] for r in runs])
    real = runs[0]
    check("the real run: 77 minutes, in epoch seconds",
          real["started_at"] == 1768780276.2787352
          and real["finished_at"] == 1768784904.952302
          and 4600 < real["duration_s"] < 4650, real)
    check("…14 distinct steps finished", real["steps_done"] == 14, real["steps_done"])
    check("a failed start carries its reason",
          runs[-1]["reason"] == "Which repo should this go in?", runs[-1]["reason"])
    check("…and nothing is live, so nothing is current",
          all(r["current"] == [] for r in runs))
    page = reg.run_query("ext.workflow_runs", {"slug": "catalogue-rebuild", "limit": 2,
                                               "before": runs[1]["run_id"]})["runs"]
    check("before + limit page through older runs",
          [r["run_id"] for r in page] == [runs[2]["run_id"], runs[3]["run_id"]],
          [r["run_id"] for r in page])
    check("a workflow with no runs answers an empty list",
          reg.run_query("ext.workflow_runs", {"slug": "nothing-here"}) == {"runs": []})
    try:
        reg.run_query("ext.workflow_runs", {"slug": "../etc"})
        check("a bad slug is refused", False)
    except HandlerError as e:
        check("a bad slug is refused", e.code == "invalid", e)

    print("\nE5 · ext.workflow_run")
    detail = reg.run_query("ext.workflow_run", {"slug": "catalogue-rebuild",
                                                "run_id": runs[0]["run_id"]})
    check("the summary, the timeline and the definition come together",
          detail["status"] == "done" and len(detail["timeline"]) == 16
          and "definition" in detail, sorted(detail))
    check("with no state file the definition is today's, flagged as maybe older",
          detail["older_version"] is True, detail["older_version"])
    try:
        reg.run_query("ext.workflow_run", {"slug": "catalogue-rebuild",
                                           "run_id": "catalogue-rebuild@1"})
        check("an unknown run is not_found", False)
    except HandlerError as e:
        check("an unknown run is not_found", e.code == "not_found", e)

    print("\nE5 · a live run with a state file")
    import test_extensions_workflow_runner as t
    wf._register_step_runners()
    t.write_workflow("livewf", start="a", steps=[
        {"id": "a", "kind": "agent", "agent": "builder", "prompt": "build",
         "title": "Build it", "phase": "Phase 1", "next": "b"},
        {"id": "b", "kind": "notify", "message": "built"},
    ])
    pool = t.FakePool()
    run = wf.WorkflowRunner(pool=pool, now=t.FakeClock()).begin("livewf")
    rows = reg.run_query("ext.workflow_runs", {"slug": "livewf"})["runs"]
    check("its status is the state file's: running",
          len(rows) == 1 and rows[0]["status"] == "running", rows)
    check("…current names the step by title",
          rows[0]["current"] == [{"step": "a", "title": "Build it"}], rows[0]["current"])
    check("…steps_total counts the definition", rows[0]["steps_total"] == 2, rows[0])
    detail = reg.run_query("ext.workflow_run", {"slug": "livewf", "run_id": run.run_id})
    step = next(r for r in detail["timeline"] if r["type"] == "step")
    check("the timeline reads title and phase off the run's own snapshot",
          (step["title"], step["phase"], step["state"]) == ("Build it", "Phase 1", "running"),
          step)
    check("…and the snapshot matches today's file", detail["older_version"] is False)
    check("a run id from another workflow is not found under this one",
          _raises(lambda: reg.run_query("ext.workflow_run", {
              "slug": "catalogue-rebuild", "run_id": run.run_id})))


def test_status(tmp: str) -> None:
    from vori.extensions import workflow_runview as rv
    from vori.state.registry import Registry
    from vori.storage import paths as storage_paths

    print("\nE6 · status: state file, else the log's end row, else no record")
    started = events(R5)[:11]            # the real run, cut off inside b_p2
    check("no state file and no run_finished: ended, no record",
          rv.status_of(started, None) == rv.NO_RECORD, rv.status_of(started, None))
    check("the state file wins over the log",
          rv.status_of(events(R1), {"status": "running"}) == "running")
    check("the log's end row when there is no state file",
          rv.status_of(events(R4), None) == "cancelled")
    reopened = events(R1) + [{"ts": events(R1)[-1]["ts"] + 5, "ev": "run_reopened",
                              "step": "b_p01", "reopened": 1}]
    check("an end row followed by a reopen, with no state file, is no record",
          rv.status_of(reopened, None) == rv.NO_RECORD)
    check("an empty log is no record", rv.status_of([], None) == rv.NO_RECORD)

    dest = storage_paths.logs() / "workflows" / "cutoff"
    dest.mkdir(parents=True, exist_ok=True)
    run_id = "cutoff@1768780276277"
    with open(dest / f"{run_id}.jsonl", "w", encoding="utf-8") as f:
        for e in started:
            f.write(json.dumps({**e, "run": run_id}) + "\n")
    reg = Registry()
    rv.register(reg)
    row = reg.run_query("ext.workflow_runs", {"slug": "cutoff"})["runs"][0]
    check("the list row says no-record, never running",
          row["status"] == "no-record", row["status"])
    check("…ends at its last event, with a reason in words",
          row["finished_at"] == started[-1]["ts"]
          and row["reason"] == "the run stopped without writing how it ended", row)
    check("…and nothing is current", row["current"] == [], row["current"])
    detail = reg.run_query("ext.workflow_run", {"slug": "cutoff", "run_id": run_id})
    last = [r for r in detail["timeline"] if r["type"] == "step"][-1]
    check("the step it was on is the last row, ended with no end time — never running",
          (last["step"], last["state"], last["ended_at"]) == ("b_p2", "ended", None),
          (last["step"], last["state"], last["ended_at"]))


def test_fan_block(tmp: str) -> None:
    from vori.extensions import workflow_runview as rv

    print("\nP10 · a three-branch log reads as one fan block")
    with open(os.path.join(FIXTURES, "fanout-three.jsonl"), encoding="utf-8") as f:
        evs = [json.loads(ln) for ln in f if ln.strip()]
    with open(os.path.join(FIXTURES, "fanout-three.definition.json"), encoding="utf-8") as f:
        defn = json.load(f)
    rows = rv.timeline(evs, definition=defn)
    top = [(r["type"], r["event"] if r["type"] == "event" else r["step"]) for r in rows]
    check("the main list: start, the fan-out step, ONE fan block, the join row, the rest",
          top == [("event", "run_started"), ("step", "plan"), ("fan", "plan"),
                  ("event", "fan_joined"), ("step", "join"), ("step", "end"),
                  ("event", "run_finished")], top)
    fan = rows[2]
    check("three lanes, one per branch, in the order the fan-out lists them",
          [l["branch"] for l in fan["lanes"]] == ["ba", "bb", "bc"], fan["lanes"])
    check("the block joined at `join`, all three passed",
          (fan["state"], fan["join"], fan["passed"], fan["failed"])
          == ("joined", "join", ["ba", "bb", "bc"], []), fan)
    lane = {l["branch"]: l for l in fan["lanes"]}
    steps_in = {b: [r["step"] for r in l["rows"] if r["type"] == "step"] for b, l in lane.items()}
    check("each lane holds its own steps", steps_in == {"ba": ["ba", "ma"], "bb": ["bb", "mb"],
                                                        "bc": ["bc"]}, steps_in)
    check("each lane ends done", all(l["state"] == "done" for l in fan["lanes"]),
          [l["state"] for l in fan["lanes"]])
    waits = [r["text"] for r in lane["bb"]["rows"] if r.get("event") == "lock_waiting"]
    check("the lock wait is in the waiting branch's lane, in words",
          waits and waits[0].startswith("Waiting for the merge:fx lock"), waits)
    merge_a = next(r for r in lane["ba"]["rows"] if r.get("step") == "ma" and r["type"] == "step")
    check("a lane's step row has its title, verdict and tags",
          merge_a["title"] == "Merge A" and merge_a["verdict"] == "ma is in"
          and merge_a["tags"] == [{"key": "done", "value": "yes"}], merge_a)
    check("the fan_joined row says it in words", rows[3]["text"] == "All 3 branches passed — joined",
          rows[3]["text"])
    check("nothing inside a branch leaked into the main list",
          not any(r.get("branch") for r in rows if r["type"] != "fan"))

    print("\nP10 · a failed join reads as a failed block")
    failed = [e for e in evs if e["ev"] not in ("fan_joined", "step_started", "step_ok",
                                                "run_finished") or e.get("branch")
              or e.get("step") == "plan"]
    failed = [e if not (e["ev"] == "branch_finished" and e.get("branch") == "bb")
              else {**e, "status": "failed", "error": "merge conflicted in x.py"} for e in failed]
    failed.append({"ts": evs[-1]["ts"], "ev": "fan_joined", "step": "plan",
                   "passed": ["ba", "bc"], "failed": ["bb"]})
    failed.append({"ts": evs[-1]["ts"], "ev": "run_finished", "status": "failed",
                   "terminal": "failed", "message": "2 of 3 branches passed; bb: merge conflicted"})
    rows = rv.timeline(failed, definition=defn)
    fan = next(r for r in rows if r["type"] == "fan")
    check("the block is failed, naming who passed and who did not",
          (fan["state"], fan["passed"], fan["failed"]) == ("failed", ["ba", "bc"], ["bb"]), fan)
    check("the failed lane carries its reason",
          next(l for l in fan["lanes"] if l["branch"] == "bb")["error"] == "merge conflicted in x.py")
    check("the join row says it did not join",
          any(r.get("text") == "2 of 3 branches passed — not joined" for r in rows))

    print("\nP10 · the live slice names every cursor in flight")
    import test_extensions_workflow_runner as t
    from vori.extensions import workflow_runner as wf
    t.write_workflow("livefan", start="fan", steps=[
        {"id": "fan", "kind": "notify", "message": "go", "next": ["x", "y"]},
        {"id": "x", "kind": "agent", "agent": "b", "prompt": "x", "next": "j"},
        {"id": "y", "kind": "agent", "agent": "b", "prompt": "y", "next": "j"},
        {"id": "j", "kind": "notify", "message": "joined"},
    ])
    pool = t.FakePool()
    run = wf.WorkflowRunner(pool=pool, now=t.FakeClock()).begin("livefan")
    row = next(r for r in wf.activity_rows() if r["run_id"] == run.run_id)
    check("steps lists one cursor per live branch",
          row["steps"] == [{"step": "x", "branch": "x"}, {"step": "y", "branch": "y"}],
          row["steps"])
    check("step stays a single id, the first, for an older bundle", row["step"] == "x", row["step"])
    check("fans carries statuses only",
          row["fans"] == {"fan": {"join": "j", "joined": False,
                                  "branches": {"x": "running", "y": "running"}}}, row["fans"])
    s_row = rv.list_workflow_runs("livefan")[0]
    check("the run list's current names both branches' steps",
          [c["step"] for c in s_row["current"]] == ["x", "y"], s_row["current"])


def _raises(fn) -> bool:
    from vori.state.registry import HandlerError
    try:
        fn()
    except HandlerError:
        return True
    return False


def main() -> int:
    test_timeline()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ["VORI_HOME"] = tmp
        os.environ.pop("VORI_WORKER", None)
        test_queries(tmp)
        test_status(tmp)
        test_fan_block(tmp)
    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
