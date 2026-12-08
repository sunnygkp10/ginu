#!/usr/bin/env python3
"""workspace-boundaries T22 — `taskctl desk migrate`.

Temp-home fixture only. Guards: the dry run prints the src → dst mapping and
writes nothing; apply gives exactly one commit while the originals stay;
retire refuses (removing nothing) when a twin is missing or differs, and
removes the sources once every twin is byte-identical; docs/ is refused.

Run:  python scripts/test_desk_migrate.py
"""
from __future__ import annotations

import contextlib
import io
import json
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


def verb(*args: str) -> tuple[int, dict]:
    from vori import taskctl
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = taskctl.main(["desk", *args])
    return rc, json.loads(buf.getvalue())


def main() -> int:
    tmp = tempfile.TemporaryDirectory()
    t = Path(tmp.name)
    for k in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
        os.environ[k] = os.devnull
    os.environ["HOME"] = str(t)
    os.environ["VORI_HOME"] = str(t / "vori")

    from vori import desk
    from vori.storage import paths

    home = paths.home()
    notes = home / "notes"
    (paths.vault() / "projects" / "alpha").mkdir(parents=True)
    (paths.vault() / "projects" / "alpha" / "project.md").write_text("---\n---\n")
    notes.mkdir(parents=True)
    (notes / "alpha-plan.md").write_text("plan\n")
    (notes / "random.md").write_bytes(b"loose\r\n")
    (notes / "evidence").mkdir()
    (notes / "evidence" / "a.txt").write_text("a")
    (notes / "evidence" / "sub").mkdir()
    (notes / "evidence" / "sub" / "b.txt").write_text("b")
    (notes / "session.md").write_text("runtime")
    (notes / "session.md.1.tmp").write_text("stray")
    desk_dir = paths.desk()

    print("dry run")
    rc, r = verb("migrate")
    got = {Path(m["src"]).name: m["dst"] for m in r["mapping"]}
    check("exit 0, not applied", rc == 0 and r["applied"] is False)
    check("slug in name → projects/<slug>/imported",
          got.get("alpha-plan.md") == "projects/alpha/imported/alpha-plan.md", str(got))
    check("no slug → loose/imported-notes",
          got.get("random.md") == "loose/imported-notes/random.md", str(got))
    check("directory maps whole", got.get("evidence") == "loose/imported-notes/evidence")
    check("runtime files are not mapped", "session.md" not in got and "session.md.1.tmp" not in got)
    check("dry run created no desk", not desk_dir.exists())

    print("apply")
    rc, r = verb("migrate", "--apply")
    check("applied", rc == 0 and r["applied"] and not r["retired"], str(r))
    check("create + exactly one import commit", git(desk_dir, "rev-list", "--count", "HEAD") == "2")
    check("subject counts files", git(desk_dir, "log", "-1", "--format=%s")
          == "desk: import ~/.vori/notes (4 files)")
    check("bytes identical on the desk",
          (desk_dir / "loose/imported-notes/random.md").read_bytes() == b"loose\r\n"
          and (desk_dir / "loose/imported-notes/evidence/sub/b.txt").read_text() == "b")
    check("originals intact", all(p.exists() for p in (
        notes / "alpha-plan.md", notes / "random.md", notes / "evidence/sub/b.txt")))
    rc, r = verb("migrate", "--apply")
    check("re-apply is idempotent (no new commit)",
          rc == 0 and git(desk_dir, "rev-list", "--count", "HEAD") == "2", str(r))

    print("retire refusals")
    (notes / "late.md").write_text("never imported\n")
    rc, r = verb("migrate", "--apply", "--retire")
    # late.md is copied by this very run, so it has a twin before retire checks
    check("fully imported tree retires", rc == 0 and r["retired"], str(r))
    check("sources removed", not (notes / "random.md").exists() and not (notes / "evidence").exists())
    check("runtime strays untouched", (notes / "session.md").exists())

    # fresh scenario: twin differs / missing at retire time
    (notes / "random.md").write_bytes(b"loose\r\n")
    (notes / "alpha-plan.md").write_text("changed after import\n")
    from vori import desk as d
    plan = d.plan_import(notes, ["alpha"])
    pairs = d._pairs(plan)
    bad = d._twin_problems(desk_dir, pairs)
    check("differing twin is reported", any("differs" in b for b in bad), str(bad))
    (notes / "brand-new.md").write_text("x")
    bad = d._twin_problems(desk_dir, d._pairs(d.plan_import(notes, ["alpha"])))
    check("missing twin is reported", any("missing" in b for b in bad), str(bad))

    # through the verb: apply copies brand-new, but a differing existing twin refuses
    rc, r = verb("migrate", "--apply", "--retire")
    check("conflicting twin refuses before anything is written",
          rc == 1 and "differing" in r["error"], str(r))
    check("nothing removed after refusal", (notes / "random.md").exists()
          and (notes / "alpha-plan.md").exists() and (notes / "brand-new.md").exists())

    # retire with a twin deleted between import and retire
    (notes / "alpha-plan.md").write_text("plan\n")  # identical again
    orig = d._on_main
    d._on_main = lambda root, rel: "" if rel.endswith("random.md") else orig(root, rel)
    try:
        rc, r = verb("migrate", "--apply", "--retire")
    finally:
        d._on_main = orig
    check("missing twin refuses retire", rc == 1 and "missing on desk main" in r["error"], str(r))
    check("all sources kept when one twin is missing",
          (notes / "random.md").exists() and (notes / "alpha-plan.md").exists()
          and (notes / "brand-new.md").exists())

    print("docs/ guard and flags")
    (paths.vault() / "projects" / "docs").mkdir()
    (paths.vault() / "projects" / "docs" / "project.md").write_text("---\n---\n")
    plan2 = d.import_tree(notes, slugs=["docs"])
    check("plain names never reach docs/", plan2["ok"])
    orig_plan = d.plan_import
    d.plan_import = lambda src, slugs: [(notes / "random.md", "docs/random.md")]
    try:
        r = d.import_tree(notes, apply=True)
    finally:
        d.plan_import = orig_plan
    check("a touched set including docs/ is refused", r["ok"] is False and "docs/" in r["error"], str(r))
    rc, r = verb("migrate", "--retire")
    check("--retire without --apply is refused", rc == 1 and "--apply" in r["error"], str(r))
    rc, r = verb("bogus")
    check("unknown action is refused", rc == 2)

    tmp.cleanup()
    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
