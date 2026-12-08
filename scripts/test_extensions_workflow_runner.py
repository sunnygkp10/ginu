#!/usr/bin/env python3
"""extensions/65 — the workflow runner (`vori/extensions/workflow_runner.py`,
Extensions design §3.5.3, implementation task 65 `workflowrunner`).

The spec's own four guards, which are also the four ways this piece fails
badly:

  - a simulated crash mid-run resumes WITHOUT re-executing completed steps
  - a `running` step whose spawned task died fails per `on_error` on restart
  - cancel disarms every armed trigger and cancels live tasks
  - the flag-off path constructs nothing — no thread, no slice writer

and the rest of §3.5.3, which the list does not spell out:

  - a `waiting` run is re-adopted byte-for-byte untouched
  - `on_error: step` routes a failure to the step it names
  - a definition edited mid-run does not change that run, and the run says
    so ("this ran an older version")
  - a run that fails says so once, through the outbound queue, as a REPORT

Every assertion below is about something a person could observe: what ran,
what the run's page would say, whether a trigger still fires, whether a
task got cancelled. Nothing here reaches into the runner's internals to
check a private flag.

No test starts a real daemon thread except the one that has to (the
flag-on half of the flag test), and that one joins it before returning.

Run:  python scripts/test_extensions_workflow_runner.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


# ── the injected halves ──────────────────────────────────────────────────

class FakeClock:
    def __init__(self, t: float = 1_700_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class FakeRecord:
    def __init__(self, status: str, result: str = "") -> None:
        self.status = status
        self.result = result
        self.summary = result[:400]


class FakeWorker:
    def __init__(self, pool, label: str) -> None:
        self.pool, self.label = pool, label

    def cancel(self) -> str:
        self.pool.cancelled.append(self.label)
        self.pool.records[self.label].status = "cancelled"
        return "cancelled"


class FakeStore:
    def __init__(self, pool) -> None:
        self.pool = pool

    def load(self, label: str):
        return self.pool.records.get(label)


class FakePool:
    """`WorkerPool`'s shape, only the four members the runner touches:
    `spawn`, `query`, `store.load` and `get(...).cancel()`."""

    def __init__(self) -> None:
        self.records: dict[str, FakeRecord] = {}
        self.spawned: list[tuple[str, str]] = []
        self.cancelled: list[str] = []
        self.store = FakeStore(self)

    # what the test drives
    def add(self, label: str, status: str, result: str = "") -> str:
        self.records[label] = FakeRecord(status, result)
        return label

    def finish(self, label: str, result: str) -> None:
        self.records[label].status = "finished"
        self.records[label].result = result

    # what the runner calls
    def spawn(self, label, prompt, **kw):
        self.spawned.append((label, prompt))
        self.add(label, "running")
        return True, label

    def query(self, label: str, reconcile: bool = True):
        rec = self.records.get(label)
        if rec is None:
            return None
        return {"label": label, "status": rec.status, "summary": rec.summary}

    def get(self, label: str):
        return FakeWorker(self, label) if label in self.records else None

    def cancel_queued(self, label: str):
        self.cancelled.append(label)
        return True, "cancelled"


class FakeOutbound:
    def __init__(self) -> None:
        self.pushed: list[tuple[str, str, str]] = []
        self.kwargs: list[dict] = []

    def push(self, text, source="banked", tag="", **kw):
        self.pushed.append((text, source, tag))
        self.kwargs.append(kw)


# ── fixtures ─────────────────────────────────────────────────────────────

def write_workflow(slug: str, steps: list[dict], start: str, **extra) -> None:
    """A workflow straight onto disk. `workflows.create_workflow` still
    refuses a non-empty `steps` (task 55's guard, lifted by tasks 58-64),
    so a runner fixture has to write the file the same way a person with
    an editor would."""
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
    """Two step kinds of our own, wired through the same public seam tasks
    60-64 use. Nothing here mocks the runner — it is driving real
    registered handlers."""

    def run_note(ctx):
        calls.append(str(ctx.step.get("id")))
        return runner_mod.StepOutcome(text=str(ctx.step.get("say") or "done"))

    def run_spawn(ctx):
        calls.append(str(ctx.step.get("id")))
        ok, label = ctx.pool.spawn(str(ctx.step.get("label")), "go")
        return runner_mod.StepOutcome(status="spawned", task_label=label)

    def run_hold(ctx):
        calls.append(str(ctx.step.get("id")))
        return runner_mod.StepOutcome(status="suspend",
                                      suspend_as=runner_mod.WAITING,
                                      message="waiting on the world")

    runner_mod.register_step_runner("note", run_note)
    runner_mod.register_step_runner("spawn", run_spawn)
    runner_mod.register_step_runner("hold", run_hold)


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori import outbound as outbound_mod
        from vori.config import CFG
        from vori.extensions import workflow_runner as wf
        from vori.extensions import trigger_state

        calls: list[str] = []
        install_test_kinds(wf, calls)

        # ── 1 · a crash mid-run resumes without re-executing anything ────
        print("\ncrash and resume")
        write_workflow("triage", start="a", steps=[
            {"id": "a", "kind": "note", "say": "first", "next": "b"},
            # `output: true` is WF-21's opt-in: the task is asked to end
            # with one structured line, and the runner parses it back into
            # `.text` and `.json` when the task finishes.
            {"id": "b", "kind": "spawn", "label": "wf-triage-b", "next": "c",
             "output": True},
            {"id": "c", "kind": "note", "say": "third"},
        ])
        pool = FakePool()
        clk = FakeClock()
        first = wf.WorkflowRunner(pool=pool, now=clk)
        run = first.begin("triage", by="voice")

        check("the run stops at the step that spawned a task",
              run.status == wf.RUNNING and run.cursor == "b", f"{run.status}/{run.cursor}")
        check("only the steps up to the spawn ran", calls == ["a", "b"], calls)
        check("the spawned task's label is persisted before it is read back",
              wf.load_run(run.run_id).tasks.get("b") == "wf-triage-b",
              wf.load_run(run.run_id).tasks)

        live_row = next((r for r in wf.activity_rows() if r["run_id"] == run.run_id), {})
        check("the activity row carries each finished step's outcome for the canvas",
              live_row.get("history") == [{"step": "a", "status": "ok"}], live_row.get("history"))
        check("…and the task each spawning step started, so the page can open it",
              live_row.get("task_labels") == {"b": "wf-triage-b"}, live_row.get("task_labels"))

        # The crash: `first` is simply dropped — no stop, no flush. What is
        # on disk is all a new process would have. The task finished while
        # vori was down.
        pool.finish("wf-triage-b", 'a summary of the work\n{"tickets": 3}')
        calls.clear()
        second = wf.WorkflowRunner(pool=pool, now=clk)
        second.adopt()

        resumed = wf.load_run(run.run_id)
        check("a completed step is NOT re-executed on resume",
              "a" not in calls, calls)
        check("the resumed run picks up at the step after the spawn",
              calls == ["c"], calls)
        check("the run finishes", resumed.status == wf.DONE, resumed.status)
        check("the spawned task's structured result reached the bag",
              resumed.bag["steps"]["b"]["json"] == {"tickets": 3},
              resumed.bag["steps"].get("b"))
        check("the first step's result survived the crash",
              resumed.bag["steps"]["a"]["text"] == "first",
              resumed.bag["steps"].get("a"))

        # ── 2 · a spawned task that died fails per on_error ──────────────
        print("\na spawned task that died")
        write_workflow("nightly", start="a", steps=[
            {"id": "a", "kind": "spawn", "label": "wf-nightly-a", "next": "b"},
            {"id": "b", "kind": "note", "say": "never"},
        ])
        pool2 = FakePool()
        calls.clear()
        r1 = wf.WorkflowRunner(pool=pool2, now=clk)
        dead_run = r1.begin("nightly")
        pool2.records["wf-nightly-a"].status = "orphaned"

        calls.clear()
        out = FakeOutbound()
        r2 = wf.WorkflowRunner(pool=pool2, outbound=out, now=clk)
        r2.adopt()
        after = wf.load_run(dead_run.run_id)
        check("a run whose spawned task died comes back failed",
              after.status == wf.FAILED, after.status)
        check("the failure names what happened",
              "orphaned" in after.error, after.error)
        check("the step after the dead one never ran", calls == [], calls)
        check("the failure is said once, through the outbound queue as a REPORT",
              len(out.pushed) == 1 and out.pushed[0][1] == "report"
              and out.pushed[0][2] == "workflow:nightly", out.pushed)
        check("…and it is handed to the conversation and never expires unheard",
              out.kwargs and out.kwargs[0].get("via_model") is True
              and out.kwargs[0].get("ttl") == 0.0, out.kwargs)
        real_q = outbound_mod.OutboundQueue()
        write_workflow("firstfail", start="a", steps=[
            {"id": "a", "kind": "spawn", "label": "wf-firstfail-a"}])
        pool3 = FakePool()
        rf = wf.WorkflowRunner(pool=pool3, outbound=real_q, now=clk)
        ff = rf.begin("firstfail")
        pool3.records["wf-firstfail-a"].status = "failed"
        rf.adopt()
        snap = [i for i in real_q.snapshot() if i.tag == "workflow:firstfail"]
        check("a real queue holds the failure as a durable, model-delivered fact",
              len(snap) == 1 and snap[0].via_model and snap[0].expires_at == float("inf"),
              snap)

        # ── 2b · on_error: step routes to the step it names ──────────────
        print("\non_error routing")
        write_workflow("rescued", start="a", steps=[
            {"id": "a", "kind": "spawn", "label": "wf-rescued-a", "next": "b",
             "on_error": "step", "on_error_step": "ask"},
            {"id": "b", "kind": "note", "say": "never"},
            {"id": "ask", "kind": "note", "say": "handed back"},
        ])
        pool3 = FakePool()
        r3 = wf.WorkflowRunner(pool=pool3, now=clk)
        routed = r3.begin("rescued")
        pool3.records["wf-rescued-a"].status = "failed"
        calls.clear()
        wf.WorkflowRunner(pool=pool3, now=clk).adopt()
        routed_after = wf.load_run(routed.run_id)
        check("on_error: step hands the run to the step it names",
              calls == ["ask"], calls)
        check("the rescued run reaches its own end, not a failure",
              routed_after.status == wf.DONE, routed_after.status)

        # ── 3 · a waiting run is re-adopted untouched ────────────────────
        print("\nwaiting and checkpoint runs")
        write_workflow("weekly", start="a", steps=[
            {"id": "a", "kind": "hold", "next": "b"},
            {"id": "b", "kind": "note", "say": "later"},
        ])
        calls.clear()
        held = wf.WorkflowRunner(pool=FakePool(), now=clk).begin("weekly")
        check("a suspending step leaves the run waiting",
              held.status == wf.WAITING, held.status)
        before_bytes = wf.run_path(held.run_id).read_bytes()

        calls.clear()
        after_restart = wf.WorkflowRunner(pool=FakePool(), now=clk)
        after_restart.adopt()
        check("a waiting run is re-adopted byte-for-byte untouched",
              wf.run_path(held.run_id).read_bytes() == before_bytes)
        check("nothing in a waiting run is re-executed on adoption",
              calls == [], calls)

        # A `wait` has to be looked at again or a duration never comes
        # true, so the beat re-examines it — and finds it still waiting,
        # so it neither advances nor rewrites the file.
        calls.clear()
        after_restart.tick()
        check("the beat re-examines a waiting run",
              calls == ["a"], calls)
        check("a run still waiting is not rewritten",
              wf.run_path(held.run_id).read_bytes() == before_bytes)

        # And resuming it carries on from where it stopped, without
        # replaying the step before.
        calls.clear()
        after_restart.resume(held.run_id, text="the world moved")
        resumed_wait = wf.load_run(held.run_id)
        check("resuming a waiting run walks on from the step it held at",
              calls == ["b"] and resumed_wait.status == wf.DONE,
              (calls, resumed_wait.status))
        check("the resumed step's own result is recorded",
              resumed_wait.bag["steps"]["a"]["text"] == "the world moved",
              resumed_wait.bag["steps"].get("a"))

        # ── 4 · cancel disarms every armed trigger, cancels live tasks ───
        print("\ncancel")
        write_workflow("sweep", start="a", steps=[
            {"id": "a", "kind": "spawn", "label": "wf-sweep-a", "next": "b"},
            {"id": "b", "kind": "note", "say": "never"},
        ])
        pool4 = FakePool()
        r4 = wf.WorkflowRunner(pool=pool4, now=clk)
        sweeping = r4.begin("sweep")
        r4.arm(sweeping, ["inner-watch", "inner-poll"])

        # The behavioural half: while armed, the trigger engine fires them.
        from vori import triggers as engine_mod

        def trig(slug):
            return {"slug": slug, "name": slug, "enabled": True,
                    "trigger_source": {"kind": "schedule", "interval_s": 60},
                    "action": {"kind": "task"}}

        fired: list[str] = []
        engine_mod.set_action_runner(lambda t, **kw: fired.append(t["slug"]) or
                                     {"outcome": "filed"})
        eng = engine_mod.TriggerEngine(
            now=clk, list_triggers=lambda: [trig("inner-watch"), trig("inner-poll")])
        eng.startup_pass()
        clk.advance(120)
        eng.tick()
        check("an armed trigger fires while its run is live",
              sorted(fired) == ["inner-poll", "inner-watch"], fired)

        calls.clear()
        cancelled = r4.cancel(sweeping.run_id, reason="the user changed their mind")
        check("cancel cancels the run's live task",
              pool4.cancelled == ["wf-sweep-a"], pool4.cancelled)
        check("the cancelled run is cancelled on disk",
              wf.load_run(sweeping.run_id).status == wf.CANCELLED,
              wf.load_run(sweeping.run_id).status)
        check("no further step runs after a cancel", calls == [], calls)

        fired.clear()
        clk.advance(600)
        eng.tick()
        check("every trigger the run armed goes silent once it is cancelled",
              fired == [], fired)
        check("the run no longer claims to hold any armed trigger",
              wf.load_run(sweeping.run_id).armed == [],
              wf.load_run(sweeping.run_id).armed)
        engine_mod.set_action_runner(None)
        for slug in ("inner-watch", "inner-poll"):
            trigger_state.clear(slug)

        # ── 5 · a definition edited mid-run does not change that run ─────
        print("\nan older version")
        write_workflow("drafting", start="a", steps=[
            {"id": "a", "kind": "hold", "next": "b"},
            {"id": "b", "kind": "note", "say": "original"},
        ])
        r5 = wf.WorkflowRunner(pool=FakePool(), now=clk)
        drafting = r5.begin("drafting")
        check("a run of the current definition is not an older version",
              wf.ran_older_version(drafting) is False)

        write_workflow("drafting", start="a", steps=[
            {"id": "a", "kind": "hold", "next": "b"},
            {"id": "b", "kind": "note", "say": "rewritten"},
            {"id": "c", "kind": "note", "say": "added later"},
        ])
        reread = wf.load_run(drafting.run_id)
        check("a run whose definition was edited says it ran an older version",
              wf.ran_older_version(reread) is True)
        check("the run's page shows it too",
              any(row["run_id"] == drafting.run_id and row["older_version"]
                  for row in wf.activity_rows()), wf.activity_rows())

        # And it runs the version it started with, not the new one.
        reread.status = wf.RUNNING
        reread.cursor = "b"
        wf.save_run(reread)
        calls.clear()
        finished = wf.WorkflowRunner(pool=FakePool(), now=clk)
        finished.advance(reread)
        done = wf.load_run(drafting.run_id)
        check("the edited definition's new step is not run by the old run",
              calls == ["b"] and done.status == wf.DONE, (calls, done.status))
        check("the old run used the wording it started with",
              done.bag["steps"]["b"]["text"] == "original",
              done.bag["steps"].get("b"))

        # ── 5b · the kinds that have landed, driven by the runner ───────
        #
        # `branch` and `loop` are task 59's; the runner only adapts them.
        # What is under test here is the adaptation: that a branch's
        # condition sees resolved values, that a loop body sees its item,
        # and that a kind nobody has built yet fails by name instead of
        # being skipped.
        print("\nbranch and loop")
        wf._register_step_runners()

        write_workflow("routing", start="pick", steps=[
            {"id": "pick", "kind": "branch", "else": "file", "cases": [
                {"when": {"left": "{{input.mode}}", "op": "is",
                          "right": "urgent"}, "next": "escalate"}]},
            {"id": "escalate", "kind": "note", "say": "escalated"},
            {"id": "file", "kind": "note", "say": "filed"},
        ], inputs=[{"name": "mode", "type": "text"}])
        calls.clear()
        urgent = wf.WorkflowRunner(pool=FakePool(), now=clk).begin(
            "routing", inputs={"mode": "urgent"})
        check("a branch compares the resolved value, not the reference",
              calls == ["escalate"] and urgent.status == wf.DONE, calls)
        calls.clear()
        wf.WorkflowRunner(pool=FakePool(), now=clk).begin(
            "routing", inputs={"mode": "routine"})
        check("a branch with no matching case takes its else",
              calls == ["file"], calls)

        write_workflow("sweeping", start="each", steps=[
            {"id": "each", "kind": "loop", "over": "{{input.items}}",
             "body": [{"id": "one", "kind": "note", "say": "{{loop.item}}"}]},
        ], inputs=[{"name": "items", "type": "list"}])
        calls.clear()
        swept = wf.WorkflowRunner(pool=FakePool(), now=clk).begin(
            "sweeping", inputs={"items": ["alpha", "beta"]})
        check("a loop runs its body once per item",
              calls == ["one", "one"], calls)
        check("a loop body reads the item it is on",
              wf.load_run(swept.run_id).bag["steps"]["each"]["json"]
              == ["alpha", "beta"],
              wf.load_run(swept.run_id).bag["steps"].get("each"))
        check("a loop body's own steps stay out of the run's bag",
              "one" not in wf.load_run(swept.run_id).bag["steps"],
              wf.load_run(swept.run_id).bag["steps"])

        # A kind with no runner. It used to be `checkpoint` here, and the
        # message used to name the task that owed it — which stayed on
        # screen for months after that task landed, because what was
        # missing was the registration and not the kind. All ten are
        # registered together now, so the only way to reach this is a
        # word that is not one of the ten, and that is what it says.
        write_workflow("unbuilt", start="ask", steps=[
            {"id": "ask", "kind": "telepathy", "next": "b"},
            {"id": "b", "kind": "note", "say": "never"},
        ])
        calls.clear()
        # The preflight (the on-switch's own pass, run before a run id
        # exists) refuses it now, so no run is ever written for it.
        before_runs = {r.run_id for r in wf.all_runs()}
        try:
            wf.WorkflowRunner(pool=FakePool(), now=clk).begin("unbuilt")
            unbuilt_error = ""
        except ValueError as e:
            unbuilt_error = str(e)
        check("a step kind that is not one of the ten refuses the start by name",
              "'telepathy' is not something a workflow can do" in unbuilt_error,
              unbuilt_error)
        check("…and the refusal names the ten rather than blaming a task",
              "checkpoint" in unbuilt_error and "task" not in unbuilt_error,
              unbuilt_error)
        check("…and no run is left behind",
              {r.run_id for r in wf.all_runs()} == before_runs)
        check("and the step after it never runs", calls == [], calls)

        # Fan-out is refused BEFORE the step does anything, because a
        # result in the bag with a cursor that cannot move is how a
        # completed step gets run twice.
        write_workflow("fanout", start="a", steps=[
            {"id": "a", "kind": "note", "say": "first", "next": ["b", "c"]},
            {"id": "b", "kind": "note", "say": "left"},
            {"id": "c", "kind": "note", "say": "right"},
        ])
        calls.clear()
        # Branches that never meet have no join to wait at; the start
        # preflight refuses that shape before anything runs (parallel
        # runs themselves are scripts/test_workflow_fanout.py's).
        try:
            wf.WorkflowRunner(pool=FakePool(), now=clk).begin("fanout")
            fan_error = ""
        except ValueError as e:
            fan_error = str(e)
        check("a fan-out with no join is refused rather than half-run",
              "never meet again" in fan_error and calls == [], (fan_error, calls))
        check("the refused start left no run behind",
              not [r for r in wf.all_runs() if r.workflow == "fanout"])

        # ── 5c · the kinds that were built and never registered ─────────
        # `checkpoint`, `call`, `subflow`, `notify`, `wait` and `stop` all and
        # none of them was ever handed to `register_step_runner`, so every
        # graph below used to fail at its first step with "that kind is not
        # built yet". Driven here through the real runner, one graph per kind.
        # (`checkpoint`'s own end-to-end — the question reaching a screen and a
        # voice — is in scripts/test_extensions_boot.py, where the seams it needs are
        # filled.)
        print("\nnotify, stop, call, wait, subflow")
        queue = FakeOutbound()

        write_workflow("shouting", start="say", steps=[
            {"id": "say", "kind": "notify", "message": "it is done",
             "next": "end"},
            {"id": "end", "kind": "stop", "status": "done",
             "message": "that's all"},
        ])
        shouted = wf.WorkflowRunner(pool=FakePool(), now=clk,
                                    outbound=queue).begin("shouting")
        check("a notify step speaks through the session's own outbound "
              "queue, as a REPORT",
              any(t[0] == "it is done" and t[1] == outbound_mod.REPORT
                  for t in queue.pushed), str(queue.pushed))
        check("…and a stop step ends the run on purpose, with its message",
              shouted.status == wf.DONE and shouted.message == "that's all",
              (shouted.status, shouted.message))

        write_workflow("shelling", start="cmd", steps=[
            {"id": "cmd", "kind": "call", "run": "echo hello"},
        ])
        # A `call` with no `integration` is what the on-switch (and so the
        # start preflight) refuses; these two fixtures test the kind's
        # execution, not that rule, so the preflight is lifted for them
        # alone and put back straight after.
        real_preflight = wf.preflight_problems
        wf.preflight_problems = lambda env: []
        shelled = wf.WorkflowRunner(pool=FakePool(), now=clk).begin("shelling")
        check("a call step runs the command and keeps its output",
              shelled.status == wf.DONE
              and wf.load_run(shelled.run_id).bag["steps"]["cmd"]["text"].strip()
              == "hello", wf.load_run(shelled.run_id).bag["steps"].get("cmd"))

        write_workflow("shelling-badly", start="cmd", steps=[
            {"id": "cmd", "kind": "call", "run": "exit 3"},
        ])
        broke = wf.WorkflowRunner(pool=FakePool(), now=clk).begin("shelling-badly")
        wf.preflight_problems = real_preflight
        check("…and a non-zero exit is a step FAILURE, so retry and "
              "on_error can see the commonest way a call step fails",
              broke.status == wf.FAILED and "it exited 3" in broke.error, broke.error)

        write_workflow("patience", start="hold-on", steps=[
            {"id": "hold-on", "kind": "wait", "for": "duration",
             "seconds": 300, "next": "go"},
            {"id": "go", "kind": "note", "say": "on with it"},
        ])
        calls.clear()
        patient = wf.WorkflowRunner(pool=FakePool(), now=clk)
        held = patient.begin("patience")
        check("a wait step suspends the run rather than blocking the beat",
              held.status == wf.WAITING and calls == [], (held.status, calls))

        def beat(run_id: str) -> None:
            """One beat, for one run — what `tick()` does per run, without
            walking every other run this file left on disk."""
            r = wf.load_run(run_id)
            r.status = wf.RUNNING
            patient.advance(r)

        beat(held.run_id)
        check("…and a beat before its time leaves it waiting",
              wf.load_run(held.run_id).status == wf.WAITING and calls == [],
              (wf.load_run(held.run_id).status, calls))
        check("…saying what it is waiting on",
              wf.load_run(held.run_id).message == "waiting 300s",
              wf.load_run(held.run_id).message)
        clk.advance(301)
        beat(held.run_id)
        check("…then it carries on by itself",
              wf.load_run(held.run_id).status == wf.DONE and calls == ["go"],
              (wf.load_run(held.run_id).status, calls))
        check("…and the wait did not spend the step's max_step_runs budget",
              wf.load_run(held.run_id).step_runs.get("hold-on") == 1,
              wf.load_run(held.run_id).step_runs)

        write_workflow("child-flow", start="inner", steps=[
            {"id": "inner", "kind": "note", "say": "inside",
             "set": {"answer": "42"}},
        ], outputs=[{"name": "answer"}])
        write_workflow("parent-flow", start="down", steps=[
            {"id": "down", "kind": "subflow", "workflow": "child-flow",
             "inputs": {}},
        ])
        calls.clear()
        nested = wf.WorkflowRunner(pool=FakePool(), now=clk).begin("parent-flow")
        check("a subflow walks the child's graph inside the same run",
              nested.status == wf.DONE and calls == ["inner"],
              (nested.status, calls))
        check("…and the child's outputs come back as the step's result",
              wf.load_run(nested.run_id).bag["steps"]["down"]["json"]
              == {"answer": "42"},
              wf.load_run(nested.run_id).bag["steps"].get("down"))
        check("…while the child's own steps stay out of the parent's bag, "
              "the same as a loop body's",
              "inner" not in wf.load_run(nested.run_id).bag["steps"],
              wf.load_run(nested.run_id).bag["steps"])

        # The bound the subflow module names and nobody built: a nested
        # step has no address a cursor can hold, so one that would suspend
        # is refused by name rather than run and lost.
        write_workflow("child-that-waits", start="hold", steps=[
            {"id": "hold", "kind": "hold"},
        ])
        write_workflow("parent-that-waits", start="down", steps=[
            {"id": "down", "kind": "subflow", "workflow": "child-that-waits"},
        ])
        stuck = wf.WorkflowRunner(pool=FakePool(), now=clk).begin(
            "parent-that-waits")
        check("a child step that would suspend is refused by name",
              stuck.status == wf.FAILED and "cannot do yet" in stuck.error,
              stuck.error)

        # ── 6 · the flag ────────────────────────────────────────────────
        print("\nthe config flag")
        from vori import extensions as ext_pkg

        was = CFG.WORKFLOWS
        CFG.WORKFLOWS = False
        try:
            started = wf.start(pool=FakePool(), now=clk)
            check("flag off: start() builds nothing", started is None)
            check("flag off: there is no process runner", wf.runner() is None)
            check("flag off: no thread is running",
                  not any(t.name == "workflows" for t in threading.enumerate()),
                  [t.name for t in threading.enumerate()])
            check("flag off: no slice writer is registered",
                  wf.AREA not in ext_pkg.registered_areas(),
                  ext_pkg.registered_areas())

            CFG.WORKFLOWS = True
            live = wf.start(pool=FakePool(), now=clk)
            check("flag on: a runner exists", live is not None and wf.runner() is live)
            check("flag on: its thread is running",
                  any(t.name == "workflows" for t in threading.enumerate()),
                  [t.name for t in threading.enumerate()])
            check("flag on: the slice writer is registered",
                  wf.AREA in ext_pkg.registered_areas(), ext_pkg.registered_areas())
            wf.stop()
            check("stop() leaves no thread behind",
                  not any(t.name == "workflows" for t in threading.enumerate()),
                  [t.name for t in threading.enumerate()])
        finally:
            CFG.WORKFLOWS = was
            wf.stop()
            ext_pkg.reset_for_tests()

        # ── 7 · the run history a page reads ────────────────────────────
        print("\nthe run record")
        from vori.extensions import runs as run_log

        record = run_log.get_run("workflow", "triage", run.run_id)
        events = [e.get("ev") for e in record["events"]]
        check("the run's history opens with run_started and ends finished",
              events[0] == "run_started" and events[-1] == "run_finished", events)
        check("every step that ran is in the record",
              [e.get("step") for e in record["events"] if e.get("ev") == "step_ok"]
              == ["a", "b", "c"], events)
        check("a resumed run records the resume rather than a second start",
              events.count("run_started") == 1
              and "run_resumed" in events, events)
        check("the summary row's terminal word is done, not the trigger outcome slot",
              record["terminal"] == "done" and record["outcome"] is None, record)

        # ── 7b · the summary carries the right terminal word for each end ─
        print("\na workflow run's terminal word on the summary row: done, failed, cancelled")

        # A step that fails at run time (an unknown kind is refused before
        # the start now, so it can no longer stand in for a failure).
        wf.register_step_runner("boom", lambda ctx: wf.StepOutcome(
            status="error", error="it went bang"))
        write_workflow("failme", start="a", steps=[
            {"id": "a", "kind": "boom"},
        ])
        failed_run = wf.WorkflowRunner(pool=FakePool(), now=clk).begin("failme")
        check("the run ends failed", failed_run.status == wf.FAILED, failed_run.status)
        failed_record = run_log.get_run("workflow", "failme", failed_run.run_id)
        check("its summary row's terminal is failed",
              failed_record["terminal"] == "failed" and failed_record["outcome"] is None,
              failed_record)
        failed_rows = run_log.list_runs("workflow", "failme")
        check("list_runs agrees",
              len(failed_rows) == 1 and failed_rows[0]["terminal"] == "failed",
              failed_rows)

        write_workflow("cancelme", start="a", steps=[
            {"id": "a", "kind": "spawn", "label": "wf-cancelme-a", "next": "b"},
            {"id": "b", "kind": "note", "say": "never"},
        ])
        cancel_pool = FakePool()
        cancel_runner = wf.WorkflowRunner(pool=cancel_pool, now=clk)
        to_cancel = cancel_runner.begin("cancelme")
        check("the run is parked on its spawned task",
              to_cancel.status == wf.RUNNING and to_cancel.cursor == "a",
              (to_cancel.status, to_cancel.cursor))
        cancelled_run = cancel_runner.cancel(to_cancel.run_id, reason="test cancel")
        check("cancel() ends the run cancelled",
              cancelled_run is not None and cancelled_run.status == wf.CANCELLED,
              cancelled_run and cancelled_run.status)
        cancelled_record = run_log.get_run("workflow", "cancelme", to_cancel.run_id)
        check("its summary row's terminal is cancelled",
              cancelled_record["terminal"] == "cancelled" and cancelled_record["outcome"] is None,
              cancelled_record)

        # ── 8 · finished run files are bounded, live ones never touched ──
        print("\nfinished run files")
        # Stamped later than every run above, so "newest" is unambiguous.
        for i in range(6):
            wf.save_run(wf.Run(run_id=f"old@{1000 + i}", workflow="triage",
                               status=wf.DONE, finished_at=9e9 + i))
        wf.save_run(wf.Run(run_id="held@2000", workflow="triage",
                           status=wf.CHECKPOINT, started_at=2000.0))
        wf.prune_terminal_runs(keep=3)
        left = {r.run_id for r in wf.all_runs()}
        check("a run still waiting on the user is never pruned",
              "held@2000" in left, sorted(left))
        check("only the newest finished runs keep a state file",
              {"old@1003", "old@1004", "old@1005"} <= left
              and "old@1000" not in left, sorted(left))

    print()
    print("FAILED" if FAILED else "all passed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
