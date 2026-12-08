#!/usr/bin/env python3
"""extensions/9 — the Agents area module (`vori/extensions/agents.py`,
Extensions design §3.1.2, decisions §6-7, implementation task 9 `agentdef`).

Guards, the spec's own list:
  - CRUD round-trips: create, get, update, delete, list all agree
  - case-insensitive slug/name collisions across a fixture table are
    refused, at create and at rename-on-update
  - `tier: apex` is refused at create, naming the engine table
  - an edit attempt on a fixture `system: true` item's `tier` is refused
    while its `name` succeeds
  - a body over 32,000 characters is refused

Plus the two "warn, don't refuse" degrades the spec calls for explicitly
(unknown integrations/skills/output_surface until tasks 25/15/19 exist,
and a body over 16,000 but under the refusal ceiling).

Run:  python scripts/test_extensions_agent_def.py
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


def refused(fn, code: str | None = None) -> str:
    """Run `fn`, returning the `HandlerError` message, or '' if it did not
    raise one. `code`, when given, is checked too."""
    from vori.state.registry import HandlerError

    try:
        fn()
    except HandlerError as e:
        if code is not None and e.code != code:
            return f"__WRONG_CODE__ got {e.code!r}, wanted {code!r}: {e.message}"
        return e.message
    return ""


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori.extensions import agents
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)

        print("create / get round-trip")
        row = agents.create_agent(
            {"name": "The Reviewer", "use_when": "reviewing a diff",
             "tier": "standard", "mandate": "tests", "spoken": "the reviewer",
             "body": "You review diffs."},
            writer=w, actor="test")
        check("create returns the row", row["name"] == "The Reviewer", row)
        check("slug derived from name", row["slug"] == "the-reviewer", row["slug"])
        check("tier persisted", row["tier"] == "standard")
        check("mandate persisted", row["mandate"] == "tests")
        check("kind is agent", row["kind"] == "agent")
        check("not modified (no source)", row["modified"] is None, str(row["modified"]))
        check("no warnings on a clean create", row["warnings"] == [], row["warnings"])

        fetched = agents.get_agent("the-reviewer")
        check("get finds it", fetched is not None)
        check("get agrees with create", fetched["name"] == "The Reviewer" and
              fetched["body"].strip() == "You review diffs.")

        listed = [r["slug"] for r in agents.list_agents()]
        check("list includes it", "the-reviewer" in listed, listed)

        print("update round-trip")
        updated = agents.update_agent(
            "the-reviewer", {"use_when": "reviewing a pull request", "spoken": "the critic"},
            writer=w, actor="test")
        check("use_when changed", updated["use_when"] == "reviewing a pull request")
        check("spoken changed", updated["spoken"] == "the critic")
        check("name untouched by a partial patch", updated["name"] == "The Reviewer")
        refetched = agents.get_agent("the-reviewer")
        check("update persisted to disk", refetched["use_when"] == "reviewing a pull request")

        print("delete round-trip")
        agents.delete_agent("the-reviewer", writer=w, actor="test")
        check("get is None after delete", agents.get_agent("the-reviewer") is None)
        check("list no longer has it",
              "the-reviewer" not in [r["slug"] for r in agents.list_agents()])

        print("get/update/delete on a slug that never existed")
        check("get returns None", agents.get_agent("no-such-agent") is None)
        msg = refused(lambda: agents.update_agent(
            "no-such-agent", {"name": "X"}, writer=w, actor="test"), "not_found")
        check("update refuses not_found", msg != "", msg)
        msg = refused(lambda: agents.delete_agent("no-such-agent", writer=w, actor="test"),
                      "not_found")
        check("delete refuses not_found", msg != "", msg)

        # Names here avoid the six system agents a vault is seeded with
        # (task 10) — colliding with one of those is its own case, and it
        # belongs in test_extensions_agent_spine.py, not here.
        print("case-insensitive collisions")
        agents.create_agent({"name": "Auditor", "body": ""}, writer=w, actor="test")
        msg = refused(lambda: agents.create_agent(
            {"name": "AUDITOR", "body": ""}, writer=w, actor="test"), "conflict")
        check("same name, different case, refused at create", msg != "", msg)
        msg = refused(lambda: agents.create_agent(
            {"name": "Someone Else", "slug": "auditor", "body": ""}, writer=w, actor="test"),
            "conflict")
        check("colliding slug refused even with a different name", msg != "", msg)

        agents.create_agent({"name": "Curator", "body": ""}, writer=w, actor="test")
        msg = refused(lambda: agents.update_agent(
            "curator", {"name": "auditor"}, writer=w, actor="test"), "conflict")
        check("renaming into a collision on update is refused too", msg != "", msg)

        print("tier: apex refused at create")
        msg = refused(lambda: agents.create_agent(
            {"name": "Apex Tester", "tier": "apex", "body": ""}, writer=w, actor="test"),
            "invalid")
        check("apex refused", msg != "", msg)
        check("names the engine table", "engine table" in msg or "Settings" in msg, msg)
        check("apex agent was never written", agents.get_agent("apex-tester") is None)

        print("tier: an unknown tier is refused too")
        msg = refused(lambda: agents.create_agent(
            {"name": "Bad Tier", "tier": "medium", "body": ""}, writer=w, actor="test"),
            "invalid")
        check("unknown tier refused", msg != "", msg)

        print("mandate: an unknown mandate is refused")
        msg = refused(lambda: agents.create_agent(
            {"name": "Bad Mandate", "mandate": "yolo", "body": ""}, writer=w, actor="test"),
            "invalid")
        check("unknown mandate refused", msg != "", msg)

        print("system: true — locked-field enforcement (AG-6)")
        sys_row = agents.create_agent(
            {"name": "verifier", "slug": "analyst-spine", "system": True,
             "tier": "deep", "mandate": "read_only", "body": ""},
            writer=w, actor="test")
        check("fixture created as system", sys_row["system"] is True)
        msg = refused(lambda: agents.update_agent(
            "analyst-spine", {"tier": "light"}, writer=w, actor="test"), "invalid")
        check("tier edit on a system agent refused", msg != "", msg)
        check("refusal names the locked field", "tier" in msg, msg)
        still = agents.get_agent("analyst-spine")
        check("tier unchanged on disk", still["tier"] == "deep", still["tier"])

        renamed = agents.update_agent(
            "analyst-spine", {"name": "the analyst"}, writer=w, actor="test")
        check("name edit on a system agent succeeds", renamed["name"] == "the analyst",
              renamed["name"])
        check("slot fields still untouched by the rename",
              renamed["tier"] == "deep" and renamed["mandate"] == "read_only")

        msg = refused(lambda: agents.update_agent(
            "analyst-spine", {"mandate": "code", "tools": ["bash"]}, writer=w, actor="test"),
            "invalid")
        check("mandate+tools edit on a system agent refused together", msg != "", msg)
        check("names both locked fields",
              "mandate" in msg and "tools" in msg, msg)

        msg = refused(lambda: agents.update_agent(
            "analyst-spine", {"slug": "renamed-slug"}, writer=w, actor="test"), "invalid")
        check("slug edit refused on a system agent", msg != "", msg)

        msg = refused(lambda: agents.delete_agent(
            "analyst-spine", writer=w, actor="test"), "invalid")
        check("delete refused on a system agent", msg != "", msg)
        check("system agent survives the refused delete",
              agents.get_agent("analyst-spine") is not None)

        print("slug is never editable, even on a plain user agent")
        agents.create_agent({"name": "Plain Agent", "body": ""}, writer=w, actor="test")
        msg = refused(lambda: agents.update_agent(
            "plain-agent", {"slug": "renamed"}, writer=w, actor="test"), "invalid")
        check("slug edit refused on a user agent too", msg != "", msg)

        print("body length: warns past 16,000, refuses past 32,000")
        warn_row = agents.create_agent(
            {"name": "Long Body", "body": "x" * 20_000}, writer=w, actor="test")
        check("a long-but-legal body is written", len(warn_row["body"].rstrip()) == 20_000)
        check("it carries a warning", any("body" in w_ for w_ in warn_row["warnings"]),
              warn_row["warnings"])

        msg = refused(lambda: agents.create_agent(
            {"name": "Too Long", "body": "x" * 32_001}, writer=w, actor="test"), "invalid")
        check("a body over 32,000 chars is refused", msg != "", msg)
        check("names body in the refusal", "body" in msg, msg)
        check("the over-long agent was never written",
              agents.get_agent("too-long") is None)

        exactly_max = agents.create_agent(
            {"name": "Exactly Max", "body": "x" * 32_000}, writer=w, actor="test")
        check("exactly 32,000 chars is accepted", len(exactly_max["body"].rstrip()) == 32_000)

        print("unknown integrations/skills/output_surface degrade to a warning, not a refusal")
        degraded = agents.create_agent(
            {"name": "Reaches Out", "body": "", "integrations": ["not-yet-a-thing"],
             "skills": ["also-not-yet"], "output_surface": "no-surface-yet"},
            writer=w, actor="test")
        check("agent with unknown references is still written",
              degraded["integrations"] == ["not-yet-a-thing"])
        check("it carries a warning per unknown reference",
              len(degraded["warnings"]) >= 3, degraded["warnings"])
        check("none of the warnings are refusals (the agent exists)",
              agents.get_agent("reaches-out") is not None)

        print("permissions ceiling (permission modes §3.2, T17)")
        from vori import roles
        capped = agents.create_agent(
            {"name": "Capped", "body": "", "ceiling": "edit"}, writer=w, actor="test")
        check("a ceiling given at create is stored", capped["ceiling"] == "edit",
              capped.get("ceiling"))
        check("the facade row carries it",
              any(r.get("ceiling") == "edit" for r in agents.list_agents()
                  if r["slug"] == "capped"))
        check("the role built from it has it",
              roles._user_role(agents.get_agent("capped")).ceiling == "edit")
        check("an agent created without one stores the mandate default (\"\")",
              agents.get_agent("plain-agent")["ceiling"] == "")
        msg = refused(lambda: agents.create_agent(
            {"name": "Bad Ceiling", "body": "", "ceiling": "bypassPermissions"},
            writer=w, actor="test"), "invalid")
        check("a ceiling that is not a Ginu mode is refused at create",
              "ceiling" in msg and agents.get_agent("bad-ceiling") is None, msg)
        msg = refused(lambda: agents.update_agent(
            "capped", {"ceiling": "yolo"}, writer=w, actor="test"), "invalid")
        check("…and at update, leaving the stored one",
              "ceiling" in msg and agents.get_agent("capped")["ceiling"] == "edit", msg)
        back = agents.update_agent("capped", {"ceiling": ""}, writer=w, actor="test")
        check("\"\" puts it back on the default", back["ceiling"] == "")
        msg = refused(lambda: agents.update_agent(
            "analyst-spine", {"ceiling": "full_auto"}, writer=w, actor="test"), "invalid")
        check("a system agent's ceiling is locked (AG-6)", "ceiling" in msg, msg)

        print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
        return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
