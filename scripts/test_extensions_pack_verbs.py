#!/usr/bin/env python3
"""extensions/31 — `vori/extensions/packs.py`: `ext pack
export|install|list|show|remove` and the pack receipt (Extensions design
§2.6, §2.8, §2.10; task 31 `packverbs`).

Guards, the task's own list:
  - installing a two-item pack writes ONE receipt with per-item outcomes
  - plain `remove` keeps the items and deletes only the receipt
  - `--items remove` deletes both the items and, for a bundled skill, its
    synced `~/.claude/skills` directory (a faked home — never the real one)
  - a receipt row reads `removed` for an item deleted independently
    afterward, without the stored receipt file itself being rewritten

Plus one shape guard on `export_picker()`: tick-all-by-default, grouped
per kind — the verb-level shape task 32's frontend picker drives.

Run:  python scripts/test_extensions_pack_verbs.py
"""
from __future__ import annotations

import os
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


STAMP = "2026-09-07T10:00:00Z"


def agent_text(slug: str, name: str, body: str, *, skills: list[str] | None = None) -> str:
    lines = [
        "---",
        "schema_version: 1",
        "kind: agent",
        f"slug: {slug}",
        f"name: {name}",
        "use_when: a synthetic fixture",
        "enabled: true",
        "system: false",
        "products: []",
        "auto_update: inherit",
        f"created: {STAMP}",
        f"updated: {STAMP}",
        "tier: standard",
        "mandate: code",
        "tools: []",
        "integrations: []",
        f"skills: [{', '.join(skills or [])}]",
        "output_surface: ''",
        "spoken: ''",
        "---",
        "",
        body,
        "",
    ]
    return "\n".join(lines)


def skill_text(slug: str, name: str, body: str) -> str:
    return "\n".join([
        "---",
        f"name: {slug}",
        "description: a synthetic fixture skill",
        "vori:",
        "  schema_version: 1",
        "  kind: skill",
        f"  slug: {slug}",
        f"  name: {name}",
        "  enabled: true",
        "  system: false",
        "  products: []",
        "  auto_update: inherit",
        f"  created: {STAMP}",
        f"  updated: {STAMP}",
        "---",
        "",
        body,
        "",
    ])


def row(kind: str, slug: str, text: str, fmt: str = "markdown") -> dict:
    return {"kind": kind, "slug": slug, "format": fmt, "body": text}


def bundle(slug: str, name: str, items: list[dict], *, description: str = "") -> dict:
    return {
        "format": "vori.pack",
        "schema_version": 1,
        "name": name,
        "slug": slug,
        "description": description,
        "exported_at": STAMP,
        "source": "",
        "items": items,
        "requires": [],
    }


def _writer():
    from vori.storage import bootstrap
    from vori.storage.writer import VaultWriter

    report = bootstrap.start(skip_lock=True)
    return VaultWriter(report.vault)


# ── install writes one receipt with per-item outcomes ────────────────────

def install_case() -> None:
    from vori.extensions import packs
    from vori.storage import paths

    w = _writer()
    vault = paths.vault()

    doc = bundle("review-kit", "Review Kit", [
        row("agent", "checker-agent", agent_text("checker-agent", "Checker Agent", "Reviews things.",
                                            skills=["raise-review"])),
        row("skill", "raise-review", skill_text("raise-review", "Raise review",
                                                 "How to raise a review.")),
    ], description="An agent and the skill it uses.")

    receipt = packs.install_pack(doc, writer=w, actor="test")

    check("the receipt carries both items", len(receipt.items) == 2,
          str([(i.kind, i.slug, i.outcome) for i in receipt.items]))
    outcomes = {(i.kind, i.slug): i.outcome for i in receipt.items}
    check("the agent installed", outcomes.get(("agent", "checker-agent")) == "installed", str(outcomes))
    check("the skill installed", outcomes.get(("skill", "raise-review")) == "installed", str(outcomes))

    receipt_path = vault / "extensions/packs/review-kit.yaml"
    check("exactly one receipt file was written", receipt_path.is_file())

    on_disk = list_packs_count(vault)
    check("list_packs sees one pack", on_disk == 1, str(on_disk))

    shown = packs.show_pack("review-kit")
    check("show_pack reflects both items with their outcomes",
          {(i["kind"], i["slug"]): i["outcome"] for i in shown["items"]} ==
          {("agent", "checker-agent"): "installed", ("skill", "raise-review"): "installed"},
          str(shown["items"]))
    check("the synced skill directory is recorded on the receipt",
          any("raise-review" in p for p in receipt.claude_skills), str(receipt.claude_skills))

    synced = Path(os.environ["VORI_CLAUDE_SKILLS"]) / "raise-review" / "SKILL.md"
    check("the skill was actually synced out to the faked ~/.claude/skills",
          synced.is_file())


