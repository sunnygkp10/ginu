#!/usr/bin/env python3
"""extensions/53 — `vori/extensions/migrate_apply.py`: the owned-item
migration notification and its one action (Extensions design §2.2.4,
§4.4, §9.2 decision 5; task 53 `migrateapply`).

There is no real schema-2 yet (`EXT_SCHEMA` is 1), so this is proved the
same way task 2's and task 29's own tests prove their own migration
machinery: raise `envelope.EXT_SCHEMA` (and this module's own copy) to 2,
point `migrations.MIGRATIONS_DIR` at a temp package holding one fake
`0002_*.py` hop, and write a fixture item declaring the old format
straight onto disk.

`bootstrap.start()` seeds the six system agents plus a `vori` vocabulary
entry (`vori/storage/vault.py`'s own skeleton), all at whatever
`EXT_SCHEMA` currently is — so once the goal is raised to 2 those become
genuinely outstanding too, correctly. Tests capture that baseline before
adding fixtures and check deltas/membership rather than exact totals, so
this file does not become a change detector for the vault's own seed list.

Guards, the task's own list:
  - a synthetic outstanding migration raises EXACTLY ONE attention item,
    however many items are actually behind
  - "migrate everything" applies it in one vault commit and clears the
    item — the next look already reads no outstanding items
  - `auto_migrate` defaults to on in a fresh settings file
  - a `--kind` filter narrows both `status()` and `apply()`
  - `dry_run` writes nothing and leaves the notification standing
  - one item's hop failing does not lose it, and does not stop the rest
    of the batch from landing in the same commit (SV-8)
  - a skill's nested `vori:` envelope is read and written correctly, not
    mistaken for the native frontmatter around it

Run:  python scripts/test_extensions_migrate_apply.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


STAMP = "2026-09-07T10:00:00Z"

STEP_2 = textwrap.dedent("""\
    def item(kind, env, body):
        if env.get("slug") == "boom":
            raise RuntimeError("simulated hop failure")
        env["marker"] = "from-hop-2"
        return env, body

    def pack(doc):
        return doc
    """)


def agent_text(slug: str, name: str, body: str, *, schema: int = 1) -> str:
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
        "integrations: []",
        "skills: []",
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


def put(vault: Path, rel: str, text: str) -> Path:
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def git_commit(vault: Path) -> None:
    subprocess.run(["git", "-C", str(vault), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(vault), "commit", "-m", "fixture"],
                   check=True, capture_output=True)


def commits(vault: Path) -> int:
    out = subprocess.run(["git", "-C", str(vault), "rev-list", "--count", "HEAD"],
                         capture_output=True, text=True)
    return int(out.stdout.strip() or 0)


def with_steps(root: Path, files: dict[str, str], n: list[int]) -> Path:
    n[0] += 1
    d = root / f"steps-{n[0]}"
    d.mkdir()
    for name, text in files.items():
        (d / name).write_text(text)
    return d


def slugs_of(items) -> set[str]:
    return {i.slug for i in items}


def by_slug(items, slugs):
    want = set(slugs)
    return [i for i in items if i.slug in want]


# ── the setting ─────────────────────────────────────────────────────────

def settings_case() -> None:
    from vori.extensions import migrate_apply as ma

    check("defaults on with nothing set", ma.global_auto_migrate({}) is True)
    check("defaults on with no extensions block",
          ma.global_auto_migrate({"unrelated": 1}) is True)
    check("reads settings.extensions.auto_migrate — off",
          ma.global_auto_migrate({"extensions": {"auto_migrate": False}}) is False)
    check("reads settings.extensions.auto_migrate — on",
          ma.global_auto_migrate({"extensions": {"auto_migrate": True}}) is True)


def fresh_vault_default_case() -> None:
    """A fresh settings file (or none at all) reads on — the actual
    on-disk default, not just the in-memory function default."""
    from vori.extensions import migrate_apply as ma
    from vori.storage import bootstrap

    bootstrap.start(skip_lock=True)
    check("no settings.yaml at all still reads auto_migrate on",
          ma.global_auto_migrate() is True)


# ── nothing outstanding ───────────────────────────────────────────────────

def no_outstanding_case() -> None:
    from vori.extensions import migrate_apply as ma
    from vori.storage import bootstrap, paths
    from vori.storage.writer import VaultWriter

    report = bootstrap.start(skip_lock=True)
    w = VaultWriter(report.vault)

    check("a fresh vault, at the format it was seeded in, has nothing outstanding",
          ma.outstanding() == [])
    check("...so status says zero",
          ma.status() == {"outstanding": 0, "target_schema": ma.EXT_SCHEMA,
                          "by_kind": {}, "items": [], "auto_migrate": True})
    check("...and no attention item", ma.attention_items() == [])

    before = commits(paths.vault())
    out = ma.apply(writer=w, actor="test")
    check("apply() on nothing outstanding writes no commit",
          out.commit is None and out.migrated == [] and out.failed == [])
    check("...and touches no commits at all", commits(paths.vault()) == before)


# ── the core guard: exactly one attention item, one commit, then cleared ──

def notification_and_apply_case() -> None:
    from vori.extensions import envelope, migrate_apply as ma, migrations
    from vori.storage import bootstrap, paths
    from vori.storage.writer import VaultWriter

    report = bootstrap.start(skip_lock=True)
    vault = paths.vault()
    w = VaultWriter(report.vault)

    old_dir = migrations.MIGRATIONS_DIR
    old_env_schema = envelope.EXT_SCHEMA
    old_ma_schema = ma.EXT_SCHEMA
    _n = [0]
    with tempfile.TemporaryDirectory() as tmp:
        migrations.MIGRATIONS_DIR = with_steps(Path(tmp), {"0002_marker.py": STEP_2}, _n)
        envelope.EXT_SCHEMA = 2
        ma.EXT_SCHEMA = 2
        try:
            baseline_n = len(ma.outstanding())
            check("raising the goal makes the vault's own seeded items "
                  "outstanding too — a real fact, not a fixture artefact",
                  baseline_n > 0, baseline_n)

            put(vault, "extensions/agents/alpha.md",
                agent_text("alpha", "Alpha", "Alpha, at format 1."))
            put(vault, "extensions/agents/bravo.md",
                agent_text("bravo", "Bravo", "Bravo, at format 1."))
            git_commit(vault)
            before = commits(vault)

            items = ma.outstanding()
            check("both fixtures now read as outstanding, on top of the baseline",
                  len(items) == baseline_n + 2
                  and {"alpha", "bravo"} <= slugs_of(items),
                  [i.as_dict() for i in items])

            attn = ma.attention_items()
            check("exactly one attention item, whatever the count",
                  len(attn) == 1, attn)
            check("...naming the actual total",
                  str(baseline_n + 2) in attn[0]["text"], attn[0]["text"])
            check("...low priority, tagged, pointed at the settings page",
                  attn[0]["priority"] == "low"
                  and attn[0]["tag"] == "extensions:schema-migration"
                  and attn[0]["ref"] == "/extensions/settings", attn[0])

            out = ma.apply(writer=w, actor="test")
            check("both fixtures migrated, nothing failed",
                  {"alpha", "bravo"} <= slugs_of(out.migrated)
                  and out.failed == [], out.as_dict())
            check("exactly one commit for the whole batch, however many items",
                  commits(vault) == before + 1, f"{before} -> {commits(vault)}")
            check("the commit hash is returned", bool(out.commit))

            alpha = (vault / "extensions/agents/alpha.md").read_text()
            check("the migrated bytes carry the hop's change and the new schema",
                  "marker: from-hop-2" in alpha and "schema_version: 2" in alpha, alpha)
            check("the body survived untouched",
                  "Alpha, at format 1." in alpha)

            check("nothing is outstanding any more", ma.outstanding() == [])
            check("the attention item is cleared, with no separate call needed",
                  ma.attention_items() == [])
        finally:
            migrations.MIGRATIONS_DIR = old_dir
            envelope.EXT_SCHEMA = old_env_schema
            ma.EXT_SCHEMA = old_ma_schema


# ── --kind narrows both status() and apply() ─────────────────────────────

def kind_filter_case() -> None:
    from vori.extensions import envelope, migrate_apply as ma, migrations
    from vori.storage import bootstrap, paths
    from vori.storage.writer import VaultWriter

    report = bootstrap.start(skip_lock=True)
    vault = paths.vault()
    w = VaultWriter(report.vault)

    old_dir = migrations.MIGRATIONS_DIR
    old_env_schema = envelope.EXT_SCHEMA
    old_ma_schema = ma.EXT_SCHEMA
    _n = [0]
    with tempfile.TemporaryDirectory() as tmp:
        migrations.MIGRATIONS_DIR = with_steps(Path(tmp), {"0002_marker.py": STEP_2}, _n)
        envelope.EXT_SCHEMA = 2
        ma.EXT_SCHEMA = 2
        try:
            baseline_agents = len(ma.outstanding(kind="agent"))

            put(vault, "extensions/agents/charlie.md",
                agent_text("charlie", "Charlie", "Charlie, at format 1."))
            put(vault, "extensions/skills/delta/SKILL.md",
                skill_text("delta", "Delta", "Delta, a synthetic skill body."))
            git_commit(vault)
            before = commits(vault)

            check("both new kinds read as outstanding with no filter",
                  {"agent", "skill"} <= {i.kind for i in ma.outstanding()})
            check("--kind agent narrows status() to just that kind",
                  ma.status(kind="agent")["by_kind"] == {"agent": baseline_agents + 1},
                  ma.status(kind="agent"))
            check("--kind skill sees only the skill",
                  slugs_of(ma.outstanding(kind="skill")) == {"delta"})

            out = ma.apply(kind="agent", writer=w, actor="test")
            check("charlie was migrated under the kind filter",
                  "charlie" in slugs_of(out.migrated), out.as_dict())
            check("the skill was NOT touched by the agent-only apply",
                  "delta" not in slugs_of(out.migrated), out.as_dict())
            check("one commit for the filtered apply",
                  commits(vault) == before + 1, f"{before} -> {commits(vault)}")
            check("the skill is still outstanding, charlie is not — a skill's "
                  "nested vori: envelope was read correctly, not skipped as "
                  "already current",
                  "delta" in slugs_of(ma.outstanding())
                  and "charlie" not in slugs_of(ma.outstanding()), ma.outstanding())

            skill_out = ma.apply(kind="skill", writer=w, actor="test")
            check("the skill migrates through its own nested envelope",
                  slugs_of(skill_out.migrated) == {"delta"}, skill_out.as_dict())
            text = (vault / "extensions/skills/delta/SKILL.md").read_text()
            check("the native frontmatter (name/description) survived untouched",
                  "name: delta" in text and "description: a synthetic fixture skill" in text,
                  text)
            check("the nested vori: block carries the migration",
                  "marker: from-hop-2" in text and "schema_version: 2" in text, text)

            # mop up whatever the vault's own baseline (the seeded vocab
            # entry) left behind — an unfiltered apply is still "everything"
            ma.apply(writer=w, actor="test")
            check("nothing outstanding left at all", ma.outstanding() == [])
        finally:
            migrations.MIGRATIONS_DIR = old_dir
            envelope.EXT_SCHEMA = old_env_schema
            ma.EXT_SCHEMA = old_ma_schema


# ── dry_run writes nothing ────────────────────────────────────────────────

def dry_run_case() -> None:
    from vori.extensions import envelope, migrate_apply as ma, migrations
    from vori.storage import bootstrap, paths
    from vori.storage.writer import VaultWriter

    report = bootstrap.start(skip_lock=True)
    vault = paths.vault()
    w = VaultWriter(report.vault)

    old_dir = migrations.MIGRATIONS_DIR
    old_env_schema = envelope.EXT_SCHEMA
    old_ma_schema = ma.EXT_SCHEMA
    _n = [0]
    with tempfile.TemporaryDirectory() as tmp:
        migrations.MIGRATIONS_DIR = with_steps(Path(tmp), {"0002_marker.py": STEP_2}, _n)
        envelope.EXT_SCHEMA = 2
        ma.EXT_SCHEMA = 2
        try:
            put(vault, "extensions/agents/echo.md",
                agent_text("echo", "Echo", "Echo, at format 1."))
            git_commit(vault)
            before = commits(vault)

            out = ma.apply(writer=w, actor="test", dry_run=True)
            check("dry_run reports echo as something that would move",
                  "echo" in slugs_of(out.migrated), out.as_dict())
            check("...but writes no commit", out.commit is None)
            check("no commit actually landed", commits(vault) == before)
            check("the file on disk is untouched",
                  "schema_version: 1" in (vault / "extensions/agents/echo.md").read_text())
            check("the notification still stands after a dry run",
                  len(ma.attention_items()) == 1)
        finally:
            migrations.MIGRATIONS_DIR = old_dir
            envelope.EXT_SCHEMA = old_env_schema
            ma.EXT_SCHEMA = old_ma_schema


# ── SV-8: a failed hop never loses the original, never blocks the batch ──

def failed_hop_case() -> None:
    from vori.extensions import envelope, migrate_apply as ma, migrations
    from vori.storage import bootstrap, paths
    from vori.storage.writer import VaultWriter

    report = bootstrap.start(skip_lock=True)
    vault = paths.vault()
    w = VaultWriter(report.vault)

    old_dir = migrations.MIGRATIONS_DIR
    old_env_schema = envelope.EXT_SCHEMA
    old_ma_schema = ma.EXT_SCHEMA
    _n = [0]
    with tempfile.TemporaryDirectory() as tmp:
        migrations.MIGRATIONS_DIR = with_steps(Path(tmp), {"0002_marker.py": STEP_2}, _n)
        envelope.EXT_SCHEMA = 2
        ma.EXT_SCHEMA = 2
        try:
            put(vault, "extensions/agents/boom.md",
                agent_text("boom", "Boom", "This one's hop always raises."))
            put(vault, "extensions/agents/foxtrot.md",
                agent_text("foxtrot", "Foxtrot", "This one migrates cleanly."))
            git_commit(vault)
            before = commits(vault)
            boom_before = (vault / "extensions/agents/boom.md").read_text()

            out = ma.apply(writer=w, actor="test")
            check("the failing item is named in failed, not migrated",
                  [f["slug"] for f in out.failed] == ["boom"]
                  and "boom" not in slugs_of(out.migrated), out.as_dict())
            check("foxtrot still migrated alongside the failure",
                  "foxtrot" in slugs_of(out.migrated), out.as_dict())
            check("the failing item's bytes are untouched — the original is never lost",
                  (vault / "extensions/agents/boom.md").read_text() == boom_before)
            check("one commit still covers everything that DID succeed",
                  commits(vault) == before + 1, f"{before} -> {commits(vault)}")
            check("the failed item is still outstanding, still worth telling the user about",
                  slugs_of(ma.outstanding()) == {"boom"}, ma.outstanding())
            check("...so the attention item still stands",
                  len(ma.attention_items()) == 1)
        finally:
            migrations.MIGRATIONS_DIR = old_dir
            envelope.EXT_SCHEMA = old_env_schema
            ma.EXT_SCHEMA = old_ma_schema


# ── maybe_auto_apply: the auto_migrate=on half ───────────────────────────

def auto_apply_case() -> None:
    from vori.extensions import envelope, migrate_apply as ma, migrations
    from vori.storage import bootstrap, paths
    from vori.storage.writer import VaultWriter

    report = bootstrap.start(skip_lock=True)
    vault = paths.vault()
    w = VaultWriter(report.vault)

    check("nothing to do on a vault that is already current",
          ma.maybe_auto_apply(writer=w) is None)

    old_dir = migrations.MIGRATIONS_DIR
    old_env_schema = envelope.EXT_SCHEMA
    old_ma_schema = ma.EXT_SCHEMA
    _n = [0]
    with tempfile.TemporaryDirectory() as tmp:
        migrations.MIGRATIONS_DIR = with_steps(Path(tmp), {"0002_marker.py": STEP_2}, _n)
        envelope.EXT_SCHEMA = 2
        ma.EXT_SCHEMA = 2
        try:
            put(vault, "extensions/agents/golf.md",
                agent_text("golf", "Golf", "Golf, at format 1."))
            git_commit(vault)

            out = ma.maybe_auto_apply(writer=w, actor="vori")
            check("auto_migrate on applies without being asked",
                  out is not None and "golf" in slugs_of(out.migrated),
                  None if out is None else out.as_dict())
            check("nothing outstanding afterward", ma.outstanding() == [])

            out2 = ma.maybe_auto_apply(writer=w, actor="vori")
            check("nothing left to auto-apply the second time", out2 is None)
        finally:
            migrations.MIGRATIONS_DIR = old_dir
            envelope.EXT_SCHEMA = old_env_schema
            ma.EXT_SCHEMA = old_ma_schema


# ── the items= seam: act on a result already in hand ─────────────────────

def items_seam_case() -> None:
    """`apply(items=...)` acts on exactly what it is given, without
    re-scanning the vault — the seam a caller who already ran `status()`
    (or a screen showing a filtered list) uses instead of paying for a
    second walk of every kind's directory."""
    from vori.extensions import envelope, migrate_apply as ma, migrations
    from vori.storage import bootstrap, paths
    from vori.storage.writer import VaultWriter

    report = bootstrap.start(skip_lock=True)
    vault = paths.vault()
    w = VaultWriter(report.vault)

    old_dir = migrations.MIGRATIONS_DIR
    old_env_schema = envelope.EXT_SCHEMA
    old_ma_schema = ma.EXT_SCHEMA
    _n = [0]
    with tempfile.TemporaryDirectory() as tmp:
        migrations.MIGRATIONS_DIR = with_steps(Path(tmp), {"0002_marker.py": STEP_2}, _n)
        envelope.EXT_SCHEMA = 2
        ma.EXT_SCHEMA = 2
        try:
            put(vault, "extensions/agents/hotel.md",
                agent_text("hotel", "Hotel", "Hotel, at format 1."))
            put(vault, "extensions/agents/india.md",
                agent_text("india", "India", "India, at format 1."))
            git_commit(vault)
            before = commits(vault)

            picked = by_slug(ma.outstanding(), ["hotel"])
            out = ma.apply(items=picked, writer=w, actor="test")
            check("only the handed-in item was migrated",
                  slugs_of(out.migrated) == {"hotel"}, out.as_dict())
            check("one commit for the explicit selection",
                  commits(vault) == before + 1, f"{before} -> {commits(vault)}")
            check("india, never handed in, is still outstanding",
                  "india" in slugs_of(ma.outstanding()), ma.outstanding())
        finally:
            migrations.MIGRATIONS_DIR = old_dir
            envelope.EXT_SCHEMA = old_env_schema
            ma.EXT_SCHEMA = old_ma_schema


def main() -> int:
    cases = [
        ("the setting, standalone", settings_case),
        ("a fresh vault defaults auto_migrate on", fresh_vault_default_case),
        ("nothing outstanding", no_outstanding_case),
        ("exactly one attention item; migrate everything, one commit, cleared",
         notification_and_apply_case),
        ("--kind narrows status() and apply()", kind_filter_case),
        ("dry_run writes nothing", dry_run_case),
        ("a failed hop never loses the original, never blocks the batch",
         failed_hop_case),
        ("maybe_auto_apply — the auto_migrate=on half", auto_apply_case),
        ("apply(items=...) acts on exactly what it's given", items_seam_case),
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
