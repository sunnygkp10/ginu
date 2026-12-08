#!/usr/bin/env python3
"""extensions/12 — `ext agent` verbs and voice-first creation
(`vori/extensions/agent_verbs.py`, Extensions design §3.1.2, decisions §6-7,
implementation task 12 `agentverbs`).

Guards, the spec's own list:
  - create refuses to save without an accepted use-when
  - a drafted use-when is returned to the caller for acceptance rather than
    written immediately
  - enable/disable flips `enabled` only
  - the nine tier×mandate pairs are all accepted and each resolves to the
    right slot label or `-`

Plus install's own gate (the same proposal shape, PR-15) and its collision
refusal, and the plain CRUD doors (edit/delete/list/show).

Run:  python scripts/test_extensions_agent_verbs.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def refused(fn, code: str | None = None) -> str:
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

        from vori.extensions import agent_verbs as verbs
        from vori.extensions import agents
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)

        print("create: never saves without acceptance")
        proposal = verbs.create(
            {"name": "Helper Bot",
             "description": "Handles quick file lookups for the team. Also answers questions."},
            writer=w, actor="test")
        check("status is proposed", proposal["status"] == "proposed", proposal)
        check("use_when is drafted from the description",
              proposal["use_when"] == "Handles quick file lookups for the team.",
              proposal["use_when"])
        check("body is drafted from the description",
              "quick file lookups" in proposal["body"], proposal["body"])
        check("nothing was written", agents.get_agent("helper-bot") is None)
        check("proposal carries a slot label",
              proposal["slot"] == verbs.slot_label(agents.DEFAULT_TIER, agents.DEFAULT_MANDATE),
              proposal["slot"])

        print("create: a caller-composed draft is echoed back untouched, still unsaved")
        composed = verbs.create(
            {"name": "Helper Bot", "use_when": "look things up fast",
             "body": "You look things up fast for the team."},
            writer=w, actor="test")
        check("status is proposed", composed["status"] == "proposed")
        check("caller's use_when wins over the heuristic",
              composed["use_when"] == "look things up fast", composed["use_when"])
        check("still nothing written", agents.get_agent("helper-bot") is None)

        print("create: accepted=True is what actually saves")
        saved = verbs.create(
            {"name": "Helper Bot", "use_when": "look things up fast",
             "body": "You look things up fast for the team.",
             "tier": "light", "mandate": "code"},
            accepted=True, writer=w, actor="test")
        check("row was written", saved.get("slug") == "helper-bot", saved)
        check("use_when persisted", saved["use_when"] == "look things up fast")
        check("row carries a slot", saved["slot"] == "assistant", saved["slot"])
        check("really is on disk now", agents.get_agent("helper-bot") is not None)

        print("create: accepted=True with no writer is refused")
        msg = refused(lambda: verbs.create(
            {"name": "No Writer", "use_when": "x", "body": "y"}, accepted=True),
            "invalid")
        check("refused", msg != "", msg)

        print("create: name is required")
        msg = refused(lambda: verbs.create({}, writer=w, actor="test"), "invalid")
        check("refused", msg != "", msg)

        print("enable/disable flips `enabled` only")
        before = verbs.show("helper-bot")
        check("starts enabled", before["enabled"] is True)
        off = verbs.disable("helper-bot", writer=w, actor="test")
        check("disabled", off["enabled"] is False)
        check("use_when untouched by disable", off["use_when"] == before["use_when"])
        check("tier untouched by disable", off["tier"] == before["tier"])
        on = verbs.enable("helper-bot", writer=w, actor="test")
        check("re-enabled", on["enabled"] is True)
        check("body untouched by enable/disable round trip",
              on["body"].strip() == before["body"].strip())

        print("plain CRUD doors")
        listed = [r["slug"] for r in verbs.list_agents()]
        check("list includes it", "helper-bot" in listed, listed)
        edited = verbs.edit("helper-bot", {"spoken": "the helper"}, writer=w, actor="test")
        check("edit applied", edited["spoken"] == "the helper")
        shown = verbs.show("helper-bot")
        check("show carries the edit", shown["spoken"] == "the helper")
        check("show carries a slot label", shown["slot"] == "assistant", shown["slot"])
        check("show on a missing slug is None", verbs.show("no-such-agent") is None)
        verbs.delete("helper-bot", writer=w, actor="test")
        check("deleted", agents.get_agent("helper-bot") is None)

        print("decision 7/7a: all nine tier×mandate pairs, computed slot labels")
        expected = {
            ("light", "code"): "assistant",
            ("light", "tests"): "—",
            ("light", "read_only"): "—",
            ("standard", "code"): "specialist",
            ("standard", "tests"): "reviewer",
            ("standard", "read_only"): "planner",
            ("deep", "code"): "lead",
            ("deep", "tests"): "—",
            ("deep", "read_only"): "analyst",
        }
        for (tier, mandate), want in expected.items():
            got = verbs.slot_label(tier, mandate)
            check(f"{tier}+{mandate} -> {want!r}", got == want, got)

            row = verbs.create(
                {"name": f"Pair {tier} {mandate}", "use_when": "x", "body": "y",
                 "tier": tier, "mandate": mandate},
                accepted=True, writer=w, actor="test")
            check(f"{tier}+{mandate} accepted at create", row["tier"] == tier and
                  row["mandate"] == mandate, row)
            check(f"{tier}+{mandate} row's own slot matches", row["slot"] == want, row["slot"])

        print("install: a bare paste with no use-when is proposed, not saved")
        proposed = verbs.install(text="# Filer\n\nKeeps files organized.", writer=w, actor="test")
        check("status is proposed", proposed["status"] == "proposed", proposed)
        check("name from the heading", proposed["name"] == "Filer", proposed)
        check("nothing written", agents.get_agent("filer") is None)

        print("install: supplying use_when= finishes it")
        installed = verbs.install(
            text="# Filer\n\nKeeps files organized.",
            use_when="organizing files", writer=w, actor="test")
        check("installed", installed.get("slug") == "filer", installed)
        check("use_when saved", installed["use_when"] == "organizing files")
        check("carries a slot", installed["slot"] == "specialist", installed["slot"])

        print("install: a name collision is refused (task 29 stub)")
        msg = refused(lambda: verbs.install(
            text="# Filer\n\nA second one.", use_when="also organizing files",
            writer=w, actor="test"), "conflict")
        check("refused", msg != "", msg)

        print("install: a frontmatter source with its own use_when installs in one call")
        fm_text = (
            "---\n"
            "kind: agent\n"
            "name: Scheduler\n"
            "use_when: booking meetings\n"
            "tier: standard\n"
            "mandate: read_only\n"
            "---\n"
            "You book meetings.\n"
        )
        fm_row = verbs.install(text=fm_text, writer=w, actor="test")
        check("installed immediately, no proposal", fm_row.get("status") != "proposed", fm_row)
        check("tier carried through", fm_row["tier"] == "standard", fm_row)
        check("mandate carried through", fm_row["mandate"] == "read_only", fm_row)
        check("slot computed", fm_row["slot"] == "planner", fm_row["slot"])

        print("install: exactly one of text/url/path is required")
        msg = refused(lambda: verbs.install(writer=w, actor="test"), "invalid")
        check("refused with none given", msg != "", msg)
        msg = refused(lambda: verbs.install(
            text="a", path="b", writer=w, actor="test"), "invalid")
        check("refused with two given", msg != "", msg)

        print("install: the url door goes through a fake fetcher")
        fetched = verbs.install(
            url="https://example.invalid/agent.md",
            fetch_url=lambda _u: "# Fetched\n\nDoes fetched things.",
            use_when="doing fetched things", writer=w, actor="test")
        check("installed via the fake fetch", fetched.get("slug") == "fetched", fetched)

        print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
        return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
