#!/usr/bin/env python3
"""extensions/29 — `vori/extensions/install.py`: the one install / export /
dedup path (Extensions design §2.6, §2.8, §5.4; task 29 `installcore`).

Guards, the spec's own list:
  - all four verdicts on synthetic items: `new`, `identical` (skipped with
    no question), `differs`, `differs-modified` (diff always shown)
  - replace / keep mine / install alongside, with in-bundle references
    re-pointed — both the typed bare-slug form (an agent's `skills:`) and
    the `<kind>:<slug>` form in a body — inside one multi-item bundle that
    lands as exactly one vault commit
  - "and do the same for the rest" is offered on the first collision of a
    multi-item install, and the `"*"` key answers the rest
  - a secret-lint hit strikes exactly one item from an export and the
    export continues
  - `clamp()` is a proven no-op against the empty baseline — the seam
    runs, the item comes back unchanged, the change list is empty — and a
    proven clamp against a filled one, with `tier` untouched either way
  - a fabricated newer-schema item refuses cleanly at `plan()`, by name,
    and an older one is migrated forward BEFORE the hash comparison, so it
    reads `identical` rather than a bogus `differs`

Plus one drift guard: install's re-point table and `agents.py`'s own
reference-field tables must agree, or an import silently fails to
re-point the field they disagree about.

Run:  python scripts/test_extensions_install.py
"""
from __future__ import annotations

import os
import subprocess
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


def agent_text(slug: str, name: str, body: str, *, schema: int = 1,
               skills: list[str] | None = None, origin: str = "",
               tier: str = "standard", mandate: str = "code",
               tools: list[str] | None = None, extra: str = "") -> str:
    """A synthetic agent file. `origin` records a `source.origin_hash`, so
    a fixture can be made to read `modified`."""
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
    ]
    if origin:
        lines += ["source:", "  kind: file", "  url: fixture",
                  f"  origin_hash: {origin}", f"  installed_at: {STAMP}"]
    lines += [
        "auto_update: inherit",
        f"created: {STAMP}",
        f"updated: {STAMP}",
        f"tier: {tier}",
        f"mandate: {mandate}",
        f"tools: [{', '.join(tools or [])}]",
        "integrations: []",
        f"skills: [{', '.join(skills or [])}]",
        "output_surface: ''",
        "spoken: ''",
    ]
    if extra:
        lines.append(extra)
    lines += ["---", "", body, ""]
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


def commits(vault: Path) -> int:
    out = subprocess.run(["git", "-C", str(vault), "rev-list", "--count", "HEAD"],
                         capture_output=True, text=True)
    return int(out.stdout.strip() or 0)


# ── the four verdicts ────────────────────────────────────────────────────

def verdicts_case() -> None:
    from vori.extensions import install
    from vori.storage import bootstrap, paths

    bootstrap.start(skip_lock=True)
    vault = paths.vault()

    # bravo: installed byte-identical to what arrives
    bravo = agent_text("bravo", "Bravo", "Bravo body.")
    put(vault, "extensions/agents/bravo.md", bravo)
    # charlie: installed, different, and *not* modified (no origin to
    # compare against, so `modified` is None — which is not `False`)
    put(vault, "extensions/agents/charlie.md",
        agent_text("charlie", "Charlie", "The installed Charlie."))
    # delta: installed, different, and modified — its recorded origin_hash
    # does not match its own bytes
    put(vault, "extensions/agents/delta.md",
        agent_text("delta", "Delta", "Delta, since edited by hand.",
                   origin="sha256:" + "0" * 64))

    incoming = [
        row("agent", "alpha", agent_text("alpha", "Alpha", "Alpha body.")),
        row("agent", "bravo", bravo),
        row("agent", "charlie", agent_text("charlie", "Charlie", "The incoming Charlie.")),
        row("agent", "delta", agent_text("delta", "Delta", "The incoming Delta.")),
    ]
    p = install.plan(incoming)
    got = {r.slug: r.verdict for r in p.rows}
    check("new: nothing local", got.get("alpha") == install.NEW, str(got))
    check("identical: same body_hash", got.get("bravo") == install.IDENTICAL, str(got))
    check("differs: local unmodified", got.get("charlie") == install.DIFFERS, str(got))
    check("differs-modified: local edited",
          got.get("delta") == install.DIFFERS_MODIFIED, str(got))

    by = {r.slug: r for r in p.rows}
    check("identical never asks", not by["bravo"].asks)
    check("new never asks", not by["alpha"].asks)
    check("the two collisions ask", by["charlie"].asks and by["delta"].asks)
    check("differs-modified always shows its diff",
          by["delta"].show_diff and by["delta"].diff.strip() != "")
    check("modified is three-valued (None, not False)",
          by["charlie"].modified is None and by["delta"].modified is True,
          f"{by['charlie'].modified!r} / {by['delta'].modified!r}")
    check("the questions are exactly the two collisions",
          [r.slug for r in p.questions] == ["charlie", "delta"])
    check("bulk answer offered on a multi-collision install", p.bulk_offer)

    ask = p.ask()
    check("the ask names the first collision and its three options",
          ask is not None and ask["ref"] == "agent:charlie"
          and [o["id"] for o in ask["options"]] == list(install.RESOLUTIONS),
          str(ask))
    check("the ask carries `and do the same for the rest`",
          ask is not None and ask.get("bulk", {}).get("id") == install.ALL)
    check("the summary says one commit",
          "one vault commit" in p.summary, p.summary)

    # matching falls back to name within the kind
    renamed = agent_text("charlie-elsewhere", "Charlie", "Yet another Charlie.")
    p2 = install.plan([row("agent", "charlie-elsewhere", renamed)])
    check("match by name when the slug misses",
          p2.rows[0].match_by == "name" and p2.rows[0].verdict == install.DIFFERS,
          f"{p2.rows[0].match_by} / {p2.rows[0].verdict}")


