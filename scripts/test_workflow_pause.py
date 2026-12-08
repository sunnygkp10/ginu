#!/usr/bin/env python3
"""Pausing a workflow run (workflow redesign plan §5.1, tasks P1 and P2).

  P1  pause after this step: the step in flight completes, the next never
      starts; resume continues from the cursor; no step runs twice; the
      beat skips a paused run; `on_busy` still counts it; a pause asked
      for at a wait lands when the wait resolves
  P2  pause now: the in-flight task is cancelled with its branch kept, the
      step is recorded `interrupted`, and on resume it runs again under a
      fresh label with the kept branch named in its brief; `step_runs` is
      not charged; a restart while paused leaves it paused

Run:  python scripts/test_workflow_pause.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

FAILED = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def log_events(slug: str, run_id: str) -> list[dict]:
    from vori.storage import paths as storage_paths

    p = storage_paths.logs() / "workflows" / slug / f"{run_id}.jsonl"
    return [json.loads(ln) for ln in p.read_text().splitlines() if ln.strip()]


def chain(t, slug: str) -> None:
    t.write_workflow(slug, start="a", steps=[
        {"id": "a", "kind": "agent", "agent": "builder", "prompt": "build a", "next": "b"},
        {"id": "b", "kind": "agent", "agent": "builder", "prompt": "build b", "next": "c"},
        {"id": "c", "kind": "notify", "message": "all built"},
    ])


def test_pause_after_step(t, wf) -> None:
    print("\nP1 · pause after this step")
    chain(t, "pa")
    pool = t.FakePool()
    r = wf.WorkflowRunner(pool=pool, outbound=t.FakeOutbound(), now=t.FakeClock())
    run = r.begin("pa")
    label_a = pool.spawned[0][0]
    r.pause(run.run_id)
    held = wf.load_run(run.run_id)
    check("a pause asked for mid-step leaves the run running, marked pausing",
          (held.status, held.pause) == (wf.RUNNING, wf.PAUSE_AFTER_STEP),
          (held.status, held.pause))
    check("…and the step in flight is not touched", pool.cancelled == [], pool.cancelled)
    pool.finish(label_a, "a is built")
    r.tick()
    held = wf.load_run(run.run_id)
    check("the step in flight completes: its result is recorded",
          held.bag["steps"]["a"]["text"] == "a is built", held.bag.get("steps"))
    check("the next step never starts: the run is paused at b, nothing spawned",
          (held.status, held.cursor, len(pool.spawned)) == (wf.PAUSED, "b", 1),
          (held.status, held.cursor, len(pool.spawned)))
    check("…and the pause request is spent", held.pause == "", held.pause)
    for _ in range(3):
        r.tick()
    check("the beat skips a paused run",
          len(pool.spawned) == 1 and wf.load_run(run.run_id).status == wf.PAUSED)

    print("\nP1 · on_busy counts a paused run")
    try:
        r.begin("pa")
        busy = ""
    except ValueError as e:
        busy = str(e)
    check("a second start of a skip-on-busy workflow is refused while paused",
          "already running" in busy, busy)

    print("\nP1 · a paused run keeps its slot against the queue")
    t.write_workflow("pqueue", start="a", steps=[
        {"id": "a", "kind": "agent", "agent": "builder", "prompt": "x", "next": "b"},
        {"id": "b", "kind": "notify", "message": "y"}], settings={
            "concurrency": {"on_busy": "queue"}, "on_error": {"route": "notify-and-stop"}})
    qpool = t.FakePool()
    qr = wf.WorkflowRunner(pool=qpool, outbound=t.FakeOutbound(), now=t.FakeClock())
    first = qr.begin("pqueue")
    qr.pause(first.run_id)
    qpool.finish(qpool.spawned[0][0], "done")
    qr.tick()
    second = qr.begin("pqueue")
    qr.tick()
    check("a run queued behind a paused one stays queued",
          (wf.load_run(first.run_id).status, wf.load_run(second.run_id).status)
          == (wf.PAUSED, wf.QUEUED) and len(qpool.spawned) == 1,
          (wf.load_run(first.run_id).status, wf.load_run(second.run_id).status))
    qr.cancel(first.run_id)
    qr.cancel(second.run_id)

    print("\nP1 · resume")
    r.unpause(run.run_id)
    after = wf.load_run(run.run_id)
    check("resume carries on from the cursor: b starts",
          after.status == wf.RUNNING and [s[0] for s in pool.spawned][1:]
          == [f"wf-pa-b-{run.run_id}"], (after.status, pool.spawned))
    pool.finish(pool.spawned[1][0], "b is built")
    r.tick()
    done = wf.load_run(run.run_id)
    check("…and the run finishes", done.status == wf.DONE, (done.status, done.error))
    started = [e["step"] for e in log_events("pa", run.run_id) if e["ev"] == "step_started"]
    check("no step ran twice", started == ["a", "b", "c"], started)
    names = [e["ev"] for e in log_events("pa", run.run_id)]
    check("the log says pause_requested, run_paused, run_resumed in order",
          [n for n in names if n in ("pause_requested", "run_paused", "run_resumed")]
          == ["pause_requested", "run_paused", "run_resumed"], names)

    print("\nP1 · withdrawing a pause before it lands")
    chain(t, "pw")
    pool = t.FakePool()
    r = wf.WorkflowRunner(pool=pool, outbound=t.FakeOutbound(), now=t.FakeClock())
    run = r.begin("pw")
    r.pause(run.run_id)
    r.unpause(run.run_id)
    check("resume while pausing clears the request and the run keeps going",
          (wf.load_run(run.run_id).pause, wf.load_run(run.run_id).status) == ("", wf.RUNNING))
    pool.finish(pool.spawned[0][0], "ok")
    r.tick()
    check("…so b starts as normal", len(pool.spawned) == 2, pool.spawned)

    print("\nP1 · a pause at a wait lands when the wait resolves")
    t.write_workflow("pwait", start="w", steps=[
        {"id": "w", "kind": "wait", "for": "duration", "seconds": 60, "next": "n"},
        {"id": "n", "kind": "notify", "message": "after"},
    ])
    clk = t.FakeClock()
    r = wf.WorkflowRunner(pool=t.FakePool(), outbound=t.FakeOutbound(), now=clk)
    run = r.begin("pwait")
    check("the run is waiting", run.status == wf.WAITING, run.status)
    r.pause(run.run_id)
    r.tick()
    check("a beat before the wait is up keeps it waiting, still pausing",
          (wf.load_run(run.run_id).status, wf.load_run(run.run_id).pause)
          == (wf.WAITING, wf.PAUSE_AFTER_STEP))
    clk.advance(61)
    r.tick()
    held = wf.load_run(run.run_id)
    check("once the wait resolves the run pauses before the next step",
          (held.status, held.cursor) == (wf.PAUSED, "n")
          and "w" in held.bag.get("steps", {}), (held.status, held.cursor))

    print("\nP1 · an ended or unknown run")
    t.write_workflow("pq", start="a", steps=[
        {"id": "a", "kind": "notify", "message": "x"}], settings={
            "concurrency": {"on_busy": "queue"}, "on_error": {"route": "notify-and-stop"}})
    pool = t.FakePool()
    r = wf.WorkflowRunner(pool=pool, outbound=t.FakeOutbound(), now=t.FakeClock())
    check("an ended run cannot be paused",
          _raises(lambda: r.pause(r.begin("pq").run_id)))
    check("the pause verb is refused by name for a run that does not exist",
          r.pause("pq@1") is None)


def test_pause_now(t, wf) -> None:
    print("\nP2 · pause now")
    chain(t, "pn")
    pool = t.FakePool()
    out = t.FakeOutbound()
    r = wf.WorkflowRunner(pool=pool, outbound=out, now=t.FakeClock())
    run = r.begin("pn")
    pool.finish(pool.spawned[0][0], "a is built")
    r.tick()
    label_b = pool.spawned[1][0]
    pool.records[label_b].branch = "task/wf-pn-b"
    r.pause(run.run_id, now=True)
    held = wf.load_run(run.run_id)
    check("the in-flight task is cancelled", pool.cancelled == [label_b], pool.cancelled)
    check("the run is paused at once, cursor still on the step",
          (held.status, held.cursor, held.tasks) == (wf.PAUSED, "b", {}),
          (held.status, held.cursor, held.tasks))
    check("the step is recorded interrupted in its history, naming the branch",
          held.history[-1] == {"step": "b", "at": held.history[-1]["at"],
                               "status": "interrupted", "task": label_b,
                               "branch": "task/wf-pn-b"}, held.history[-1])
    check("…and is not charged against max_step_runs",
          held.step_runs.get("b") == 0, held.step_runs)
    check("b has no result in the bag", "b" not in held.bag.get("steps", {}))
    evs = [e["ev"] for e in log_events("pn", run.run_id)]
    check("the log says step_interrupted then run_paused",
          evs[-3:] == ["pause_requested", "step_interrupted", "run_paused"], evs[-4:])

    print("\nP2 · restart while paused")
    fresh = wf.WorkflowRunner(pool=pool, outbound=out, now=t.FakeClock())
    fresh.adopt()
    fresh.tick()
    still = wf.load_run(run.run_id)
    check("a new runner's startup scan leaves the paused run untouched",
          (still.status, still.cursor, len(pool.spawned)) == (wf.PAUSED, "b", 2),
          (still.status, still.cursor, len(pool.spawned)))

    print("\nP2 · resume after pause now")
    fresh.unpause(run.run_id)
    label_b2, brief_b2 = pool.spawned[2]
    check("the step runs again under a fresh task label",
          label_b2 == f"wf-pn-b-{run.run_id}-r1" and label_b2 != label_b, label_b2)
    check("…briefed with the branch the stopped attempt left",
          brief_b2.startswith("An earlier attempt at this step was stopped part-way; "
                              "its commits are on branch task/wf-pn-b. Start from there."),
          brief_b2[:160])
    after = wf.load_run(run.run_id)
    check("…and the kept-branch note is spent once used", after.interrupted == {},
          after.interrupted)
    check("…and it counts as its first real run", after.step_runs.get("b") == 1,
          after.step_runs)
    pool.finish(label_b2, "b is built")
    fresh.tick()
    done = wf.load_run(run.run_id)
    check("the run finishes", done.status == wf.DONE, (done.status, done.error))
    started = [e["step"] for e in log_events("pn", run.run_id) if e["ev"] == "step_started"]
    check("a never re-ran; b ran twice, once interrupted", started == ["a", "b", "b", "c"],
          started)

    print("\nP2 · pause now with nothing in flight")
    t.write_workflow("pnw", start="w", steps=[
        {"id": "w", "kind": "wait", "for": "duration", "seconds": 60, "next": "n"},
        {"id": "n", "kind": "notify", "message": "after"},
    ])
    clk = t.FakeClock()
    r = wf.WorkflowRunner(pool=t.FakePool(), outbound=t.FakeOutbound(), now=clk)
    run = r.begin("pnw")
    r.pause(run.run_id, now=True)
    check("a waiting run pauses at once", wf.load_run(run.run_id).status == wf.PAUSED)
    clk.advance(61)
    r.tick()
    check("…and the beat leaves it paused even once the wait is up",
          wf.load_run(run.run_id).status == wf.PAUSED)
    r.unpause(run.run_id)
    check("resume re-examines the wait, keeping its start, and walks on",
          wf.load_run(run.run_id).status == wf.DONE, wf.load_run(run.run_id).status)

    print("\nP2 · the brief line with no branch")
    from vori.extensions import workflow_step_agent as sa
    check("an attempt that left no branch says start fresh",
          sa.earlier_attempt_line(sa.NO_EARLIER_BRANCH).startswith(
              "An earlier attempt at this step was stopped part-way before it left a branch"))
    check("no earlier attempt, no line", sa.earlier_attempt_line("") == "")


def _raises(fn) -> bool:
    try:
        fn()
    except ValueError:
        return True
    return False


def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ["VORI_HOME"] = tmp
        os.environ.pop("VORI_WORKER", None)
        import test_extensions_workflow_runner as t
        from vori.extensions import workflow_runner as wf

        wf._register_step_runners()
        test_pause_after_step(t, wf)
        test_pause_now(t, wf)

    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
