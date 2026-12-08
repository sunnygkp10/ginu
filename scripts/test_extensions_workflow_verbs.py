#!/usr/bin/env python3
"""extensions/67 — the full workflow verb surface, and Tasks-board hiding
(`vori/extensions/workflow_verbs.py`, `vori/extensions/verbs.py`'s
`workflow-*` branch; Extensions design §3.5.5 WF-19, decision 10b).

The task's own two guards:
  - a workflow-spawned task carries `source: "workflow:<slug>"` (task 58)
    and is never filtered out on the backend — hiding it is a UI concern
    only, so it stays fully queryable, which is decision 10b's "nothing is
    lost" half
  - the required-input interview (WF-17) asks about the FIRST genuinely
    missing required input only, never one already given, and never more
    than one at a time

Plus the rest of the verb surface `workflow_verbs.WorkflowVerbs` builds:
CRUD, step add/edit/delete/move, connect/disconnect, input/output/var,
trigger set/clear, and the run/answer/resume/cancel bridge onto the runner
and the ask-slot.

Run:  python scripts/test_extensions_workflow_verbs.py
"""
from __future__ import annotations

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


def refused(fn, code: str | None = None) -> str:
    """Run `fn`, returning the `HandlerError` message, or '' if it did not
    raise one. `code`, when given, is checked too."""
    from vori.state.registry import HandlerError

    try:
        fn()
    except HandlerError as e:
        if code is not None and e.code != code:
            return f"__WRONG_CODE__ got {e.code!r}, wanted {code!r}: {e.message}"
        return e.message
    return ""


