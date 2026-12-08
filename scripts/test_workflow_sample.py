#!/usr/bin/env python3
"""The sample parallel workflow (workflow redesign plan P11):
`scripts/fixtures/workflows/parallel-merge.yaml` — two phases built in
parallel, each merged into one shared branch under a lock, then a report.

It passes the full validation pass, and it runs: both merges take turns
on the lock, each merge step's brief carries the merge pattern with the
lock it holds, and a merge that answers no fails its branch and the run
at the join without the report step starting.

Run:  python scripts/test_workflow_sample.py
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

SAMPLE = os.path.join(HERE, "fixtures", "workflows", "parallel-merge.yaml")
FAILED = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def install(enabled: bool) -> None:
    from vori.storage import paths as storage_paths

    d = storage_paths.vault() / "extensions" / "workflows"
    d.mkdir(parents=True, exist_ok=True)
    text = open(SAMPLE, encoding="utf-8").read()
    if enabled:
        text = text.replace("enabled: false", "enabled: true", 1)
    (d / "parallel-merge.yaml").write_text(text, encoding="utf-8")


def drive(r, pool, run_id: str, wf, answers: dict[str, dict]) -> int:
    """Finish each task as it appears, answering per step id. Returns the
    most merge tasks ever alive at once."""
    peak = 0
    for _ in range(20):
        run = wf.load_run(run_id)
        if not run.live:
            break
        live = [l for l, rec in pool.records.items() if rec.status == "running"]
        peak = max(peak, sum(1 for l in live if "-merge_" in l))
        for label in live:
            step = next(s for s in answers if f"-{s}-" in label)
            pool.finish(label, f"Done with {step}.\n" + json.dumps(answers[step]))
        r.tick()
    return peak


def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ["VORI_HOME"] = tmp
        os.environ.pop("VORI_WORKER", None)
        import test_extensions_workflow_runner as t
        from vori.extensions import workflow_runner as wf
        from vori.extensions import workflow_step_agent as sa
        from vori.extensions import workflow_validate as v
        from vori.extensions import workflows

        print("\nthe sample passes validation")
        install(enabled=False)
        env = workflows.get_workflow("parallel-merge")
        report = v.validate(env)
        check("no problems and no warnings — it could be switched on", report.clean,
              report.all_messages())
        check("it ships switched off", env.get("enabled") is False)
        # Reference checking is registered into the pass at boot; this test
        # does not boot, so the sample's `{{…}}` references are checked
        # here directly.
        from vori.extensions import workflow_data
        refs = workflow_data.check_workflow(env)
        check("every {{…}} reference in it resolves", refs == [], refs)

        wf._register_step_runners()
        install(enabled=True)
        ok = {"build_a": {"branch": "task/a", "done": "yes"},
              "build_b": {"branch": "task/b", "done": "yes"},
              "merge_a": {"pass": "yes", "sha": "aaa111", "why": "A merged"},
              "merge_b": {"pass": "yes", "sha": "bbb222", "why": "B merged"}}

        print("\nit runs: both phases merge, one at a time")
        pool = t.FakePool()
        r = wf.WorkflowRunner(pool=pool, outbound=t.FakeOutbound(), now=t.FakeClock())
        run = r.begin("parallel-merge")
        check("both builds start together",
              sorted(l.split("-")[3] for l, _ in pool.spawned) == ["build_a", "build_b"],
              [l for l, _ in pool.spawned])
        peak = drive(r, pool, run.run_id, wf, ok)
        st = wf.load_run(run.run_id)
        check("the run is done and the report ran", st.status == wf.DONE
              and "join" in st.bag["steps"], (st.status, st.message))
        check("never two merges in flight at once", peak == 1, peak)
        merge_brief = next(b for l, b in pool.spawned if "-merge_a-" in l)
        check("a merge step's brief carries the merge pattern and its resolved lock",
              sa.LOCKED_STEP_NOTE.format(lock="merge:wf-build") in merge_brief,
              merge_brief[merge_brief.find("You hold"):][:120])
        build_brief = next(b for l, b in pool.spawned if "-build_a-" in l)
        check("…and a build step's does not", "You hold the workflow lock" not in build_brief)

        print("\na merge that answers no fails its branch and the run, at the join")
        no = dict(ok, merge_b={"pass": "no", "sha": "", "why": "conflict in vori-web/src/x.tsx"})
        pool = t.FakePool()
        r = wf.WorkflowRunner(pool=pool, outbound=t.FakeOutbound(), now=t.FakeClock())
        run = r.begin("parallel-merge")
        drive(r, pool, run.run_id, wf, no)
        st = wf.load_run(run.run_id)
        check("the run fails, saying which branch and why",
              st.status == wf.FAILED and st.message ==
              "1 of 2 branches passed; build_b: Phase B did not merge: "
              "conflict in vori-web/src/x.tsx", st.message)
        check("…phase A's merge still landed, and the report never ran",
              "merge_a" in st.bag["steps"] and "join" not in st.bag["steps"],
              sorted(st.bag["steps"]))

    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
