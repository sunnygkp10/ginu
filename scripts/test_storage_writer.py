#!/usr/bin/env python3
"""storage/4 — the single writer.

Guards (storage spec §14 tests 5/6 + rollback):
  - one mutation touching three files → exactly one commit, trailers per
    §2.4, deletion via content=None
  - two concurrent writes serialise: two commits, no interleaving, both
    land
  - a failure after staging (index hook raises) rolls the tree back
    clean and re-raises; a validation failure refuses before disk
  - path escapes (.., absolute, .git) are refused

Run:  .venv/bin/python scripts/test_storage_writer.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pydantic import ValidationError

from vori.storage import bootstrap, git
from vori.storage.writer import VaultWriter, WriteRefused

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


NOTE = """---
id: mem_01A
title: One fact
scope: decisions
kind: decision
status: active
created: 2026-09-01T00:00:00Z
last_confirmed: 2026-09-01T00:00:00Z
confirmations: 1
source: {actor: user, ref: s1}
tags: []
---

The fact.
"""


async def run() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        report = bootstrap.start(skip_lock=True)
        v = report.vault
        w = VaultWriter(v)
        commits_before = git.log(v.path).count("\x1e")

        print("one mutation, three files")
        h = await w.write(
            [("memory/decisions/a.md", NOTE),
             ("memory/decisions/b.md", NOTE.replace("mem_01A", "mem_01B")),
             ("projects/vori/project.yaml", "name: vori\nrepos: []\n")],
            actor="vori", source="s1", reason="test-batch")
        check("one commit", git.log(v.path).count("\x1e") == commits_before + 1)
        check("head returned", h == git.rev_parse(v.path))
        check("trailers", "Vori-Reason: test-batch" in git.log(v.path, max_count=1))
        check("clean", git.status_porcelain(v.path) == "")

        print("deletion")
        await w.write([("memory/decisions/b.md", None)], actor="user", reason="forget")
        check("file gone", not v.exists("memory/decisions/b.md"))
        check("clean after delete", git.status_porcelain(v.path) == "")

        print("concurrency")
        n0 = git.log(v.path).count("\x1e")
        await asyncio.gather(
            w.write([("memory/decisions/c1.md", NOTE.replace("mem_01A", "mem_01C1"))],
                    actor="vori"),
            w.write([("memory/decisions/c2.md", NOTE.replace("mem_01A", "mem_01C2"))],
                    actor="vori"))
        check("two commits", git.log(v.path).count("\x1e") == n0 + 2)
        check("both landed", v.exists("memory/decisions/c1.md") and v.exists("memory/decisions/c2.md"))
        check("clean", git.status_porcelain(v.path) == "")

        print("rollback after staging")
        class Boom:  # the index seam raising mid-pipeline
            def update(self, paths):
                raise RuntimeError("index exploded")
            def commit_head(self, head):
                pass
        wb = VaultWriter(v, index=Boom())
        head = git.rev_parse(v.path)
        try:
            await wb.write([("memory/decisions/doomed.md", NOTE.replace("mem_01A", "mem_01D"))],
                           actor="vori")
            check("re-raised", False)
        except RuntimeError:
            check("re-raised", True)
        check("tree rolled back", git.status_porcelain(v.path) == "",
              git.status_porcelain(v.path))
        check("head unchanged", git.rev_parse(v.path) == head)
        check("file not present", not v.exists("memory/decisions/doomed.md"))

        print("refusals")
        try:
            await w.write([("memory/decisions/bad.md", "---\nid: only\n---\nx")], actor="vori")
            check("invalid note refused", False)
        except ValidationError:
            check("invalid note refused before disk", not v.exists("memory/decisions/bad.md"))
        for bad in ["../outside.md", "/abs.md", ".git/hooks/x"]:
            try:
                await w.write([(bad, "x")], actor="vori")
                check(f"refused {bad}", False)
            except WriteRefused:
                check(f"refused {bad}", True)
        try:
            await w.write([], actor="vori")
            check("empty refused", False)
        except WriteRefused:
            check("empty refused", True)

        os.environ.pop("VORI_HOME", None)


def main() -> int:
    asyncio.run(run())
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