# ── resolutions, re-pointing, one commit ─────────────────────────────────

def resolutions_case() -> None:
    from vori.extensions import install
    from vori.storage import bootstrap, paths
    from vori.storage.writer import VaultWriter

    report = bootstrap.start(skip_lock=True)
    vault = paths.vault()
    w = VaultWriter(report.vault)

    bravo = agent_text("bravo", "Bravo", "Bravo body.")
    put(vault, "extensions/agents/bravo.md", bravo)
    put(vault, "extensions/agents/charlie.md",
        agent_text("charlie", "Charlie", "The installed Charlie."))
    put(vault, "extensions/agents/delta.md",
        agent_text("delta", "Delta", "Delta, since edited by hand.",
                   origin="sha256:" + "0" * 64))
    put(vault, "extensions/skills/raise-review/SKILL.md",
        skill_text("raise-review", "Raise review", "The installed skill."))
    subprocess.run(["git", "-C", str(vault), "add", "-A"], check=True,
                   capture_output=True)
    subprocess.run(["git", "-C", str(vault), "commit", "-m", "fixtures"],
                   check=True, capture_output=True)
    before = commits(vault)

    # `echo` names the skill both ways a reference is written: the typed
    # bare-slug field, and `<kind>:<slug>` in the prose.
    echo = agent_text(
        "echo", "Echo",
        "Delegate to skill:raise-review when a review is needed.",
        skills=["raise-review"])
    bundle = [
        row("agent", "alpha", agent_text("alpha", "Alpha", "Alpha body.")),
        row("agent", "bravo", bravo),
        row("agent", "charlie", agent_text("charlie", "Charlie", "The incoming Charlie.")),
        row("agent", "delta", agent_text("delta", "Delta", "The incoming Delta.")),
        row("skill", "raise-review",
            skill_text("raise-review", "Raise review", "The incoming skill.")),
        row("agent", "echo", echo),
    ]
    p = install.plan(bundle)
    check("three collisions in the bundle", len(p.questions) == 3,
          str([r.slug for r in p.questions]))

    receipt = install.apply(
        p,
        {"agent:charlie": install.REPLACE,
         "agent:delta": install.KEEP,
         "skill:raise-review": install.ALONGSIDE},
        writer=w, actor="test", source={"kind": "file", "url": "fixture.pack"},
        pack="fixtures")

    outcomes = {(r.kind, r.slug): r.outcome for r in receipt.items}
    check("new → installed", outcomes.get(("agent", "alpha")) == install.INSTALLED,
          str(outcomes))
    check("identical → skipped", outcomes.get(("agent", "bravo")) == install.SKIPPED,
          str(outcomes))
    check("replace → replaced", outcomes.get(("agent", "charlie")) == install.REPLACED,
          str(outcomes))
    check("keep mine → kept-mine", outcomes.get(("agent", "delta")) == install.KEPT_MINE,
          str(outcomes))
    check("alongside → renamed",
          outcomes.get(("skill", "raise-review-2")) == install.RENAMED, str(outcomes))

    check("one vault commit for the whole plan", commits(vault) == before + 1,
          f"{before} → {commits(vault)}")
    check("the summary says one commit and names the directories",
          "one vault commit" in receipt.summary
          and "outside git" in receipt.summary, receipt.summary)

    # the renamed copy, and the two reference forms re-pointed
    new_skill = vault / "extensions/skills/raise-review-2/SKILL.md"
    check("the renamed skill was written", new_skill.is_file())
    check("the original skill was left alone",
          (vault / "extensions/skills/raise-review/SKILL.md").read_text()
          .find("The installed skill.") >= 0)
    check("the renamed copy is named `<name> (2)`",
          "Raise review (2)" in new_skill.read_text(), new_skill.read_text()[:400])

    echo_file = (vault / "extensions/agents/echo.md").read_text()
    check("typed bare-slug reference re-pointed",
          "raise-review-2" in echo_file and "skills: [raise-review]" not in echo_file,
          echo_file[:600])
    check("<kind>:<slug> reference in the body re-pointed",
          "skill:raise-review-2" in echo_file, echo_file[-300:])

    # replace overwrote, keep mine did not
    check("replace wrote the incoming bytes",
          "The incoming Charlie." in (vault / "extensions/agents/charlie.md").read_text())
    check("keep mine wrote nothing",
          "Delta, since edited by hand." in (vault / "extensions/agents/delta.md").read_text())

    # provenance, so the item reads unmodified the instant it is installed
    p2 = install.plan([row("agent", "alpha", agent_text("alpha", "Alpha", "Alpha body."))])
    check("a just-installed item re-reads as identical",
          p2.rows[0].verdict == install.IDENTICAL, p2.rows[0].verdict)
    check("…and as unmodified, not as `nothing to compare against`",
          p2.rows[0].modified is False, repr(p2.rows[0].modified))
    check("the pack slug is stamped on the provenance",
          "pack: fixtures" in (vault / "extensions/agents/alpha.md").read_text())

    # the N adapter writes, recorded rather than discovered during a revert
    check("the skill's directory write is on the receipt",
          any("raise-review-2" in w_ for w_ in receipt.adapter_writes),
          str(receipt.adapter_writes))

    # an unanswered collision refuses rather than guessing
    from vori.state.registry import HandlerError
    p3 = install.plan([row("agent", "charlie",
                           agent_text("charlie", "Charlie", "A third Charlie."))])
    try:
        install.apply(p3, {}, writer=w, actor="test")
        check("an unanswered collision refuses", False, "it did not raise")
    except HandlerError as e:
        check("an unanswered collision refuses, naming the item",
              "agent:charlie" in e.message, e.message)

    # "and do the same for the rest"
    put(vault, "extensions/agents/foxtrot.md",
        agent_text("foxtrot", "Foxtrot", "Installed foxtrot."))
    put(vault, "extensions/agents/golf.md",
        agent_text("golf", "Golf", "Installed golf."))
    p4 = install.plan([
        row("agent", "foxtrot", agent_text("foxtrot", "Foxtrot", "Incoming foxtrot.")),
        row("agent", "golf", agent_text("golf", "Golf", "Incoming golf.")),
    ])
    r4 = install.apply(p4, {install.ALL: install.KEEP}, writer=w, actor="test")
    check("`*` answers every remaining collision",
          [i.outcome for i in r4.items] == [install.KEPT_MINE, install.KEPT_MINE],
          str([i.outcome for i in r4.items]))

    # two items landing on one file stop the apply rather than letting the
    # later one clobber the earlier one inside a single commit
    p6 = install.plan([
        row("agent", "charlie", agent_text("charlie", "Charlie", "One.")),
        row("agent", "charlie-elsewhere", agent_text("charlie-elsewhere", "Charlie", "Two.")),
    ])
    try:
        install.apply(p6, {install.ALL: install.REPLACE}, writer=w, actor="test")
        check("two items on one path refuse", False, "it did not raise")
    except HandlerError as e:
        check("two items on one path refuse, naming the file",
              "extensions/agents/charlie.md" in e.message, e.message)

    # an install with no source named at all still writes a valid envelope
    p5 = install.plan([row("agent", "hotel", agent_text("hotel", "Hotel", "Pasted."))])
    r5 = install.apply(p5, {}, writer=w, actor="test")
    check("a source-less install writes, and records the door it came through",
          r5.outcome("agent", "hotel") == install.INSTALLED
          and "kind: paste" in (vault / "extensions/agents/hotel.md").read_text(),
          str(r5.as_dict()))