def list_packs_count(vault: Path) -> int:
    from vori.extensions import packs
    return len(packs.list_packs())


# ── plain remove: receipt only ────────────────────────────────────────────

def plain_remove_case() -> None:
    from vori.extensions import packs
    from vori.storage import paths

    w = _writer()
    vault = paths.vault()

    doc = bundle("solo-fixture-agent", "Solo Fixture Agent",
                 [row("agent", "solo-fixture", agent_text("solo-fixture", "Solo Fixture", "Just an agent."))])
    packs.install_pack(doc, writer=w, actor="test")

    agent_path = vault / "extensions/agents/solo-fixture.md"
    check("the agent file exists before remove", agent_path.is_file())

    result = packs.remove_pack("solo-fixture-agent", writer=w, actor="test")
    check("plain remove reports items untouched", result["items_removed"] is False, str(result))
    check("the receipt is gone",
          not (vault / "extensions/packs/solo-fixture-agent.yaml").is_file())
    check("the item is still there", agent_path.is_file())

    from vori.state.registry import HandlerError
    try:
        packs.show_pack("solo-fixture-agent")
        check("showing a removed receipt is a miss", False, "it did not raise")
    except HandlerError as e:
        check("showing a removed receipt is a clean not_found", e.code == "not_found", e.code)


# ── --items remove: items + skill sync directory ──────────────────────────

def items_remove_case() -> None:
    from vori.extensions import packs
    from vori.storage import paths

    w = _writer()
    vault = paths.vault()

    doc = bundle("kit-with-skill", "Kit With Skill", [
        row("agent", "fixture-helper", agent_text("fixture-helper", "Fixture Helper", "Helps.")),
        row("skill", "fixture-helper-skill", skill_text("fixture-helper-skill", "Fixture Helper skill", "How to help.")),
    ])
    packs.install_pack(doc, writer=w, actor="test")

    agent_path = vault / "extensions/agents/fixture-helper.md"
    skill_path = vault / "extensions/skills/fixture-helper-skill/SKILL.md"
    synced_dir = Path(os.environ["VORI_CLAUDE_SKILLS"]) / "fixture-helper-skill"
    check("fixtures landed", agent_path.is_file() and skill_path.is_file() and synced_dir.is_dir())

    preview = packs.remove_pack("kit-with-skill", items=True, writer=w, actor="test")
    check("an unconfirmed --items remove writes nothing",
          preview.get("confirm") == "required", str(preview))
    check("...and names exactly what it would delete",
          set(preview["would_delete"]) == {"agent:fixture-helper", "skill:fixture-helper-skill"},
          str(preview["would_delete"]))
    check("...and names the skill sync directory it would undo",
          preview["would_unsync"] == ["fixture-helper-skill"], str(preview))
    check("nothing was deleted yet",
          agent_path.is_file() and skill_path.is_file() and synced_dir.is_dir())

    result = packs.remove_pack("kit-with-skill", items=True, confirm=True, writer=w, actor="test")
    check("the confirmed remove reports items removed", result["items_removed"] is True, str(result))
    check("the agent file is gone", not agent_path.is_file())
    # the vault write deletes files, not directories — an emptied directory
    # sticking around is the same shape `skills.py`'s own `delete()` leaves
    # (git tracks no empty directory either way), so the file is what matters
    check("the skill's SKILL.md is gone", not skill_path.is_file())
    check("the receipt is gone too",
          not (vault / "extensions/packs/kit-with-skill.yaml").is_file())
    check("the synced ~/.claude/skills directory was undone", not synced_dir.is_dir())
    check("the sync-undo is on the result",
          any("fixture-helper-skill" in p for p in result["unsynced_skill_dirs"]),
          str(result["unsynced_skill_dirs"]))


