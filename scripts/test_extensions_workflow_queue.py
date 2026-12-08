#!/usr/bin/env python3
"""extensions/67 — the workflow run queue (`vori/extensions/workflow_runner.py`,
`_busy_verdict`/`_dequeue_all`, task 67 `workflowqueue`).

Before this landed, `on_busy: queue` refused every request by name — the
queue it claimed to be did not exist. This is what a real one has to prove:

  - a second start while one is running QUEUES rather than refuses, and
    does not run alongside the one already live
  - the queued run starts on its own once the running one finishes
  - the queue is a run-state file like any other, so it survives a restart
  - a per-workflow depth cap refuses the run that would exceed it, by a
    message a person can read — not a silent drop and not a stack trace
  - the ordinary case, one run at a time, queues nothing at all

Run:  python scripts/test_extensions_workflow_queue.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class FakePool:
    """Nothing spawned in this file needs a real task, so the pool is
    only here because `WorkflowRunner.__init__` wants one."""

    def spawn(self, label, prompt, **kw):
        return True, label

    def query(self, label, reconcile=True):
        return None

    def get(self, label):
        return None

    def cancel_queued(self, label):
        return True, "cancelled"


def write_workflow(slug: str, steps: list[dict], start: str, **extra) -> None:
    """A workflow straight onto disk, the same as
    `test_extensions_workflow_runner.py`'s fixture — `create_workflow`
    still refuses a non-empty `steps`."""
    from vori.extensions import envelope
    from vori.storage import paths as storage_paths

    env = {
        "kind": "workflow", "slug": slug, "name": slug.replace("-", " "),
        "use_when": "a test", "enabled": True, "system": False,
        "products": [], "description": "", "inputs": [], "outputs": [],
        "vars": [], "trigger": None,
        "settings": {"concurrency": {"on_busy": "skip"},
                     "on_error": {"route": "notify-and-stop"}},
        "start": start, "steps": steps,
        "schema_version": envelope.EXT_SCHEMA,
        "created": "2026-09-07T00:00:00Z", "updated": "2026-09-07T00:00:00Z",
    }
    env.update(extra)
    p = storage_paths.vault() / "extensions" / "workflows" / f"{slug}.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(envelope.render(env, "", "yaml"))


def install_test_kinds(runner_mod, calls: list[str]):
    """`note` runs and moves on; `hold` suspends the run — the only lever
    this file needs to keep a run occupying its concurrency slot."""

    def run_note(ctx):
        calls.append(str(ctx.step.get("id")))
        return runner_mod.StepOutcome(text=str(ctx.step.get("say") or "done"))

    def run_hold(ctx):
        calls.append(str(ctx.step.get("id")))
        return runner_mod.StepOutcome(status="suspend",
                                      suspend_as=runner_mod.WAITING,
                                      message="waiting on the world")

    runner_mod.register_step_runner("note", run_note)
    runner_mod.register_step_runner("hold", run_hold)


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori.extensions import workflow_runner as wf

        calls: list[str] = []
        install_test_kinds(wf, calls)

        queue_settings = {"concurrency": {"on_busy": "queue", "max": 1},
                           "on_error": {"route": "notify-and-stop"}}

        # ── 1 · a second start while one runs queues, not refuses ────────
        print("\nqueue instead of refuse")
        write_workflow("busy1", start="a", steps=[
            {"id": "a", "kind": "hold", "next": "b"},
            {"id": "b", "kind": "note", "say": "first done"},
        ], settings=queue_settings)

        runner = wf.WorkflowRunner(pool=FakePool())
        first = runner.begin("busy1")
        check("the first run occupies the concurrency slot",
              first.status == wf.WAITING, first.status)
        check("only its own step ran", calls == ["a"], calls)

        calls.clear()
        second = runner.begin("busy1")
        check("a second start is queued rather than refused",
              second is not None and second.status == wf.QUEUED, second and second.status)
        check("the queued run does not execute alongside the live one",
              calls == [], calls)
        check("the queue is persisted, not just returned",
              wf.load_run(second.run_id).status == wf.QUEUED,
              wf.load_run(second.run_id).status)
        check("the busy workflow now shows one queued run",
              [r.run_id for r in wf.queued_runs("busy1")] == [second.run_id],
              wf.queued_runs("busy1"))

        # ── 2 · the queued run starts once the running one finishes ──────
        print("\nqueued run starts on finish")
        calls.clear()
        runner.resume(first.run_id, text="go")
        check("the finishing run's own remaining step ran",
              "b" in calls, calls)
        check("the finished run reached done",
              wf.load_run(first.run_id).status == wf.DONE,
              wf.load_run(first.run_id).status)
        check("the queued run was dequeued and its first step actually ran",
              calls == ["b", "a"], calls)
        check("the dequeued run is no longer queued",
              wf.load_run(second.run_id).status == wf.WAITING,
              wf.load_run(second.run_id).status)
        check("nothing is left queued for this workflow",
              wf.queued_runs("busy1") == [], wf.queued_runs("busy1"))

        # ── 3 · the queue survives a restart, because it is a run file ───
        print("\nqueue survives a restart")
        write_workflow("busy2", start="a", steps=[
            {"id": "a", "kind": "hold", "next": "b"},
            {"id": "b", "kind": "note", "say": "done"},
        ], settings=queue_settings)

        runner2 = wf.WorkflowRunner(pool=FakePool())
        occupant = runner2.begin("busy2")
        check("busy2's slot is occupied",
              occupant.status == wf.WAITING, occupant.status)
        queued = runner2.begin("busy2")
        check("busy2's second run queued",
              queued.status == wf.QUEUED, queued.status)

        # Read the state back off disk, not off the `Run` object still in
        # hand — the queue is only real if the file says so too.
        with open(wf.run_path(queued.run_id)) as f:
            on_disk = json.load(f)
        check("the queued run's on-disk file says queued",
              on_disk["status"] == "queued", on_disk["status"])
        before_bytes = wf.run_path(queued.run_id).read_bytes()

        # A restart is a new process: a new runner, nothing carried over
        # except what is on disk.
        runner3 = wf.WorkflowRunner(pool=FakePool())
        runner3.adopt()
        with open(wf.run_path(queued.run_id)) as f:
            after_restart = json.load(f)
        check("the queued run is still on disk, still queued, after adopt()",
              after_restart["status"] == "queued", after_restart["status"])
        check("adopt() leaves a queued run byte-for-byte untouched",
              wf.run_path(queued.run_id).read_bytes() == before_bytes)

        # ── 4 · the depth limit refuses the run that exceeds it ──────────
        print("\ndepth limit")
        write_workflow("floodme", start="a", steps=[
            {"id": "a", "kind": "hold", "next": "b"},
            {"id": "b", "kind": "note", "say": "done"},
        ], settings=queue_settings)

        runner4 = wf.WorkflowRunner(pool=FakePool())
        flood_occupant = runner4.begin("floodme")
        check("floodme's slot is occupied",
              flood_occupant.status == wf.WAITING, flood_occupant.status)

        limit = wf._QUEUE_DEPTH_PER_WORKFLOW
        queued_ids = []
        for i in range(limit):
            r = runner4.begin("floodme")
            queued_ids.append(r.run_id)
        check(f"the queue fills to its limit of {limit} without refusing",
              all(wf.load_run(rid).status == wf.QUEUED for rid in queued_ids),
              [wf.load_run(rid).status for rid in queued_ids])
        check("queue_depth agrees",
              wf.queue_depth("floodme")[0] == limit, wf.queue_depth("floodme"))

        try:
            runner4.begin("floodme")
            check(f"the {limit + 1}th start past the limit is refused", False)
        except ValueError as e:
            msg = str(e)
            check("the refusal names the limit, not a stack trace",
                  str(limit) in msg and "queue" in msg.lower(), msg)
            check("the refusal names the workflow",
                  "floodme" in msg, msg)
        check("the refused run left no state file behind",
              wf.queue_depth("floodme")[0] == limit, wf.queue_depth("floodme"))

        # ── 5 · the ordinary single-run case queues nothing ──────────────
        print("\nthe ordinary case")
        write_workflow("solo", start="a", steps=[
            {"id": "a", "kind": "note", "say": "just the one"},
        ])  # default settings: on_busy=skip, no concurrency ceremony
        runner5 = wf.WorkflowRunner(pool=FakePool())
        solo = runner5.begin("solo")
        check("a workflow with no concurrency pressure just runs",
              solo.status == wf.DONE, solo.status)
        check("nothing was queued for it",
              wf.queued_runs("solo") == [], wf.queued_runs("solo"))
        check("queue_depth for it is zero",
              wf.queue_depth("solo") == (0, wf.queue_depth("solo")[1]))

    print()
    print("FAILED" if FAILED else "all passed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
