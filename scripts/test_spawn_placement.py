#!/usr/bin/env python3
"""workspace-boundaries T7 — `spawn` calls the resolver; `taskctl` flags.

Guards:
  - B8: one project bound through every door — direct spawn (its task
    line), queue → run_queued, a workflow step, a trigger — gives the same
    `repo`, written as a fact at spawn with the rest of the placement
  - E5: launched from a folder that is not a repo, a linked builder is cut
    from its project's repo, an unbound builder is refused with C2's
    question, a read-only lane goes to the desk — and the launch folder is
    untouched, no `.git` made in it
  - the resolver runs at `run_queued` time, against the links as they are
  - `--repo`, `--store desk`, `--product` reach the record; a bad `--store`
    is a clean error from taskctl (exit 2) and from the pool
  - `_note_repo` confirms and logs; it never overwrites a spawn fact
  - no launch-folder read is left in the spawn path

Run:  python scripts/test_spawn_placement.py
"""
from __future__ import annotations

import ast
import contextlib
import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import placement_testkit as kit  # noqa: E402  (sets VORI_HOME first)

from vori import delivery, taskctl, tasks, workers  # noqa: E402
from vori.extensions import trigger_action, workflow_step_agent  # noqa: E402
from vori.storage import paths  # noqa: E402

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def real(p: str) -> str:
    return os.path.realpath(p) if p else ""


