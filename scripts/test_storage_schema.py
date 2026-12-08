#!/usr/bin/env python3
"""storage/2 — vault file schemas and frontmatter.

Guards:
  - frontmatter round-trips: parse(render(meta, body)) == (meta, body);
    a file with no fence parses as ({}, text)
  - the memory-note model is strict: a missing field and an unknown field
    both fail validation with the field named
  - kind_for_path maps the §2.2 skeleton; index extraction exposes the
    §4.2 fields and never lets a note's own kind clobber the entry kind

Run:  .venv/bin/python scripts/test_storage_schema.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pydantic import ValidationError

from vori.storage import schema

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


NOTE_META = {
    "id": "mem_01TEST", "title": "Transport is WebSocket-primary",
    "scope": "projects/vori", "kind": "decision", "status": "active",
    "created": "2026-08-31T22:10:04Z", "last_confirmed": "2026-09-01T18:02:41Z",
    "confirmations": 3, "source": {"actor": "user", "ref": "session_01"},
    "supersedes": None, "superseded_by": None, "tags": ["transport"],
}


def main() -> int:
    print("frontmatter")
    body = "One fact.\n\nSecond paragraph."
    text = schema.render_frontmatter(dict(NOTE_META), body)
    meta2, body2 = schema.parse_frontmatter(text)
    check("round-trip meta", meta2 == NOTE_META, str(meta2))
    check("round-trip body", body2.strip() == body.strip())
    check("no fence → empty meta", schema.parse_frontmatter("plain text") == ({}, "plain text"))
    check("hash stable", schema.content_hash(text) == schema.content_hash(text))

    print("memory note model")
    schema.MemoryNoteMeta.model_validate(NOTE_META)
    check("valid note passes", True)
    try:
        schema.MemoryNoteMeta.model_validate({**NOTE_META, "confirmations": "many"})
        check("bad type fails", False)
    except ValidationError as e:
        check("bad type fails naming field", "confirmations" in str(e))
    missing = dict(NOTE_META); missing.pop("title")
    try:
        schema.MemoryNoteMeta.model_validate(missing)
        check("missing field fails", False)
    except ValidationError as e:
        check("missing field fails naming field", "title" in str(e))
    try:
        schema.MemoryNoteMeta.model_validate({**NOTE_META, "surprise": 1})
        check("unknown field fails", False)
    except ValidationError as e:
        check("unknown field fails", "surprise" in str(e))

    print("kinds + index extraction")
    cases = {
        "memory/projects/vori/transport.md": "memory",
        "settings/settings.yaml": "settings",
        "profile/profile.md": "profile",
        "products/digest/product.yaml": "product",
        "projects/vori/project.yaml": "project",
        "projects/vori/knowledge.md": "project",
        "extensions/skills/review/SKILL.md": "skill",
        "extensions/triggers/evening.yaml": "trigger",
        "extensions/agents/oncall.yaml": "agent",
        "permissions/baseline.yaml": "permissions",
        ".vori-schema": "other",
    }
    for p, k in cases.items():
        check(f"kind {p}", schema.kind_for_path(p) == k, schema.kind_for_path(p))

    entry = schema.extract_index_fields("memory/projects/vori/transport.md", text)
    check("note entry kind stays 'memory'", entry["kind"] == "memory", str(entry))
    check("note kind exposed as note_kind", entry.get("note_kind") == "decision")
    check("note entry title/scope/status",
          entry["title"] == NOTE_META["title"] and entry["scope"] == "projects/vori"
          and entry["status"] == "active")
    check("note entry has hash", entry["content_hash"].startswith("sha256:"))

    trig = schema.extract_index_fields(
        "extensions/triggers/evening.yaml",
        "name: evening-dreamer\nenabled: true\naction: dreamer.run\n")
    check("trigger entry", trig["kind"] == "trigger" and trig["enabled"] is True
          and trig["action"] == "dreamer.run" and trig["title"] == "evening-dreamer", str(trig))

    print("validate_file")
    try:
        schema.validate_file("memory/decisions/x.md", "---\nid: only\n---\nbody")
        check("invalid note file refused", False)
    except ValidationError:
        check("invalid note file refused", True)
    schema.validate_file("projects/vori/project.yaml", "name: vori\nrepos: []\n")
    check("valid project yaml passes", True)
    schema.validate_file("projects/vori/knowledge.md", "free text, no frontmatter")
    check("plain markdown passes", True)

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