# ── the receipt is history: an independent delete reads back `removed` ────

def history_case() -> None:
    from vori.extensions import install, packs
    from vori.storage import paths

    w = _writer()
    vault = paths.vault()

    doc = bundle("lone-agent", "Lone Agent",
                 [row("agent", "fixture-lonely", agent_text("fixture-lonely", "Fixture Lonely", "Alone."))])
    packs.install_pack(doc, writer=w, actor="test")

    # delete the item independently of the pack machinery, the way an
    # ordinary `ext agent delete` would.
    agent_rel = "extensions/agents/fixture-lonely.md"
    w.write_sync([(agent_rel, None)], actor="test", reason="agent-delete",
                summary="test: delete agent fixture-lonely")
    check("the item is really gone", not (vault / agent_rel).is_file())

    raw = (vault / "extensions/packs/lone-agent.yaml").read_text(encoding="utf-8")
    check("the stored receipt still says `installed` — history is not rewritten",
          "outcome: installed" in raw, raw)

    shown = packs.show_pack("lone-agent")
    row_out = shown["items"][0]
    check("show_pack reads it back as `removed`",
          row_out["outcome"] == packs.REMOVED, str(row_out))

    raw_again = (vault / "extensions/packs/lone-agent.yaml").read_text(encoding="utf-8")
    check("...and reading it did not rewrite the stored file",
          "outcome: installed" in raw_again, raw_again)

    # install.plan() would treat the freed slug as new again, unrelated
    # to the receipt.
    p = install.plan([row("agent", "fixture-lonely", agent_text("fixture-lonely", "Fixture Lonely", "Alone."))])
    check("the vault itself has no memory of it either",
          p.rows[0].verdict == install.NEW, p.rows[0].verdict)


# ── export_picker: tick-all-by-default, grouped per kind ─────────────────

def picker_case() -> None:
    from vori.extensions import packs
    from vori.storage import paths

    w = _writer()
    vault = paths.vault()

    doc = bundle("for-picker", "For Picker", [
        row("agent", "alpha", agent_text("alpha", "Alpha", "Alpha body.")),
        row("skill", "beta-skill", skill_text("beta-skill", "Beta skill", "Beta body.")),
    ])
    packs.install_pack(doc, writer=w, actor="test")

    groups = packs.export_picker()
    by_kind = {g["kind"]: g["items"] for g in groups}
    check("agents and skills each get their own group",
          "agent" in by_kind and "skill" in by_kind, str(sorted(by_kind)))
    check("every row starts ticked",
          all(r["checked"] is True for g in groups for r in g["items"]),
          str(groups))
    agent_slugs = {r["slug"] for r in by_kind.get("agent", [])}
    check("the installed agent is in its group", "alpha" in agent_slugs, str(agent_slugs))

    ex = packs.export([("agent", "alpha")], name="Alpha Only")
    check("export() is a thin door onto install.export_plan",
          [i.slug for i in ex.items] == ["alpha"], str([i.slug for i in ex.items]))
    _ = vault  # silence unused in case of future edits


def main() -> int:
    cases = [
        ("install: one receipt, per-item outcomes", install_case),
        ("plain remove: receipt only", plain_remove_case),
        ("--items remove: items + skill sync directory", items_remove_case),
        ("the receipt is history, not a mirror", history_case),
        ("export_picker: tick-all, grouped per kind", picker_case),
    ]
    for title, fn in cases:
        print(title)
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["VORI_HOME"] = tmp
            os.environ["VORI_CLAUDE_SKILLS"] = str(Path(tmp) / "claude-skills")
            fn()

    print("FAILED" if FAILED else "PASS", f"({FAILED} failure(s))" if FAILED else "")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
