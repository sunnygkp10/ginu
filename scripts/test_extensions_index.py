#!/usr/bin/env python3
"""extensions/5 — `vori/extensions/index.py`: the shared index and the
assembled `EXTENSIONS_MODE` block (Extensions design §2.4, §2.4.2, §5.5).

No area registers real rows yet, so every kind here is a fixture
registered inside the test — which is also the proof that the mechanism
takes its kinds as data.

Guards:
  - fixture kinds produce the three headed sections in the design's shape:
    delegate holds agents/workflows/surfaces, reach holds integrations,
    watches hold triggers, and each row says which kind it is
  - the rules (R1–R9) and the verb grammar are stated once, and an area's
    actions appear only when that area declared them
  - skills are never in the block, however they are registered, and are
    still counted and listed
  - a paused item and one with no use-when are not offered to the router,
    but both still appear in `list()` and in `counts()`
  - a synthetic overflow trips the cap: `system` rows and the active
    product's rows keep their use-when, the rest are named by name only,
    and the block closes with a line pointing at `ext list`
  - the cap holds even when the names alone would overflow
  - `counts()` matches what was registered and publishes `index_chars`
  - `path_for` puts each kind where §2.3 says, including a skill as a
    `SKILL.md` inside its own directory under the vault (decision 4), and
    refuses a slug that is not a slug
  - an area whose `rows()` raises does not take the block down with it
  - nothing routable means no block at all, rather than rules about an
    empty list

Run:  python scripts/test_extensions_index.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.extensions import index  # noqa: E402
from vori.extensions.index import (  # noqa: E402
    DELEGATE, EXT_INDEX_MAX_CHARS, REACH, WATCH,
)

FAILED = 0
TASKCTL = "python -m vori.taskctl"


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def block() -> str:
    """The block as it would reach the prompt, with a stable taskctl."""
    return index.extensions_mode("python")


def section(text: str, heading: str) -> str:
    """Everything under one heading, up to the next one."""
    if heading not in text:
        return ""
    rest = text.split(heading, 1)[1]
    for other in (DELEGATE, REACH, WATCH):
        if other != heading and other in rest:
            rest = rest.split(other, 1)[0]
    return rest


def register_fixtures() -> None:
    index.reset()
    index.register_kind("agent", lambda: [
        {"slug": "on-call", "name": "On-call",
         "use_when": "someone is paged and the runbook is unclear",
         "system": False, "products": ["vori"]},
        {"slug": "scribe", "name": "Scribe", "use_when": "notes need writing up",
         "system": True},
        {"slug": "renamed", "name": "Now called something else",
         "use_when": "the slug no longer matches the name"},
        {"slug": "paused", "name": "Paused one", "use_when": "never, it is off",
         "enabled": False},
        {"slug": "blank", "name": "No use-when yet", "use_when": ""},
    ], actions=["create", "edit", "delete"])
    index.register_kind("workflow", lambda: [
        {"slug": "weekly-report", "name": "Weekly report",
         "use_when": "the week's numbers are wanted"},
    ])
    index.register_kind("surface", lambda: [
        {"slug": "cost-table", "name": "Cost table",
         "use_when": "showing money over time", "inputs": ["rows", "total"]},
    ])
    index.register_kind("integration", lambda: [
        {"slug": "github", "name": "GitHub", "use_when": "issues, PRs and repos"},
    ])
    index.register_kind("trigger", lambda: [
        {"slug": "morning", "name": "Morning check",
         "use_when": "every weekday at eight", "mode": "watching"},
        {"slug": "pre-write", "name": "Pre-write", "use_when": "before a vault write",
         "mode": "hook"},
    ])
    index.register_kind("skill", lambda: [
        {"slug": "deploy", "name": "Deploy", "use_when": "shipping a release"},
    ])


def main() -> int:
    print("the three sections")
    register_fixtures()
    text = block()
    for heading in (DELEGATE, REACH, WATCH):
        check(f"section present: {heading}", heading in text)
    delegate, reach, watch = (section(text, h) for h in (DELEGATE, REACH, WATCH))
    check("agents, workflows and surfaces delegate",
          all(w in delegate for w in ("agents:", "workflows:", "surfaces:")))
    check("integrations are reachable, not delegable",
          "integrations:" in reach and "integrations:" not in delegate)
    check("triggers are watches, not delegable",
          "triggers:" in watch and "triggers:" not in delegate)
    check("every kind says which kind it is",
          all(lbl in text for lbl in
              ("agents:", "workflows:", "surfaces:", "integrations:", "triggers:")))

    print("row shapes")
    check("an agent row is name — use-when",
          "On-call — someone is paged and the runbook is unclear" in delegate)
    check("a surface row names its inputs",
          "Cost table — showing money over time — inputs: rows, total" in delegate)
    check("an integration row is name: use-when",
          "GitHub: issues, PRs and repos" in reach)
    check("a watching trigger says so", "[watching]" in watch)
    check("a hook trigger says so", "[hook]" in watch)
    check("a derivable slug is not repeated",
          "On-call —" in delegate and "(on-call)" not in delegate)
    check("a renamed item shows its slug",
          "Now called something else (renamed)" in delegate)

    print("what is not offered")
    check("a paused item is not in the block", "Paused one" not in text)
    check("an item with no use-when is not in the block", "No use-when yet" not in text)
    check("a paused item is still listed",
          any(r["slug"] == "paused" for r in index.list("agent")))
    check("skills are never in the block",
          "Deploy" not in text and "skills:" not in text and "shipping a release" not in text)
    check("skills are still listed", [r["slug"] for r in index.list("skill")] == ["deploy"])

    print("the rules and the grammar, once")
    check("R2 — a skill is never a routing destination",
          text.count("A SKILL IS NEVER A ROUTING DESTINATION") == 1)
    check("R3 — a workflow beats an agent",
          text.count("A WORKFLOW BEATS AN AGENT ON A TIE") == 1)
    check("R4 — a surface never competes", "A SURFACE NEVER COMPETES" in text)
    check("R5 — an explicit name wins", "AN EXPLICIT NAME BEATS ALL OF THIS" in text)
    check("R6 — no match still means an agent", "but always an agent" in text)
    check("R7 — never ask at routing time", "NEVER ASK WHICH ONE TO USE" in text)
    check("R8 — a trigger is never a destination",
          "A TRIGGER IS NEVER A ROUTING DESTINATION" in text)
    check("R9 — an integration is never a destination",
          "AN INTEGRATION IS NEVER A ROUTING DESTINATION either" in text)
    check("the reference form is kind:slug", "`<kind>:<slug>`" in text)
    check("ext list is in the grammar", "ext list [--kind <kind>]" in text)
    check("ext show is in the grammar", "ext show <kind>:<slug>" in text)
    check("a declared area's actions appear",
          "ext agent create|edit|delete" in text)
    check("an area that declared none prints none", "ext workflow " not in text)

    print("get, list and copies")
    check("get finds a row", (index.get("agent", "on-call") or {}).get("name") == "On-call")
    check("get misses cleanly", index.get("agent", "nope") is None)
    check("get on an unregistered kind misses cleanly",
          index.get("pack", "anything") is None)
    check("list() spans every kind",
          {r["kind"] for r in index.list()} ==
          {"agent", "workflow", "surface", "integration", "trigger", "skill"})
    check("list(kind) is one kind's", {r["kind"] for r in index.list("trigger")} == {"trigger"})
    row = index.get("agent", "on-call")
    row["name"] = "clobbered"
    check("rows are copies", index.get("agent", "on-call")["name"] == "On-call")
    check("a row carries its kind even when the area omits it",
          index.get("workflow", "weekly-report")["kind"] == "workflow")

    print("counts")
    c = index.counts()
    check("agents counted, paused and blank included", c["agent"] == 5)
    check("workflows counted", c["workflow"] == 1)
    check("surfaces counted", c["surface"] == 1)
    check("integrations counted", c["integration"] == 1)
    check("triggers counted", c["trigger"] == 2)
    check("skills counted even though they are not in the block", c["skill"] == 1)
    # The block embeds this interpreter's own taskctl invocation, so the
    # published cost is measured against the block as it is really built.
    check("index_chars is the assembled block",
          c["index_chars"] == len(index.extensions_mode()))
    check("rows_chars is the half the cap governs",
          0 < c["rows_chars"] < c["index_chars"])
    check("uncapped says so", c["capped"] is False)

    print("nothing registered")
    index.reset()
    check("no rules about an empty list", block() == "")
    check("counts still answer", index.counts()["index_chars"] == 0)
    index.register_kind("agent", lambda: [{"slug": "x", "name": "X", "use_when": ""}])
    check("registered but nothing routable is still no block", block() == "")

    print("a broken area")
    index.reset()

    def explodes():
        raise RuntimeError("the vault did not boot")

    index.register_kind("agent", explodes)
    index.register_kind("workflow", lambda: [
        {"slug": "weekly-report", "name": "Weekly report", "use_when": "the numbers"}])
    text = block()
    check("one broken area does not take the prompt down", "Weekly report" in text)
    check("the broken area contributes nothing", "agents:" not in text)
    check("and counts as zero rather than raising", index.counts()["agent"] == 0)

    print("the cap")
    index.reset()
    index.set_active_product("vori")

    def many_agents():
        rows = []
        for i in range(200):
            rows.append({
                "slug": f"agent-{i}", "name": f"Agent {i}",
                "use_when": "a realistically long sentence about when this one "
                            "is the right thing to reach for",
                "system": i < 3,
                "products": ["vori"] if 100 <= i < 103 else ["other"],
            })
        return rows

    index.register_kind("agent", many_agents)
    index.register_kind("trigger", lambda: [
        {"slug": f"watch-{i}", "name": f"Watch {i}", "mode": "watching",
         "use_when": "a long enough reason to make this row cost something real"}
        for i in range(80)])
    text = block()
    c = index.counts()
    check("the cap bit", c["capped"] is True)
    check("the index half is inside the cap", c["rows_chars"] <= EXT_INDEX_MAX_CHARS,
          f"{c['rows_chars']} > {EXT_INDEX_MAX_CHARS}")
    check("system rows keep their use-when",
          "Agent 0 — a realistically long sentence" in text)
    check("the active product's rows keep theirs",
          "Agent 100 — a realistically long sentence" in text)
    check("everything else loses it",
          "Agent 50 — a realistically long sentence" not in text)
    check("but is still named", "Agent 50" in text)
    check("the by-name-only list says what it is", "by name only:" in text)
    check("and the block points at ext list", "ext list` has them all" in text)
    check("counts still count every row, capped or not", c["agent"] == 200)

    print("the cap when even the names do not fit")
    index.reset()
    index.set_active_product("")
    index.register_kind("agent", lambda: [
        {"slug": f"a-{i}", "name": f"An agent with a fairly long display name {i}",
         "use_when": "a long enough reason that this row costs real characters"}
        for i in range(400)])
    text = block()
    c = index.counts()
    check("the cap still holds", c["rows_chars"] <= EXT_INDEX_MAX_CHARS,
          f"{c['rows_chars']} > {EXT_INDEX_MAX_CHARS}")
    check("what could not fit is counted, not silently dropped",
          "more not shown" in text)
    check("and ext list is still offered", "ext list` has them all" in text)

    print("path_for")
    index.reset()
    with tempfile.TemporaryDirectory() as tmp:
        before = os.environ.get("VORI_HOME")
        os.environ["VORI_HOME"] = tmp
        try:
            root = Path(tmp) / "vault"
            check("an agent is markdown",
                  index.path_for("agent", "on-call") == root / "extensions/agents/on-call.md")
            check("a trigger is yaml",
                  index.path_for("trigger", "morning") == root / "extensions/triggers/morning.yaml")
            check("a workflow is yaml",
                  index.path_for("workflow", "weekly") == root / "extensions/workflows/weekly.yaml")
            check("a surface is yaml",
                  index.path_for("surface", "cost") == root / "extensions/surfaces/cost.yaml")
            check("an integration is yaml",
                  index.path_for("integration", "github") == root / "extensions/integrations/github.yaml")
            check("a vocabulary entry is yaml",
                  index.path_for("vocab", "kubectl") == root / "extensions/vocabulary/kubectl.yaml")
            check("a pack receipt is yaml",
                  index.path_for("pack", "oncall") == root / "extensions/packs/oncall.yaml")
            check("a skill is a directory in the vault (decision 4)",
                  index.path_for("skill", "deploy")
                  == root / "extensions/skills/deploy/SKILL.md")
        finally:
            if before is None:
                os.environ.pop("VORI_HOME", None)
            else:
                os.environ["VORI_HOME"] = before
    try:
        index.path_for("agent", "../../etc/passwd")
        check("path_for refuses a slug that is not a slug", False)
    except ValueError:
        check("path_for refuses a slug that is not a slug", True)
    try:
        index.path_for("nonsense", "x")
        check("path_for names the kinds it knows", False)
    except KeyError as e:
        check("path_for names the kinds it knows", "agent" in str(e))

    index.reset()
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
