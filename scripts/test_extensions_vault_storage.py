#!/usr/bin/env python3
"""extensions/3 — vault storage extended for the extension kinds
(Extensions design §2.1–§2.3, implementation task 3 `vaultext`).

Nothing is removed here — `extensions/skills` stays in the vault alongside
the three new directories.

Guards:
  - a fresh vault's skeleton has all eight extension directories: the five
    that already existed (agents, skills, triggers, surfaces, integrations)
    plus the three this task adds (workflows, vocabulary, packs)
  - `kind_for_path` resolves each of the eight extension directories to its
    kind string
  - `validate_file` accepts a well-formed `.md` item (agent, skill) and a
    well-formed `.yaml` item under each new kind (workflow, vocab, pack),
    and rejects a malformed one of each form through the same common
    envelope checks task 1 built — not a second validation path
  - `extract_index_fields` lifts the full envelope (not just `title`) from
    a `.md` file under `extensions/**`

Run:  python scripts/test_extensions_vault_storage.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pydantic import ValidationError  # noqa: E402

from vori.extensions import envelope  # noqa: E402
from vori.storage import schema  # noqa: E402
from vori.storage import vault  # noqa: E402

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


_EXTENSION_DIRS = [
    "extensions/agents", "extensions/skills", "extensions/triggers",
    "extensions/surfaces", "extensions/integrations",
    "extensions/workflows", "extensions/vocabulary", "extensions/packs",
]

_KINDS_BY_DIR = {
    "agents": "agent", "skills": "skill", "triggers": "trigger",
    "surfaces": "surface", "integrations": "integration",
    "workflows": "workflow", "vocabulary": "vocab", "packs": "pack",
}


def _write_item(path: Path, kind: str, slug: str, fmt: str, body: str = "") -> str:
    env = {"kind": kind, "slug": slug, "name": slug.replace("-", " ").title(),
           "use_when": f"a {kind} test fixture is needed"}
    return envelope.write(path, env, body)


def main() -> int:
    print("vault skeleton")
    with tempfile.TemporaryDirectory() as d:
        v = vault.create(Path(d))
        for rel in _EXTENSION_DIRS:
            check(f"skeleton has {rel}", (v.path / rel).is_dir())
        check("skills survives (decision 4)", (v.path / "extensions/skills").is_dir())

    print("kind_for_path")
    for dirname, kind in _KINDS_BY_DIR.items():
        p = f"extensions/{dirname}/sample.md" if kind in ("agent", "skill") \
            else f"extensions/{dirname}/sample.yaml"
        check(f"kind_for_path {dirname} -> {kind}",
              schema.kind_for_path(p) == kind, schema.kind_for_path(p))

    print("validate_file — markdown extension items (agents)")
    with tempfile.TemporaryDirectory() as d:
        good = Path(d) / "agents-good.md"
        text = _write_item(good, "agent", "sample-item", "md", body="prose body")
        try:
            schema.validate_file("extensions/agents/sample-item.md", text)
            check("well-formed agent .md accepted", True)
        except ValidationError as e:
            check("well-formed agent .md accepted", False, str(e))

        bad_text = text.replace("slug: sample-item", "slug: Not A Slug!")
        try:
            schema.validate_file("extensions/agents/bad.md", bad_text)
            check("malformed agent .md rejected", False)
        except ValidationError as e:
            check("malformed agent .md rejected", True)
            check("  names the field (agent)", "slug" in str(e), str(e))

    print("validate_file — skills: the envelope is nested under `vori:` (decision 4)")
    with tempfile.TemporaryDirectory() as d:
        good_skill = (
            "---\n"
            "name: sample-item\n"
            "description: a skill test fixture is needed\n"
            "vori:\n"
            "  schema_version: 1\n"
            "  kind: skill\n"
            "  slug: sample-item\n"
            "  name: Sample Item\n"
            "  enabled: true\n"
            "  system: false\n"
            "  products: []\n"
            "  auto_update: inherit\n"
            "  created: \"2026-09-01T00:00:00Z\"\n"
            "  updated: \"2026-09-01T00:00:00Z\"\n"
            "---\n\nprose body\n"
        )
        try:
            schema.validate_file("extensions/skills/sample-item/SKILL.md", good_skill)
            check("well-formed skill SKILL.md accepted", True)
        except ValidationError as e:
            check("well-formed skill SKILL.md accepted", False, str(e))

        bad_skill = good_skill.replace("slug: sample-item", "slug: Not A Slug!")
        try:
            schema.validate_file("extensions/skills/sample-item/SKILL.md", bad_skill)
            check("malformed skill SKILL.md rejected", False)
        except ValidationError as e:
            check("malformed skill SKILL.md rejected", True)
            check("  names the field (skill)", "slug" in str(e), str(e))

        resource_text = "just a resource file, no frontmatter at all\n"
        try:
            schema.validate_file("extensions/skills/sample-item/reference.md", resource_text)
            check("a skill resource file is never validated", True)
        except ValidationError as e:
            check("a skill resource file is never validated", False, str(e))

    print("validate_file — yaml extension items (workflows, vocabulary, packs)")
    with tempfile.TemporaryDirectory() as d:
        for dirname, kind in (("workflows", "workflow"), ("vocabulary", "vocab"),
                              ("packs", "pack")):
            good = Path(d) / f"{dirname}-good.yaml"
            text = _write_item(good, kind, "sample-item", "yaml")
            try:
                schema.validate_file(f"extensions/{dirname}/sample-item.yaml", text)
                check(f"well-formed {kind} .yaml accepted", True)
            except ValidationError as e:
                check(f"well-formed {kind} .yaml accepted", False, str(e))

            bad_text = text.replace("name: Sample Item", "name: ''")
            try:
                schema.validate_file(f"extensions/{dirname}/bad.yaml", bad_text)
                check(f"malformed {kind} .yaml rejected", False)
            except ValidationError as e:
                check(f"malformed {kind} .yaml rejected", True)
                check(f"  names the field ({kind})", "name" in str(e), str(e))

    print("extract_index_fields — full envelope from .md, not just title")
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "oncall.md"
        text = _write_item(p, "agent", "oncall", "md", body="You are the oncall agent.")
        entry = schema.extract_index_fields("extensions/agents/oncall.md", text)
        check("kind lifted", entry["kind"] == "agent", str(entry))
        check("slug lifted", entry.get("slug") == "oncall", str(entry))
        check("name lifted", entry.get("name") == "Oncall", str(entry))
        check("use_when lifted", entry.get("use_when") == "a agent test fixture is needed",
              str(entry))
        check("schema_version lifted", entry.get("schema_version") == envelope.EXT_SCHEMA,
              str(entry))
        check("created/updated lifted", "created" in entry and "updated" in entry, str(entry))
        check("title falls back to name", entry.get("title") == "Oncall", str(entry))
        check("content_hash present", entry["content_hash"].startswith("sha256:"), str(entry))

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
