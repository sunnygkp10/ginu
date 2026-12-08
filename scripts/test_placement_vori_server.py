#!/usr/bin/env python3
"""workspace-boundaries T24 — the vori product with two repo artifacts.

Mirrors the live Work data shape on a throwaway store (never the live one):
product `vori` carries `ginu` (a named artifact, mapped) and
`vori-server` (identified by its remote URL, mapped). Proves:
  - a project with `repo: <vori-server remote>` (server-platform) resolves to vori-server
  - a project with `repo: <ginu remote>` resolves to ginu
  - a vori project with NO `repo:` is not guessed — it asks which repo (why T24 sets it everywhere)

Run:  python scripts/test_placement_vori_server.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile

os.environ["VORI_VERIFY"] = "0"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0
VM_REMOTE = "https://github.com/example/vori.git"
VS_REMOTE = "https://github.com/example/vori-server.git"


def check(name: str, ok: bool, detail: str = "") -> None:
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
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = os.path.join(tmp, "home")
        code = os.path.join(tmp, "code")
        from vori import placement, roles
        from vori import work as work_mod
        from vori.storage import bootstrap, secrets
        from vori.storage.index import Index
        from vori.storage.writer import VaultWriter

        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx, content_lint=secrets.lint_content)
        work = work_mod.Work(vault=v, writer=w, index=idx, scan_roots=[])

        vm = git_repo(os.path.join(code, "ginu"), VM_REMOTE)
        vs = git_repo(os.path.join(code, "vori-server"), VS_REMOTE)

        ok, prod = work.product_create(name="vori", artifacts=[
            {"kind": "repo", "identity": "ginu"}])
        assert ok, prod
        work.map_artifact(prod, "ginu", vm)
        ok, why = work.artifact_add(product=prod, kind="repo", identity=VS_REMOTE, path=vs)
        assert ok, why
        for name in ("server-platform", "website", "unbound"):
            ok, slug = work.project_create(name=name, product=prod)
            assert ok, slug
        ok, why = work.project_edit(slug="server-platform", repo=VS_REMOTE)
        assert ok, why
        ok, why = work.project_edit(slug="website", repo=VM_REMOTE)
        assert ok, why
        # the clone for ginu's remote is found by match_remotes
        work.scan_roots = [code]

        def place(project: str):
            return placement.resolve(mandate=roles.CODE, project=project, work=work)

        p = place("server-platform")
        check("server-platform -> vori-server", p.store == "repo" and os.path.realpath(p.repo) == vs
              and p.source == "project" and p.repo_identity == VS_REMOTE, repr(p))
        p = place("website")
        check("another vori project -> ginu", p.store == "repo" and os.path.realpath(p.repo) == vm
              and p.source == "project", repr(p))
        p = place("unbound")
        check("a vori project with no repo: asks, never guesses",
              not p.repo and p.ask.startswith("Which repo for"), repr(p))

    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
