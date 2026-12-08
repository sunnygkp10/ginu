#!/usr/bin/env python3
"""extensions/30 — the `vori.pack` bundle format
(`vori/extensions/install.py`'s `export_plan()`/`to_row()`/`from_row()`,
Extensions design §2.6, §2.2.2; the extension decisions on `requires` being
top-level; implementation task 30 `packformat`).

Guards, the spec's own list:
  - export/reimport round-trips an unmodified item byte-identically
  - an agent naming a skill and an integration produces a bundle with the
    skill in `items` and the integration in `requires` — never the other
    way round
  - a bundle claiming a newer `schema_version` than this build refuses at
    import via task 29's `plan()`
  - no credential value appears anywhere in an exported bundle

Run:  python scripts/test_extensions_pack_format.py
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


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


# ── fixtures ─────────────────────────────────────────────────────────────

def agent_text(slug: str, name: str, body: str, *, schema: int = 1,
               skills: list[str] | None = None,
               integrations: list[str] | None = None) -> str:
    lines = [
        "---",
        f"schema_version: {schema}",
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
        f"integrations: [{', '.join(integrations or [])}]",
        f"skills: [{', '.join(skills or [])}]",
        "output_surface: ''",
        "spoken: ''",
        "---",
        "",
        body,
        "",
    ]
    return "\n".join(lines)


def skill_text(slug: str, name: str, body: str, *, schema: int = 1) -> str:
    return "\n".join([
        "---",
        f"name: {slug}",
        "description: a synthetic fixture skill",
        "vori:",
        f"  schema_version: {schema}",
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


def integration_text(slug: str, name: str, *, schema: int = 1,
                     secret_key: str = "token", secret_env: str = "TOKEN") -> str:
    """A minimal `command` integration, with one secret *declaration* —
    never a value (§2.7). `run`/`timeout_s` are the smallest valid probe."""
    return "\n".join([
        f"schema_version: {schema}",
        "kind: integration",
        f"slug: {slug}",
        f"name: {name}",
        "use_when: a synthetic fixture integration",
        "enabled: true",
        "system: false",
        "products: []",
        "auto_update: inherit",
        f"created: {STAMP}",
        f"updated: {STAMP}",
        "integration_kind: command",
        "probe:",
        "  run: cloudtool whoami",
        "  timeout_s: 20",
        "repair: {}",
        "secrets:",
        f"  - key: {secret_key}",
        f"    env_var: {secret_env}",
        "    required: true",
        "    hint: from the account settings page",
        "notes: ''",
        "",
    ])


def row(kind: str, slug: str, text: str, fmt: str = "markdown",
        resources=None) -> dict:
    out = {"kind": kind, "slug": slug, "format": fmt, "body": text}
    if resources is not None:
        out["resources"] = resources
    return out


def put(vault: Path, rel: str, text: str) -> Path:
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


# ── the format shape itself ───────────────────────────────────────────────

def shape_case() -> None:
    from vori.extensions import install
    from vori.storage import bootstrap, paths

    bootstrap.start(skip_lock=True)
    vault = paths.vault()

    put(vault, "extensions/agents/solo.md",
        agent_text("solo", "Solo", "A lone agent."))

    ex = install.export_plan([("agent", "solo")], name="Solo pack")
    doc = ex.doc

    check("format is the bare discriminator string",
          doc["format"] == "vori.pack", doc["format"])
    check("schema_version is a top-level integer, never embedded in the string",
          isinstance(doc["schema_version"], int) and "/" not in doc["format"],
          f"format={doc['format']!r} schema_version={doc['schema_version']!r}")
    check("requires is top-level, not nested under items or anywhere else",
          "requires" in doc and isinstance(doc["requires"], list), list(doc.keys()))

    item = doc["items"][0]
    for key in ("kind", "slug", "name", "schema_version", "version", "format",
               "body", "hash"):
        check(f"item carries `{key}`", key in item, str(item.keys()))
    check("item's schema_version is its own integer, mirroring the body",
          isinstance(item["schema_version"], int))
    check("a non-skill item carries no `resources`", "resources" not in item)

    # round-trips through JSON exactly as a real export would be read back
    raw = json.loads(install.export([("agent", "solo")], name="Solo pack"))
    check("export() bytes parse back to the same shape",
          raw["format"] == "vori.pack" and raw["schema_version"] == doc["schema_version"])


def skill_resources_case() -> None:
    from vori.extensions import install
    from vori.storage import bootstrap, paths

    bootstrap.start(skip_lock=True)
    vault = paths.vault()

    put(vault, "extensions/skills/tooled/SKILL.md",
        skill_text("tooled", "Tooled", "Has a script."))

    ex = install.export_plan([("skill", "tooled")], name="Skill pack")
    item = ex.doc["items"][0]
    check("a skill item carries `resources`, even when empty",
          "resources" in item and item["resources"] == [], item)
    check("skills declare no dependencies by construction",
          install.dependencies(ex.items[0]) == [])


# ── byte-identical round trip (§2.6 rule 1) ───────────────────────────────

def round_trip_case() -> None:
    from vori.extensions import install
    from vori.storage import bootstrap, paths
    from vori.storage.writer import VaultWriter

    # vault A: author the item, export it
    with tempfile.TemporaryDirectory() as tmp_a:
        os.environ["VORI_HOME"] = tmp_a
        os.environ["VORI_CLAUDE_SKILLS"] = str(Path(tmp_a) / "claude-skills")
        bootstrap.start(skip_lock=True)
        vault_a = paths.vault()
        put(vault_a, "extensions/agents/nomad.md",
            agent_text("nomad", "Nomad", "Travels well."))
        pack1 = install.export_plan([("agent", "nomad")], name="Nomad pack")
        body1 = pack1.doc["items"][0]["body"]
        hash1 = pack1.doc["items"][0]["hash"]

    # vault B: install the exported item, then export it again
    with tempfile.TemporaryDirectory() as tmp_b:
        os.environ["VORI_HOME"] = tmp_b
        os.environ["VORI_CLAUDE_SKILLS"] = str(Path(tmp_b) / "claude-skills")
        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)

        plan = install.plan(pack1.doc["items"])
        check("the fresh item plans as new", plan.rows[0].verdict == install.NEW,
              plan.rows[0].verdict)
        install.apply(plan, {}, writer=w, actor="test",
                      source={"kind": "file", "url": "nomad.pack"}, pack="nomad-pack")

        pack2 = install.export_plan([("agent", "nomad")], name="Nomad pack")
        body2 = pack2.doc["items"][0]["body"]
        hash2 = pack2.doc["items"][0]["hash"]

        check("re-export of an unmodified, reinstalled item is byte-identical",
              body1 == body2, f"\n--- first ---\n{body1}\n--- second ---\n{body2}")
        check("…and the hashes agree too", hash1 == hash2, f"{hash1} vs {hash2}")

        # and the reimport itself reads as identical, never as a question
        replan = install.plan(pack1.doc["items"])
        check("reimporting the same export again reads as identical, never asked",
              replan.rows[0].verdict == install.IDENTICAL and not replan.rows[0].asks,
              replan.rows[0].verdict)


# ── the skill/integration split, never reversed ───────────────────────────

def dependency_split_case() -> None:
    from vori.extensions import install
    from vori.storage import bootstrap, paths

    bootstrap.start(skip_lock=True)
    vault = paths.vault()

    put(vault, "extensions/skills/raise-review/SKILL.md",
        skill_text("raise-review", "Raise review", "Raises a review."))
    put(vault, "extensions/integrations/ticket-system.yaml",
        integration_text("ticket-system", "Ticket system"))
    put(vault, "extensions/agents/oncall.md",
        agent_text("oncall", "On-call", "Pages whoever is up.",
                   skills=["raise-review"], integrations=["ticket-system"]))

    check("an agent's dependencies name the skill and the integration",
          set(install.dependencies(install.Item.from_text(
              "agent", agent_text("oncall", "On-call", "x",
                                  skills=["raise-review"],
                                  integrations=["ticket-system"]))))
          == {("skill", "raise-review"), ("integration", "ticket-system")})

    ex = install.export_plan([("agent", "oncall")], name="On-call setup")
    doc = ex.doc

    item_refs = {(i["kind"], i["slug"]) for i in doc["items"]}
    require_refs = {(r["kind"], r["slug"]) for r in doc["requires"]}

    check("the agent itself is in items", ("agent", "oncall") in item_refs, item_refs)
    check("the skill is in items — never in requires",
          ("skill", "raise-review") in item_refs
          and ("skill", "raise-review") not in require_refs,
          f"items={item_refs} requires={require_refs}")
    check("the integration is in requires — never in items",
          ("integration", "ticket-system") in require_refs
          and ("integration", "ticket-system") not in item_refs,
          f"items={item_refs} requires={require_refs}")

    req = next(r for r in doc["requires"] if r["slug"] == "ticket-system")
    check("the requires row carries reason and requires_secrets",
          "reason" in req and "requires_secrets" in req, req)
    check("the requires row names the declared secret, by key",
          any(s.get("key") == "token" for s in req["requires_secrets"]), req)
    check("the requires row never carries a `value` field",
          all("value" not in s for s in req["requires_secrets"]), req)
    check("the requires row itself carries no credential-shaped field at all",
          "secret" not in req and "credential" not in req, req)


# ── a newer schema_version refuses at import (task 29's plan()) ──────────

def newer_schema_refuses_case() -> None:
    from vori.extensions import install
    from vori.storage import bootstrap, paths

    bootstrap.start(skip_lock=True)
    vault = paths.vault()

    put(vault, "extensions/agents/base.md",
        agent_text("base", "Base", "Ordinary."))

    ex = install.export_plan([("agent", "base")], name="Base pack")
    bundle_row = dict(ex.doc["items"][0])

    # simulate a pack made by a newer vori: both the row's own mirror and
    # the body it wraps claim a schema this build does not know
    from_future = agent_text("base", "Base", "Ordinary.", schema=99)
    bundle_row["body"] = from_future
    bundle_row["schema_version"] = 99

    plan = install.plan([bundle_row])
    check("a bundle item claiming a newer schema_version refuses, never a verdict",
          plan.rows[0].verdict == install.REFUSED, plan.rows[0].verdict)
    check("…named, with what to do about it",
          "99" in plan.rows[0].reason and "Update Ginu" in plan.rows[0].reason,
          plan.rows[0].reason)
    check("…and nothing was written: apply() sees only a refusal row",
          plan.writes == [] and plan.questions == [])

    # the whole bundle document, top to bottom, also claims the newer
    # format — the shape a real `ext pack install` would be handed
    doc = dict(ex.doc)
    doc["schema_version"] = 99
    doc["items"] = [bundle_row]
    check("the document itself is shaped as a newer-format pack",
          doc["schema_version"] > install.EXT_SCHEMA)
    plan2 = install.plan(doc["items"])
    check("…and importing straight from that document still refuses",
          plan2.rows[0].verdict == install.REFUSED, plan2.rows[0].verdict)


# ── no credential value ever appears in an export ─────────────────────────

def install_scratch_keychain():
    """Replace the process's keyring backend with an in-memory one, so the
    real macOS keychain is never opened by this test."""
    import keyring
    from keyring.backend import KeyringBackend
    from keyring.errors import PasswordDeleteError

    class Scratch(KeyringBackend):
        priority = 1  # type: ignore[assignment]

        def __init__(self) -> None:
            self.store: dict[tuple[str, str], str] = {}

        def get_password(self, service, username):
            return self.store.get((service, username))

        def set_password(self, service, username, password):
            self.store[(service, username)] = password

        def delete_password(self, service, username):
            if (service, username) not in self.store:
                raise PasswordDeleteError(username)
            del self.store[(service, username)]

    backend = Scratch()
    keyring.set_keyring(backend)
    return backend


SECRET_VALUE = "sk-" + "z9y8x7w6v5u4t3s2r1q0" + "aBcDeFgH"


def no_credential_leak_case() -> None:
    from vori.extensions import install
    from vori.storage import bootstrap, paths
    from vori.storage import secrets as secrets_store

    install_scratch_keychain()
    bootstrap.start(skip_lock=True)
    vault = paths.vault()

    put(vault, "extensions/integrations/ticket-system.yaml",
        integration_text("ticket-system", "Ticket system"))
    put(vault, "extensions/agents/oncall.md",
        agent_text("oncall", "On-call", "Pages whoever is up.",
                   integrations=["ticket-system"]))

    # a real value lives in the (scratch) keychain, the way it would on a
    # real machine after `ext integration secret set`
    secrets_store.set("ginu/ticket-system/token", SECRET_VALUE)
    check("the value really is retrievable from the keychain",
          secrets_store.get("ginu/ticket-system/token") == SECRET_VALUE)

    # exporting the integration on its own, and pulled in as a dependency
    raw_direct = install.export([("integration", "ticket-system")], name="Direct")
    raw_dep = install.export([("agent", "oncall")], name="Via agent")

    check("the secret value never appears in a direct integration export",
          SECRET_VALUE.encode() not in raw_direct, raw_direct.decode()[:800])
    check("the secret value never appears in a bundle that pulls it in as a dependency",
          SECRET_VALUE.encode() not in raw_dep, raw_dep.decode()[:800])

    doc_dep = json.loads(raw_dep)
    check("…and the integration travelled as a `requires` row, not an `items` row",
          "ticket-system" in {r["slug"] for r in doc_dep["requires"]}
          and "ticket-system" not in {i["slug"] for i in doc_dep["items"]},
          doc_dep)

    # belt and braces: nothing anywhere in either document, at any depth,
    # is the literal keychain reference or value
    def walk_strings(obj):
        if isinstance(obj, str):
            yield obj
        elif isinstance(obj, dict):
            for v in obj.values():
                yield from walk_strings(v)
        elif isinstance(obj, list):
            for v in obj:
                yield from walk_strings(v)

    doc_direct = json.loads(raw_direct)
    all_strings = list(walk_strings(doc_direct)) + list(walk_strings(doc_dep))
    check("no string anywhere in either export equals or contains the secret value",
          all(SECRET_VALUE not in s for s in all_strings))


def main() -> int:
    cases = [
        ("the bundle shape: format, top-level schema_version, requires", shape_case),
        ("a skill item carries resources", skill_resources_case),
        ("export/reimport round-trips an unmodified item byte-identically", round_trip_case),
        ("skill in items, integration in requires — never reversed", dependency_split_case),
        ("a newer schema_version refuses at import, never a verdict", newer_schema_refuses_case),
        ("no credential value ever appears in an exported bundle", no_credential_leak_case),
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
