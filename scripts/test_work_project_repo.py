#!/usr/bin/env python3
"""workspace-boundaries T4 (D2) — a project may carry its own `repo:`.

Guards:
  - set / read / clear `repo:` through project_create and project_edit
  - a path is refused as a repo identity
  - a productless project round-trips its own identity and local path,
    keyed `projects/<slug>/<identity>` in `artifact_paths`
  - an existing product-keyed map still loads unchanged
  - the `artifact_key_scheme` migration keeps a `projects/` key instead of
    dropping it as an orphan

Run:  python scripts/test_work_project_repo.py
"""
from __future__ import annotations

import os
import sys
import tempfile

os.environ["VORI_VERIFY"] = "0"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0
REPO = "git@github.com:acme/book.git"


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        from vori import work as work_mod
        from vori.storage import bootstrap, secrets
        from vori.storage.index import Index
        from vori.storage.writer import VaultWriter

        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx, content_lint=secrets.lint_content)
        work = work_mod.Work(vault=v, writer=w, index=idx)

        print("product-keyed map")
        ok, prod = work.product_create(
            name="billing", description="x",
            artifacts=[{"kind": "repo", "identity": "git@github.com:acme/billing.git"}])
        check("product created", ok, str(prod))
        work.map_artifact(prod, "git@github.com:acme/billing.git", "/tmp/billing")
        before = work.artifact_paths()

        print("set / read / clear")
        ok, slug = work.project_create(name="Book", problem="write it", repo=REPO)
        check("create with repo", ok, str(slug))
        check("repo reads back", work.project(slug)["repo"] == REPO)
        ok, _ = work.project_edit(slug=slug, repo="git@github.com:acme/other.git")
        check("edit repo", ok and work.project(slug)["repo"].endswith("other.git"))
        ok, _ = work.project_edit(slug=slug, repo="")
        check("clear repo", ok and work.project(slug)["repo"] == "")
        ok, _ = work.project_edit(slug=slug, repo="/Users/me/book")
        check("a path is refused", not ok and work.project(slug)["repo"] == "")
        ok, _ = work.project_create(name="Pathy", repo="~/x")
        check("a path is refused on create", not ok)
        ok, s2 = work.project_create(name="Plain")
        check("no repo means empty", ok and work.project(s2)["repo"] == "")

        print("productless round-trip")
        work.project_edit(slug=slug, repo=REPO)
        check("no path mapped yet", work.project_repo_path(slug) == "")
        work.map_project_repo(slug, REPO, "/tmp/book")
        check("path reads back", work.project_repo_path(slug) == "/tmp/book")
        check("keyed projects/<slug>/<identity>",
              work.artifact_paths().get(f"projects/{slug}/{REPO}") == "/tmp/book")
        check("product map untouched",
              all(work.artifact_paths().get(k) == p for k, p in before.items()))
        work.project_edit(slug=slug, repo="")
        check("clearing repo unmaps it",
              f"projects/{slug}/{REPO}" not in work.artifact_paths())

        print("key-scheme migration")
        work.project_edit(slug=slug, repo=REPO)
        work.map_project_repo(slug, REPO, "/tmp/book")
        work.migrate_identity_keys_to_composite()
        m = work.artifact_paths()
        check("projects/ key survives the one-time migration",
              m.get(f"projects/{slug}/{REPO}") == "/tmp/book", str(m))
    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
