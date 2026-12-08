#!/usr/bin/env python3
"""Save-time check that an agent/skill step can be placed in a repo.

A worker-mode step runs in a repo and a workflow cannot answer "which
repo?". With no `project`, or a project under a product with two repos and
none chosen, the run used to fail on its first step. Now the save says so.

Run:  python scripts/test_workflow_agent_step_placement.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0
A = "https://github.com/acme/api.git"
B = "https://github.com/acme/web.git"


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def git_repo(path: str, remote: str) -> str:
    os.makedirs(path, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main", path], check=True)
    subprocess.run(["git", "-C", path, "remote", "add", "origin", remote], check=True)
    return os.path.realpath(path)


def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ["VORI_HOME"] = os.path.join(tmp, "home")
        from vori import work as work_mod
        from vori.extensions import workflow_step_agent as sa
        from vori.storage import bootstrap, secrets
        from vori.storage.index import Index
        from vori.storage.writer import VaultWriter

        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx, content_lint=secrets.lint_content)
        work = work_mod.Work(vault=v, writer=w, index=idx, scan_roots=[])
        work_mod.set_current(work)

        api = git_repo(os.path.join(tmp, "code", "api"), A)
        web = git_repo(os.path.join(tmp, "code", "web"), B)
        ok, two = work.product_create(name="two", artifacts=[])
        assert ok, two
        for ident, path in ((A, api), (B, web)):
            ok, why = work.artifact_add(product=two, kind="repo", identity=ident, path=path)
            assert ok, why
        ok, one = work.product_create(name="one", artifacts=[])
        ok, why = work.artifact_add(product=one, kind="repo", identity=A, path=api)
        assert ok, why
        for name, prod in (("ambiguous", two), ("bound", two), ("single", one)):
            ok, slug = work.project_create(name=name, product=prod)
            assert ok, slug
        ok, why = work.project_edit(slug="bound", repo=B)
        assert ok, why
        work.scan_roots = [os.path.join(tmp, "code")]

        def check_step(step: dict) -> tuple[list[str], list[str]]:
            return sa._check_placement({"id": "s", "kind": "agent", "prompt": "x", **step},
                                       "step `s`")

        print("\nthe two failures, caught at save")
        errs, _ = check_step({})
        check("no project is an error naming the fix",
              len(errs) == 1 and "no project" in errs[0] and "project-edit" in errs[0]
              and "--repo" in errs[0], errs)
        errs, _ = check_step({"project": "ambiguous"})
        check("a project under a two-repo product is an error naming both repos",
              len(errs) == 1 and "more than one repo" in errs[0] and "project-edit" in errs[0],
              errs)

        print("\nwhat must still pass")
        check("a project bound to a repo passes", check_step({"project": "bound"}) == ([], []))
        check("a project under a one-repo product passes",
              check_step({"project": "single"}) == ([], []))
        check("inline mode needs no repo", check_step({"mode": "inline"}) == ([], []))
        check("a templated project is left to run time",
              check_step({"project": "{{inputs.p}}"}) == ([], []))

        print("\nthe save path runs it")
        from vori.extensions import workflow_validate as wv
        sa.register()
        for kind in ("agent", "skill"):
            check(f"the {kind} kind's validators include the placement check",
                  sa._check_step in wv.step_validators(kind), kind)
        work_mod.set_current(None)
        check("no vault, nothing to check against", check_step({}) == ([], []))
    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
