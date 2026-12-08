#!/usr/bin/env python3
"""The docs queries (about brief §2–3) over the pages shipped with the package.

  - docs.list names the shipped pages with titles; docs.get returns content
    (+ parsed data for YAML)
  - ids with separators, `..`, absolute paths, dotfiles, or outside the
    directory are refused server-side before the filesystem is touched
  - a symlink out of the shipped directory is refused after resolution
  - the queries never touch the vault: no docs scope, no write, ever

Run:  .venv/bin/python scripts/test_docs.py
"""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    from vori import docs as docs_mod
    from vori.state.registry import HandlerError, Registry

    print("the shipped pages")
    docs = docs_mod.Docs()
    reg = Registry()
    docs_mod.register(reg, docs)

    rows = reg.run_query("docs.list", {})
    ids = {r["id"] for r in rows}
    check("docs.list names the pages with titles",
          "pricing" in ids
          and all(r["title"] for r in rows), str(rows))
    check("docs.list is sorted by filename", [r["id"] for r in rows] == sorted(r["id"] for r in rows))

    got = reg.run_query("docs.get", {"id": "pricing"})
    check("docs.get parses YAML server-side", got["kind"] == "yaml" and isinstance(got["data"], dict)
          and [t["id"] for t in got["data"]["tiers"]] == ["solo", "everywhere", "enterprise"])
    check("…and exactly one tier is highlighted", sum(1 for t in got["data"]["tiers"] if t.get("highlight")) == 1)

    got = reg.run_query("docs.get", {"id": "pricing.yaml"})
    check("an id may carry its extension", got["id"] == "pricing" and got["kind"] == "yaml")

    for bad in ("../settings/settings.yaml", "/etc/passwd", "~/x", ".git", "a/b", "..", "", "memory/about-me/x"):
        try:
            reg.run_query("docs.get", {"id": bad})
            check(f"refuses {bad!r}", False)
        except HandlerError as e:
            check(f"refuses {bad!r}", e.code == "invalid", e.code)
    try:
        reg.run_query("docs.get", {"id": "nope"})
        check("a missing page is not_found", False)
    except HandlerError as e:
        check("a missing page is not_found", e.code == "not_found")

    print("containment holds even if the shipped directory grows a symlink")
    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp).resolve()   # macOS: /var/folders/... is itself a symlink
        fixture = tmp / "docs_seed"
        fixture.mkdir()
        (fixture / "safe.md").write_text("# safe\nbody\n")
        outside = tmp / "outside.md"
        outside.write_text("# outside\n")
        (fixture / "leak.md").symlink_to(outside)

        fixture_docs = docs_mod.Docs()
        fixture_docs.root = fixture
        fixture_reg = Registry()
        docs_mod.register(fixture_reg, fixture_docs)

        check("a normal page under the fixture root resolves",
              fixture_reg.run_query("docs.get", {"id": "safe"})["title"] == "safe")
        try:
            fixture_reg.run_query("docs.get", {"id": "leak"})
            check("a symlink out of the directory is refused", False)
        except HandlerError as e:
            check("a symlink out of the directory is refused", e.code == "not_found")

    print("nothing touches the vault")
    with tempfile.TemporaryDirectory() as vault_tmp:
        os.environ["VORI_HOME"] = vault_tmp
        from vori.storage import bootstrap
        v = bootstrap.start(skip_lock=True).vault
        head_before = subprocess.run(["git", "-C", str(v.path), "log", "--oneline"],
                                     capture_output=True, text=True).stdout

        check("a fresh vault has no docs directory", not (v.path / "docs").exists())
        reg.run_query("docs.list", {})
        reg.run_query("docs.get", {"id": "pricing"})
        check("running the queries creates no docs directory in the vault",
              not (v.path / "docs").exists())
        head_after = subprocess.run(["git", "-C", str(v.path), "log", "--oneline"],
                                    capture_output=True, text=True).stdout
        check("running the queries lands no vault commit", head_after == head_before)

    print(f"\n  {'all passed' if not FAILED else f'{FAILED} failed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
