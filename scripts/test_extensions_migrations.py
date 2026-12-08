#!/usr/bin/env python3
"""extensions/2 — `vori/extensions/migrations`: the item/pack migration
runner and the modified-preserving rule (Extensions design §2.2.5–§2.2.7).

There is no real schema-2 yet (`EXT_SCHEMA` is 1), so the mechanism is
proved with fixture steps written into a temp directory that
`MIGRATIONS_DIR` is pointed at.

Guards:
  - `NNNN_<name>.py` discovery: sorted by version, stray files ignored,
    two files claiming one version refused
  - `migrate_item` chains one hop at a time, in order, and stamps
    `schema_version` after each hop
  - a missing hop raises `MissingMigrationHop` naming the hop and the
    build, and the input is untouched — never skipped toward the goal
  - a newer item is refused; an equal one comes back unchanged
  - the modified-preserving rule holds both ways: an unmodified item has
    `origin_hash` re-based and stays unmodified; a modified item keeps its
    `origin_hash`, stays modified, and gains `origin_schema`
  - an item with no source stays sourceless (modified stays None)
  - a step that raises → `MigrationFailed`, input untouched
  - `migrate_pack` chains `pack()` hops the same way

Run:  python scripts/test_extensions_migrations.py
"""
from __future__ import annotations

import copy
import os
import sys
import tempfile
import textwrap
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.extensions import envelope, migrations  # noqa: E402
from vori.extensions.envelope import EnvelopeRefused, hash_pair, is_modified  # noqa: E402
from vori.extensions.migrations import (  # noqa: E402
    MigrationFailed, MissingMigrationHop, discover, migrate_item, migrate_pack,
)

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


STEP_2 = textwrap.dedent("""\
    # schema 1 → 2: agents rename `tier` to `engine`; other kinds untouched
    def item(kind, env, body):
        if kind == "agent" and "tier" in env:
            env["engine"] = env.pop("tier")
        return env, body

    def pack(doc):
        doc["hops"] = doc.get("hops", []) + [2]
        return doc
    """)

STEP_3 = textwrap.dedent("""\
    # schema 2 → 3: engine becomes a map; depends on step 2 having run
    def item(kind, env, body):
        if kind == "agent":
            env["engine"] = {"name": env["engine"]}
        return env, body

    def pack(doc):
        doc["hops"] = doc.get("hops", []) + [3]
        return doc
    """)

STEP_3_BOOM = textwrap.dedent("""\
    def item(kind, env, body):
        env["half"] = "written"
        raise RuntimeError("boom")

    def pack(doc):
        raise RuntimeError("boom")
    """)

BODY = "You are the on-call agent.\n"


def agent(**over) -> dict:
    env = {
        "schema_version": 1, "kind": "agent", "slug": "on-call", "name": "On-call",
        "use_when": "paged", "enabled": True, "system": False, "products": [],
        "source": None, "auto_update": "inherit",
        "created": "2026-09-01T10:00:00Z", "updated": "2026-09-01T10:00:00Z",
        "tier": "standard",
    }
    env.update(over)
    return env


def installed(*, modified: bool) -> dict:
    """An installed agent whose origin_hash matches its bytes, optionally
    with a local edit on top."""
    env = agent(source={"url": "https://x/y", "kind": "repo", "revision": "abc",
                        "origin_hash": "", "installed_at": "2026-09-01T10:00:00Z"})
    env["source"]["origin_hash"] = hash_pair(env, BODY)
    if modified:
        env["name"] = "On-call (mine)"
    return env


_SETS = 0


def with_steps(root: Path, files: dict[str, str]) -> Path:
    """A fresh directory per fixture set — loading a step writes a
    `__pycache__` beside it, so reusing one directory is not clean."""
    global _SETS
    _SETS += 1
    d = root / f"steps-{_SETS}"
    d.mkdir()
    for name, text in files.items():
        (d / name).write_text(text)
    return d


