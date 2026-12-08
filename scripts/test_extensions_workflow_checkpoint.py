#!/usr/bin/env python3
"""extensions/60 — step kind 3, `checkpoint`, and the one scratchpad slot
(`vori/extensions/workflow_checkpoint.py`, `vori/extensions/ask_slot.py`;
Extensions design §2.11 and §3.5.2, task 60 `workflowcheckpoint`).

Guards, the task's own list:
  - a checkpoint renders through each of the three `choice` modes — Rich,
    plain text, and spoken — because reusing that component is the whole
    reason a checkpoint works on a phone with no new work
  - a pending install plan is DISPLACED by a checkpoint and re-shown,
    intact, once the checkpoint resolves (§2.11's precedence rule)
  - a checkpoint left unanswered survives a simulated restart with its
    state intact
Plus the rules this step kind owns: at most four options (the spoken
renderer drops the rest), `timeout_s` refused because the wait is forever,
outputs that name a real option and a real step, the back-edge bounded by
`max_step_runs`, and an answered checkpoint never asked twice.

Run:  python scripts/test_extensions_workflow_checkpoint.py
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


def refused(fn, code: str | None = None) -> str:
    from vori.state.registry import HandlerError

    try:
        fn()
    except HandlerError as e:
        if code is not None and e.code != code:
            return f"__WRONG_CODE__ got {e.code!r}, wanted {code!r}: {e.message}"
        return e.message
    return ""


STEP = {
    "id": "review",
    "kind": "checkpoint",
    "ask": "the draft is ready — what do you want to do?",
    "options": [
        {"id": "post", "label": "post it now", "detail": "publishes as written"},
        {"id": "revise", "label": "send it back for another pass"},
    ],
    "outputs": {"post": "publish", "revise": "draft"},
}
STEP_IDS = ["draft", "review", "publish"]


class Pushes:
    """The renderer seam, standing in for `screen.show_component`."""

    def __init__(self, ok: bool = True) -> None:
        self.objs: list[dict] = []
        self.ok = ok

    def __call__(self, obj):
        self.objs.append(obj)
        return (self.ok, "" if self.ok else "no browser attached")

    @property
    def last(self):
        return self.objs[-1] if self.objs else None


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori.components import render, speak_form, to_plain
        from vori.extensions import ask_slot
        from vori.extensions import workflow_checkpoint as cp
        from vori.extensions import workflows
        from vori.storage import bootstrap
        from vori.storage import paths as storage_paths
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)
        workflows.create_workflow(
            {"name": "Draft flow", "slug": "draft-flow",
             "use_when": "a draft needs a human eye before it goes out",
             "settings": {"max_step_runs": 3}},
            writer=w, actor="test")

        # ── the step's save-time rules ───────────────────────────────────
        print("the step kind's own rules")
        check("a well-formed checkpoint validates", cp.validate_step(STEP, step_ids=STEP_IDS) == [],
              str(cp.validate_step(STEP, step_ids=STEP_IDS)))
        no_ask = cp.validate_step({"options": STEP["options"]})
        check("a checkpoint with no ask is refused",
              any("ask" in p for p in no_ask), str(no_ask))
        five = dict(STEP, options=[{"id": f"o{i}", "label": f"option {i}"}
                                   for i in range(5)], outputs={})
        problems = cp.validate_step(five)
        check("five options are refused — only four are ever spoken",
              any("SPOKEN" in p for p in problems), str(problems))
        check("four options are fine",
              cp.validate_step(dict(five, options=five["options"][:4])) == [])
        timed = cp.validate_step(dict(STEP, timeout_s=600))
        check("timeout_s is refused: a checkpoint waits forever",
              any("waits forever" in p for p in timed), str(timed))
        bad_out = cp.validate_step(dict(STEP, outputs={"post": "nowhere"}),
                                   step_ids=STEP_IDS)
        check("an output naming no real step is refused",
              any("no step 'nowhere'" in p for p in bad_out), str(bad_out))
        stray = cp.validate_step(dict(STEP, outputs={"nope": "publish"}),
                                 step_ids=STEP_IDS)
        check("an output naming no declared option is refused",
              any("not one of this checkpoint's options" in p for p in stray), str(stray))
        dupes = cp.validate_step(dict(STEP, options=[STEP["options"][0],
                                                     STEP["options"][0]]))
        check("duplicate option ids are refused",
              any("duplicate id" in p for p in dupes), str(dupes))

        # ── the three renderers, one object ─────────────────────────────
        print("one object, three choice renderers")
        from vori.extensions import runs as run_log

        run_id = run_log.new_run_id("draft-flow")
        record = cp.make_record(run_id=run_id, workflow="draft-flow", step=STEP)
        obj = cp.component(record)
        check("it is a `choice` component", obj.get("type") == "choice", str(obj))
        rich = render(obj)
        check("mode 1 · the screen renderer returns a renderable", rich is not None)
        plain = to_plain(obj)
        check("mode 2 · plain text carries the question and both options",
              STEP["ask"] in plain and "post it now" in plain
              and "send it back for another pass" in plain, plain)
        spoken = speak_form(obj)
        check("mode 3 · the spoken form says the question and every option",
              spoken is not None and "post it now" in spoken
              and "send it back for another pass" in spoken, str(spoken))

        # ── answering ───────────────────────────────────────────────────
        print("answering")
        check("an exact option id resolves", cp.resolve(record, "post") == "post")
        check("a label resolves", cp.resolve(record, "post it now") == "post")
        check("case does not matter", cp.resolve(record, "REVISE") == "revise")
        check("an answer that is not an option is refused, not guessed",
              "is not one of the options" in refused(
                  lambda: cp.resolve(record, "maybe"), "invalid"))
        check("an option routes to its output", cp.next_step(record, "revise") == "draft")
        check("an option with no output falls through to the step's next",
              cp.next_step(dict(record, outputs={}), "post") is None)

        print("the back-edge is bounded by max_step_runs")
        check("under the bound it is allowed",
              cp.back_edge_refusal("draft", {"draft": 2}, 3) == "")
        at_bound = cp.back_edge_refusal("draft", {"draft": 3}, 3)
        check("at the bound it refuses, naming the step and the number",
              "draft" in at_bound and "3" in at_bound, at_bound)
        check("max_step_runs comes off the workflow's settings",
              cp.max_step_runs(workflows.get_workflow("draft-flow")) == 3)
        check("and falls back when the definition leaves it out",
              cp.max_step_runs({"settings": {}}) == cp.DEFAULT_MAX_STEP_RUNS)

        # ── the slot: precedence ────────────────────────────────────────
        print("the one scratchpad slot (§2.11)")
        ask_slot.reset_for_tests()
        pushes = Pushes()
        said: list[str] = []
        ask_slot.set_renderer(pushes)
        ask_slot.set_announcer(said.append)

        install_ask = {
            "ref": "agent:triage", "kind": "agent", "name": "Triage",
            "verdict": "differs", "matched_by": "slug", "remaining": 1,
            "diff": "- old\n+ new",
            "options": [
                {"id": "replace", "label": "replace", "detail": "overwrite your Triage with the incoming one"},
                {"id": "keep", "label": "keep mine", "detail": "leave Triage exactly as it is"},
            ],
        }
        held = ask_slot.hold_install(install_ask)
        check("with nothing else waiting, the install plan takes the slot",
              held["delivered"] and pushes.last["title"] == "install", str(held))
        check("its question names the item",
              "Triage" in pushes.last["question"], str(pushes.last))

        state = ask_slot.ask_checkpoint(record)
        check("a checkpoint takes the slot from the install plan",
              state["delivered"] and pushes.last["question"] == STEP["ask"],
              str(pushes.last))
        check("and vori says which one it is holding",
              any("holding your install question" in s for s in said), str(said))
        pending = ask_slot.pending_install()
        check("the install plan is not lost — it waits in its own field",
              pending.get("ref") == "agent:triage" and pending.get("delivered") is False,
              str(pending))
        check("and the field names what is in front of it",
              pending.get("held_by") == f"checkpoint:{run_id}", str(pending))
        check("`awaiting` holds the checkpoint",
              ask_slot.awaiting().get("run") == run_id, str(ask_slot.awaiting()))

        print("a second checkpoint queues behind the first, oldest first")
        second_id = run_log.new_run_id("draft-flow")
        second = cp.make_record(run_id=second_id, workflow="draft-flow", step=STEP,
                                asked_at=record["asked_at"] + 60)
        pushed_before = len(pushes.objs)
        second_state = ask_slot.ask_checkpoint(second)
        check("the newer one does not displace the one the user is looking at",
              second_state["position"] == 1 and len(pushes.objs) == pushed_before,
              str(second_state))
        check("`awaiting` counts what is behind it",
              ask_slot.awaiting().get("queued") == 1, str(ask_slot.awaiting()))

        # ── the restart ─────────────────────────────────────────────────
        print("a simulated restart")
        before = ask_slot.awaiting()
        ask_slot.reset_for_tests()          # the process dies
        check("nothing is in memory after the restart", ask_slot.front() is None)
        pushes2 = Pushes()
        ask_slot.set_renderer(pushes2)
        found = ask_slot.adopt()
        after = ask_slot.awaiting()
        check("both unanswered checkpoints are re-adopted", found == 2, str(found))
        check("the front one is the same question, intact",
              after.get("run") == before.get("run")
              and after.get("ask") == before.get("ask")
              and after.get("options") == before.get("options")
              and after.get("asked_at") == before.get("asked_at"), str(after))
        check("and it is put back on the screen",
              pushes2.last is not None and pushes2.last["question"] == STEP["ask"])
        check("the install plan is NOT re-asked after a restart",
              ask_slot.pending_install() == {}, str(ask_slot.pending_install()))

        # ── resolving, and the install plan coming back ─────────────────
        print("the install plan re-renders once the checkpoints resolve")
        ask_slot.reset_for_tests()
        pushes3 = Pushes()
        said3: list[str] = []
        ask_slot.set_renderer(pushes3)
        ask_slot.set_announcer(said3.append)
        ask_slot.adopt()
        ask_slot.hold_install(install_ask)
        check("the held install plan still does not render",
              all(o["title"] != "install" for o in pushes3.objs), str(pushes3.objs))

        out = ask_slot.answer_checkpoint("post")
        check("the answer resolves to the option and its next step",
              out["option"] == "post" and out["next"] == "publish", str(out))
        check("it was not a back-edge", out["back_edge"] is False and out["refusal"] == "")
        check("the second checkpoint comes forward, not the install plan",
              ask_slot.awaiting().get("run") == second_id
              and pushes3.last["question"] == STEP["ask"], str(ask_slot.awaiting()))
        check("the install plan is still recorded, still held",
              ask_slot.pending_install().get("held_by") == f"checkpoint:{second_id}")

        out2 = ask_slot.answer_checkpoint("revise")
        check("the second answer routes back to the earlier step",
              out2["next"] == "draft", str(out2))
        check("no checkpoint is left waiting", ask_slot.awaiting() == {})
        check("the install plan renders again, intact",
              pushes3.last["title"] == "install"
              and "Triage" in pushes3.last["question"], str(pushes3.last))
        check("and its record is unchanged by the displacement",
              {k: v for k, v in ask_slot.pending_install().items()
               if k in install_ask} == install_ask,
              str(ask_slot.pending_install()))
        check("vori says it is coming back to it",
              any("back to your install question" in s for s in said3), str(said3))
        ask_slot.clear_install()
        check("answering it empties the slot",
              ask_slot.front() is None and ask_slot.pending_install() == {})

        # ── the run state file ──────────────────────────────────────────
        print("what the run state file holds")
        path = storage_paths.workflow_run_json(run_id)
        body = json.loads(path.read_text())
        check("the answered run keeps its status until the runner advances",
              body.get("status") == "checkpoint", str(body.get("status")))
        check("the answer is recorded where the question is",
              body["checkpoint"]["answer"] == "post"
              and body["checkpoint"]["answered_at"] is not None, str(body))
        check("an answered checkpoint is never re-adopted",
              [r["run"] for r in cp.open_checkpoints()] == [], str(cp.open_checkpoints()))
        check("the run record logged both rows",
              [e["event"] for e in run_log.get_run("workflow", "draft-flow", run_id)["events"]]
              == ["checkpoint_asked", "checkpoint_answered"],
              str(run_log.get_run("workflow", "draft-flow", run_id)["events"]))

        print("keys this task does not own are preserved")
        cp._write(run_id, {"cursor": "publish", "bag": {"draft": {"text": "hi"}},
                           "step_runs": {"draft": 3}})
        third = cp.make_record(run_id=run_id, workflow="draft-flow", step=STEP)
        cp.suspend(third)
        body = json.loads(path.read_text())
        check("task 65's own keys survive a checkpoint write",
              body.get("cursor") == "publish" and body["bag"]["draft"]["text"] == "hi",
              str(body))

        print("the back-edge bound refuses at the limit, and the answer still stands")
        ask_slot.reset_for_tests()
        ask_slot.set_renderer(Pushes())
        ask_slot.adopt()
        out3 = ask_slot.answer_checkpoint("revise", run_id=run_id)
        check("the answer is recorded", out3["option"] == "revise")
        check("but the run is told not to go round again",
              "max_step_runs" in out3["refusal"] and out3["back_edge"] is True, str(out3))

        # ── the slice ───────────────────────────────────────────────────
        print("the activity slice")
        import vori.extensions as extensions

        extensions.reset_for_tests()
        ask_slot.reset_for_tests()
        ask_slot.set_renderer(Pushes())
        ask_slot.register()
        ask_slot.ask_checkpoint(cp.make_record(
            run_id=run_log.new_run_id("draft-flow"), workflow="draft-flow", step=STEP))
        composed = extensions.compose()
        check("`awaiting` and `pending_install` are on ext_activity, not extensions",
              composed["ext_activity"]["awaiting"].get("ask") == STEP["ask"]
              and composed["ext_activity"]["pending_install"] == {},
              str(composed["ext_activity"]["awaiting"]))

        ask_slot.reset_for_tests()
        extensions.reset_for_tests()

        # ── no screen ───────────────────────────────────────────────────
        print("a question with nowhere to draw is still a question")
        ask_slot.reset_for_tests()
        lonely = cp.make_record(run_id=run_log.new_run_id("draft-flow"),
                                workflow="draft-flow", step=STEP)
        state = ask_slot.ask_checkpoint(lonely)
        check("nothing was delivered", state["delivered"] is False, str(state))
        check("but the record stands", ask_slot.awaiting().get("run") == lonely["run"])
        late = Pushes()
        ask_slot.set_renderer(late)
        ok, _why = ask_slot.deliver()
        check("and it lands as soon as a screen exists",
              ok and late.last["question"] == STEP["ask"])
        ask_slot.reset_for_tests()

    print()
    print("FAILED" if FAILED else "all checks passed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
