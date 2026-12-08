#!/usr/bin/env python3
"""Step locks (workflow redesign plan §5.2, task P9, D19): a step with
`lock: <name>` starts only while it holds that name, machine-wide, in
arrival order; the lock is let go on every settle and on every end; a
lock left by a run that died is dropped by the next startup scan.

Run:  python scripts/test_workflow_locks.py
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


def events(slug: str, run_id: str) -> list[dict]:
    from vori.storage import paths as storage_paths
    p = storage_paths.logs() / "workflows" / slug / f"{run_id}.jsonl"
    return [json.loads(ln) for ln in p.read_text().splitlines() if ln.strip()]


def merge_wf(t, slug: str, lock: str = "merge:shared") -> None:
    t.write_workflow(slug, start="build", steps=[
        {"id": "build", "kind": "agent", "agent": "builder", "prompt": "build",
         "next": "merge"},
        {"id": "merge", "kind": "agent", "agent": "mechanical", "prompt": "merge",
         "lock": lock, "next": "done"},
        {"id": "done", "kind": "notify", "message": "merged"},
    ])


def live_merges(pool) -> list[str]:
    return [l for l, rec in pool.records.items() if "-merge-" in l and rec.status == "running"]


def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ["VORI_HOME"] = tmp
        os.environ.pop("VORI_WORKER", None)
        import test_extensions_workflow_runner as t
        from vori.extensions import workflow_locks as locks
        from vori.extensions import workflow_runner as wf
        from vori.extensions import workflow_validate as v

        wf._register_step_runners()
        pool = t.FakePool()
        r = wf.WorkflowRunner(pool=pool, outbound=t.FakeOutbound(), now=t.FakeClock())

        print("\ntwo runs, two workflows, one lock")
        merge_wf(t, "wa")
        merge_wf(t, "wb")
        a = r.begin("wa")
        b = r.begin("wb")
        pool.finish(f"wf-wa-build-{a.run_id}", "built a")
        pool.finish(f"wf-wb-build-{b.run_id}", "built b")
        r.tick()
        check("only one merge step starts", len(live_merges(pool)) == 1, live_merges(pool))
        holder = locks.holder("merge:shared")
        check("the lock file names who holds it",
              holder and holder["run_id"] == a.run_id and holder["step"] == "merge", holder)
        waiting = [e for e in events("wb", b.run_id) if e["ev"] == "lock_waiting"]
        check("the waiter's log says lock_waiting once, naming the holder",
              len(waiting) == 1 and waiting[0]["holder_run"] == a.run_id, waiting)
        for _ in range(3):
            r.tick()
        check("…and only once, however many beats pass",
              len([e for e in events("wb", b.run_id) if e["ev"] == "lock_waiting"]) == 1)
        pool.finish(f"wf-wa-merge-{a.run_id}", "merged a")
        r.tick()
        check("the holder settling lets the waiter in",
              live_merges(pool) == [f"wf-wb-merge-{b.run_id}"]
              and wf.load_run(a.run_id).status == wf.DONE, live_merges(pool))
        check("…its lock_released and the waiter's lock_taken are logged",
              any(e["ev"] == "lock_released" for e in events("wa", a.run_id))
              and any(e["ev"] == "lock_taken" for e in events("wb", b.run_id)))
        pool.finish(f"wf-wb-merge-{b.run_id}", "merged b")
        r.tick()
        check("once both are done the lock is free", locks.holder("merge:shared") is None
              and wf.load_run(b.run_id).status == wf.DONE)

        print("\ntwo parallel branches with one lock never overlap")
        t.write_workflow("par", start="fan", steps=[
            {"id": "fan", "kind": "notify", "message": "go", "next": ["x1", "y1"]},
            {"id": "x1", "kind": "agent", "agent": "b", "prompt": "x", "next": "xm"},
            {"id": "xm", "kind": "agent", "agent": "m", "prompt": "merge x",
             "lock": "merge:par", "next": "join"},
            {"id": "y1", "kind": "agent", "agent": "b", "prompt": "y", "next": "ym"},
            {"id": "ym", "kind": "agent", "agent": "m", "prompt": "merge y",
             "lock": "merge:par", "next": "join"},
            {"id": "join", "kind": "notify", "message": "joined"},
        ])
        run = r.begin("par")
        peak = 0
        for _ in range(12):
            live = [l for l, rec in pool.records.items()
                    if rec.status == "running" and run.run_id in l]
            merging = [l for l in live if "-xm-" in l or "-ym-" in l]
            peak = max(peak, len(merging))
            if not live:
                break
            for l in live:
                pool.finish(l, "ok")
            r.tick()
        st = wf.load_run(run.run_id)
        check("never two merge steps in flight at once", peak == 1, peak)
        check("…both merged, and the run joined and finished",
              st.status == wf.DONE and {"xm", "ym"} <= set(st.bag["steps"]), st.status)

        print("\na cancelled holder releases")
        merge_wf(t, "wc")
        merge_wf(t, "wd")
        c = r.begin("wc")
        d = r.begin("wd")
        pool.finish(f"wf-wc-build-{c.run_id}", "ok")
        pool.finish(f"wf-wd-build-{d.run_id}", "ok")
        r.tick()
        check("one holds, one waits", locks.holder("merge:shared")["run_id"] == c.run_id)
        r.cancel(c.run_id)
        check("cancel lets go of the lock", locks.holder("merge:shared") is None,
              locks.holder("merge:shared"))
        r.tick()
        check("…and the waiter takes it on the next beat",
              locks.holder("merge:shared")["run_id"] == d.run_id
              and f"wf-wd-merge-{d.run_id}" in live_merges(pool), live_merges(pool))
        r.cancel(d.run_id)

        print("\na step that fails releases")
        merge_wf(t, "we")
        e = r.begin("we")
        pool.finish(f"wf-we-build-{e.run_id}", "ok")
        r.tick()
        pool.records[f"wf-we-merge-{e.run_id}"].status = "failed"
        r.tick()
        check("the failed merge step let go, and the run failed",
              locks.holder("merge:shared") is None and wf.load_run(e.run_id).status == wf.FAILED,
              (locks.holder("merge:shared"), wf.load_run(e.run_id).status))

        print("\na failed step inside a branch lets its sibling's merge in")
        t.write_workflow("parf", start="fan", steps=[
            {"id": "fan", "kind": "notify", "message": "go", "next": ["x1", "y1"]},
            {"id": "x1", "kind": "agent", "agent": "m", "prompt": "merge x",
             "lock": "merge:parf", "next": "join"},
            {"id": "y1", "kind": "agent", "agent": "m", "prompt": "merge y",
             "lock": "merge:parf", "next": "join"},
            {"id": "join", "kind": "notify", "message": "joined"},
        ])
        pf = r.begin("parf")
        check("one branch holds, the other waits",
              len([l for l in pool.records if pf.run_id in l]) == 1)
        pool.records[f"wf-parf-x1-{pf.run_id}"].status = "failed"
        r.tick()
        check("the failed branch's lock passes to its sibling straight away",
              f"wf-parf-y1-{pf.run_id}" in pool.records
              and locks.holder("merge:parf")["step"] == "y1", locks.holder("merge:parf"))
        pool.finish(f"wf-parf-y1-{pf.run_id}", "ok")
        r.tick()
        check("…and the run then ends failed at the join, holding nothing",
              wf.load_run(pf.run_id).status == wf.FAILED and locks.holder("merge:parf") is None)

        print("\narrival order")
        for slug in ("q1", "q2", "q3"):
            merge_wf(t, slug, lock="merge:q")
        runs = [r.begin(s) for s in ("q1", "q2", "q3")]
        # They ask for the lock in the order q1, q3, q2 — not the order they
        # started, which is the order the beat visits them in.
        asked = [runs[0], runs[2], runs[1]]
        for run_ in asked:
            slug = run_.run_id.split("@")[0]
            pool.finish(f"wf-{slug}-build-{run_.run_id}", "ok")
            r.tick()
        got = []
        for _ in range(8):                 # a freed lock is taken on the next beat
            h = locks.holder("merge:q")
            if h:
                got.append(h["run_id"])
                slug = h["run_id"].split("@")[0]
                pool.finish(f"wf-{slug}-merge-{h['run_id']}", "ok")
            r.tick()
        check("waiters take the lock in the order they asked, not the order they started",
              got == [x.run_id for x in asked], got)

        print("\na crashed run's lock is dropped by the startup scan")
        merge_wf(t, "wg")
        g = r.begin("wg")
        pool.finish(f"wf-wg-build-{g.run_id}", "ok")
        locks.acquire("merge:shared", "ghost@1", "merge", now=1.0)  # a run that died holding it
        r.tick()
        check("the live run waits behind the dead one",
              locks.holder("merge:shared")["run_id"] == "ghost@1"
              and live_merges(pool) == [], live_merges(pool))
        fresh = wf.WorkflowRunner(pool=pool, outbound=t.FakeOutbound(), now=t.FakeClock())
        fresh.adopt()
        fresh.tick()
        check("a new runner's startup scan drops it, and the live run proceeds",
              locks.holder("merge:shared")["run_id"] == g.run_id
              and f"wf-wg-merge-{g.run_id}" in live_merges(pool),
              (locks.holder("merge:shared"), live_merges(pool)))
        fresh.cancel(g.run_id)

        print("\na run that died inside its locked step is not re-run")
        merge_wf(t, "wh")
        h = r.begin("wh")
        pool.finish(f"wf-wh-build-{h.run_id}", "ok")
        real = wf._step_runners["agent"]

        class Death(BaseException):
            pass

        def dies(ctx):
            if ctx.raw_step.get("id") == "merge":
                raise Death()
            return real(ctx)
        wf.register_step_runner("agent", dies)
        try:
            r.tick()
        except Death:
            pass
        finally:
            wf.register_step_runner("agent", real)
        fresh = wf.WorkflowRunner(pool=pool, outbound=t.FakeOutbound(), now=t.FakeClock())
        fresh.adopt()
        st = wf.load_run(h.run_id)
        check("its step fails as unknowable rather than running again",
              st.status == wf.FAILED and "unknowable" in st.error
              and f"wf-wh-merge-{h.run_id}" not in pool.records, (st.status, st.error))
        check("…and its lock is let go", locks.holder("merge:shared") is None,
              locks.holder("merge:shared"))

        print("\nthe field")
        env = {"slug": "x", "start": "a", "steps": [
            {"id": "a", "kind": "notify", "message": "m", "lock": "has space"}]}
        check("a lock that is not a name is refused",
              any("step `a`.lock" in p for p in v.validate(env).problems), v.validate(env).problems)
        env["steps"][0]["lock"] = "merge:ds-build"
        check("a plain name is accepted", v.validate(env).clean, v.validate(env).all_messages())

    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