class FakeRunner:
    """The runner half of `answer`/`resume`/`cancel`'s bridge, faked out so
    the bridge logic — which call goes to which method, with which
    arguments — is what is under test, not the runner's own execution
    machinery (that is task 65's own test file's job)."""

    def __init__(self) -> None:
        self.resumed: list[tuple[str, object]] = []
        self.cancelled: list[tuple[str, str]] = []
        self.resume_return = None
        self.cancel_return = None

    def resume(self, run_id, *, next_step=None, **kw):
        self.resumed.append((run_id, next_step))
        return self.resume_return

    def cancel(self, run_id, *, reason="cancelled"):
        self.cancelled.append((run_id, reason))
        return self.cancel_return


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        # Hermetic: a lane runs with VORI_WORKER=1, which WF-15 reads as "an
        # agent inside a task" and refuses `ext workflow run` for. Not what
        # is tested here.
        os.environ.pop("VORI_WORKER", None)

        from vori.extensions import workflow_runner as wf
        from vori.extensions import workflows
        from vori.extensions import ask_slot
        from vori.extensions import workflow_verbs
        from vori.extensions.workflow_verbs import WorkflowVerbs
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)
        verbs = WorkflowVerbs(writer=w)

        # `notify` is the simplest of the ten real step kinds (one required
        # field, no cross-item references), so it stands in for "any step"
        # here — this test is about the verb surface sitting on top of the
        # per-kind gate, not the gate itself. It must be a REAL kind: the
        # ten are closed (WF-11) and `register_step_kind` refuses an
        # eleventh by name rather than inventing one for a fixture.
        workflows.register_step_kind("notify", lambda step, *, where: [])

        # ── definition CRUD ──────────────────────────────────────────────
        print("\ncreate / edit / delete / enable / disable")
        row = verbs.create({"name": "Daily Digest", "use_when": "a test"})
        check("create returns the row", row["name"] == "Daily Digest", row)
        check("create defaults to disabled (decision 10a)", row["enabled"] is False)
        slug = row["slug"]

        edited = verbs.edit(slug, {"use_when": "sends a daily digest"})
        check("edit round-trips", edited["use_when"] == "sends a daily digest")

        # A workflow with no steps cannot be enabled (B7): guard 2 exists to
        # stop a half-written workflow being switched on, and an empty one is
        # the most half-written a workflow can be. Give it a step first, so
        # this stays a test of the verb surface rather than of that gate.
        msg = refused(lambda: verbs.enable(slug), "invalid")
        check("enable refuses a workflow with no steps (B7)", "no steps" in msg, msg)

        verbs.step_add(slug, {"id": "one", "kind": "notify", "message": "hi"})
        enabled = verbs.enable(slug)
        check("enable flips only enabled", enabled["enabled"] is True)
        disabled = verbs.disable(slug)
        check("disable flips only enabled", disabled["enabled"] is False)

        msg = refused(lambda: verbs.create({}), "invalid")
        check("create refuses with no name", msg != "", msg)

        verbs.delete(slug)
        check("delete removes it", workflows.get_workflow(slug) is None)
        msg = refused(lambda: verbs.edit(slug, {"use_when": "x"}), "not_found")
        check("edit on a gone workflow is not_found", msg != "", msg)

        # ── steps: add / edit / delete / move, connect / disconnect ─────
        print("\nsteps and edges")
        row = verbs.create({"name": "Sweep"})
        slug = row["slug"]

        row = verbs.step_add(slug, {"id": "a", "kind": "notify", "message": "a"})
        check("first step becomes start", row["start"] == "a", row["start"])
        row = verbs.step_add(slug, {"id": "b", "kind": "notify", "message": "b"}, after="a")
        check("step_add(after=) wires the edge",
              row["steps"][0]["next"] == "b", row["steps"])
        row = verbs.step_add(slug, {"id": "c", "kind": "notify", "message": "c"})
        check("a third step with no `after` does not touch start",
              row["start"] == "a", row["start"])

        msg = refused(lambda: verbs.step_add(slug, {"id": "a", "kind": "notify", "message": "a"}),
                     "conflict")
        check("a duplicate step id is refused", msg != "", msg)
        msg = refused(lambda: verbs.step_add(
            slug, {"id": "z", "kind": "notify", "message": "z"}, after="nope"), "not_found")
        check("step_add(after=<unknown>) is refused", msg != "", msg)

        row = verbs.connect(slug, "b", "c")
        check("connect wires an edge",
              next(s for s in row["steps"] if s["id"] == "b")["next"] == "c")
        row = verbs.connect(slug, "b", "c")
        check("connecting the same edge twice does not duplicate it",
              next(s for s in row["steps"] if s["id"] == "b")["next"] == "c")
        row = verbs.disconnect(slug, "b", "c")
        check("disconnect removes the edge",
              next(s for s in row["steps"] if s["id"] == "b")["next"] is None)

        row = verbs.step_edit(slug, "c", {"title": "the last one"})
        check("step_edit merges into the named step",
              next(s for s in row["steps"] if s["id"] == "c")["title"]
              == "the last one")
        msg = refused(lambda: verbs.step_edit(slug, "c", {"id": "z"}), "invalid")
        check("step_edit refuses to rename a step's id", msg != "", msg)
        msg = refused(lambda: verbs.step_edit(slug, "nope", {}), "not_found")
        check("step_edit on an unknown step is not_found", msg != "", msg)

        row = verbs.connect(slug, "a", "b")
        row = verbs.step_move(slug, "b", after="c")
        b_after_move = next(s for s in row["steps"] if s["id"] == "b")
        a_after_move = next(s for s in row["steps"] if s["id"] == "a")
        check("step_move detaches the old predecessor's edge",
              a_after_move.get("next") != "b", a_after_move)
        check("step_move connects the new predecessor",
              next(s for s in row["steps"] if s["id"] == "c")["next"] == "b",
              row["steps"])
        check("step_move leaves the moved step's own `next` untouched",
              b_after_move.get("next") == "c" or b_after_move.get("next") is None,
              b_after_move)

        row = verbs.step_move(slug, "b", after=None)
        check("step_move(after=None) makes the step the entry point",
              row["start"] == "b", row["start"])

        row = verbs.step_delete(slug, "c")
        check("step_delete removes it",
              all(s["id"] != "c" for s in row["steps"]), row["steps"])
        msg = refused(lambda: verbs.step_delete(slug, "c"), "not_found")
        check("deleting an already-gone step is not_found", msg != "", msg)

        # ── input / output / var ─────────────────────────────────────────
        print("\ninput / output / var")
        row = verbs.input(slug, {"name": "window", "type": "string"})
        check("input add appends", [i["name"] for i in row["inputs"]] == ["window"])
        row = verbs.input(slug, {"name": "window", "type": "string",
                                 "description": "the sweep window"})
        check("setting the same name again updates rather than duplicates",
              len(row["inputs"]) == 1 and row["inputs"][0]["description"]
              == "the sweep window", row["inputs"])
        row = verbs.input_remove(slug, "window")
        check("input remove drops it", row["inputs"] == [], row["inputs"])
        msg = refused(lambda: verbs.input_remove(slug, "window"), "not_found")
        check("removing an unknown input is not_found", msg != "", msg)

        row = verbs.output(slug, {"name": "summary", "type": "string"})
        check("output add appends", [o["name"] for o in row["outputs"]] == ["summary"])
        row = verbs.var(slug, {"name": "seen", "type": "array", "default": []})
        check("var add appends", [v["name"] for v in row["vars"]] == ["seen"])

        msg = refused(lambda: verbs.input(slug, {}), "invalid")
        check("a spec with no name is refused", msg != "", msg)

        # ── trigger: the workflow's own declaration ──────────────────────
        print("\ntrigger set / clear")
        row = verbs.trigger_set(slug, {"kind": "schedule", "interval_s": 300})
        check("trigger set persists", row["trigger"] ==
              {"kind": "schedule", "interval_s": 300}, row["trigger"])
        row = verbs.trigger_clear(slug)
        check("trigger clear nulls it", row["trigger"] is None)
        msg = refused(lambda: verbs.trigger_set(slug, {}), "invalid")
        check("trigger set with no kind is refused", msg != "", msg)

        # ── the required-input interview (WF-17) ─────────────────────────
        print("\nthe required-input interview")
        interview_row = verbs.create(
            {"name": "Two Inputs Needed",
             "inputs": [
                 {"name": "email", "type": "string", "required": True,
                  "ask": "what email should I use?"},
                 {"name": "phone", "type": "string", "required": True,
                  "ask": "what phone number?"},
                 {"name": "note", "type": "string"},
             ]})
        i_slug = interview_row["slug"]

        disabled_msg = refused(lambda: verbs.run(
            i_slug, {"email": "a@b.com", "phone": "555"}), "invalid")
        check("a disabled workflow refuses for being off, checked before "
              "any interview question",
              "switched off" in disabled_msg, disabled_msg)

        # A step first — enabling a stepless workflow is refused (B7), and
        # this section is about the interview, not that gate.
        verbs.step_add(i_slug, {"id": "one", "kind": "notify",
                                "message": "hi"})
        verbs.enable(i_slug)

        check("no workflow runner: run refuses unavailable",
              refused(lambda: verbs.run(i_slug, {"email": "a@b.com",
                                                 "phone": "555"}),
                      "unavailable") != "")

        msg = refused(lambda: verbs.run(i_slug, {}))
        check("with nothing given, the interview asks about the FIRST "
              "missing required field", "email" in msg, msg)
        check("it never lists the second missing field in the same refusal",
              "phone" not in msg, msg)

        msg = refused(lambda: verbs.run(i_slug, {"email": "a@b.com"}))
        check("once email is known, the interview moves on to phone",
              "phone" in msg, msg)
        check("a field already given is never asked about again",
              "email" not in msg, msg)
        check("the workflow's own `ask` line is what is said",
              "what phone number?" in msg, msg)

        msg = refused(lambda: verbs.run("no-such-workflow", {}), "not_found")
        check("run on an unknown workflow is not_found", msg != "", msg)

        # ── run(): the real thing, end to end ────────────────────────────
        print("\nrun(): end to end against a real runner")
        from vori.extensions import envelope
        from vori.storage import paths as storage_paths

        ran_ids: list[str] = []
        wf.register_step_runner(
            "notify", lambda ctx: (ran_ids.append(ctx.step.get("id")),
                                 wf.StepOutcome(text="done"))[1])

        env = {
            "kind": "workflow", "slug": "greet", "name": "Greet",
            "use_when": "a test", "enabled": True, "system": False,
            "products": [], "description": "", "outputs": [], "vars": [],
            "trigger": None,
            "inputs": [{"name": "who", "type": "string", "required": True,
                       "ask": "who should I greet?"}],
            "settings": {"concurrency": {"on_busy": "skip"},
                        "on_error": {"route": "notify-and-stop"}},
            "start": "a", "steps": [{"id": "a", "kind": "notify", "message": "a"}],
            "schema_version": envelope.EXT_SCHEMA,
            "created": "2026-09-07T00:00:00Z", "updated": "2026-09-07T00:00:00Z",
        }
        p = storage_paths.vault() / "extensions" / "workflows" / "greet.yaml"
        p.write_text(envelope.render(env, "", "yaml"))

        real_runner = wf.WorkflowRunner(pool=None, now=lambda: 1_700_000_000.0)
        wf._runner = real_runner
        try:
            out = verbs.run("greet", {"who": "Robin"})
            check("a valid run reaches the runner and finishes",
                  out["status"] == wf.DONE, out)
            check("the step actually ran", ran_ids == ["a"], ran_ids)
        finally:
            wf._runner = None

        # ── answer / resume / cancel: the bridge onto the runner ─────────
        print("\nanswer(): resolves the checkpoint, then drives the runner")
        fake = FakeRunner()
        wf._runner = fake
        try:
            run_id = "greet@123"
            record = {
                "run": run_id, "workflow": "greet", "step": "ask",
                "ask": "post it?", "options": [
                    {"id": "post", "label": "post", "detail": ""},
                    {"id": "revise", "label": "revise", "detail": ""},
                ],
                "outputs": {"post": "publish", "revise": "draft"},
                "asked_at": 1_700_000_000.0, "answer": None, "answered_at": None,
            }
            ask_slot.ask_checkpoint(record)
            result = verbs.answer("post", run_id=run_id)
            check("answer resolves the option to the step it routes to",
                  result["next"] == "publish", result)
            check("a clean answer resumes the runner at the routed step",
                  fake.resumed == [(run_id, "publish")], fake.resumed)
            check("a clean answer never cancels", fake.cancelled == [])
        finally:
            ask_slot.reset_for_tests()

        print("\nanswer(): a back-edge refusal cancels the run instead of resuming")
        fake2 = FakeRunner()
        wf._runner = fake2
        try:
            run_id2 = "loopy@456"
            record2 = {
                "run": run_id2, "workflow": "loopy", "step": "ask",
                "ask": "again?", "options": [{"id": "again", "label": "again", "detail": ""}],
                "outputs": {"again": "ask"},
                "asked_at": 1_700_000_000.0, "answer": None, "answered_at": None,
            }
            ask_slot.ask_checkpoint(record2)
            # the runner's own per-step counter (task 65's half of the
            # back-edge bound) — patched in directly since no runner is
            # actually driving this run in this test.
            import json as _json
            from vori.state.disk import write_json_atomic

            run_path = storage_paths.workflow_run_json(run_id2)
            body = _json.loads(run_path.read_text())
            body["step_runs"] = {"ask": 999}
            write_json_atomic(str(run_path), body)

            result = verbs.answer("again", run_id=run_id2)
            check("a back-edge past max_step_runs is reported as a refusal",
                  result["refusal"] != "", result)
            check("the runner is told to cancel, not resume",
                  fake2.cancelled and fake2.cancelled[0][0] == run_id2, fake2.cancelled)
            check("cancel is never called alongside a resume",
                  fake2.resumed == [], fake2.resumed)
        finally:
            ask_slot.reset_for_tests()

        print("\nresume() and cancel()")
        fake3 = FakeRunner()
        wf._runner = fake3
        try:
            msg = refused(lambda: verbs.resume("no-such-run"), "not_found")
            check("resume on an unknown run is not_found", msg != "", msg)

            wf.save_run(wf.Run(run_id="waiting@1", workflow="greet", status=wf.WAITING))
            fake3.resume_return = wf.Run(run_id="waiting@1", workflow="greet", status=wf.DONE)
            out = verbs.resume("waiting@1", next_step="b")
            check("resume delegates to the runner",
                  fake3.resumed == [("waiting@1", "b")], fake3.resumed)
            check("resume returns the runner's own result", out["status"] == wf.DONE, out)

            wf.save_run(wf.Run(run_id="held@1", workflow="greet", status=wf.CHECKPOINT))
            msg = refused(lambda: verbs.resume("held@1"), "invalid")
            check("resume refuses a run waiting on a checkpoint answer",
                  "answer" in msg, msg)

            msg = refused(lambda: verbs.cancel("no-such-run"), "not_found")
            check("cancel on an unknown run is not_found", msg != "", msg)

            fake3.cancel_return = wf.Run(run_id="waiting@1", workflow="greet",
                                         status=wf.CANCELLED)
            out = verbs.cancel("waiting@1", reason="the user changed their mind")
            check("cancel delegates to the runner with the given reason",
                  fake3.cancelled[-1] == ("waiting@1", "the user changed their mind"),
                  fake3.cancelled)
            check("cancel returns the runner's own result",
                  out["status"] == wf.CANCELLED, out)
        finally:
            wf._runner = None

        # ── decision 10b: nothing is lost on the backend ─────────────────
        print("\ndecision 10b: a workflow-spawned task is tagged, never "
             "backend-filtered")
        from vori import tasks as tasks_mod

        store = tasks_mod.TaskStore(tmp + "/wf-tasks")
        rec = tasks_mod.TaskRecord(label="wf-task-1", source="workflow:greet",
                                   status=tasks_mod.RUNNING)
        store.save(rec, reason="test")
        check("a workflow-spawned task is tagged with its workflow's slug",
              store.load("wf-task-1").source == "workflow:greet")
        check("the backend never filters it out — it is fully queryable "
             "(hiding is the board's own concern, task 67's frontend half)",
              any(r.label == "wf-task-1" for r in store.all()), store.all())
        check("it is a live task like any other",
              any(r.label == "wf-task-1" for r in store.live_tasks()),
              store.live_tasks())

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
