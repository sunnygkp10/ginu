#!/usr/bin/env python3
"""storage/1 — path resolution and the git wrapper.

Guards:
  - every path resolves under one home; VORI_HOME overrides per call, not
    at import (the single-resolution-point rule, storage spec §1)
  - the git wrapper round-trips init → config → add → commit → rev-parse →
    diff-names → log against a scratch repo, and failures raise GitError
    with stderr attached, never a bare return code
  - version() parses the binary on PATH

Run:  .venv/bin/python scripts/test_storage_paths_git.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.storage import git, paths

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def test_paths() -> None:
    print("paths")
    prior = os.environ.get("VORI_HOME")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["VORI_HOME"] = tmp
            check("home honours VORI_HOME after import", paths.home() == Path(tmp))
            check("vault under home", paths.vault() == Path(tmp) / "vault")
            check("index under home", paths.index_path() == Path(tmp) / "index" / "vault.json")
            check("cache name", paths.cache("embeddings") == Path(tmp) / "cache" / "embeddings")
            check("lock file", paths.lock_file() == Path(tmp) / "vault.lock")
        # The default only shows itself with VORI_HOME absent — checked here,
        # then restored below, so nothing after this function inherits an
        # unset VORI_HOME (B9's latent footgun: this used
        # to `del` it and never put it back).
        os.environ.pop("VORI_HOME", None)
        check("default is ~/.vori", paths.home() == Path.home() / ".vori")
    finally:
        if prior is None:
            os.environ.pop("VORI_HOME", None)
        else:
            os.environ["VORI_HOME"] = prior


def test_git() -> None:
    print("git wrapper")
    v = git.version()
    check("version parses", v is not None and v >= git.MIN_VERSION, str(v))

    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "r"
        git.init(repo)
        git.config_set(repo, "user.name", "vori")
        git.config_set(repo, "user.email", "vori@local")
        git.config_set(repo, "commit.gpgsign", "false")

        (repo / "a.md").write_text("one\n")
        git.add(repo)
        h1 = git.commit(repo, "vori: initialise vault\n\nVori-Actor: vori\nVori-Reason: init")
        check("commit returns head", h1 == git.rev_parse(repo))
        check("clean after commit", git.status_porcelain(repo) == "")

        (repo / "a.md").write_text("two\n")
        (repo / "b.md").write_text("new\n")
        git.add(repo)
        h2 = git.commit(repo, "user: edit a.md\n\nVori-Actor: user")
        names = dict((p, s) for s, p in git.diff_names(repo, h1, h2))
        check("diff names", names == {"a.md": "M", "b.md": "A"}, str(names))

        out = git.log(repo, "a.md", follow=True)
        check("log follows path", out.count("\x1e") == 2, out)
        check("ancestor check", git.is_ancestor(repo, h1) and not git.is_ancestor(repo, h2, h1))
        check("fsck ok", git.fsck_ok(repo))

        # rollback helpers: dirty a tracked file + add an untracked one
        (repo / "a.md").write_text("dirty\n")
        (repo / "c.md").write_text("untracked\n")
        git.checkout_paths(repo, ["a.md"])
        git.clean_paths(repo, ["c.md"])
        check("rollback leaves clean tree", git.status_porcelain(repo) == "",
              git.status_porcelain(repo))

        try:
            git.rev_parse(repo, "does-not-exist")
            check("GitError raised", False)
        except git.GitError as e:
            check("GitError raised", "does-not-exist" in str(e))


def main() -> int:
    test_paths()
    test_git()
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