# ── export: the lint strikes one, the export continues ───────────────────

def export_case() -> None:
    from vori.extensions import install
    from vori.storage import bootstrap, paths

    bootstrap.start(skip_lock=True)
    vault = paths.vault()

    put(vault, "extensions/agents/clean.md",
        agent_text("clean", "Clean", "Nothing secret here."))
    put(vault, "extensions/agents/leaky.md",
        agent_text("leaky", "Leaky",
                   "Use ghp_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa to reach it."))

    ex = install.export_plan([("agent", "clean"), "agent:leaky"], name="Two agents")
    slugs = [i["slug"] for i in ex.doc["items"]]
    check("the clean item is exported", slugs == ["clean"], str(slugs))
    check("exactly one item was struck", len(ex.struck) == 1, str(ex.struck))
    check("the struck item is named, with a visible reason",
          ex.struck[0].slug == "leaky" and "GitHub token" in ex.struck[0].reason,
          str(ex.struck[0].as_dict()))
    check("the export did not fail whole", ex.doc["format"] == "vori.pack")

    raw = install.export([("agent", "clean")], name="Two agents")
    check("export() returns bytes", isinstance(raw, bytes) and b"vori.pack" in raw)

    # provenance does not travel, so two exports of an unmodified item
    # carry byte-identical bodies (§2.6 rule 1)
    body = ex.doc["items"][0]["body"]
    check("the exported body has no provenance",
          "source:" not in body and "created:" not in body, body[:400])
    again = install.export_plan([("agent", "clean")], name="Two agents")
    check("two exports of an unmodified item agree byte for byte",
          again.doc["items"][0]["body"] == body)

    # vori's own items are on every vori already (PK-11) — bootstrap seeds
    # six of them, so this needs no fixture
    sysex = install.export_plan([("agent", "hard")], name="System")
    check("a system item is excluded, with a reason",
          sysex.doc["items"] == [] and len(sysex.struck) == 1
          and "Ginu's own" in sysex.struck[0].reason, str(sysex.struck))

    check("every kind that exists today has an empty dependency default",
          all(install.dependencies(install.Item(kind=k, env={}, body="")) == []
              for k in ("agent", "skill", "trigger", "integration",
                        "workflow", "surface", "vocab")))
    check("nothing was pulled in transitively, because nothing declares any",
          ex.doc["requires"] == [], str(ex.doc["requires"]))

    # a round trip: what was exported re-plans as identical
    p = install.plan(ex.doc["items"])
    check("an exported item re-reads as identical",
          [r.verdict for r in p.rows] == [install.IDENTICAL],
          str([(r.slug, r.verdict) for r in p.rows]))