def main() -> int:
    code = os.path.join(kit.HOME, "code")
    launch = os.path.join(kit.HOME, "launch")        # NOT a repo
    os.makedirs(launch)
    kit.CFG.WORKDIR = launch
    os.chdir(launch)
    work, pool = kit.setup(scan_roots=[code])

    app = kit.git_repo(os.path.join(code, "app"))
    other = kit.git_repo(os.path.join(code, "other"))
    ok, prod = work.product_create(name="shop", artifacts=[
        {"kind": "repo", "identity": "shop-app", "name": "Shop App"}])
    assert ok, prod
    work.map_artifact(prod, "shop-app", app)
    ok, proj = work.project_create(name="checkout", product=prod)
    assert ok, proj
    work.section_write(scope=f"projects/{proj}", file="tasks.md",
                       content="# Tasks\n\n- [ ] Fix the cart\n- [ ] Queue the cart\n")

    print("B8: every door, one answer")
    recs = {}
    ok, label = pool.spawn("direct", "p", title="Fix the cart", role="assistant",
                           project=proj)
    check("direct spawn bound to a line", ok, label)
    recs["spawn"] = pool.store.load(label)
    ok, label = pool.queue_task("queued", "p", title="Queue the cart",
                                executor="assistant", project=proj)
    check("queued", ok, label)
    ran, why = pool.run_queued(label)
    check("run_queued", ran, why)
    recs["queue"] = pool.store.load(label)
    res = workflow_step_agent.run_agent_step(
        {"id": "s", "kind": "agent", "agent": "assistant", "prompt": "p", "project": proj},
        workflow_slug="wf", run_id="r", pool=pool)
    recs["workflow"] = pool.store.load(res.label)
    out = trigger_action.run_task_action(
        {"kind": "task", "agent": "assistant", "brief": "b", "project": proj,
         "act_now": True}, trigger_slug="t", depth=0, pool=pool)
    check("trigger spawned", out.get("spawned"), str(out))
    recs["trigger"] = pool.store.load(out["label"])
    for door, rec in recs.items():
        check(f"{door}: repo is the project's repo", real(rec.repo) == app, rec.repo)
        check(f"{door}: worktree cut from it",
              real(delivery.repo_root_of(rec.worktree_path)) == app, rec.worktree_path)
        check(f"{door}: placement facts", rec.store == "repo"
              and rec.store_source == "product" and rec.repo_identity == "shop-app"
              and rec.repo_display == "Shop App" and rec.scope == ""
              and rec.workdir_rel == "", str((rec.store, rec.store_source,
                                              rec.repo_identity, rec.repo_display)))
        check(f"{door}: base is the repo's branch", rec.base_branch == "main"
              and bool(rec.base_commit), f"{rec.base_branch} {rec.base_commit}")
    for rec in recs.values():
        kit.wait_closed(pool, rec.label)

    print("E5: a non-repo launch folder")
    before = sorted(os.listdir(launch))
    ok, why = pool.spawn("loose-build", "fix the thing", title="t", role="assistant")
    check("unbound builder asks C2's question",
          not ok and why.startswith("Which repo should this go in?"), why)
    rec = pool.store.load("loose-build")
    check("...and reserved nothing", rec is not None and not rec.worktree_path
          and not rec.pid and pool.get("loose-build") is None
          and not os.path.exists(os.path.join(workers.WORKTREE_ROOT, "loose-build")))
    ok, label = pool.spawn("look", "read things", title="t", role="analyst")
    check("read-only unbound runs", ok, label)
    rec = pool.store.load(label)
    check("...on the desk, loose scope", rec.store == "desk" and rec.scope == "loose"
          and real(rec.repo) == real(str(paths.desk())), f"{rec.store} {rec.scope} {rec.repo}")
    check("...its workspace is the scope folder",
          pool.get(label)._workspace() == os.path.join(rec.worktree_path, "loose"),
          pool.get(label)._workspace())
    kit.wait_closed(pool, label)
    ok, label = pool.spawn("plan", "plan it", title="t", role="analyst", project=proj,
                           task_line_id="")
    check("read-only on a project needs a line (unchanged door)", not ok, label)
    out = trigger_action.run_task_action(
        {"kind": "task", "agent": "analyst", "brief": "b", "project": proj,
         "act_now": True}, trigger_slug="t2", depth=0, pool=pool)
    rec = pool.store.load(out["label"])
    check("read-only bound to a project → desk with the repo as reference",
          rec.store == "desk" and rec.scope == f"projects/{proj}"
          and real(rec.reference_repo) == app, f"{rec.store} {rec.scope} {rec.reference_repo}")
    kit.wait_closed(pool, rec.label)
    check("the launch folder is untouched", sorted(os.listdir(launch)) == before)
    check("...and has no .git", not os.path.exists(os.path.join(launch, ".git")))

    print("streams: explicit binds, active does not (D1)")
    from vori import streams as streams_mod
    st = streams_mod.Stream(name="cart work", slug="cart-work", kind="project",
                            project=proj, state="owned", owned_at=1.0,
                            parked_at=0.0, body="")
    streams_mod.write(st, work.writer, actor="test", reason="fixture")
    work.set_active_stream("cart-work")
    ok, why = pool.spawn("ambient", "p", title="t", role="assistant")
    check("the active stream's project binds nothing", not ok and "Which repo" in why, why)
    ok, label = pool.spawn("streamed", "p", title="t", role="assistant", stream="cart work")
    rec = pool.store.load(label) if ok else None
    check("an explicit --stream binds its project's repo",
          ok and real(rec.repo) == app, label)
    if ok:
        kit.wait_closed(pool, label)
    work.set_active_stream("")

    print("explicit flags")
    ok, label = pool.spawn("by-path", "p", title="t", role="assistant", repo=other)
    rec = pool.store.load(label)
    check("--repo cuts from that repo", ok and real(rec.repo) == other
          and rec.store_source == "explicit", f"{ok} {label}")
    kit.wait_closed(pool, label)
    ok, label = pool.spawn("spike", "p", title="t", role="assistant", store="desk")
    rec = pool.store.load(label)
    check("--store desk on a builder", ok and rec.store == "desk"
          and rec.store_source == "explicit", f"{ok} {label}")
    kit.wait_closed(pool, label)
    ok, label = pool.spawn("prod", "p", title="t", role="assistant", product=prod)
    rec = pool.store.load(label)
    check("--product binds the product's repo", ok and real(rec.repo) == app
          and rec.place_product == prod, f"{ok} {label}")
    kit.wait_closed(pool, label)
    ok, why = pool.spawn("bad", "p", title="t", role="assistant", store="cloud")
    check("bad store from the pool is refused", not ok and "--store" in why, why)
    ok, why = pool.queue_task("badq", "p", title="t", executor="assistant", store="cloud")
    check("bad store at queue time is refused", not ok and "--store" in why, why)

    print("resolved at run time")
    ok, later = work.project_create(name="later")
    ok, label = pool.queue_task("waits", "p", title="t", executor="assistant",
                                place_project=later)
    check("queued with nothing linked (queue does not resolve)", ok, label)
    work.project_edit(slug=later, repo="other-id")
    work.map_project_repo(later, "other-id", other)
    ran, why = pool.run_queued(label)
    rec = pool.store.load(label)
    check("after linking, run_queued uses the new link",
          ran and real(rec.repo) == other and rec.store_source == "project", why)
    kit.wait_closed(pool, label)
    ok, label = pool.queue_task("prodq", "p", title="t", executor="assistant",
                                product=prod, store="repo")
    ran, why = pool.run_queued(label)
    rec = pool.store.load(label)
    check("queued --product/--store are inputs used at run time",
          ran and real(rec.repo) == app and rec.place_store == "repo", why)
    kit.wait_closed(pool, label)

    print("taskctl flags")
    sent = []
    real_request = taskctl.request
    taskctl.request = lambda payload, *a, **k: (sent.append(payload), {"ok": True, "label": "x"})[1]
    try:
        os.chdir(code)
        with contextlib.redirect_stdout(io.StringIO()):
            rc = taskctl.main(["spawn", "--title", "t", "--store", "desk", "--repo", "app",
                               "--product", prod, "lbl", "do", "it"])
        check("spawn flags parse", rc == 0 and sent and sent[-1].get("store") == "desk"
              and sent[-1].get("product") == prod, str(sent[-1:]))
        check("--repo is made absolute against the caller's folder",
              real(sent[-1].get("repo", "")) == real(os.path.join(code, "app")), str(sent[-1:]))
        with contextlib.redirect_stdout(io.StringIO()):
            rc = taskctl.main(["queue", "--title", "t", "--repo", "~/x", "--product", "p",
                               "lbl", "brief"])
        check("queue flags parse", rc == 0 and sent[-1].get("repo") == os.path.expanduser("~/x")
              and sent[-1].get("product") == "p", str(sent[-1:]))
        for verb in ("spawn", "queue"):
            n = len(sent)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = taskctl.main([verb, "--title", "t", "--store", "cloud", "lbl", "x"])
            reply = json.loads(buf.getvalue().strip().splitlines()[-1])
            check(f"{verb}: bad --store exits 2 with a clean error",
                  rc == 2 and reply == {"ok": False, "error":
                                        f"{verb} --store must be repo or desk, not 'cloud'"}
                  and len(sent) == n, f"{rc} {reply}")
    finally:
        taskctl.request = real_request
        os.chdir(launch)

    print("_note_repo confirms, never overwrites")
    rec = tasks.TaskRecord(label="n", worktree_path=recs["spawn"].worktree_path,
                           repo=other, store="repo")
    if os.path.isdir(rec.worktree_path):
        workers._note_repo(rec)
        check("a spawn fact survives a disagreeing harvest", real(rec.repo) == other, rec.repo)
        legacy = tasks.TaskRecord(label="o", worktree_path=rec.worktree_path, repo=launch)
        workers._note_repo(legacy)
        check("a pre-placement guess is still corrected", real(legacy.repo) == app, legacy.repo)
    else:
        check("worktree still there to ask", False, rec.worktree_path)

    print("no launch-folder read in the spawn path")
    tree = ast.parse(open(workers.__file__, encoding="utf-8").read())
    fns = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    for name in ("spawn", "_make_worktree", "worktree_report", "worktree_sweep",
                 "queue_task", "run_queued", "_stamp_placement", "_lane_dir"):
        attrs = {n.attr for n in ast.walk(fns[name]) if isinstance(n, ast.Attribute)}
        check(f"{name} reads no WORKDIR/getcwd", not attrs & {"WORKDIR", "getcwd"},
              str(attrs & {"WORKDIR", "getcwd"}))

    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
