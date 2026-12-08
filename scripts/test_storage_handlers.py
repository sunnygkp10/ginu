#!/usr/bin/env python3
"""sqc/2 — vault.read / vault.write over the registry.

Guards (storage §13, memory §12 test 10 storage side):
  - vault.read returns content + frontmatter + content_hash + head;
    missing path → not_found
  - vault.write with the current hash lands (one commit, index current);
    with a stale hash → conflict and nothing changes; with None expected
    on an existing file → conflict (create-only semantics)
  - a token-shaped write refuses as invalid through the same door
  - write_sync serialises with itself from plain threads

Run:  .venv/bin/python scripts/test_storage_handlers.py
"""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import threading

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.storage import bootstrap, git, secrets
from vori.storage.handlers import register
from vori.storage.index import Index
from vori.storage.schema import content_hash
from vori.storage.writer import VaultWriter
from vori.state.registry import HandlerError, Registry

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def expect_error(fn, code: str):
    try:
        fn()
        return None
    except HandlerError as e:
        return e.code == code, e


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx, content_lint=secrets.lint_content)
        reg = Registry()
        register(reg, vault=v, writer=w, index=idx)

        print("vault.read")
        # The skeleton's settings file is the declared defaults, not `{}`
        # (onboarding design §10.1) — this checks the read surface, so it
        # asks defaults.py what to expect rather than freezing the text.
        from vori.storage import defaults
        want = defaults.settings_document()
        r = reg.run_query("vault.read", {"path": "settings/settings.yaml"})
        check("reads", r["content"] == want and r["head"] == v.head()
              and r["content_hash"] == content_hash(want), str(r))
        got = expect_error(lambda: reg.run_query("vault.read", {"path": "nope.md"}), "not_found")
        check("missing → not_found", bool(got and got[0]))

        print("vault.write")
        out = reg.run_command("vault.write", {
            "path": "projects/vori/knowledge.md",
            "content": "# knowledge\n", "expected_hash": None})
        check("create lands", v.read("projects/vori/knowledge.md") == "# knowledge\n")
        check("index current", idx.get("projects/vori/knowledge.md") is not None
              and idx.head == v.head())
        h1 = out["content_hash"]

        out2 = reg.run_command("vault.write", {
            "path": "projects/vori/knowledge.md",
            "content": "# knowledge\n\nmore\n", "expected_hash": h1})
        check("edit with current hash lands", "more" in v.read("projects/vori/knowledge.md"))

        got = expect_error(lambda: reg.run_command("vault.write", {
            "path": "projects/vori/knowledge.md",
            "content": "stale clobber\n", "expected_hash": h1}), "conflict")
        check("stale hash → conflict", bool(got and got[0]), str(got))
        check("nothing changed", "more" in v.read("projects/vori/knowledge.md")
              and git.status_porcelain(v.path) == "")

        got = expect_error(lambda: reg.run_command("vault.write", {
            "path": "projects/vori/knowledge.md",
            "content": "x\n", "expected_hash": None}), "conflict")
        check("None on existing → conflict", bool(got and got[0]))

        got = expect_error(lambda: reg.run_command("vault.write", {
            "path": "projects/vori/knowledge.md",
            "content": "token ghp_ABCDEFGHIJKLMNOPQRSTuvwxyz012345\n",
            "expected_hash": out2["content_hash"]}), "invalid")
        check("secret refused as invalid", bool(got and got[0]))

        print("write_sync from threads")
        results: list[str] = []
        def worker(n: int):
            results.append(w.write_sync(
                [(f"memory/decisions/t{n}.md", NOTE.replace("IDX", str(n)))],
                actor="vori"))
        ts = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        check("four commits, serialised", len(set(results)) == 4
              and git.status_porcelain(v.path) == "")

        os.environ.pop("VORI_HOME", None)
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


NOTE = """---
id: mem_tIDX
title: Thread note IDX
scope: decisions
kind: decision
status: active
created: 2026-09-01T00:00:00Z
last_confirmed: 2026-09-01T00:00:00Z
confirmations: 1
source: {actor: vori, ref: s1}
tags: []
---

Body IDX.
"""


if __name__ == "__main__":
    sys.exit(main())
