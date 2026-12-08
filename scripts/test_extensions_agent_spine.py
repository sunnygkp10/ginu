#!/usr/bin/env python3
"""extensions/10 — one single source of truth for the six system agents
(`vori/roles.py`, `vori/extensions/agents.py`, decisions §6, task 10
`agentspine`).

Every background task on this machine is spawned through `--role <word>`,
so what is pinned here is what a person can actually observe:

  - a fresh vault comes with the six system agents, at the six fixed slugs,
    named with the generic words
  - every one of those words spawns, case however it was said
  - renaming an agent in the Agents tab is what `--role` then answers to;
    the old word stops working, and the tier/mandate behind it never moved
  - the tier is not editable — it is not a label
  - restarting vori does not undo a rename, and a vault that somehow lost
    the agents gets them back
  - with no vault at all, every role word still resolves — nothing on this
    machine may become undelegatable

Run:  python scripts/test_extensions_agent_spine.py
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
    """The `HandlerError` message `fn` raises, or '' if it did not raise."""
    from vori.state.registry import HandlerError

    try:
        fn()
    except HandlerError as e:
        if code is not None and e.code != code:
            return f"__WRONG_CODE__ got {e.code!r}, wanted {code!r}: {e.message}"
        return e.message
    return ""


SLOTS = ("mechanical", "standard", "hard", "diagnose", "verify", "writeup")
GENERIC = ("assistant", "specialist", "lead", "analyst", "reviewer", "planner")


def main() -> int:
    from vori import roles, workers
    from vori.extensions import agents
    from vori.storage import bootstrap, paths
    from vori.storage import vault as vault_mod
    from vori.storage.writer import VaultWriter

    home = tempfile.mkdtemp()
    os.environ["VORI_HOME"] = home
    report = bootstrap.start(skip_lock=True)
    w = VaultWriter(report.vault)

    print("a fresh vault comes with the six system agents")
    rows = agents.list_agents()
    check("exactly six agents exist", len(rows) == 6, [r["slug"] for r in rows])
    check("at the six fixed slugs",
          sorted(r["slug"] for r in rows) == sorted(SLOTS),
          [r["slug"] for r in rows])
    check("named with the generic words",
          sorted(r["name"] for r in rows) == sorted(GENERIC),
          [r["name"] for r in rows])
    check("all six are system items", all(r["system"] is True for r in rows))
    check("all six are enabled", all(r["enabled"] is True for r in rows))
    check("each says when to use it", all(r["use_when"] for r in rows))
    check("each carries a body a worker can be given",
          all(len(r["body"]) > 40 for r in rows))
    check("none is marked modified as shipped",
          all(r["modified"] is False for r in rows),
          [r["modified"] for r in rows])
    check("the files are committed, not left loose in the vault",
          vault_mod.classify(paths.vault())[0] == "clean",
          vault_mod.classify(paths.vault())[1])

    print("every one of the six words spawns, whatever case it was said in")
    table = workers._team_table()
    for word in GENERIC:
        r = roles.get(word, table)
        check(f"--role {word} resolves", r is not None)
        check(f"--role {word.upper()} resolves the same",
              roles.get(word.upper(), table) == r)
        check(f"--role ' {word.title()} ' resolves the same",
              roles.get(f" {word.title()} ", table) == r)
    check("an unknown word still resolves to nothing",
          roles.get("wizard", table) is None)
    check("every slot is covered exactly once",
          sorted(r.slot for r in table.values()) == sorted(SLOTS))
    check("the tiers are the spine's, not the file's",
          [(r.slot, r.tier, r.mandate) for r in roles.ordered(table)] ==
          [("mechanical", "light", "code"), ("standard", "standard", "code"),
           ("hard", "deep", "code"), ("diagnose", "deep", "read_only"),
           ("verify", "standard", "tests"), ("writeup", "standard", "read_only")],
          [(r.slot, r.tier, r.mandate) for r in roles.ordered(table)])

    print("renaming one is what --role then answers to")
    before = roles.get("analyst", workers._team_table())
    agents.update_agent("diagnose", {"name": "detective"}, writer=w, actor="test")
    after_table = workers._team_table()
    after = roles.get("detective", after_table)
    check("the new word resolves", after is not None)
    check("...to the same slot", after and after.slot == before.slot)
    check("...at the same tier", after and after.tier == before.tier)
    check("...with the same mandate", after and after.mandate == before.mandate)
    check("...and the mandate is still enforced by the harness",
          roles.is_read_only("detective", after_table) is True)
    check("the old word stops resolving",
          roles.get("analyst", after_table) is None)
    # The punctuation after the name is not pinned: task 11 made the brief
    # "You are <name> on this team." followed by the agent's stored BODY,
    # so the identity line ends rather than running into the work. What is
    # guarded here is the same thing it always was — the word is the new one.
    check("the brief a worker is given uses the new word",
          after and after.brief.startswith("You are a detective on this team"),
          after and after.brief[:60])
    check("the file's slug never moved",
          agents.get_agent("diagnose")["name"] == "detective")
    check("a rename reads as modified, not as shipped",
          agents.get_agent("diagnose")["modified"] is True)
    check("the other five are untouched",
          sorted(r.word for r in after_table.values()) ==
          sorted(["detective"] + [g for g in GENERIC if g != "analyst"]))

    print("the tier is not a label the user can edit")
    msg = refused(lambda: agents.update_agent(
        "diagnose", {"tier": "light"}, writer=w, actor="test"), "invalid")
    check("editing a system agent's tier is refused", msg != "", msg)
    check("...and says why it is one of vori's own", "AG-6" in msg, msg)
    check("the tier on disk did not move",
          agents.get_agent("diagnose")["tier"] == "deep")
    check("...nor the mandate",
          refused(lambda: agents.update_agent(
              "diagnose", {"mandate": "code"}, writer=w, actor="test")) != "")
    check("deleting one of vori's own is refused too",
          refused(lambda: agents.delete_agent("diagnose", writer=w, actor="test"),
                  "invalid") != "")
    check("--role still resolves after the refusals",
          roles.get("detective", workers._team_table()) is not None)

    print("a new agent cannot take one of the six names")
    check("creating an agent named after a system one is refused",
          refused(lambda: agents.create_agent(
              {"name": "Reviewer", "body": ""}, writer=w, actor="test"),
              "conflict") != "")
    check("...and neither can it take one of the six slugs",
          refused(lambda: agents.create_agent(
              {"name": "Something Else", "slug": "verify", "body": ""},
              writer=w, actor="test"), "conflict") != "")

    print("restarting vori")
    bootstrap.start(skip_lock=True)
    check("a rename survives the next boot",
          agents.get_agent("diagnose")["name"] == "detective")
    check("no seventh agent appeared", len(agents.list_agents()) == 6)
    check("--role still answers to the renamed word",
          roles.get("detective", workers._team_table()) is not None)

    print("a vault that lost the agents gets them back")
    (paths.vault() / "extensions/agents/verify.md").unlink()
    check("...and it really was gone", agents.get_agent("verify") is None)
    bootstrap.start(skip_lock=True)
    restored = agents.get_agent("verify")
    check("the missing one is restored", restored is not None)
    check("...with the generic word, not a guess",
          restored and restored["name"] == "reviewer")
    check("...and the renamed one was left alone",
          agents.get_agent("diagnose")["name"] == "detective")
    check("the restore was committed",
          vault_mod.classify(paths.vault())[0] == "clean")

    print("no vault at all — nothing may become undelegatable")
    os.environ["VORI_HOME"] = tempfile.mkdtemp()
    check("there is no vault", not (paths.vault() / "extensions").exists())
    bare = workers._team_table()
    check("all six generic words still resolve",
          all(roles.get(g, bare) is not None for g in GENERIC),
          [g for g in GENERIC if roles.get(g, bare) is None])
    check("a task with no role still gets one",
          roles.infer("haiku", bare) == "assistant")

    print("a workspace the janitor classified is seeded with words that fit")
    from vori import primer

    ws = tempfile.mkdtemp()
    primer._DIR = tempfile.mkdtemp()
    primer.save(ws, {"kind": "software"})
    seeds = roles.system_agent_seeds(roles.seed_preset(ws))
    check("a software workspace seeds software words",
          [s["name"] for s in seeds] ==
          ["intern", "SDE", "senior SDE", "on-call", "SDET", "PM"],
          [s["name"] for s in seeds])
    check("...at the same six slugs", [s["slug"] for s in seeds] == list(SLOTS))
    check("...with the spine's tiers, whatever the words are",
          [s["tier"] for s in seeds] ==
          ["light", "standard", "deep", "deep", "standard", "standard"])
    check("an unclassified workspace seeds the generic words",
          [s["name"] for s in roles.system_agent_seeds(
              roles.seed_preset(tempfile.mkdtemp()))] == list(GENERIC))

    print("a preset name is not a runtime override any more")
    try:
        roles.for_workspace(ws, override="software")
        check("naming a preset at runtime is refused", False)
    except ValueError as e:
        check("naming a preset at runtime is refused", True)
        check("...and points at the Agents tab", "Agents" in str(e), str(e))

    print()
    print("PASS" if FAILED == 0 else f"{FAILED} FAILED")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