def main() -> int:
    saved = migrations.MIGRATIONS_DIR
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        try:
            print("discovery")
            migrations.MIGRATIONS_DIR = with_steps(root, {
                "0003_three.py": STEP_3, "0002_two.py": STEP_2,
                "notes.md": "ignored", "helper.py": "x = 1", "02_short.py": STEP_2,
            })
            found = discover()
            check("sorted by version", [s.version for s in found] == [2, 3])
            check("names kept", [s.name for s in found] == ["0002_two", "0003_three"])
            check("real package has no steps yet", discover(saved) == [])
            migrations.MIGRATIONS_DIR = with_steps(root, {
                "0002_two.py": STEP_2, "0002_dup.py": STEP_2})
            try:
                discover()
                check("duplicate version refused", False)
            except MigrationFailed as e:
                check("duplicate version refused", "0002" in str(e))
            migrations.MIGRATIONS_DIR = with_steps(root, {
                "0002_broken.py": "def item(kind, env, body):\n    return env, body\n"})
            try:
                discover()
                check("step without pack() refused", False)
            except MigrationFailed as e:
                check("step without pack() refused", "pack" in str(e))

            print("chaining")
            migrations.MIGRATIONS_DIR = with_steps(root, {"0002_two.py": STEP_2, "0003_three.py": STEP_3})
            src = agent()
            before = copy.deepcopy(src)
            env, body = migrate_item("agent", src, BODY, to_schema=3)
            check("both hops applied in order", env.get("engine") == {"name": "standard"}, repr(env.get("engine")))
            check("old field gone", "tier" not in env)
            check("schema_version stamped at the goal", env["schema_version"] == 3)
            check("body carried", body == BODY)
            check("input not mutated", src == before)
            t_env, _ = migrate_item("trigger", agent(kind="trigger"), BODY, to_schema=3)
            check("a step that ignores a kind leaves it alone", t_env.get("tier") == "standard" and "engine" not in t_env)
            check("...but still stamps the version", t_env["schema_version"] == 3)

            print("equal and newer")
            same_env, same_body = migrate_item("agent", agent(schema_version=3), BODY, to_schema=3)
            check("equal comes back unchanged", same_env == agent(schema_version=3) and same_body == BODY)
            caught: Exception | None = None
            try:
                migrate_item("agent", agent(schema_version=4), BODY, to_schema=3)
                check("newer refused", False)
            except EnvelopeRefused as e:
                caught = e
                check("newer refused naming both", "format 4" in str(e) and "reads 3" in str(e), str(e))
            check("newer is not a missing hop", not isinstance(caught, MissingMigrationHop))

            print("missing hop")
            migrations.MIGRATIONS_DIR = with_steps(root, {"0003_three.py": STEP_3})
            src = agent()
            before = copy.deepcopy(src)
            caught = None
            try:
                migrate_item("agent", src, BODY, to_schema=3)
                check("gap refused", False)
            except MissingMigrationHop as e:
                caught = e
                check("gap refused naming the hop", "0002" in str(e), str(e))
                check("...and the build", "this build" in str(e))
                check("...and says nothing changed", "Nothing was changed" in str(e))
            check("input untouched on a gap", src == before)
            check("a missing hop reads as EnvelopeRefused", isinstance(caught, EnvelopeRefused))
            # the seam the vault runner also has
            try:
                migrate_item("agent", agent(), BODY, to_schema=3, available=[])
                check("available=[] refuses", False)
            except MissingMigrationHop:
                check("available=[] refuses", True)

            print("modified-preserving rule")
            migrations.MIGRATIONS_DIR = with_steps(root, {"0002_two.py": STEP_2, "0003_three.py": STEP_3})
            clean = installed(modified=False)
            check("fixture: unmodified before", is_modified(clean, BODY) is False)
            old_hash = clean["source"]["origin_hash"]
            env, body = migrate_item("agent", clean, BODY, to_schema=3)
            check("unmodified stays unmodified", is_modified(env, body) is False)
            check("origin_hash re-based to the migrated bytes",
                  env["source"]["origin_hash"] == hash_pair(env, body) and env["source"]["origin_hash"] != old_hash)
            check("origin_schema records the new format", env["source"]["origin_schema"] == 3)
            check("rest of source untouched", env["source"]["revision"] == "abc" and env["source"]["url"] == "https://x/y")

            edited = installed(modified=True)
            check("fixture: modified before", is_modified(edited, BODY) is True)
            old_hash = edited["source"]["origin_hash"]
            env, body = migrate_item("agent", edited, BODY, to_schema=3)
            check("modified stays modified", is_modified(env, body) is True)
            check("origin_hash left untouched", env["source"]["origin_hash"] == old_hash)
            check("origin_schema records the baseline's format", env["source"]["origin_schema"] == 1)
            check("the edit survived", env["name"] == "On-call (mine)")

            none = agent()
            env, body = migrate_item("agent", none, BODY, to_schema=3)
            check("no source stays no source", env["source"] is None)
            check("modified stays None", is_modified(env, body) is None)

            print("a step that raises")
            migrations.MIGRATIONS_DIR = with_steps(root, {"0002_two.py": STEP_2, "0003_boom.py": STEP_3_BOOM})
            src = agent()
            before = copy.deepcopy(src)
            try:
                migrate_item("agent", src, BODY, to_schema=3)
                check("raised", False)
            except MigrationFailed as e:
                check("failure names the step", "0003_boom" in str(e), str(e))
                check("failure names the format it was left at", "format 2" in str(e), str(e))
            check("input untouched on failure", src == before)

            print("migrate_pack")
            migrations.MIGRATIONS_DIR = with_steps(root, {"0002_two.py": STEP_2, "0003_three.py": STEP_3})
            doc = {"format": "vori.pack", "schema_version": 1, "name": "on-call setup", "items": []}
            before = copy.deepcopy(doc)
            out = migrate_pack(doc, to_schema=3)
            check("pack hops chained in order", out.get("hops") == [2, 3])
            check("pack schema_version stamped", out["schema_version"] == 3)
            check("pack input not mutated", doc == before)
            check("pack equal unchanged", migrate_pack({"schema_version": 3}, to_schema=3) == {"schema_version": 3})
            try:
                migrate_pack({"schema_version": 5, "name": "future"}, to_schema=3)
                check("newer pack refused", False)
            except EnvelopeRefused as e:
                check("newer pack refused naming both", "format 5" in str(e) and "reads 3" in str(e))
            migrations.MIGRATIONS_DIR = with_steps(root, {"0003_three.py": STEP_3})
            try:
                migrate_pack({"schema_version": 1, "name": "gap"}, to_schema=3)
                check("pack gap refused", False)
            except MissingMigrationHop as e:
                check("pack gap refused naming the hop", "0002" in str(e))
        finally:
            migrations.MIGRATIONS_DIR = saved

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
