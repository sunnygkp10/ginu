#!/usr/bin/env python3
"""extensions/16 — `vori/extensions/adapters/claude_skills.py`: the
Claude-Code adapter (implementation task 16 `skillsync`, decision 4).

The vault is the source of truth for a skill; `~/.claude/skills` is a
rendered projection of it. Everything below is stated from the point of
view of someone who edits a skill by voice and then expects the CLI to
behave — never from the adapter's internals.

Guards:
  - creating a skill in the vault puts a matching copy where the CLI looks,
    carrying the native fields and third-party passthrough byte-for-byte
    and none of vori's `vori:` envelope
  - resource files beside the `SKILL.md` are copied too, and a resource
    removed from the vault stops being visible to the CLI
  - editing the vault copy updates the synced copy — through the vault
    writer's own hook, so a write from any caller syncs, not just the ones
    the Skills verbs make
  - disabling takes the directory off the CLI's search path (PR-19: the
    CLI has no "disabled" state) and leaves the vault file untouched;
    re-enabling puts it back
  - deleting removes both copies
  - `resync_all()` repairs a hand-deleted synced copy without touching the
    vault original, and is idempotent
  - a directory in the skills root that the vault does not manage — the
    user's own hand-written skills — is never read, written or deleted
  - the skills root is injectable and the real `~/.claude/skills` is never
    touched by this test

Run:  python scripts/test_extensions_skill_sync.py
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.extensions import index as ext_index  # noqa: E402
from vori.extensions.adapters import claude_skills  # noqa: E402
from vori.extensions.adapters.claude_skills import ClaudeSkills  # noqa: E402
from vori.extensions.skills import Skills  # noqa: E402
from vori.storage import bootstrap, git  # noqa: E402
from vori.storage.writer import VaultWriter  # noqa: E402

FAILED = 0

#: The real one. Nothing in this file may write inside it; the listing is
#: taken before anything runs and compared after everything has.
REAL_ROOT = Path.home() / ".claude" / "skills"


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def real_root_listing() -> list[str]:
    if not REAL_ROOT.is_dir():
        return []
    return sorted(p.name for p in REAL_ROOT.iterdir())


#: A skill as a third party wrote it, with the `vori:` block a vori-managed
#: copy carries. The quoting matters: `argument-hint`'s brackets and the
#: quoted version string come out differently if anything re-dumps them.
FOREIGN = """---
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

# UI Styling

