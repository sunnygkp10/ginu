#!/usr/bin/env python3
"""spawn picks the repo the caller stood in when no binding names one.

Regression: every unbound code spawn asked "Which repo should this go
in?" even when `taskctl` ran inside a git repo. The caller's folder (sent
by taskctl as `cwd`, never the conversation process's own) now decides when
nothing else does, and a binding or --repo still beats it.

Run:  python scripts/test_spawn_caller_cwd.py
"""
from __future__ import annotations

import contextlib
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import placement_testkit as kit  # noqa: E402  (sets VORI_HOME first)

from vori import taskctl  # noqa: E402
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
    launch = os.path.join(kit.HOME, "launch")        # the conversation's cwd: not a repo
    os.makedirs(launch)
    kit.CFG.WORKDIR = launch
    os.chdir(launch)
    work, pool = kit.setup(scan_roots=[code])
    app = kit.git_repo(os.path.join(code, "app"))
    sub = os.path.join(app, "pkg")
    os.makedirs(sub)
    plain = os.path.join(code, "plain")
    os.makedirs(plain)

    print("caller cwd in a repo, nothing bound")
    ok, label = pool.spawn("fromcwd", "p", title="t", role="assistant", caller_cwd=sub)
    check("spawns instead of asking", ok, label)
    rec = pool.store.load(label if ok else "fromcwd")
    check("cut from the caller's repo root", real(rec.repo) == app, rec.repo)
    kit.wait_closed(pool, rec.label)

    print("caller cwd is not a repo, or is vori's own")
    ok, why = pool.spawn("plainfolder", "p", title="t", role="assistant", caller_cwd=plain)
    check("plain folder still asks", not ok and why.startswith("Which repo should this go in?"), why)
    ok, why = pool.spawn("nocwd", "p", title="t", role="assistant")
    check("no caller cwd still asks", not ok and why.startswith("Which repo should this go in?"), why)
    ok, why = pool.spawn("indesk", "p", title="t", role="assistant",
                         caller_cwd=str(paths.desk()))
    check("the desk is not a caller repo", not ok and why.startswith("Which repo"), why)

    print("bindings beat the caller")
    other = kit.git_repo(os.path.join(code, "other"))
    ok, label = pool.spawn("explicit", "p", title="t", role="assistant",
                           repo=other, caller_cwd=app)
    check("--repo wins over cwd", ok, label)
    check("...cut from --repo", real(pool.store.load(label).repo) == other)
    kit.wait_closed(pool, label)

    print("several repo artifacts")
    ok, prod = work.product_create(name="duo", artifacts=[
        {"kind": "repo", "identity": "duo-a", "name": "A"},
        {"kind": "repo", "identity": "duo-b", "name": "B"}])
    assert ok, prod
    work.map_artifact(prod, "duo-a", app)
    work.map_artifact(prod, "duo-b", other)
    third = kit.git_repo(os.path.join(code, "third"))
    ok, why = pool.spawn("amb", "p", title="t", role="assistant", product=prod,
                         caller_cwd=third)
    check("cwd outside the choices still asks which", not ok and "Which repo for" in why, why)
    ok, label = pool.spawn("tiebreak", "p", title="t", role="assistant", product=prod,
                           caller_cwd=other)
    check("cwd inside one of the choices breaks the tie", ok, label)
    check("...cut from it", real(pool.store.load(label).repo) == other)
    kit.wait_closed(pool, label)

    print("taskctl sends its own folder")
    sent = {}
    orig = taskctl.request
    taskctl.request = lambda payload: sent.update(payload) or {"ok": True, "label": "x"}
    os.chdir(sub)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            taskctl.main(["spawn", "--title", "t", "lbl", "do it"])
    finally:
        taskctl.request = orig
        os.chdir(launch)
    check("spawn payload carries the invoking folder", real(sent.get("cwd", "")) == real(sub),
          str(sent.get("cwd")))

    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
