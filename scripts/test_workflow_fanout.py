#!/usr/bin/env python3
"""Parallel steps (workflow redesign plan §5.2, tasks P4-P8, P10).

  P4  the validator accepts exactly one fan-out shape and refuses every
      other, each refusal naming the offending step
  P5  run state `fans`; a fan-out creates its branches in one save and
      branches advance independently; a kill-and-reload between any two
      saves never re-runs a finished step
  P6  the join: wait_all and cancel_others; a failed branch ends the run
      failed without the join step starting
  P7  adopt and reopen per branch; pause across branches
  P8  settings.parallel_max and slot queueing

Run:  python scripts/test_workflow_fanout.py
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


def note(sid: str, nxt=None, **kw) -> dict:
    step = {"id": sid, "kind": "notify", "message": sid, **kw}
    if nxt is not None:
        step["next"] = nxt
    return step


def good_steps() -> list[dict]:
    """fan → three branches (one two steps long, one with a decision) → join."""
    return [
        note("fan", ["a1", "b1", "c1"], on_branch_error="wait_all"),
        note("a1", "a2", touches=["vori/extensions/*.py"]),
        note("a2", "join"),
        note("b1", "join", touches=["vori-web/**"]),
        {"id": "c1", "kind": "branch", "cases": [
            {"when": {"left": "x", "op": "is", "right": "x"}, "next": "join"}],
         "else": "c_no"},
        note("c_no", "join", fail=True),
        note("join", "after"),
        note("after"),
    ]


def env(steps: list[dict]) -> dict:
    return {"slug": "f", "start": steps[0]["id"], "steps": steps}


def problems(steps: list[dict]) -> list[str]:
    from vori.extensions import workflow_validate as v
    return v.validate(env(steps)).problems


def test_validator() -> None:
    from vori.extensions import workflow_fanout as fo
    from vori.extensions import workflow_validate as v

    print("\nP4 · the accepted shape")
    r = v.validate(env(good_steps()))
    check("three branches meeting at one join, with a decision and a fail step, is clean",
          r.clean, r.all_messages())
    s = fo.shape(good_steps(), "fan")
    check("the join is the first step every branch reaches",
          s.join == "join" and s.branches == {"a1": ["a1", "a2"], "b1": ["b1"],
                                              "c1": ["c1", "c_no"]}, (s.join, s.branches))

    def refused(name: str, steps: list[dict], *needles: str) -> None:
        got = problems(steps)
        check(name, any(all(n in p for n in needles) for p in got), got)

    print("\nP4 · one test per refusal")
    st = good_steps()
    st[4] = {"id": "c1", "kind": "notify", "message": "c"}       # dead end
    refused("a branch that ends short of the join", st,
            "step `c1`", "ends without reaching the join `join`")

    st = [note("fan", ["a", "b"]), note("a", "x"), note("b", "y"), note("x"), note("y")]
    refused("branches that never meet", st, "step `fan`", "never meet again")

    st = good_steps()
    st[2] = note("a2", "b1")                                       # cross edge
    refused("an edge from one branch into another", st,
            "step `b1`", "reached from both parallel branches")

    st = good_steps()
    st[2] = note("a2", "after")                                    # skips the join
    refused("an edge that jumps past the join", st,
            "step `a2`", "past the join `join`")

    st = good_steps()
    st[2] = note("a2", "join", on_error={"route": "step", "step": "after"})
    refused("an on_error target outside the branch", st, "step `a2`")

    for kind, extra in (("checkpoint", {"ask": "ok?"}), ("stop", {}),
                        ("subflow", {"workflow": "other"}),
                        ("loop", {"over": [1], "body": [note("lb")]})):
        st = good_steps()
        body = {"id": "b1", "kind": kind, **extra}
        if kind != "stop":
            body["next"] = "join"
        st[3] = body
        refused(f"a {kind} inside a branch", st, "step `b1`", f"is a {kind} inside")

    st = good_steps()
    st[3] = note("b1", ["b2", "b3"])
    st[4:4] = []
    st = st[:4] + [note("b2", "join"), note("b3", "join")] + st[4:]
    refused("a second fan-out inside a branch", st, "step `b1`", "fans out again")

    st = good_steps()
    st[2] = note("a2", "join", set={"result": "a"})
    st[3] = note("b1", "join", set={"result": "b"}, touches=["vori-web/**"])
    refused("two siblings setting the same variable", st,
            "variable `result`", "`a2`", "`b1`")
    st[3] = note("b1", "join", append={"result": "b"}, touches=["vori-web/**"])
    check("…while append from both is fine", problems(st) == [], problems(st))

    st = good_steps()
    st[7] = note("after", fail=True)
    refused("fail: true outside a branch", st, "step `after`.fail")

    st = good_steps()
    st[0] = note("fan", ["a1", "b1", "c1"], on_branch_error="ignore")
    refused("an unknown on_branch_error", st, "step `fan`.on_branch_error", "'ignore'")
    st = good_steps()
    st[6] = note("join", "after", on_branch_error="wait_all")
    refused("on_branch_error on a step that does not fan out", st,
            "step `join`.on_branch_error")

    st = good_steps()
    st[2] = note("a2", "join", touches=["x"])
    refused("touches on a step that is not a branch's first", st, "step `a2`.touches")

    st = [note("fan", ["a", "join"]), note("a", "join"), note("join")]
    refused("a branch that is also the join", st, "step `join`", "both a parallel branch")

    st = [{"id": "lp", "kind": "loop", "over": [1, 2], "body": [
        note("l1", ["l2", "l3"]), note("l2"), note("l3")]}]
    refused("a fan-out inside a loop body", st, "step `l1`", "inside a loop body")

    bad = env(good_steps())
    bad["settings"] = {"parallel_max": 0}
    check("a parallel_max that is not a whole number above 0 is refused",
          any("settings.parallel_max" in p for p in v.validate(bad).problems),
          v.validate(bad).problems)

    print("\nP4 · touches overlap is a warning, not a refusal")
    st = good_steps()
    st[3] = note("b1", "join", touches=["vori/extensions/workflow_runner.py"])
    r = v.validate(env(st))
    check("overlapping sibling globs warn, naming both branches",
          not r.problems and any("`a1` and `b1`" in w for w in r.warnings),
          r.all_messages())
    check("glob overlap: a directory glob and a file under it",
          fo.globs_overlap("vori/**", "vori/x.py") and not fo.globs_overlap("vori/*", "web/*"))


# ── the runner ───────────────────────────────────────────────────────────

class Crash(BaseException):   # a process death, not an error a step can catch
    pass


def kinds(wf, calls: list[str]) -> None:
    """Probe kinds through the runner's public seam: `tick` settles inline,
    `job` spawns a task named by its `label`."""
    def tick_kind(ctx):
        calls.append(str(ctx.raw_step.get("id")))
        return wf.StepOutcome(text=str(ctx.step.get("say") or "ok"),
                              json_value=ctx.step.get("answer"))

    def job_kind(ctx):
        calls.append(str(ctx.raw_step.get("id")))
        ok, label = ctx.pool.spawn(str(ctx.step.get("label")), "go")
        return wf.StepOutcome(status="spawned", task_label=label)

    wf.register_step_runner("tick", tick_kind)
    wf.register_step_runner("job", job_kind)


def three_way(t, slug: str, **settings) -> None:
    t.write_workflow(slug, start="fan", steps=[
        {"id": "fan", "kind": "tick", "next": ["a1", "b1", "c1"]},
        {"id": "a1", "kind": "job", "label": f"{slug}-a1", "next": "a2"},
        {"id": "a2", "kind": "tick", "next": "join"},
        {"id": "b1", "kind": "job", "label": f"{slug}-b1", "next": "join"},
        {"id": "c1", "kind": "tick", "next": "join"},
        {"id": "join", "kind": "tick", "next": "after"},
        {"id": "after", "kind": "tick"},
    ], settings={"concurrency": {"on_busy": "skip"},
                 "on_error": {"route": "notify-and-stop"}, **settings})


def drive(r, pool, run_id: str, wf, rounds: int = 40) -> None:
    """Finish every live task and beat, until the run ends."""
    for _ in range(rounds):
        run = wf.load_run(run_id)
        if run is None or not run.live:
            return
        for label, rec in list(pool.records.items()):
            if rec.status == "running":
                pool.finish(label, f"{label} done")
        r.tick()


def events(slug: str, run_id: str) -> list[dict]:
    from vori.storage import paths as storage_paths
    p = storage_paths.logs() / "workflows" / slug / f"{run_id}.jsonl"
    return [json.loads(ln) for ln in p.read_text().splitlines() if ln.strip()]


def test_fan_runs(t, wf) -> None:
    calls: list[str] = []
    kinds(wf, calls)
    print("\nP5 · three branches all run")
    three_way(t, "three")
    pool = t.FakePool()
    r = wf.WorkflowRunner(pool=pool, outbound=t.FakeOutbound(), now=t.FakeClock())
    run = r.begin("three")
    state = wf.load_run(run.run_id)
    check("the fan-out step ran and its branches opened in the same pass",
          calls[:1] == ["fan"] and "fan" in state.bag["steps"]
          and set(state.fans["fan"]["branches"]) == {"a1", "b1", "c1"}, (calls, state.fans))
    check("the trunk cursor stays on the fan-out step", state.cursor == "fan", state.cursor)
    check("both worker branches are in flight at once, the inline one is done",
          sorted(l for l, _ in pool.spawned) == ["three-a1", "three-b1"]
          and state.fans["fan"]["branches"]["c1"]["status"] == "done",
          (pool.spawned, state.fans["fan"]["branches"]))
    check("the join has not started", "join" not in calls, calls)
    pool.finish("three-b1", "b done")
    r.tick()
    state = wf.load_run(run.run_id)
    check("one branch finishing does not release the join",
          state.fans["fan"]["branches"]["b1"]["status"] == "done"
          and "join" not in calls and state.cursor == "fan", (calls, state.cursor))
    pool.finish("three-a1", "a done")
    r.tick()
    state = wf.load_run(run.run_id)
    check("the last branch finishing releases the join, and the run walks on",
          state.status == wf.DONE and calls[-3:] == ["a2", "join", "after"], (state.status, calls))
    check("every step ran exactly once",
          sorted(calls) == sorted(["fan", "a1", "a2", "b1", "c1", "join", "after"]), calls)
    evs = [e["ev"] for e in events("three", run.run_id)]
    check("the log has fan_started, three branch_finished and fan_joined",
          evs.count("fan_started") == 1 and evs.count("branch_finished") == 3
          and evs.count("fan_joined") == 1, evs)
    branch_of = {e["step"]: e.get("branch") for e in events("three", run.run_id)
                 if e["ev"] == "step_started"}
    check("every step event inside a branch names its branch",
          branch_of == {"fan": None, "a1": "a1", "a2": "a1", "b1": "b1", "c1": "c1",
                        "join": None, "after": None}, branch_of)

    print("\nP5 · kill-and-reload between any two saves never re-runs a finished step")
    real_save = wf.save_run
    total = None
    n = 0
    while True:
        n += 1
        slug = f"crash{n}"
        three_way(t, slug)
        calls.clear()
        pool = t.FakePool()
        count = {"n": 0}

        def crashing(run, _n=n, _count=count):
            real_save(run)
            if run.workflow.startswith("crash"):
                _count["n"] += 1
                if _count["n"] == _n:
                    raise Crash()
        wf.save_run = crashing
        r = wf.WorkflowRunner(pool=pool, outbound=t.FakeOutbound(), now=t.FakeClock())
        run_id = None
        try:
            run_id = r.begin(slug).run_id
            drive(r, pool, run_id, wf)
            crashed = False
        except Crash:
            crashed = True
        finally:
            wf.save_run = real_save
        if run_id is None:
            run_id = next(x.run_id for x in wf.all_runs() if x.workflow == slug)
        if not crashed:
            total = n - 1
            break
        fresh = wf.WorkflowRunner(pool=pool, outbound=t.FakeOutbound(), now=t.FakeClock())
        fresh.adopt()
        drive(fresh, pool, run_id, wf)
        twice = sorted({c for c in calls if calls.count(c) > 1})
        end = wf.load_run(run_id)
        if twice or end.live:
            check(f"crash after save {n}: nothing ran twice and the run ended",
                  False, (twice, end.status, calls))
        if n > 80:
            check("the crash sweep terminates", False)
            break
    check(f"a crash after each of the {total} saves of a three-branch run: no step "
          f"ever ran twice, every run ended", total is not None and total > 5, total)

    print("\nP5 · a crash inside each step, after it did its work, is never re-run")
    for victim in ("fan", "a1", "a2", "b1", "c1", "join", "after"):
        slug = f"die-{victim.replace('_', '-')}"
        three_way(t, slug)
        calls.clear()
        pool = t.FakePool()
        real_tick = wf._step_runners["tick"]
        real_job = wf._step_runners["job"]

        def dying(handler, _victim=victim):
            def run_it(ctx):
                out = handler(ctx)                 # the side effect happened
                if str(ctx.raw_step.get("id")) == _victim and not getattr(run_it, "done", False):
                    run_it.done = True
                    raise Crash()
                return out
            return run_it
        wf.register_step_runner("tick", dying(real_tick))
        wf.register_step_runner("job", dying(real_job))
        r = wf.WorkflowRunner(pool=pool, outbound=t.FakeOutbound(), now=t.FakeClock())
        try:
            try:
                r.begin(slug)
                drive(r, pool, next(x.run_id for x in wf.all_runs() if x.workflow == slug), wf)
            except Crash:
                pass
        finally:
            wf.register_step_runner("tick", real_tick)
            wf.register_step_runner("job", real_job)
        run_id = next(x.run_id for x in wf.all_runs() if x.workflow == slug)
        fresh = wf.WorkflowRunner(pool=pool, outbound=t.FakeOutbound(), now=t.FakeClock())
        fresh.adopt()
        drive(fresh, pool, run_id, wf)
        end = wf.load_run(run_id)
        check(f"died inside {victim}: it ran once, and the run ended "
              f"({end.status})", calls.count(victim) == 1 and not end.live,
              (calls, end.status))


def failing_fan(t, slug: str, policy: str) -> None:
    """Two worker branches and one whose decision routes to a fail step."""
    t.write_workflow(slug, start="fan", steps=[
        {"id": "fan", "kind": "tick", "on_branch_error": policy,
         "next": ["a1", "b1", "v1"]},
        {"id": "a1", "kind": "job", "label": f"{slug}-a1", "next": "join"},
        {"id": "b1", "kind": "job", "label": f"{slug}-b1", "next": "join"},
        {"id": "v1", "kind": "job", "label": f"{slug}-v1", "next": "vg"},
        {"id": "vg", "kind": "branch", "cases": [
            {"when": {"left": "{{steps.v1.text}}", "op": "is", "right": "yes"},
             "next": "join"}], "else": "vno"},
        {"id": "vno", "kind": "tick", "say": "verify said no: the panel overflows",
         "fail": True, "next": "join"},
        {"id": "join", "kind": "tick", "next": "after"},
        {"id": "after", "kind": "tick"},
    ])


def test_join(t, wf) -> None:
    calls: list[str] = []
    kinds(wf, calls)

    print("\nP6 · wait_all: a failed branch lets its siblings finish, then the run fails")
    failing_fan(t, "jw", "wait_all")
    pool = t.FakePool()
    r = wf.WorkflowRunner(pool=pool, outbound=t.FakeOutbound(), now=t.FakeClock())
    run = r.begin("jw")
    pool.finish("jw-v1", "no")
    r.tick()
    st = wf.load_run(run.run_id)
    br = st.fans["fan"]["branches"]
    check("the fail step marks its branch failed with its own words",
          br["v1"]["status"] == "failed"
          and br["v1"]["error"] == "verify said no: the panel overflows", br["v1"])
    check("…while its siblings carry on, nothing cancelled",
          br["a1"]["status"] == br["b1"]["status"] == "running" and pool.cancelled == []
          and st.status == wf.RUNNING, (br, pool.cancelled))
    pool.finish("jw-a1", "a ok")
    pool.finish("jw-b1", "b ok")
    r.tick()
    st = wf.load_run(run.run_id)
    check("once no branch is live the run ends failed",
          st.status == wf.FAILED, (st.status, st.message))
    check("…saying how many passed and why the other did not",
          st.message == "2 of 3 branches passed; v1: verify said no: the panel overflows",
          st.message)
    check("…the siblings' work stays recorded",
          {"a1", "b1"} <= set(st.bag["steps"]), sorted(st.bag["steps"]))
    check("…and the join step never started", "join" not in calls and "after" not in calls,
          calls)
    evs = [e for e in events("jw", run.run_id) if e["ev"] == "fan_joined"]
    check("fan_joined names who passed and who failed",
          evs and evs[0]["passed"] == ["a1", "b1"] and evs[0]["failed"] == ["v1"], evs)

    print("\nP6 · cancel_others: the same save stops every other branch")
    calls.clear()
    failing_fan(t, "jc", "cancel_others")
    pool = t.FakePool()
    r = wf.WorkflowRunner(pool=pool, outbound=t.FakeOutbound(), now=t.FakeClock())
    run = r.begin("jc")
    pool.finish("jc-v1", "no")
    r.tick()
    st = wf.load_run(run.run_id)
    br = st.fans["fan"]["branches"]
    check("the other branches' tasks are cancelled",
          sorted(pool.cancelled) == ["jc-a1", "jc-b1"], pool.cancelled)
    check("…and marked cancelled, naming the branch that failed",
          br["a1"]["status"] == br["b1"]["status"] == "cancelled"
          and "v1" in br["a1"]["error"], br)
    check("the run ends failed at once, the join never started",
          st.status == wf.FAILED and "join" not in calls
          and st.message.startswith("0 of 3 branches passed; v1:"), (st.status, st.message))
    check("…and holds no task", st.tasks == {}, st.tasks)

    print("\nP6 · a worker step that fails inside a branch")
    calls.clear()
    failing_fan(t, "je", "wait_all")
    pool = t.FakePool()
    r = wf.WorkflowRunner(pool=pool, outbound=t.FakeOutbound(), now=t.FakeClock())
    run = r.begin("je")
    pool.records["je-a1"].status = "failed"
    pool.finish("je-b1", "ok")
    pool.finish("je-v1", "yes")
    r.tick()
    st = wf.load_run(run.run_id)
    check("its on_error stop fails the branch, not the run straight away",
          st.fans["fan"]["branches"]["a1"]["status"] == "failed"
          and st.fans["fan"]["branches"]["v1"]["status"] == "done", st.fans["fan"]["branches"])
    check("…and the run ends failed at the join",
          st.status == wf.FAILED and st.message.startswith("2 of 3 branches passed; a1:"),
          st.message)

    print("\nP6 · all branches pass")
    calls.clear()
    failing_fan(t, "jp", "wait_all")
    pool = t.FakePool()
    r = wf.WorkflowRunner(pool=pool, outbound=t.FakeOutbound(), now=t.FakeClock())
    run = r.begin("jp")
    for b in ("a1", "b1"):
        pool.finish(f"jp-{b}", "ok")
    pool.finish("jp-v1", "yes")
    r.tick()
    st = wf.load_run(run.run_id)
    check("the join step runs once, then the rest, and the run is done",
          st.status == wf.DONE and calls.count("join") == 1 and calls[-1] == "after"
          and "vno" not in calls, (st.status, calls))
    check("the fan is recorded as joined", st.fans["fan"]["joined"] is True)


def test_restart_reopen_pause(t, wf) -> None:
    calls: list[str] = []
    kinds(wf, calls)

    print("\nP7 · restart with one branch's task gone")
    three_way(t, "rs")
    pool = t.FakePool()
    r = wf.WorkflowRunner(pool=pool, outbound=t.FakeOutbound(), now=t.FakeClock())
    run = r.begin("rs")
    del pool.records["rs-a1"]                      # its record did not survive
    fresh = wf.WorkflowRunner(pool=pool, outbound=t.FakeOutbound(), now=t.FakeClock())
    fresh.adopt()
    st = wf.load_run(run.run_id)
    br = st.fans["fan"]["branches"]
    check("that branch's step fails, naming the lost task",
          br["a1"]["status"] == "failed" and "rs-a1" in br["a1"]["error"], br["a1"])
    check("…the surviving branch re-attaches to its task, not re-spawned",
          br["b1"]["status"] == "running" and st.tasks.get("b1") == "rs-b1"
          and [l for l, _ in pool.spawned] == ["rs-a1", "rs-b1"], (br["b1"], pool.spawned))
    check("…and the run is still waiting on it", st.status == wf.RUNNING, st.status)
    pool.finish("rs-b1", "b ok")
    fresh.tick()
    st = wf.load_run(run.run_id)
    check("once it finishes the run fails at the join, 2 of 3",
          st.status == wf.FAILED and st.message.startswith("2 of 3 branches passed; a1:"),
          st.message)

    print("\nP7 · reopen re-runs only the branch that did not finish")
    before = list(calls)
    fresh.reopen(run.run_id)
    st = wf.load_run(run.run_id)
    check("the reopened run is running again with only a1 live",
          st.status == wf.RUNNING
          and {b: r_["status"] for b, r_ in st.fans["fan"]["branches"].items()}
          == {"a1": "running", "b1": "done", "c1": "done"}, st.fans["fan"]["branches"])
    check("a1, and only a1, is spawned again",
          pool.spawned[-1][0] == "rs-a1" and calls[len(before):] == ["a1"], (pool.spawned, calls))
    pool.finish("rs-a1", "a ok")
    fresh.tick()
    st = wf.load_run(run.run_id)
    check("…and the run finishes", st.status == wf.DONE, (st.status, st.message))
    check("b1, c1 and the fan step never ran again",
          calls.count("b1") == calls.count("c1") == calls.count("fan") == 1
          and calls.count("a1") == 2, calls)

    print("\nP7 · reopen from a named step inside a branch")
    calls.clear()
    failing_fan(t, "rn", "wait_all")
    pool = t.FakePool()
    r = wf.WorkflowRunner(pool=pool, outbound=t.FakeOutbound(), now=t.FakeClock())
    run = r.begin("rn")
    for b in ("a1", "b1"):
        pool.finish(f"rn-{b}", "ok")
    pool.finish("rn-v1", "no")
    r.tick()
    check("the verify branch failed the run", wf.load_run(run.run_id).status == wf.FAILED)
    r.reopen(run.run_id, from_step="v1")
    st = wf.load_run(run.run_id)
    check("reopening from v1 re-runs that branch from v1 only",
          st.fans["fan"]["branches"]["v1"]["cursor"] == "v1"
          and calls.count("a1") == 1 and pool.spawned[-1][0].startswith("rn-v1"),
          (st.fans["fan"]["branches"], pool.spawned))

    print("\nP7 · pause after this step, across branches")
    calls.clear()
    t.write_workflow("pb", start="fan", steps=[
        {"id": "fan", "kind": "tick", "next": ["a1", "b1"]},
        {"id": "a1", "kind": "job", "label": "pb-a1", "next": "a2"},
        {"id": "a2", "kind": "job", "label": "pb-a2", "next": "join"},
        {"id": "b1", "kind": "job", "label": "pb-b1", "next": "join"},
        {"id": "join", "kind": "tick"},
    ])
    pool = t.FakePool()
    r = wf.WorkflowRunner(pool=pool, outbound=t.FakeOutbound(), now=t.FakeClock())
    run = r.begin("pb")
    r.pause(run.run_id)
    pool.finish("pb-a1", "a1 ok")
    r.tick()
    st = wf.load_run(run.run_id)
    check("a branch whose step finishes holds before its next step",
          st.fans["fan"]["branches"]["a1"]["cursor"] == "a2" and "a2" not in calls
          and st.status == wf.RUNNING, (st.fans["fan"]["branches"], calls, st.status))
    pool.finish("pb-b1", "b1 ok")
    r.tick()
    st = wf.load_run(run.run_id)
    check("once none is in flight the run is paused",
          st.status == wf.PAUSED and "a2" not in calls, (st.status, calls))
    r.unpause(run.run_id)
    check("resume starts the held step", "a2" in calls and wf.load_run(run.run_id).status
          == wf.RUNNING, calls)
    pool.finish("pb-a2", "a2 ok")
    r.tick()
    check("…and the run finishes", wf.load_run(run.run_id).status == wf.DONE)

    print("\nP7 · pause now, across branches")
    calls.clear()
    three_way(t, "pnb")
    pool = t.FakePool()
    r = wf.WorkflowRunner(pool=pool, outbound=t.FakeOutbound(), now=t.FakeClock())
    run = r.begin("pnb")
    r.pause(run.run_id, now=True)
    st = wf.load_run(run.run_id)
    check("both in-flight tasks are cancelled and their branches interrupted",
          sorted(pool.cancelled) == ["pnb-a1", "pnb-b1"]
          and st.fans["fan"]["branches"]["a1"]["status"] == "interrupted"
          and st.fans["fan"]["branches"]["b1"]["status"] == "interrupted"
          and st.status == wf.PAUSED, (pool.cancelled, st.fans["fan"]["branches"]))
    r.unpause(run.run_id)
    check("resume re-runs both interrupted steps",
          calls.count("a1") == 2 and calls.count("b1") == 2, calls)
    drive(r, pool, run.run_id, wf)
    check("…and the run finishes", wf.load_run(run.run_id).status == wf.DONE,
          wf.load_run(run.run_id).status)


def test_slots(t, wf) -> None:
    calls: list[str] = []
    kinds(wf, calls)
    print("\nP8 · 5 branches, parallel_max 2")
    branches = [f"s{i}" for i in range(1, 6)]
    t.write_workflow("slots", start="fan", steps=[
        {"id": "fan", "kind": "tick", "next": branches},
        *[{"id": b, "kind": "job", "label": f"slots-{b}", "next": "join"} for b in branches],
        {"id": "join", "kind": "tick"},
    ], settings={"concurrency": {"on_busy": "skip"}, "parallel_max": 2,
                 "on_error": {"route": "notify-and-stop"}})
    pool = t.FakePool()
    r = wf.WorkflowRunner(pool=pool, outbound=t.FakeOutbound(), now=t.FakeClock())
    run = r.begin("slots")

    def alive() -> int:
        return sum(1 for rec in pool.records.values() if rec.status == "running")

    peak = alive()
    check("only two branches start", [l for l, _ in pool.spawned] == ["slots-s1", "slots-s2"],
          pool.spawned)
    order = []
    for _ in range(10):
        live = [l for l, rec in pool.records.items() if rec.status == "running"]
        if not live:
            break
        pool.finish(live[0], "ok")
        order.append(live[0])
        r.tick()
        peak = max(peak, alive())
    check("never more than two tasks alive at once", peak == 2, peak)
    check("the waiting branches start in the order the fan-out lists them",
          [l for l, _ in pool.spawned] == [f"slots-{b}" for b in branches],
          [l for l, _ in pool.spawned])
    check("…and the run finishes once all five are in",
          wf.load_run(run.run_id).status == wf.DONE and calls.count("join") == 1,
          wf.load_run(run.run_id).status)

    print("\nP8 · the default and the worker cap")
    from vori.config import CFG
    probe = wf.Run(run_id="x@1", workflow="x", definition={"settings": {}})
    check("parallel_max defaults to 3", r._parallel_max(probe) == 3, r._parallel_max(probe))
    probe.definition = {"settings": {"parallel_max": 50}}
    check("…and is never above the worker cap",
          r._parallel_max(probe) == CFG.WORKER_CAP, (r._parallel_max(probe), CFG.WORKER_CAP))


def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ["VORI_HOME"] = tmp
        os.environ.pop("VORI_WORKER", None)
        test_validator()
        import test_extensions_workflow_runner as t
        from vori.extensions import workflow_runner as wf
        wf._register_step_runners()
        test_fan_runs(t, wf)
        test_join(t, wf)
        test_restart_reopen_pause(t, wf)
        test_slots(t, wf)
    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