# ── clamp: the seam runs, and today it changes nothing ───────────────────

def clamp_case() -> None:
    from vori.extensions import install
    from vori.storage import bootstrap, paths

    bootstrap.start(skip_lock=True)
    vault = paths.vault()

    baseline_file = vault / install.BASELINE_PATH
    check("the vault ships the baseline as `{}`",
          baseline_file.read_text().strip() in ("{}", ""), baseline_file.read_text())
    check("baseline() reads it as empty", install.baseline() == {})

    item = install.Item.from_text(
        "agent",
        agent_text("greedy", "Greedy", "Wants everything.",
                   tier="deep", mandate="code", tools=["Bash", "Write"]))
    before = item.text
    clamped, changes = install.clamp(item)
    check("the empty baseline clamps nothing", changes == [], str(changes))
    check("…and the item comes back unchanged", clamped.text == before)
    check("…and the original was not mutated either", item.text == before)
    check("tier survives (cost, not permission)", clamped.env["tier"] == "deep")

    # the seam is live, not dead code: fill the baseline and it bites
    baseline_file.write_text("mandate: read_only\ntools: [Read]\n", encoding="utf-8")
    tightened, changes = install.clamp(item)
    check("a filled baseline tightens the mandate toward read_only",
          tightened.env["mandate"] == "read_only", str(tightened.env.get("mandate")))
    check("…and shrinks tools to the intersection",
          tightened.env["tools"] == [], str(tightened.env.get("tools")))
    check("…and says every clamp out loud", len(changes) == 2, str(changes))
    check("…and still never clamps tier", tightened.env["tier"] == "deep")

    # tighten-only: an incoming item stricter than the baseline is left alone
    strict = install.Item.from_text(
        "agent", agent_text("strict", "Strict", "Asks for little.",
                            mandate="read_only", tools=["Read"]))
    kept, changes = install.clamp(strict)
    check("an item already tighter than the baseline is not loosened",
          kept.env["mandate"] == "read_only" and kept.env["tools"] == ["Read"]
          and changes == [], str(changes))
    baseline_file.write_text("{}\n", encoding="utf-8")


