#!/usr/bin/env python3
"""Every engine vori can drive declares where it keeps its own memory.

The steering this test exists to be: registering an engine (a row in
`models.REGISTRY`, or a CLI in `cli_discovery.CLIS`) without a
memory-source declaration in `vori/engine_memory.py` fails the suite.
Without it the dreamer's CLI-store sync and the onboarding scanner would
silently never see the new engine's files, and nothing would say so.

Guards:
  - every registered engine and every discovered CLI has a declaration,
    and the checker itself goes red on a registry with one missing
  - a declaration is rows OR a stated reason for having none
  - rows use the fixed vocabulary; a project row never wildcards a
    directory; nothing climbs out with `..` or recurses with `**`
  - a user row has a home to resolve against
  - no row can produce a file the scanner promises never to open
  - the scanner's table is the declarations, not a second copy

Run:  python scripts/test_engine_memory_sources.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import cli_discovery, engine_memory, models  # noqa: E402
from vori.onboarding import scan  # noqa: E402

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}"
          + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def registered() -> list[str]:
    """Every engine id vori knows: the model registry plus every CLI it
    looks for (Kiro is detect-only and in the second list alone)."""
    ids = list(models.REGISTRY)
    ids += [c.id for c in cli_discovery.CLIS if c.id not in ids]
    return ids


def missing(ids: list[str], decls: dict) -> list[str]:
    return [i for i in ids if i not in decls]


def main() -> int:
    decls = engine_memory.DECLARATIONS
    ids = registered()

    print("every registered engine declares its memory sources")
    gone = missing(ids, decls)
    check("no registered engine lacks a declaration", not gone,
          f"missing: {gone} — add an EngineMemory to vori/engine_memory.py")
    # The checker must be able to fail: a registry with one more engine
    # than the table is exactly the mistake this test is for.
    check("checker goes red on an undeclared engine",
          "newcli" in missing(ids + ["newcli"], decls))
    stale = [k for k in decls if k not in ids]
    check("no declaration for an engine nobody registers", not stale,
          f"stale: {stale}")
    try:
        engine_memory.declaration("newcli")
        check("declaration() refuses an unknown engine", False)
    except KeyError as e:
        check("declaration() names the missing duty",
              "engine_memory.py" in str(e), str(e))

    print("each declaration is rows or a reason")
    for eid, d in decls.items():
        check(f"{eid}: keyed by its own id", d.engine == eid)
        check(f"{eid}: rows xor none_because",
              bool(d.sources) != bool(d.none_because.strip()),
              f"sources={len(d.sources)} none_because={d.none_because!r}")

    print("rows are well-formed")
    for eid, d in decls.items():
        for s in d.sources:
            tag = f"{eid}:{s.scope}:{s.glob}"
            check(f"{tag} vocabulary",
                  s.scope in engine_memory.SCOPES
                  and s.kind in engine_memory.KINDS
                  and s.format in engine_memory.FORMATS)
            parts = s.glob.split("/")
            check(f"{tag} relative, no climb, no recursion",
                  not s.glob.startswith(("/", "~")) and ".." not in parts
                  and "**" not in s.glob)
            if s.scope == "project":
                check(f"{tag} wildcards no directory",
                      not any(ch in p for p in parts[:-1] for ch in "*?["))
            check(f"{tag} cannot produce a never-open file",
                  not scan.never_matches("/h/" + s.glob.replace("*", "x")))
        if any(s.scope == "user" for s in d.sources):
            row = cli_discovery.cli(d.home_id)
            check(f"{eid}: user rows have a home",
                  row is not None and bool(row.home_default),
                  f"home_id={d.home_id!r}")

    print("the scanner reads the declarations")
    want = {(cli, s.scope, s.kind, s.glob)
            for cli, s in engine_memory.scan_rows()}
    got = {(s.cli, s.scope, s.kind, s.glob) for s in scan.SOURCES}
    check("scan.SOURCES == declared rows", want == got,
          f"only declared: {want - got}; only scanned: {got - want}")

    print("FAILED" if FAILED else "all ok")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
