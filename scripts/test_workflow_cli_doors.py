"""`taskctl ext workflow run|runs|status|answer|resume|cancel` — the command
line reaches the run verbs the server already handled, and the two
read-only doors (`runs`, `status`) answer from the run-state files.

Run:  python scripts/test_workflow_cli_doors.py
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        from vori import taskctl
        from vori.extensions import verbs, workflow_runner as wf

        sent: list[dict] = []
        orig = taskctl.request
        taskctl.request = lambda payload, *a, **k: (sent.append(payload) or {"ok": True})

        def ctl(*argv: str) -> tuple[int, dict | None]:
            sent.clear()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = taskctl.main(list(argv))
            return rc, (sent[-1] if sent else None)

        try:
            print("\nparser")
            rc, p = ctl("ext", "workflow", "run", "wf", '{"a": 1}')
            check("run sends workflow-run with inputs",
                  p == {"verb": "ext", "action": "workflow-run", "slug": "wf",
                        "inputs": {"a": 1}} or (p and p.get("action") == "workflow-run"
                        and p.get("slug") == "wf" and p.get("inputs") == {"a": 1}), p)
            rc, p = ctl("ext", "workflow", "runs", "wf")
            check("runs sends workflow-runs", p and p["action"] == "workflow-runs"
                  and p["slug"] == "wf", p)
            rc, p = ctl("ext", "workflow", "status", "r1")
            check("status sends workflow-status", p and p["action"] == "workflow-status"
                  and p["run_id"] == "r1", p)
            rc, p = ctl("ext", "workflow", "answer", "--run", "r1", "yes", "please")
            check("answer carries run id and text", p and p["action"] == "workflow-answer"
                  and p["run_id"] == "r1" and p["answer"] == "yes please", p)
            rc, p = ctl("ext", "workflow", "resume", "r1", "--next", "s2")
            check("resume carries next step", p and p["action"] == "workflow-resume"
                  and p["run_id"] == "r1" and p["next_step"] == "s2", p)
            rc, p = ctl("ext", "workflow", "cancel", "r1", "no", "longer", "needed")
            check("cancel carries reason", p and p["action"] == "workflow-cancel"
                  and p["reason"] == "no longer needed", p)
            rc, p = ctl("ext", "workflow", "note", "r1", "use", "5173", "only")
            check("note carries the run id and the rule", p and p["action"] == "workflow-note"
                  and p["run_id"] == "r1" and p["text"] == "use 5173 only", p)
            rc, p = ctl("ext", "workflow", "pause", "r1")
            check("pause sends workflow-pause with the run id, after the step",
                  p == {"verb": "ext", "action": "workflow-pause", "run_id": "r1"}
                  or (p and p["action"] == "workflow-pause" and p["run_id"] == "r1"
                      and "now" not in p), p)
            rc, p = ctl("ext", "workflow", "pause", "r1", "--now")
            check("pause --now carries now", p and p["action"] == "workflow-pause"
                  and p["now"] is True, p)
            rc, p = ctl("ext", "workflow", "pause", "r1", "--later")
            check("pause with anything else is refused locally", rc == 2 and p is None)
            rc, p = ctl("ext", "workflow", "pause")
            check("pause without a run id is refused locally", rc == 2 and p is None)
            rc, p = ctl("ext", "workflow", "run")
            check("run without a slug is refused locally", rc == 2 and p is None)
            check("usage text documents the doors",
                  all(f"ext workflow {w}" in (taskctl.__doc__ or "")
                      for w in ("run", "runs", "status", "answer", "resume", "cancel",
                                "pause")))
        finally:
            taskctl.request = orig

        print("\nread-only doors")
        wf.save_run(wf.Run(run_id="r-old", workflow="wf", status="failed",
                           started_at=100.0, error="boom",
                           history=[{"step": "s1", "at": 101.0, "status": "error"}],
                           definition={"big": "snapshot"}))
        wf.save_run(wf.Run(run_id="r-new", workflow="wf", status="done", started_at=200.0))
        wf.save_run(wf.Run(run_id="r-other", workflow="zz", status="done", started_at=300.0))
        r = verbs._workflow_action("workflow-runs", {"slug": "wf"})
        check("runs lists only that workflow, newest first",
              [x["run_id"] for x in r["runs"]] == ["r-new", "r-old"], r)
        r = verbs._workflow_action("workflow-runs", {})
        check("runs with no slug lists all", len(r["runs"]) == 3, r)
        r = verbs._workflow_action("workflow-status", {"run_id": "r-old"})
        check("status shows error and history, not the definition snapshot",
              r["run"]["error"] == "boom" and r["run"]["history"][0]["step"] == "s1"
              and "definition" not in r["run"], r)
        from vori.state.registry import HandlerError
        try:
            verbs._workflow_action("workflow-status", {"run_id": "nope"})
            check("unknown run is not_found", False)
        except HandlerError as e:
            check("unknown run is not_found", e.code == "not_found", e.code)
        print("\npause through the server door (the act passes straight to on_ext)")
        os.environ.pop("VORI_WORKER", None)
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import test_extensions_workflow_runner as t
        wf._register_step_runners()
        t.write_workflow("doorwf", start="a", steps=[
            {"id": "a", "kind": "agent", "agent": "builder", "prompt": "x", "next": "b"},
            {"id": "b", "kind": "notify", "message": "y"}])
        pool = t.FakePool()
        eng = wf.WorkflowRunner(pool=pool, now=t.FakeClock())
        wf._runner = eng
        try:
            run = eng.begin("doorwf")
            r = verbs.on_ext({"action": "workflow-pause", "run_id": run.run_id})
            check("workflow-pause answers the run, pausing after the step",
                  r.get("ok") and r["run"]["pause"] == "after_step"
                  and "definition" not in r["run"], r)
            r = verbs.on_ext({"action": "workflow-pause", "run_id": run.run_id, "now": True})
            check("workflow-pause now stops the step and pauses",
                  r.get("ok") and r["run"]["status"] == "paused" and pool.cancelled, r)
            r = verbs.on_ext({"action": "workflow-resume", "run_id": run.run_id})
            check("workflow-resume carries a paused run on",
                  r.get("ok") and r["run"]["status"] == "running"
                  and len(pool.spawned) == 2, (r, pool.spawned))
            r = verbs.on_ext({"action": "workflow-pause"})
            check("workflow-pause without a run is refused", not r.get("ok"), r)
            r = verbs.on_ext({"action": "workflow-pause", "run_id": "doorwf@1"})
            check("…and an unknown run is not found", not r.get("ok")
                  and "no run" in str(r.get("error")), r)
        finally:
            wf._runner = None
    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
