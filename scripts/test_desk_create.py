#!/usr/bin/env python3
"""workspace-boundaries T1 — `paths.desk()` and `desk.ensure()`.

Guards: a first call creates desk/.git with README/.gitignore/.gitattributes
and one `desk: create` commit by repo-local user vori (no global gitconfig
needed); a second call is a no-op; git off PATH raises DeskUnavailable.

Run:  python scripts/test_desk_create.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def git(root: Path, *a: str) -> str:
    return subprocess.run(["git", "-C", str(root), *a], capture_output=True,
                          text=True, check=True).stdout.strip()


def main() -> int:
    tmp = tempfile.TemporaryDirectory()
    t = Path(tmp.name)
    (t / "home").mkdir()
    for k in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
        os.environ[k] = os.devnull
    os.environ["HOME"] = str(t / "home")
    os.environ["VORI_HOME"] = str(t / "vori")

    from vori import desk
    from vori.storage import paths

    print("desk.ensure()")
    check("paths.desk() is home()/desk", paths.desk() == t / "vori" / "desk")
    root = desk.ensure()
    check("returns the desk path", root == paths.desk())
    check("desk/.git exists", (root / ".git").exists())
    for f in ("README.md", ".gitignore", ".gitattributes"):
        check(f"{f} written", (root / f).is_file())
    check(".gitattributes is '* -text'", (root / ".gitattributes").read_text().strip() == "* -text")
    check("one commit 'desk: create'", git(root, "log", "--format=%s") == "desk: create")
    check("no identity written to the desk's config",
          subprocess.run(["git", "-C", str(root), "config", "--local", "user.name"],
                         capture_output=True).returncode != 0)
    check("branch is main", git(root, "rev-parse", "--abbrev-ref", "HEAD") == "main")
    head = git(root, "rev-parse", "HEAD")
    desk.ensure()
    check("second call is idempotent", git(root, "rev-parse", "HEAD") == head
          and git(root, "rev-list", "--count", "HEAD") == "1")

    print("desk.ensure() without git")
    old = os.environ["PATH"]
    os.environ["PATH"] = str(t / "empty")
    try:
        for label, p in (("fresh desk", t / "vori2"), ("existing desk", t / "vori")):
            os.environ["VORI_HOME"] = str(p)
            try:
                desk.ensure()
                check(f"git off PATH raises DeskUnavailable ({label})", False, "no raise")
            except desk.DeskUnavailable:
                check(f"git off PATH raises DeskUnavailable ({label})", True)
    finally:
        os.environ["PATH"] = old

    print(f"\n{'FAILED' if FAILED else 'all ok'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