Body the CLI reads.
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
    before_real = real_root_listing()

    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        root = Path(tmp) / "claude-skills"
        os.environ[claude_skills.ENV_ROOT] = str(root)

        report = bootstrap.start(skip_lock=True)
        v = report.vault
        adapter = ClaudeSkills(vault=v)
        w = VaultWriter(v, post_commit=[adapter.hook()])
        skills = Skills(vault=v, writer=w)
        ext_index.reset()
        skills.register()

        print("the root is injectable — nothing here goes near the real one")
        check("VORI_CLAUDE_SKILLS is what the adapter resolves",
              adapter.root == root, str(adapter.root))
        check("an explicitly injected root wins over the environment",
              ClaudeSkills(vault=v, root=Path(tmp) / "other").root
              == Path(tmp) / "other")

        print("create — the CLI gets a copy, without vori's envelope")
        ok, slug = skills.create(
            name="On-call Runbook",
            use_when="Reach for this during a live incident.",
            body="# On-call\n\nRing the primary first.\n")
        check("create ok", ok, slug)
        synced = root / slug / "SKILL.md"
        check("the CLI has a copy of the new skill", synced.is_file(), str(synced))
        text = synced.read_text() if synced.is_file() else ""
        check("the use-when is there, as the native description",
              "description: Reach for this during a live incident." in text, text)
        check("the body is there", "Ring the primary first." in text, text)
        check("vori's envelope is not", "vori:" not in text, text)
        check("nor any of its fields", "schema_version" not in text
              and "auto_update" not in text, text)
        check("the vault original still carries the envelope",
              "vori:" in v.read(f"extensions/skills/{slug}/SKILL.md"))

        print("resources beside the SKILL.md come along")
        w.write_sync([(f"extensions/skills/{slug}/reference.md", "# escalation ladder\n"),
                      (f"extensions/skills/{slug}/scripts/page.sh", "#!/bin/sh\necho page\n")],
                     actor="test", reason="fixture-resources")
        check("a resource file reached the CLI's copy",
              (root / slug / "reference.md").read_text() == "# escalation ladder\n"
              if (root / slug / "reference.md").is_file() else False)
        check("so did one in a subdirectory",
              (root / slug / "scripts" / "page.sh").is_file())

        print("edit — the synced copy follows the vault")
        skills.update(slug, use_when="Only during a page, not for planning.",
                      body="# On-call\n\nRewritten body.\n")
        text = (root / slug / "SKILL.md").read_text()
        check("the CLI sees the new use-when",
              "Only during a page, not for planning." in text, text)
        check("and not the old one",
              "Reach for this during a live incident." not in text, text)
        check("and the new body", "Rewritten body." in text, text)

        print("a resource removed from the vault stops being visible")
        w.write_sync([(f"extensions/skills/{slug}/reference.md", None)],
                     actor="test", reason="fixture-drop-resource")
        check("the removed resource is gone from the CLI's copy",
              not (root / slug / "reference.md").exists())
        check("the resource that stayed is still there",
              (root / slug / "scripts" / "page.sh").is_file())

        print("passthrough — what a third party wrote reaches the CLI unchanged")
        w.write_sync([("extensions/skills/ui-styling/SKILL.md", FOREIGN)],
                     actor="test", reason="fixture-foreign")
        foreign_synced = (root / "ui-styling" / "SKILL.md").read_text()
        for line in _PASSTHROUGH_LINES:
            check(f"{line.strip()!r} reaches the CLI byte-for-byte",
                  line in foreign_synced, foreign_synced)
        check("the foreign copy has no vori: block either",
              "vori:" not in foreign_synced, foreign_synced)
        skills.update("ui-styling", use_when="A different use-when.")
        foreign_synced = (root / "ui-styling" / "SKILL.md").read_text()
        for line in _PASSTHROUGH_LINES:
            check(f"{line.strip()!r} survives a vori edit, in the synced copy too",
                  line in foreign_synced, foreign_synced)

        print("pause — disabling takes it off the CLI's search path (PR-19)")
        skills.disable(slug)
        check("the CLI can no longer see the skill", not (root / slug).exists())
        check("the vault still has it",
              v.exists(f"extensions/skills/{slug}/SKILL.md"))
        check("the vault copy records the pause",
              skills.get(slug).vori.get("enabled") is False)
        check("the other skill is untouched by one skill's pause",
              (root / "ui-styling" / "SKILL.md").is_file())
        skills.enable(slug)
        check("re-enabling puts it back", (root / slug / "SKILL.md").is_file())
        check("with its resources", (root / slug / "scripts" / "page.sh").is_file())

        print("a hand-written skill in the root is never touched")
        foreign_dir = root / "hand-written"
        foreign_dir.mkdir(parents=True)
        (foreign_dir / "SKILL.md").write_text("---\nname: hand-written\n---\n\nMine.\n")
        (foreign_dir / "notes.md").write_text("also mine\n")
        adapter.resync_all()
        check("the hand-written skill survives a full resync",
              (foreign_dir / "SKILL.md").read_text().endswith("Mine.\n"))
        check("including its own files",
              (foreign_dir / "notes.md").is_file())

        print("resync_all repairs a hand-deleted synced copy")
        vault_before = v.read(f"extensions/skills/{slug}/SKILL.md")
        shutil.rmtree(root / slug)
        check("the copy is gone before the repair", not (root / slug).exists())
        outcome = adapter.resync_all()
        check("resync reports the slug as synced",
              outcome.get(slug) == claude_skills.SYNCED, str(outcome))
        check("the CLI's copy is back", (root / slug / "SKILL.md").is_file())
        check("its resources are back too",
              (root / slug / "scripts" / "page.sh").is_file())
        check("the vault original was not touched",
              v.read(f"extensions/skills/{slug}/SKILL.md") == vault_before)
        check("and the vault is clean", git.status_porcelain(v.path) == "")

        stamp = (root / slug / "SKILL.md").stat().st_mtime_ns
        again = adapter.resync_all()
        check("a second pass changes nothing",
              (root / slug / "SKILL.md").stat().st_mtime_ns == stamp, str(again))

        print("delete — both copies go")
        skills.delete(slug)
        check("the vault copy is gone",
              not v.exists(f"extensions/skills/{slug}/SKILL.md"))
        check("the CLI's copy is gone", not (root / slug).exists())
        check("the vault is clean after the delete",
              git.status_porcelain(v.path) == "")
        check("the other skill survived the delete",
              (root / "ui-styling" / "SKILL.md").is_file())
        check("so did the hand-written one", (foreign_dir / "SKILL.md").is_file())

        print("a vault with no skills writes nothing at all")
        with tempfile.TemporaryDirectory() as tmp2:
            os.environ["VORI_HOME"] = tmp2
            empty_root = Path(tmp2) / "never-created"
            os.environ[claude_skills.ENV_ROOT] = str(empty_root)
            empty = bootstrap.start(skip_lock=True)
            ClaudeSkills(vault=empty.vault).resync_all()
            check("the skills root is not even created",
                  not empty_root.exists())

        os.environ.pop(claude_skills.ENV_ROOT, None)

    # Not byte-identical (finding 1): the real root is
    # live machine state, and a skill installed by the running vori session
    # or by Anthropic Claude mid-test false-fails a strict listing compare.
    # What this test can actually promise is that none of ITS OWN
    # vori-managed names leaked into the real root — the thing an adapter
    # that silently ignored the injected root would produce.
    leaked = (set(real_root_listing()) - set(before_real)) \
        & {slug, "ui-styling", "hand-written"}
    check("the real ~/.claude/skills gained none of this test's own skills",
          not leaked,
          f"leaked {leaked}: {before_real} -> {real_root_listing()}")

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
