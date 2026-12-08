#!/usr/bin/env python3
"""workspace-boundaries T5 — `placement.resolve()`, the pure resolver.

One table, every binding shape (design §2.3):
  - explicit `--repo` / `--store`, and a bad `--store` value refuses
  - project repo beats product repo (B2); product-only (B3)
  - a product with several repos and no project choice asks which
  - role default: READ_ONLY → desk with the linked clone as reference,
    anything else with nothing linked → C2's ask
  - a linked repo with no clone here refuses "not on this machine" (B7)
  - the active stream / active project does not bind (D1)
  - productless project with its own `repo:` (D2)
and, across every row: no answer is under the vault or the cwd, and the
resolver creates nothing in the cwd.

Run:  python scripts/test_placement.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile

os.environ["VORI_VERIFY"] = "0"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def git_repo(path: str, remote: str = "") -> str:
    os.makedirs(path, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main", path], check=True)
    if remote:
        subprocess.run(["git", "-C", path, "remote", "add", "origin", remote], check=True)
    return os.path.realpath(path)


def under(path: str, root: str) -> bool:
    p, r = os.path.realpath(path), os.path.realpath(root)
    return p == r or p.startswith(r + os.sep)


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        home = os.path.join(tmp, "home")
        code = os.path.join(tmp, "code")
        os.environ["VORI_HOME"] = home
        from vori import placement, roles
        from vori import work as work_mod
        from vori.storage import bootstrap, paths, secrets
        from vori.storage.index import Index
        from vori.storage.writer import VaultWriter

        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx, content_lint=secrets.lint_content)
        work = work_mod.Work(vault=v, writer=w, index=idx, scan_roots=[code])
        desk = str(paths.desk())

        a = git_repo(os.path.join(code, "a"))
        b = git_repo(os.path.join(code, "b"))
        c = git_repo(os.path.join(code, "c"))
        remote = git_repo(os.path.join(code, "remote-one"), "git@github.com:acme/remote-one.git")
        book = git_repo(os.path.join(code, "book"))
        launch = git_repo(os.path.join(tmp, "launch"))   # the "cwd" vori was started from
        plain = os.path.join(tmp, "plain")
        os.makedirs(plain)

        # one-repo product, mapped
        ok, solo = work.product_create(name="solo", artifacts=[
            {"kind": "repo", "identity": "repo-a", "name": "Alpha"}])
        assert ok, solo
        work.map_artifact(solo, "repo-a", a)
        ok, p_solo = work.project_create(name="solo work", product=solo)
        assert ok, p_solo
        # two-repo product; one project points at B, one says nothing
        ok, duo = work.product_create(name="duo", artifacts=[
            {"kind": "repo", "identity": "repo-a2", "name": "Alpha2"},
            {"kind": "repo", "identity": "repo-b", "name": "Beta"}])
        assert ok, duo
        work.map_artifact(duo, "repo-a2", a)
        work.map_artifact(duo, "repo-b", b)
        ok, p_b = work.project_create(name="beta work", product=duo, repo="repo-b")
        assert ok, p_b
        ok, p_amb = work.project_create(name="ambiguous", product=duo)
        assert ok, p_amb
        # product with a repo linked but not cloned on this machine
        ok, gone = work.product_create(name="gone", artifacts=[
            {"kind": "repo", "identity": "git@github.com:acme/nowhere.git", "name": "Nowhere"}])
        assert ok, gone
        ok, p_gone = work.project_create(name="gone work", product=gone)
        assert ok, p_gone
        # product whose repo is only findable by its remote (match_remotes)
        ok, far = work.product_create(name="far", artifacts=[
            {"kind": "repo", "identity": "git@github.com:acme/remote-one.git"}])
        assert ok, far
        # creation already maps a remote it can find; unmap it so the
        # resolver itself has to find it and write it back
        work.map_artifact(far, "git@github.com:acme/remote-one.git", "")
        # product with no repo; productless projects with and without repo:
        ok, bare = work.product_create(name="bare")
        assert ok, bare
        ok, p_book = work.project_create(name="book", repo="book-id")
        assert ok, p_book
        work.map_project_repo(p_book, "book-id", book)
        ok, p_none = work.project_create(name="loose project")
        assert ok, p_none
        # a mapping that points INTO the vault must never be honoured
        ok, bad = work.product_create(name="bad", artifacts=[
            {"kind": "repo", "identity": "memory"}])
        assert ok, bad
        work.map_artifact(bad, "memory", str(paths.vault()))

        # D1: an active project and an active stream exist, and bind nothing
        work.set_active(p_solo)
        work.set_active_stream("some-stream")

        CODE, RO = roles.CODE, roles.READ_ONLY
        # (name, kwargs, expected: store, repo, scope, source, reference, ask?, refusal-substring)
        cases = [
            ("explicit --repo", dict(mandate=CODE, explicit_repo=c),
             dict(store="repo", repo=c, source="explicit")),
            ("explicit --repo inside a repo resolves to its root",
             dict(mandate=CODE, explicit_repo=os.path.join(c, ".")),
             dict(store="repo", repo=c)),
            ("explicit --repo records a mapped identity",
             dict(mandate=CODE, explicit_repo=a),
             dict(store="repo", repo=a, identity_in=("repo-a", "repo-a2"))),
            ("explicit --repo not a git repo refuses",
             dict(mandate=CODE, explicit_repo=plain), dict(refusal="not a git repository")),
            ("explicit --repo into the vault refuses",
             dict(mandate=CODE, explicit_repo=str(paths.vault())), dict(refusal="memory")),
            ("bad --store refuses", dict(mandate=CODE, explicit_store="cloud"),
             dict(refusal="--store must be repo or desk")),
            ("--repo with --store desk refuses",
             dict(mandate=CODE, explicit_repo=c, explicit_store="desk"),
             dict(refusal="contradict")),
            ("builder --store desk on a linked project",
             dict(mandate=CODE, explicit_store="desk", project=p_solo),
             dict(store="desk", repo=desk, scope=f"projects/{p_solo}",
                  source="explicit", reference=a)),
            ("planner --store repo on a linked project",
             dict(mandate=RO, explicit_store="repo", project=p_solo),
             dict(store="repo", repo=a, source="explicit")),
            ("planner --store repo with nothing linked asks",
             dict(mandate=RO, explicit_store="repo", project=p_none),
             dict(ask=placement.ASK_WHICH_REPO)),
            ("project repo beats product repo (B2)",
             dict(mandate=CODE, project=p_b),
             dict(store="repo", repo=b, source="project", identity="repo-b", display="Beta")),
            ("product-only project (B3 via project)",
             dict(mandate=CODE, project=p_solo),
             dict(store="repo", repo=a, source="product", identity="repo-a", display="Alpha")),
            ("--product with no project (B3)",
             dict(mandate=CODE, product=solo),
             dict(store="repo", repo=a, source="product")),
            ("tests mandate is code-changing",
             dict(mandate=roles.TESTS, project=p_solo), dict(store="repo", repo=a)),
            ("ambiguous multi-repo product asks which",
             dict(mandate=CODE, project=p_amb), dict(ask="Which repo for")),
            ("ambiguous --product asks which",
             dict(mandate=CODE, product=duo), dict(ask="Alpha2 or Beta")),
            ("read-only on a linked project → desk with reference (B4)",
             dict(mandate=RO, project=p_b),
             dict(store="desk", repo=desk, scope=f"projects/{p_b}", source="role",
                  reference=b)),
            ("read-only on a product → products/<slug> scope",
             dict(mandate=RO, product=solo),
             dict(store="desk", scope=f"products/{solo}", reference=a)),
            ("read-only unbound → desk loose (C1)",
             dict(mandate=RO), dict(store="desk", repo=desk, scope="loose", source="role")),
            ("read-only on a not-cloned link → desk, no reference",
             dict(mandate=RO, project=p_gone),
             dict(store="desk", reference="")),
            ("roleless unbound is CODE → asks (C3)",
             dict(mandate=""), dict(ask=placement.ASK_WHICH_REPO)),
            ("builder on a project with nothing linked asks (C2)",
             dict(mandate=CODE, project=p_none), dict(ask=placement.ASK_WHICH_REPO)),
            ("builder on a repo-less product asks",
             dict(mandate=CODE, product=bare), dict(ask=placement.ASK_WHICH_REPO)),
            ("linked but not on this machine refuses (B7)",
             dict(mandate=CODE, project=p_gone), dict(refusal="but not on this machine")),
            ("match_remotes finds the clone",
             dict(mandate=CODE, product=far), dict(store="repo", repo=remote)),
            ("productless project with its own repo (D2)",
             dict(mandate=CODE, project=p_book),
             dict(store="repo", repo=book, source="project", identity="book-id",
                  display="book")),
            ("a link mapped into the vault refuses (H3)",
             dict(mandate=CODE, product=bad), dict(refusal="memory")),
            ("unknown project refuses", dict(mandate=CODE, project="nope"),
             dict(refusal="no project called")),
            ("unknown product refuses", dict(mandate=CODE, product="nope"),
             dict(refusal="no product called")),
        ]

        cwd_before = sorted(os.listdir(launch))
        os.chdir(launch)
        try:
            for name, kw, exp in cases:
                print(name)
                got = placement.resolve(work=work, **kw)
                if "refusal" in exp:
                    check("refuses", exp["refusal"] in got.refusal, repr(got))
                    check("refusal carries no placement", not got.store and not got.repo, repr(got))
                    continue
                if "ask" in exp:
                    check("asks", got.ask.startswith(exp["ask"]) or exp["ask"] in got.ask,
                          repr(got))
                    check("ask carries no placement", not got.store and not got.repo
                          and not got.refusal, repr(got))
                    continue
                check("no refusal or ask", not got.refusal and not got.ask, repr(got))
                for field, attr in (("store", "store"), ("repo", "repo"), ("scope", "scope"),
                                    ("source", "source"), ("reference", "reference_repo"),
                                    ("identity", "repo_identity"), ("display", "display")):
                    if field in exp:
                        want, have = exp[field], getattr(got, attr)
                        if field in ("repo", "reference") and want:
                            want, have = os.path.realpath(want), os.path.realpath(have)
                        check(f"{field} == {exp[field]!r}", have == want, repr(got))
                if "identity_in" in exp:
                    check("identity recorded", got.repo_identity in exp["identity_in"], repr(got))
                if got.store == "repo":
                    check("repo store has no scope", got.scope == "" and got.workdir_rel == "")
                if got.store == "desk":
                    check("desk workdir is the scope", got.workdir_rel == got.scope)
                # H3 and E5, on every row that placed anything
                for p in (got.repo, got.reference_repo):
                    if p:
                        check("never under the vault", not under(p, str(paths.vault())), p)
                        check("never the launch folder", not under(p, launch), p)
        finally:
            os.chdir(tmp)

        print("purity")
        check("the launch folder is untouched", sorted(os.listdir(launch)) == cwd_before)
        check("a match_remotes hit is written back to the map",
              os.path.realpath(work.artifact_paths().get(
                  f"{far}/git@github.com:acme/remote-one.git", "")) == remote)
        import ast
        tree = ast.parse(open(placement.__file__, encoding="utf-8").read())
        names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)} | \
            {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        check("no cwd / CFG.WORKDIR reads in code",
              not names & {"getcwd", "getcwdb", "CFG", "WORKDIR", "chdir"}, str(names & {"getcwd", "CFG"}))

    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