# ── the schema gate, and the order it runs in ────────────────────────────

def schema_case(tmp: Path) -> None:
    """The most important ordering in the module: migrate the incoming
    side, *then* compare. A fabricated hop from format 1 to 2 makes the
    two orders give visibly different verdicts."""
    from vori.extensions import envelope, install, migrations
    from vori.storage import bootstrap, paths

    bootstrap.start(skip_lock=True)
    vault = paths.vault()

    # a newer item refuses at plan(), by name, with no verdict at all
    p = install.plan([row("agent", "future",
                          agent_text("future", "Future", "From next year.",
                                     schema=99))])
    check("a newer-schema item refuses at plan()",
          p.rows[0].verdict == install.REFUSED, p.rows[0].verdict)
    check("…naming both formats and what to do",
          "99" in p.rows[0].reason and "Update Ginu" in p.rows[0].reason,
          p.rows[0].reason)
    check("…and it is not one of the four verdicts, so it is never asked",
          p.questions == [] and p.writes == [])

    # now fabricate a hop 1 → 2 and prove the order
    steps = tmp / "steps"
    steps.mkdir(parents=True, exist_ok=True)
    (steps / "0002_marker.py").write_text(
        "def item(kind, env, body):\n"
        "    env['marker'] = 'from-hop-2'\n"
        "    return env, body\n"
        "\n"
        "def pack(doc):\n"
        "    return doc\n", encoding="utf-8")

    old_dir = migrations.MIGRATIONS_DIR
    old_schema = envelope.EXT_SCHEMA
    migrations.MIGRATIONS_DIR = steps
    envelope.EXT_SCHEMA = 2
    install.EXT_SCHEMA = 2
    try:
        # what the local copy looks like *after* the hop has been applied
        put(vault, "extensions/agents/legacy.md",
            agent_text("legacy", "Legacy", "Legacy body.", schema=2,
                       extra="marker: from-hop-2"))
        # the incoming copy is the same item, still written at format 1
        incoming = agent_text("legacy", "Legacy", "Legacy body.", schema=1)
        p = install.plan([row("agent", "legacy", incoming)])
        check("an older item is migrated forward BEFORE the hash comparison",
              p.rows[0].verdict == install.IDENTICAL,
              f"{p.rows[0].verdict} — a `differs` here means the comparison "
              f"ran on unmigrated bytes")
        check("…and no question was raised out of formatting drift",
              p.questions == [])
        check("the migrated item carries the hop's change",
              p.rows[0].item is not None
              and p.rows[0].item.env.get("marker") == "from-hop-2")

        # and the refusal still fires against the raised goal
        p2 = install.plan([row("agent", "legacy",
                               agent_text("legacy", "Legacy", "x", schema=3))])
        check("a newer item still refuses once the goal moves",
              p2.rows[0].verdict == install.REFUSED, p2.rows[0].verdict)
    finally:
        migrations.MIGRATIONS_DIR = old_dir
        envelope.EXT_SCHEMA = old_schema
        install.EXT_SCHEMA = old_schema


# ── the drift guard ──────────────────────────────────────────────────────

def drift_case() -> None:
    from vori.extensions import agents, install

    theirs = {**agents._REF_LIST_FIELDS, **agents._REF_SCALAR_FIELDS}
    check("install's re-point table agrees with agents.py's own",
          install.reference_fields("agent") == theirs,
          f"{install.reference_fields('agent')} vs {theirs}")


def main() -> int:
    cases = [
        ("the four verdicts", verdicts_case),
        ("replace / keep mine / install alongside", resolutions_case),
        ("export: strike one, continue", export_case),
        ("clamp: the PR-21 seam", clamp_case),
        ("export: the reference table", drift_case),
    ]
    for title, fn in cases:
        print(title)
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["VORI_HOME"] = tmp
            os.environ["VORI_CLAUDE_SKILLS"] = str(Path(tmp) / "claude-skills")
            fn()

    print("the schema gate, and the order it runs in")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        os.environ["VORI_CLAUDE_SKILLS"] = str(Path(tmp) / "claude-skills")
        schema_case(Path(tmp))

    print("FAILED" if FAILED else "PASS", f"({FAILED} failure(s))" if FAILED else "")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
