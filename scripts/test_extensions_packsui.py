#!/usr/bin/env python3
"""extensions/32 — `packsui`: the browser's door onto pack export/install
(`vori/extensions/packs.py`'s `register()`, `export_picker_detail()`,
`install_plan_preview()`).

Guards:
  - `ext.pack_export_picker` reports bytes and no secret hit for a clean
    item
  - a body that trips the secret lint is struck (unchecked, `secret_reason`
    set) in the picker, and stays out of `items` at export time EVEN WHEN
    it is explicitly selected — the HARD RULE: no credential value may
    appear anywhere in an exported `vori.pack` bundle, proven by walking
    every string in the exported document
  - `ext.pack_install_plan` serializes every `install.plan()` row, with
    `options` only on the asking ones, and `bulk_offer` true only when more
    than one row asks
  - `ext.pack_install` with the bulk resolution key (`"*"`) answers every
    colliding row the same way — the "and do the same for the rest" case
    task 32's frontend drives

Run:  python scripts/test_extensions_packsui.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0
STAMP = "2026-09-07T10:00:00Z"

#: an OpenAI-style key shape — trips `secrets.lint_content`'s first pattern
SECRET_VALUE = "sk-" + "z9y8x7w6v5u4t3s2r1q0" + "aBcDeFgH"


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def agent_text(slug: str, name: str, body: str) -> str:
    return "\n".join([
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
        "skills: []",
        "output_surface: ''",
        "spoken: ''",
        "---",
        "",
        body,
        "",
    ])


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


def put(vault: Path, rel: str, text: str) -> Path:
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def row(kind: str, slug: str, text: str, fmt: str = "markdown") -> dict:
    return {"kind": kind, "slug": slug, "format": fmt, "body": text}


def bundle(slug: str, name: str, items: list[dict]) -> dict:
    return {
        "format": "vori.pack", "schema_version": 1, "name": name, "slug": slug,
        "description": "", "exported_at": STAMP, "source": "", "items": items,
        "requires": [],
    }


def _boot():
    from vori.storage import bootstrap
    from vori.storage import paths
    report = bootstrap.start(skip_lock=True)
    return report, paths.vault()


def _writer(report):
    from vori.storage.writer import VaultWriter
    return VaultWriter(report.vault)


def _registry_with_packs(writer=None):
    from vori.state.registry import Registry
    from vori.extensions import packs
    reg = Registry()
    packs.register(reg, writer=writer)
    return reg


# ── export_picker_detail / ext.pack_export_picker ─────────────────────────

def picker_detail_case() -> None:
    report, vault = _boot()
    put(vault, "extensions/agents/reporter.md",
        agent_text("reporter", "Reporter", "Summarizes standup notes."))
    put(vault, "extensions/skills/raise-review/SKILL.md",
        skill_text("raise-review", "Raise review", "How to raise a review."))

    reg = _registry_with_packs()
    groups = reg.run_query("ext.pack_export_picker", {})["groups"]
    by_kind = {g["kind"]: {r["slug"]: r for r in g["items"]} for g in groups}

    check("agents and skills each get their own group",
          "agent" in by_kind and "skill" in by_kind, str(sorted(by_kind)))
    r = by_kind["agent"]["reporter"]
    check("a clean item starts checked with no secret reason",
          r["checked"] is True and r["secret_reason"] == "", str(r))
    check("a clean item reports a real byte size", r["bytes"] > 0, str(r))


# ── the HARD RULE: no credential value in an exported bundle ─────────────

def secret_lint_strike_case() -> None:
    report, vault = _boot()
    put(vault, "extensions/agents/leaky.md",
        agent_text("leaky", "Leaky", f"Notes: the old key was {SECRET_VALUE} — rotate it."))
    put(vault, "extensions/agents/clean.md",
        agent_text("clean", "Clean", "Nothing sensitive here."))

    reg = _registry_with_packs()
    groups = reg.run_query("ext.pack_export_picker", {})["groups"]
    by_slug = {r["slug"]: r for g in groups for r in g["items"]}

    leaky = by_slug["leaky"]
    check("the leaky item is struck: unchecked with a reason",
          leaky["checked"] is False and bool(leaky["secret_reason"]), str(leaky))
    check("the clean item next to it is untouched",
          by_slug["clean"]["checked"] is True and by_slug["clean"]["secret_reason"] == "")

    # Select everything, including the leaky item — the picker's own
    # checked=False is a UI hint, not the enforcement. export_plan()'s lint
    # is what actually decides, so this proves the rule holds even if a
    # selection somehow still named the struck item.
    ack = reg.run_command("ext.pack_export", {
        "selection": [["agent", "leaky"], ["agent", "clean"]], "name": "Leak Test",
    })
    doc = ack["doc"]
    struck_slugs = {s["slug"] for s in ack["struck"]}
    item_slugs = {i["slug"] for i in doc["items"]}
    check("the leaky item never reaches `items`",
          "leaky" not in item_slugs and "leaky" in struck_slugs, str(ack["struck"]))
    check("the clean item does", "clean" in item_slugs, str(item_slugs))

    raw = json.dumps(doc)
    check("HARD RULE: the secret value appears nowhere in the exported bundle",
          SECRET_VALUE not in raw)

    def walk_strings(obj):
        if isinstance(obj, str):
            yield obj
        elif isinstance(obj, dict):
            for v in obj.values():
                yield from walk_strings(v)
        elif isinstance(obj, list):
            for v in obj:
                yield from walk_strings(v)

    check("…confirmed string-by-string, at any depth of the document",
          all(SECRET_VALUE not in s for s in walk_strings(doc)))


# ── install_plan_preview / ext.pack_install_plan ──────────────────────────

def install_plan_case() -> None:
    report, vault = _boot()
    put(vault, "extensions/agents/checker.md",
        agent_text("checker", "Checker", "Original body."))
    put(vault, "extensions/agents/solo.md",
        agent_text("solo", "Solo", "Unrelated, not in the bundle."))

    doc = bundle("mixed", "Mixed", [
        row("agent", "checker", agent_text("checker", "Checker", "Changed body.")),
        row("agent", "brand-new", agent_text("brand-new", "Brand New", "Never seen before.")),
    ])

    reg = _registry_with_packs()
    plan = reg.run_command("ext.pack_install_plan", {"doc": doc})

    by_slug = {r["slug"]: r for r in plan["rows"]}
    check("the colliding item asks, with the three answers on offer",
          by_slug["checker"]["asks"] is True
          and {o["id"] for o in by_slug["checker"]["options"]} == {"replace", "keep", "alongside"},
          str(by_slug["checker"]))
    check("the brand-new item does not ask", by_slug["brand-new"]["asks"] is False)
    check("only one row asks, so no bulk offer",
          plan["bulk_offer"] is False and sum(r["asks"] for r in plan["rows"]) == 1)
    check("solo, never named in the bundle, is untouched",
          "solo" not in by_slug)


def install_bulk_answer_case() -> None:
    report, vault = _boot()
    put(vault, "extensions/agents/alpha.md", agent_text("alpha", "Alpha", "v1"))
    put(vault, "extensions/agents/beta.md", agent_text("beta", "Beta", "v1"))

    doc = bundle("two-collisions", "Two Collisions", [
        row("agent", "alpha", agent_text("alpha", "Alpha", "v2")),
        row("agent", "beta", agent_text("beta", "Beta", "v2")),
    ])

    w = _writer(report)
    reg = _registry_with_packs(writer=w)

    plan = reg.run_command("ext.pack_install_plan", {"doc": doc})
    check("two rows ask, so the bulk offer is on",
          plan["bulk_offer"] is True and sum(r["asks"] for r in plan["rows"]) == 2, str(plan))

    # the frontend flow: pick "replace" on the first collision with the
    # bulk toggle armed — recorded as resolutions["*"], never per-ref
    ack = reg.run_command("ext.pack_install", {"doc": doc, "resolutions": {"*": "replace"}})
    outcomes = {i["slug"]: i["outcome"] for i in ack["pack"]["items"]}
    check("'and do the same for the rest' replaced every colliding item",
          outcomes.get("alpha") == "replaced" and outcomes.get("beta") == "replaced",
          str(outcomes))


def main() -> int:
    cases = [
        ("ext.pack_export_picker: bytes and no secret hit on a clean item", picker_detail_case),
        ("HARD RULE: no credential value in an exported bundle", secret_lint_strike_case),
        ("ext.pack_install_plan: asks, options, bulk_offer", install_plan_case),
        ("ext.pack_install: the bulk resolution key answers every collision", install_bulk_answer_case),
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
    sys.exit(main())
