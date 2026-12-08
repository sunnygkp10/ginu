#!/usr/bin/env python3
"""extensions/15 — `vori/extensions/skills.py`: the Skills area module
(Extensions design §3.2, decision 4, implementation task 15 `skilldef`).

Guards:
  - CRUD goes through `VaultWriter.write` and produces valid, clean vault
    commits — create, edit, enable/disable, delete
  - a `SKILL.md` with foreign frontmatter keys (`argument-hint`, `license`,
    a nested `metadata` block, exactly as real skills on this Mac carry
    them) round-trips those keys byte-for-byte on every vori write,
    including a write that changes the use-when and the body
  - `description` doubles as the use-when for index purposes — there is no
    second field, and the nested `vori:` envelope never carries one
  - registering with the shared index makes a skill listed and counted,
    but never fed into the `EXTENSIONS_MODE` prompt block (SK-9)
  - delete removes the whole directory — `SKILL.md` and every resource
    file beside it — in one commit
  - a missing use-when refuses at create, naming the field

Run:  python scripts/test_extensions_skills_store.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.extensions import index as ext_index  # noqa: E402
from vori.extensions.skills import Skills, SkillRefused  # noqa: E402
from vori.storage import bootstrap, git  # noqa: E402
from vori.storage.writer import VaultWriter  # noqa: E402

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


#: A realistic third-party `SKILL.md` — matches the shape of the real
#: skills on this Mac (`~/.claude/skills/ui-styling/SKILL.md`): quoted
#: values that would come out differently if re-dumped through
#: `yaml.safe_dump` (`argument-hint`'s brackets, `version`'s quoted
#: number-shaped string), plus a `vori:` block as if task 17's `adopt`
#: had already run.
FIXTURE = """---
name: ui-styling
description: Create beautiful, accessible interfaces with shadcn/ui and Tailwind CSS.
argument-hint: "[component or layout]"
license: MIT
metadata:
  author: claudekit
  version: "1.0.0"
vori:
  schema_version: 1
  kind: skill
  slug: ui-styling
  name: UI Styling
  enabled: true
  system: false
  products: []
  auto_update: inherit
  created: "2026-09-01T00:00:00Z"
  updated: "2026-09-01T00:00:00Z"
---

# UI Styling Skill

Original body.
"""

_PASSTHROUGH_LINES = (
    'argument-hint: "[component or layout]"\n',
    "license: MIT\n",
    "metadata:\n",
    "  author: claudekit\n",
    '  version: "1.0.0"\n',
)


def main() -> int:
    global FAILED
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        report = bootstrap.start(skip_lock=True)
        v = report.vault
        w = VaultWriter(v)
        skills = Skills(vault=v, writer=w)
        ext_index.reset()
        skills.register()

        print("create")
        commits_before = git.log(v.path).count("\x1e")
        ok, slug = skills.create(
            name="On-call Runbook", use_when="Reach for this during a live incident.",
            body="# On-call\n\nSteps.\n")
        check("create ok", ok, slug)
        check("slug derived from name", slug == "on-call-runbook", slug)
        rel = f"extensions/skills/{slug}/SKILL.md"
        check("file exists at decision-4's path", v.exists(rel))
        check("one commit", git.log(v.path).count("\x1e") == commits_before + 1)
        check("vault clean after create", git.status_porcelain(v.path) == "")

        parsed = skills.get(slug)
        check("native description is the use-when", parsed is not None
              and parsed.native.get("description") == "Reach for this during a live incident.")
        check("no second use_when field in the vori: block",
              parsed is not None and "use_when" not in parsed.vori)
        check("native name defaults to the slug",
              parsed is not None and parsed.native.get("name") == slug)
        check("vori block carries the display name",
              parsed is not None and parsed.vori.get("name") == "On-call Runbook")

        print("index registration — listed and counted, never in the prompt block")
        ext_index.register_kind("agent", lambda: [
            {"slug": "on-call", "name": "On-call", "use_when": "reach for this"}])
        rows = ext_index.list("skill")
        check("one skill row", len(rows) == 1, str(rows))
        check("row's use_when is the description",
              rows and rows[0]["use_when"] == "Reach for this during a live incident.")
        counts = ext_index.counts()
        check("counts() counts the skill", counts.get("skill") == 1, str(counts))
        block = ext_index.extensions_mode()
        check("the block is non-empty (the agent made it routable)", bool(block))
        check("the skill's name never appears in the block",
              "On-call Runbook" not in block)
        check("the skill's slug never appears in the block", slug not in block)

        print("edit — foreign frontmatter keys round-trip byte-for-byte")
        w2 = VaultWriter(v)
        skills2 = Skills(vault=v, writer=w2)
        w2.write_sync([(f"extensions/skills/ui-styling/SKILL.md", FIXTURE)],
                      actor="test", reason="fixture")
        before_text = v.read("extensions/skills/ui-styling/SKILL.md")
        for line in _PASSTHROUGH_LINES:
            check(f"fixture carries {line.strip()!r} before any vori write",
                  line in before_text)

        ok, _ = skills2.update(
            "ui-styling", use_when="A completely different use-when line.",
            body="# UI Styling Skill\n\nRewritten body.\n")
        check("update ok", ok)
        after_text = v.read("extensions/skills/ui-styling/SKILL.md")
        for line in _PASSTHROUGH_LINES:
            check(f"{line.strip()!r} survives byte-for-byte after an edit",
                  line in after_text)
        check("the use-when actually changed",
              "A completely different use-when line." in after_text
              and "Create beautiful, accessible interfaces" not in after_text)
        check("the body actually changed", "Rewritten body." in after_text)
        check("native name (untouched key) is unchanged",
              "name: ui-styling\n" in after_text)

        ok, _ = skills2.update("ui-styling", use_when="Yet another pass.")
        after_text_2 = v.read("extensions/skills/ui-styling/SKILL.md")
        for line in _PASSTHROUGH_LINES:
            check(f"{line.strip()!r} survives a second edit too", line in after_text_2)

        print("enable/disable flip only `enabled`")
        ok, _ = skills2.disable(slug)
        check("disable ok", ok)
        check("enabled is now false", skills.get(slug).vori.get("enabled") is False)
        check("use_when untouched by disable",
              skills.get(slug).native.get("description")
              == "Reach for this during a live incident.")
        ok, _ = skills2.enable(slug)
        check("re-enable ok", ok)
        check("enabled is true again", skills.get(slug).vori.get("enabled") is True)

        print("delete removes the whole directory")
        w2.write_sync([(f"extensions/skills/{slug}/reference.md", "a resource file\n")],
                      actor="test", reason="fixture-resource")
        check("resource file exists before delete",
              v.exists(f"extensions/skills/{slug}/reference.md"))
        ok, _ = skills2.delete(slug)
        check("delete ok", ok)
        check("SKILL.md gone", not v.exists(rel))
        check("resource file gone too", not v.exists(f"extensions/skills/{slug}/reference.md"))
        check("vault clean after delete", git.status_porcelain(v.path) == "")
        check("deleting again is a clean miss, not a crash",
              skills2.delete(slug) == (False, f"no skill {slug!r}"))

        print("validation — a missing use-when refuses at create")
        try:
            skills.create(name="No use-when", use_when="")
            check("refused", False)
        except SkillRefused as e:
            check("refused", True)
            check("names the field", any("description" in p for p in e.problems), str(e.problems))

        print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
