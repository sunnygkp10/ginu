#!/usr/bin/env python3
"""extensions/66 — failure policy and the `VORI_WORKER=1` marker
(`vori/extensions/workflow_failure.py`, Extensions design §3.5.3/§3.5.4,
implementation task 66 `workflowfailure`).

What is asserted here is what a person would notice:
  - the user's sentence, end to end. *"retry the fix twice, then hand back to
    me"* is `retry: {attempts: 2}` + `on_error: step` → the step runs
    three times and the run is then sitting at the checkpoint, not dead
  - a retry that works costs one extra run of the step and nothing else
  - **never retry forever**: `attempts: 1000` is eleven runs, not a
    thousand, and is refused at save time by name
  - **never re-run a step whose process died inside it** — a `retry` on
    that step must not undo the runner's own invariant
  - **never die silently**: every attempt and the route taken are in the
    run log
  - a `VORI_WORKER=1` environment calling `run`/`answer`/`resume` is
    refused, and that marker is really in every worker's environment
  - three consecutive failed runs set the audit flag and the workflow is
    **still switched on**, byte-for-byte the file it was

Run:  /Users/alex/code/ginu/.venv/bin/python \\
          scripts/test_extensions_workflow_failure.py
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


# ── fixtures ─────────────────────────────────────────────────────────────

def write_workflow(slug: str, steps: list[dict], start: str, **extra) -> None:
    """A workflow straight onto disk — the same shape task 65's own test
    writes, for the same reason: `create_workflow` cannot take steps of a
    kind this test invents."""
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


class Kinds:
    """Step kinds of our own, wired through the same public seam tasks
    58-64 use. `fail_until` is how many times a `flaky` step fails before
    it works; a step id absent from it always fails."""

    def __init__(self, runner_mod) -> None:
        self.calls: list[str] = []
        self.fail_until: dict[str, int] = {}
        runner_mod.register_step_runner("flaky", self._flaky)
        runner_mod.register_step_runner("note", self._note)
        runner_mod.register_step_runner("handback", self._handback)
        self._mod = runner_mod

    def ran(self, step_id: str) -> int:
        return self.calls.count(step_id)

    def _flaky(self, ctx):
        sid = str(ctx.step.get("id"))
        self.calls.append(sid)
        limit = self.fail_until.get(sid)
        if limit is None or self.ran(sid) <= limit:
            return self._mod.StepOutcome(status="error",
                                         error="the fix did not apply")
        return self._mod.StepOutcome(text="fixed")

    def _note(self, ctx):
        self.calls.append(str(ctx.step.get("id")))
        return self._mod.StepOutcome(text="noted")

    def _handback(self, ctx):
        self.calls.append(str(ctx.step.get("id")))
        return self._mod.StepOutcome(status="suspend",
                                     suspend_as=self._mod.CHECKPOINT,
                                     message="over to you")


class Waits:
    """A sleeper that records instead of sleeping."""

    def __init__(self) -> None:
        self.slept: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.slept.append(round(float(seconds), 3))


def log_rows(slug: str, run_id: str) -> list[dict]:
    from vori.storage import logs

    out = []
    for line in logs.tail(f"workflows/{slug}/{run_id}.jsonl", 200):
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def write_outcome(slug: str, ms: int, status: str) -> str:
    """One finished run's record, hand-written — for the outcomes a real
    run cannot cheaply produce here (a cancel needs a live run)."""
    from vori.storage import logs

    run_id = f"{slug}@{ms}"
    logs.append(f"workflows/{slug}/{run_id}.jsonl",
                {"ts": float(ms) / 1000, "run": run_id, "ev": "run_started"})
    logs.append(f"workflows/{slug}/{run_id}.jsonl",
                {"ts": float(ms) / 1000, "run": run_id, "ev": "run_finished",
                 "status": status})
    return run_id


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        os.environ.pop("VORI_WORKER", None)

        from vori.extensions import workflow_failure as wff
        from vori.extensions import workflow_runner as wf
        from vori.extensions import workflows as workflow_defs
        from vori.state.registry import HandlerError

        wff.register()
        kinds = Kinds(wf)
        waits = Waits()
        wff.set_sleeper(waits)

        # ── 1 · "retry the fix twice, then hand back to me" ──────────────
        print("\nretry the fix twice, then hand back to me")
        write_workflow("fixit", start="fix", steps=[
            {"id": "fix", "kind": "flaky", "retry": {"attempts": 2},
             "on_error": "step", "on_error_step": "hand-back", "next": "after"},
            {"id": "hand-back", "kind": "handback"},
            {"id": "after", "kind": "note"},
        ])
        run = wf.WorkflowRunner().begin("fixit")

        check("the step ran three times — the first and two retries",
              kinds.ran("fix") == 3, kinds.calls)
        check("the run is sitting at the checkpoint, not dead",
              (run.status, run.cursor) == (wf.CHECKPOINT, "hand-back"),
              f"{run.status}/{run.cursor}")
        check("the step after the failure never ran", kinds.ran("after") == 0)
        check("the two waits between attempts were 1s then 2s",
              waits.slept == [1.0, 2.0], waits.slept)

        rows = log_rows("fixit", run.run_id)
        actions = [r.get("action") for r in rows if r.get("ev") == "step_error"]
        check("every attempt and the route taken are in the run log",
              actions == ["retry", "retry", "step"], actions)
        attempts = [r.get("attempt") for r in rows
                    if r.get("ev") == "step_started" and r.get("step") == "fix"]
        check("the log numbers the attempts", attempts == [1, 2, 3], attempts)

        # ── 2 · a retry that works costs one extra run and nothing else ──
        print("\na retry that works")
        kinds.calls.clear()
        waits.slept.clear()
        kinds.fail_until["patch"] = 1          # fails once, then works
        write_workflow("patchit", start="patch", steps=[
            {"id": "patch", "kind": "flaky",
             "retry": {"attempts": 2, "backoff_s": 0},
             "on_error": "step", "on_error_step": "hand-back", "next": "after"},
            {"id": "hand-back", "kind": "handback"},
            {"id": "after", "kind": "note"},
        ])
        run2 = wf.WorkflowRunner().begin("patchit")
        check("the step ran twice", kinds.ran("patch") == 2, kinds.calls)
        check("the run carried on past it and finished",
              run2.status == wf.DONE, run2.status)
        check("it never handed back", kinds.ran("hand-back") == 0)
        check("backoff_s: 0 waits for nothing", waits.slept == [], waits.slept)

        # ── 3 · never retry forever ──────────────────────────────────────
        print("\nnever retry forever")
        check("attempts: 1000 is clamped to the ceiling",
              wff.retry_plan({"retry": {"attempts": 1000}}).attempts == wff.MAX_RETRIES)
        problems = wff.validate_failure_fields({"retry": {"attempts": 1000}},
                                               where="steps[0] (fix)")
        check("and refused at save time, by name",
              any("nothing retries forever" in p for p in problems), problems)

        kinds.calls.clear()
        waits.slept.clear()
        write_workflow("forever", start="spin", steps=[
            {"id": "spin", "kind": "flaky",
             "retry": {"attempts": 1000, "backoff_s": 0}},
        ])
        run3 = wf.WorkflowRunner().begin("forever")
        check("a step asking for a thousand retries runs eleven times",
              kinds.ran("spin") == wff.MAX_RETRIES + 1, kinds.ran("spin"))
        check("and then the run fails, loudly", run3.status == wf.FAILED)

        check("a bad retry block reads as no retry, never as ten",
              wff.retry_plan({"retry": "twice"}).attempts == 0)
        check("and is refused at save time",
              wff.validate_failure_fields({"retry": "twice"}, where="s") != [])

        # ── 4 · the waiting is bounded twice over ────────────────────────
        print("\nbounded waiting")
        plan = wff.RetryPlan(attempts=5, backoff_s=1.0)
        check("exponential doubles", [plan.delay_for(i) for i in (1, 2, 3)] == [1.0, 2.0, 4.0])
        check("one wait is capped",
              wff.RetryPlan(attempts=2, backoff_s=1000).delay_for(1) == wff.MAX_BACKOFF_S)
        fat = wff.RetryPlan(attempts=10, backoff_s=wff.MAX_BACKOFF_S)
        total = sum(wff._budgeted_delay(fat, i) for i in range(1, 11))
        check("and everything one step may ever wait is capped",
              total <= wff.MAX_TOTAL_BACKOFF_S, total)
        check("past the budget it still retries, it just stops waiting",
              wff.should_retry(None, {"retry": {"attempts": 10,
                                                "backoff_s": wff.MAX_BACKOFF_S}},
                               10, "it broke") is True)

        # ── 5 · a step whose process died inside it is never re-run ──────
        print("\nthe invariant retry must not undo")
        kinds.calls.clear()
        write_workflow("crashy", start="fix", steps=[
            {"id": "fix", "kind": "flaky", "retry": {"attempts": 2, "backoff_s": 0}},
        ])
        env = workflow_defs.get_workflow("crashy")
        crashed = wf.Run(run_id="crashy@1", workflow="crashy", status=wf.RUNNING,
                         def_hash=wf.definition_hash(env), started_at=1.0,
                         updated_at=1.0, cursor="fix", definition=env)
        wf.save_run(crashed)
        wf.WorkflowRunner().adopt()
        after = wf.load_run("crashy@1")

        check("the step is not re-run, whatever its retry says",
              kinds.ran("fix") == 0, kinds.calls)
        check("the run fails instead", after.status == wf.FAILED, after.status)
        check("and says why", "unknowable" in after.error, after.error)
        check("that failure is not retryable, by name",
              wff.retryable(after.error) is False)

        # The other half of the same rule: the step spawned a task, and
        # that task's record did not survive the restart. Retrying would
        # re-spawn work that may well have finished.
        crashed2 = wf.Run(run_id="crashy@2", workflow="crashy", status=wf.RUNNING,
                          def_hash=wf.definition_hash(env), started_at=1.0,
                          updated_at=1.0, cursor="fix", definition=env,
                          tasks={"fix": "wf-crashy-fix-gone"})
        wf.save_run(crashed2)
        wf.WorkflowRunner().adopt()
        check("nor is a step whose spawned task's record is gone",
              kinds.ran("fix") == 0 and
              wf.load_run("crashy@2").status == wf.FAILED, kinds.calls)

        # ── 6 · one reading of on_error, not two ─────────────────────────
        print("\non_error, read the same way the runner reads it")
        shapes = [
            {},
            {"on_error": "continue"},
            {"on_error": "step", "on_error_step": "back"},
            {"on_error": {"route": "step", "step": "back"}},
            {"on_error": "nonsense"},
        ]
        agree = all(wff.on_error_of(s) == wf._on_error_of(s) and
                    wff.on_error_step_of(s) == wf._on_error_step(s) for s in shapes)
        check("both shapes, and both readers, give one answer", agree,
              [(wff.on_error_of(s), wf._on_error_of(s)) for s in shapes])
        check("an unreadable route defers to the workflow's own",
              wff.on_error_of({"on_error": "nonsense"}) == "workflow")
        check("a workflow with no route set gets notify-and-stop",
              wff.workflow_route({}) == "notify-and-stop")
        check("and so does one with a route nobody understands",
              wff.workflow_route({"settings": {"on_error": {"route": "shrug"}}})
              == "notify-and-stop")
        check("on_error: step naming nothing is refused at save time",
              wff.validate_failure_fields({"on_error": "step"}, where="s") != [])
        check("and so is one naming a step that doesn't exist",
              any("doesn't exist" in p for p in wff.validate_failure_fields(
                  {"on_error": "step", "on_error_step": "ghost"},
                  where="s", step_ids=["fix"])))

        # ── 7 · WF-15: an agent inside a task never starts a workflow ────
        print("\nthe VORI_WORKER marker")
        worker_env = {"VORI_WORKER": "1", "PATH": "/usr/bin"}
        check("a worker's environment is recognised", wff.is_worker(worker_env))
        check("the session's is not", wff.is_worker({"PATH": "/usr/bin"}) is False)
        check("and neither is an explicit zero",
              wff.is_worker({"VORI_WORKER": "0"}) is False)

        # The guard itself now reads the stamped caller (G3); the marker is
        # still on every worker, below, but no longer what decides it.
        # Driven over a real socket in scripts/test_ext_caller_identity.py.
        for verb in wff.GUARDED_VERBS:
            try:
                wff.refuse_if_worker(verb, caller="lane:somelane")
                check(f"ext workflow {verb} is refused from a lane", False,
                      "it was allowed")
            except HandlerError as e:
                check(f"ext workflow {verb} is refused from a lane",
                      wff.WORKER_REFUSAL in e.message and verb in e.message,
                      e.message)

        for who in ("session", "", None):
            try:
                wff.refuse_if_worker("run", caller=who)
                check(f"a {who!r} caller goes through", True)
            except HandlerError as e:
                check(f"a {who!r} caller goes through", False, e.message)

        from vori import workers

        check("every worker really carries the marker — with a worktree",
              workers._worker_env("/tmp/nowhere-worktree").get("VORI_WORKER") == "1",
              workers._worker_env("/tmp/nowhere-worktree"))
        check("and without one",
              workers._worker_env("") == wff.WORKER_ENV_MARKER,
              workers._worker_env(""))

        # ── 8 · three consecutive failed runs flag, and change nothing ───
        print("\nthree failed runs set the flag and disable nothing")
        from vori.storage import paths as storage_paths

        kinds.calls.clear()
        write_workflow("nightly", start="spin", steps=[
            {"id": "spin", "kind": "flaky"},
        ])
        definition = storage_paths.vault() / "extensions" / "workflows" / "nightly.yaml"
        before = definition.read_text()

        runner = wf.WorkflowRunner()
        for _ in range(3):
            runner.begin("nightly")
            time.sleep(0.002)          # run ids are millisecond-stamped

        check("the streak is three", wff.failure_streak("nightly") == 3,
              wff.run_outcomes("nightly"))
        flag = wff.flag_for("nightly")
        check("the workflow is flagged for the audit",
              flag is not None and wff.is_flagged("nightly"))
        check("the flag names the three runs that failed",
              flag is not None and len(flag["runs"]) == 3, flag)
        check("it appears in the audit's list",
              [f["slug"] for f in wff.flags()] == ["nightly"], wff.flags())
        check("the flag says it is still on",
              flag is not None and "still switched on" in flag["message"])

        check("THE WORKFLOW IS STILL ENABLED",
              workflow_defs.get_workflow("nightly")["enabled"] is True)
        check("its definition was not touched at all",
              definition.read_text() == before)

        kinds.fail_until["spin"] = 3       # the fourth run works
        runner.begin("nightly")
        check("one good run clears the streak",
              wff.failure_streak("nightly") == 0, wff.run_outcomes("nightly"))
        check("and the flag with it", wff.flag_for("nightly") is None)
        check("nothing is flagged any more", wff.flags() == [])

        # ── 9 · what counts as consecutive ───────────────────────────────
        print("\nwhat counts as consecutive")
        for ms, status in ((1000, "failed"), (2000, "failed"),
                           (3000, "cancelled"), (4000, "failed")):
            write_outcome("cancels", ms, status)
        check("a cancelled run neither adds to the streak nor clears it",
              wff.failure_streak("cancels") == 3, wff.run_outcomes("cancels"))

        for ms, status in ((1000, "failed"), (2000, "done"),
                           (3000, "failed"), (4000, "failed")):
            write_outcome("mixed", ms, status)
        check("a good run in the middle does clear it",
              wff.failure_streak("mixed") == 2, wff.run_outcomes("mixed"))
        check("and two failures are not a flag",
              wff.flag_for("mixed") is None)

        from vori.storage import logs

        logs.append("workflows/inflight/inflight@5000.jsonl",
                    {"ts": 5.0, "run": "inflight@5000", "ev": "run_started"})
        check("a run still in flight is not counted either way",
              wff.run_outcomes("inflight") == [] and
              wff.failure_streak("inflight") == 0, wff.run_outcomes("inflight"))
        check("a workflow that has never run is not flagged",
              wff.flag_for("never-run") is None)

    print()
    print("FAILURES:", FAILED)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
