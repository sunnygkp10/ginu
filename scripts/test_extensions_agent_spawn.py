#!/usr/bin/env python3
"""extensions/11 — spawning a vault-defined agent (`agentspawn`).

Task 10 made the vault the one source of the six system agents' NAMES. This
is the other half: what a name actually buys you when you spawn it.

  - a user's own agent is a role word like any other — `--role "code
    reviewer"` resolves, and its tier, mandate and tools come from its file
  - all nine tier×mandate pairs are legal (decision 7); the three the spine
    does not occupy show a blank slot rather than being refused
  - a non-empty `tools` list is enforced by the HARNESS, not by the prompt:
    a tool outside it is denied at the gate, with no ask and no standing
    grant able to widen it. An empty list restricts nothing
  - `mandate: read_only` is harness-enforced; `mandate: tests` is prompt
    text and nothing more (AG-26) — the gate must not quietly enforce it
  - the worker's system prompt is WORKER_PROMPT, then the agent's own body,
    then the declared context of each product it owns
  - a product that this machine's vault does not have, or has archived,
    contributes nothing rather than a promise the agent cannot back up
  - `--model` still beats a named agent's tier, for that one spawn
  - a paused agent is not a word `--role` answers to, and says so

Run:  python scripts/test_extensions_agent_spawn.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lane_repo  # noqa: E402

# Artifact verification would fire real git/HTTP at the fictional remote the
# product below declares; this suite is about the spawn path.
os.environ["VORI_VERIFY"] = "0"

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class FakeTurn:
    # The default carries a NEWS line because that is what tells the harness
    # a turn ended because the work was DONE (workers.`_judge_turn`). Without
    # one every fake worker here yields three times before it dies, stays in
    # LIVE_STATES that whole while, and the later spawns hit WORKER_CAP.
    def __init__(self, text: str = "done\n\nNEWS: it is done."):
        self.full_text = text
        self.is_error = False
        self.was_interrupted = False
        self.tool_uses: list = []


class FakeBridge:
    """ClaudeBridge's surface, no process. What this test reads off it is
    `kw` — the model the tier resolved to and the system prompt assembled."""

    def __init__(self, **kw):
        self.kw = kw
        self.session_id = "fake-session"
        self.alive = True

    def start(self):
        pass

    def send(self, text):
        pass

    def wait_for_turn(self, timeout=0, turn=None):
        time.sleep(0.02)
        return FakeTurn()

    def interrupt(self):
        pass

    def stop(self):
        self.alive = False


def main() -> int:
    home = tempfile.mkdtemp()
    os.environ["VORI_HOME"] = home

    from vori import models, roles, tasklog, tasks, work as work_mod, workers
    from vori import permissions as P
    from vori.config import CFG
    from vori.extensions import agents
    from vori.storage import bootstrap, paths, secrets
    from vori.storage.index import Index
    from vori.storage.writer import VaultWriter

    tasklog.PATH = os.path.join(tempfile.mkdtemp(), "task-log.jsonl")
    CFG.PERMISSIONS_LOG_PATH = os.path.join(tempfile.mkdtemp(), "perm.jsonl")

    report = bootstrap.start(skip_lock=True)
    vault = report.vault
    idx = Index.load_or_rebuild(vault)
    w = VaultWriter(vault, index=idx, content_lint=secrets.lint_content)

    # ── the two agents this whole file is about ──────────────────────────
    #
    # `checker` is the concrete want behind allowing all nine pairs
    # (decision 7): light + read_only, the cheap reader that costs almost
    # nothing. `detective` sits at deep + read_only — the pair vori's own
    # analyst already occupies — because that collision is the one that
    # could quietly displace a system agent everywhere the team is listed.
    agents.create_agent(
        {"name": "checker", "use_when": "a cheap read of something specific",
         "tier": "light", "mandate": "read_only",
         "tools": ["Read", "Grep"],
         "products": ["billing-core", "ghost-product"],
         "body": "Read only what you were pointed at. Report in the handover."},
        writer=w, actor="test")
    agents.create_agent(
        {"name": "detective", "use_when": "a live problem to explain",
         "tier": "deep", "mandate": "read_only", "body": "Explain what broke."},
        writer=w, actor="test")

    print("a user's agent is a role word like any other")
    table = workers._team_table()
    r = roles.get("checker", table)
    check("--role checker resolves", r is not None)
    check("...case however it was said",
          roles.get("  Checker ", table) == r)
    check("...at the tier its file names", r and r.tier == "light", r and r.tier)
    check("...with the mandate its file names",
          r and r.mandate == "read_only", r and r.mandate)
    check("...and the tools its file names",
          r and r.tools == ("Read", "Grep"), r and r.tools)
    check("...keyed on its own slug, not on a slot",
          r and (r.slug, r.system) == ("checker", False), r and (r.slug, r.system))
    check("...carrying the products it owns",
          r and r.products == ("billing-core", "ghost-product"), r and r.products)
    check("the six are still all there",
          all(roles.get(g, table) is not None
              for g in ("assistant", "specialist", "lead", "analyst",
                        "reviewer", "planner")))

    print("all nine tier×mandate pairs, and the slot each one shows")
    pairs = {("light", "code"): "mechanical", ("standard", "code"): "standard",
             ("deep", "code"): "hard", ("deep", "read_only"): "diagnose",
             ("standard", "tests"): "verify", ("standard", "read_only"): "writeup",
             ("light", "tests"): "", ("deep", "tests"): "",
             ("light", "read_only"): ""}
    wrong = {p: roles.slot_for(*p) for p, want in pairs.items()
             if roles.slot_for(*p) != want}
    check("six pairs name a spine slot, three deliberately name none",
          not wrong, str(wrong))
    check("light + read_only is legal and shows no slot",
          r is not None and r.slot == "", r and r.slot)

    print("a user agent never displaces one of vori's own")
    spine = roles.ordered(table)
    check("the team still lists exactly the six",
          [x.slot for x in spine] == list(roles.SLOTS), [x.slot for x in spine])
    check("...and the diagnose slot is still vori's analyst, not 'detective'",
          next(x.word for x in spine if x.slot == "diagnose") == "analyst",
          next(x.word for x in spine if x.slot == "diagnose"))
    check("a role-less record still infers a system word",
          roles.infer("opus", table) == "lead", roles.infer("opus", table))
    check("the user's own agents are listable as their own half",
          [x.word for x in roles.user_agents(table)] == ["checker", "detective"],
          [x.word for x in roles.user_agents(table)])

    print("the agent's body is what the worker is briefed with")
    check("the brief opens by naming the agent, freshly",
          r and r.brief.startswith("You are a checker on this team."),
          r and r.brief[:60])
    check("...then the body, verbatim",
          r and "Read only what you were pointed at." in r.brief)
    check("...and a read-only agent is told so, even though it never wrote it",
          r and "You do NOT make the change yourself" in r.brief)
    sysagent = roles.get("analyst", table)
    check("a system agent's brief carries its stored body too",
          sysagent and "The work: diagnosing" in sysagent.brief,
          sysagent and sysagent.brief[:80])
    check("...and does not say the read-only rule twice",
          sysagent and sysagent.brief.count("You do NOT make the change") == 1,
          sysagent and sysagent.brief.count("You do NOT make the change"))

    # ── the gate: the tools allow-list is harness-enforced ───────────────
    print("a non-empty tools list is enforced at the gate")
    ws = tempfile.mkdtemp()
    responses: list[tuple] = []
    asks: list = []

    def respond(rid, allow, msg, inp):
        responses.append((rid, allow, msg, inp))

    grants = P.Grants(path=os.path.join(tempfile.mkdtemp(), "grants.yaml"))
    gate = P.PermissionGate(respond, ws, on_ask=asks.append, label="checker",
                            grants=grants, read_only=True,
                            tools=["Read", "Grep"])
    gate.handle("t1", "Read", {"file_path": "router.py"})
    check("a tool on the list still goes through the normal classifier",
          responses[-1][:2] == ("t1", True))
    gate.handle("t2", "Bash", {"command": "git status"})
    check("a tool off the list is denied outright, though it would be free",
          responses[-1][:2] == ("t2", False), str(responses[-1][:3]))
    check("...with no ask parked — this is not a decision to bring to the user",
          gate.pending is None and not asks)
    check("...and the denial names what it IS limited to",
          "Read, Grep" in responses[-1][2], responses[-1][2])
    grants.add("read")
    gate.handle("t3", "WebFetch", {"url": "https://example.com"})
    check("a standing grant cannot widen the list",
          responses[-1][:2] == ("t3", False), str(responses[-1][:3]))
    grants.remove("read")

    open_gate = P.PermissionGate(respond, ws, on_ask=asks.append, label="open",
                                 grants=grants, tools=[])
    open_gate.handle("t4", "Bash", {"command": "git status"})
    check("an empty list is no restriction at all",
          responses[-1][:2] == ("t4", True), str(responses[-1][:3]))
    open_gate.handle("t5", "Edit", {"file_path": "router.py"})
    check("...not even on the tools read_only would have stopped",
          responses[-1][1] is True or open_gate.pending is not None,
          str(responses[-1][:3]))

    mcp_gate = P.PermissionGate(respond, ws, label="mcp", grants=grants,
                                tools=["chrome-devtools"])
    mcp_gate.handle("t6", "mcp__chrome-devtools__navigate_page", {"url": "x"})
    check("naming a server covers the tools behind it — this one reached "
          "the classifier, which parked it as an ordinary ask",
          mcp_gate.pending is not None and responses[-1][0] != "t6",
          str(responses[-1][:3]))
    mcp_gate.handle("t7", "mcp__playwright__browser_click", {})
    check("...and only that server's",
          responses[-1][:2] == ("t7", False), str(responses[-1][:3]))
    check("...refused by the list, not parked as a question",
          mcp_gate.pending is not None and mcp_gate.pending.request_id == "t6")

    print("read_only is harness-enforced; tests is prompt text only (AG-26)")
    tests_gate = P.PermissionGate(respond, ws, on_ask=asks.append,
                                  label="reviewer", grants=grants,
                                  read_only=False, tools=[])
    tests_gate.handle("t8", "Edit", {"file_path": "router.py"})
    check("a tests mandate does not deny an edit at the gate",
          responses[-1][1] is True or tests_gate.pending is not None,
          str(responses[-1][:3]))
    check("...it reaches the ordinary classifier like anything else",
          not any(row[1] is False and "mandate" in str(row[2])
                  for row in responses[-1:]))

    # ── the spawn path, with a real pool and a fake CLI ──────────────────
    print("spawning by name")
    CFG.WORKER_WORKTREES = False
    CFG.WORKER_PERMISSIONS = True
    workers.bridge_for = lambda **kw: FakeBridge(**kw)
    pool = workers.WorkerPool(on_event=lambda *a: None,
                              store=tasks.TaskStore(root=tempfile.mkdtemp()))
    lane_repo.bind(pool)

    ok, label = pool.spawn("read1", "look at the router", role="checker")
    check("--role <user agent> spawns", ok, str(label))
    time.sleep(0.1)
    worker = pool.get("read1")
    check("...at the tier the agent's file names",
          worker.bridge.kw.get("model") == models.for_worker("light"),
          worker.bridge.kw.get("model"))
    check("...with the agent's body in the system prompt",
          "Read only what you were pointed at." in worker.bridge.kw["system_prompt"])
    check("...and the gate carrying its mandate",
          worker.gate is not None and worker.gate.read_only is True)
    check("...and its tools allow-list",
          worker.gate is not None and worker.gate.tools == ["Read", "Grep"],
          worker.gate and worker.gate.tools)

    ok, _ = pool.spawn("read2", "look again", role="checker", model="opus")
    time.sleep(0.1)
    check("--model still beats the agent's tier for that one spawn",
          pool.get("read2").bridge.kw.get("model") == "opus",
          pool.get("read2").bridge.kw.get("model"))
    check("...and the agent is still on the record, so the mandate stands",
          pool.store.load("read2").role == "checker")

    ok, _ = pool.spawn("plain", "do a thing")
    time.sleep(0.1)
    check("a spawn with no role has no tools restriction",
          pool.get("plain").gate is not None
          and pool.get("plain").gate.tools == [],
          pool.get("plain").gate and pool.get("plain").gate.tools)

    # ── task-core 9a: the board submits the SLUG, never the name ─────────
    #
    # Decision 0035: a binding stores the id, not the display name. The
    # tasks board's role picker submits `extensions.agents`' `slug`, and
    # for a freshly-created agent that slug is auto-derived from the name
    # (`envelope.new_slug`) and does not spell the same — this is the gap
    # requirement E's own text names as still open.
    print("the board submits the slug; the door must resolve it too")
    agents.create_agent(
        {"name": "Code Reviewer", "use_when": "a second look at a diff",
         "tier": "standard", "mandate": "code",
         "body": "Read the diff. Say what's wrong before it merges."},
        writer=w, actor="test")
    table = workers._team_table()
    by_word = roles.get("Code Reviewer", table)
    by_slug = roles.get("code-reviewer", table)
    check("the auto-derived slug differs from the name",
          by_word is not None and by_word.slug == "code-reviewer",
          by_word and (by_word.word, by_word.slug))
    check("the slug resolves to the very same role as the word",
          by_slug is not None and by_slug == by_word, (by_slug, by_word))
    check("...whatever case it's said in",
          roles.get(" CODE-REVIEWER ", table) == by_word)

    ok, label = pool.spawn("bySlug", "look at the diff", role="code-reviewer")
    check("a spawn keyed by the SLUG resolves — the board's own path",
          ok, label)
    time.sleep(0.1)
    check("...at the agent's own tier",
          pool.get("bySlug").bridge.kw.get("model")
          == models.for_worker("standard"))
    check("...with its body inlined",
          "Read the diff. Say what's wrong before it merges."
          in pool.get("bySlug").bridge.kw["system_prompt"])

    ok, label = pool.spawn("byWord", "look again", role="Code Reviewer")
    check("the same agent still spawns when a person SAYS the name",
          ok, label)

    print("a word wins over a different agent's colliding slug")
    agents.create_agent(
        {"name": "researcher-x", "slug": "analyst",
         "use_when": "never actually reachable by that slug",
         "tier": "standard", "mandate": "code", "body": "n/a"},
        writer=w, actor="test")
    collided = workers._team_table()
    hit = roles.get("analyst", collided)
    check("the WORD 'analyst' still means vori's own diagnose role",
          hit is not None and hit.slot == "diagnose", hit)
    check("...never the agent that merely took that string as its slug",
          hit is not None and hit.word == "analyst", hit and hit.word)

    print("an unresolvable key still refuses, naming both what it tried")
    ok, why = pool.spawn("nope", "x", role="not-a-role-or-slug")
    check("the spawn is refused", not ok)
    check("...saying it isn't a word or a slug",
          "role word or slug" in why, why)
    check("...and listing the valid words",
          "assistant" in why, why)

    print("the six spine roles are unaffected by any of it")
    spine_words = ("assistant", "specialist", "lead", "analyst",
                   "reviewer", "planner")
    check("every spine word still resolves",
          all(roles.get(g, collided) is not None for g in spine_words))
    check("...and so does each one's own slug (its slot)",
          all(roles.get(slot, collided) is not None for slot in roles.SLOTS),
          [s for s in roles.SLOTS if roles.get(s, collided) is None])

    # ── products: inlined only when this machine really has one ──────────
    print("an agent's products are inlined, when the vault actually has them")
    work = work_mod.Work(vault=vault, writer=w, index=idx, scan_roots=[])
    work_mod.set_current(work)
    ok, why = work.product_create(
        name="billing-core", description="Everything the payments team owns.",
        artifacts=[{"kind": "repo", "identity": "https://corp/payments/billing-core"}],
        build_test="make test-fast", guidelines="Never log a card number.")
    check("the product exists in this vault", ok, str(why))

    pool.spawn("prod1", "look at billing", role="checker")
    time.sleep(0.1)
    prompt = pool.get("prod1").bridge.kw["system_prompt"]
    check("the product's declared context is inlined",
          "product billing-core (declared, authoritative)" in prompt)
    check("...including its build and test line",
          "make test-fast" in prompt)
    check("...and its guidelines",
          "Never log a card number." in prompt)
    check("a product this machine does not have contributes nothing",
          "ghost-product" not in prompt)
    check("the body still comes before the product context",
          prompt.index("Read only what you were pointed at.")
          < prompt.index("product billing-core"))

    work.archive(scope="products/billing-core")
    pool.spawn("prod2", "look again", role="checker")
    time.sleep(0.1)
    check("an ARCHIVED product is not inlined either",
          "product billing-core" not in pool.get("prod2").bridge.kw["system_prompt"])
    check("...and the agent is still perfectly spawnable without it",
          "Read only what you were pointed at."
          in pool.get("prod2").bridge.kw["system_prompt"])

    work.archive(scope="products/billing-core", archived=False)
    work_mod.set_current(None)
    pool.spawn("prod3", "no work section booted", role="checker")
    time.sleep(0.1)
    check("no Work booted at all: the prompt is the body, and nothing breaks",
          "product billing-core"
          not in pool.get("prod3").bridge.kw["system_prompt"])
    work_mod.set_current(work)

    # ── a paused agent ───────────────────────────────────────────────────
    print("a paused agent is not a word --role answers to")
    agents.update_agent("checker", {"enabled": False}, writer=w, actor="test")
    check("it stops resolving",
          roles.get("checker", workers._team_table()) is None)
    ok, why = pool.spawn("paused", "look at it", role="checker")
    check("...and a spawn is refused", not ok)
    check("...naming it as paused, not as unknown",
          "turned off" in why, why)
    ok, why = pool.queue_task("pausedq", "later", title="Later", executor="checker")
    check("queueing under it is refused the same way",
          not ok and "turned off" in why, why)
    agents.update_agent("checker", {"enabled": True}, writer=w, actor="test")
    check("re-enabling brings the word back",
          roles.get("checker", workers._team_table()) is not None)

    print("the six are still the six after all of that")
    final = workers._team_table()
    check("no seventh system agent appeared",
          len([x for x in final.values() if x.system]) == 6,
          [x.word for x in final.values() if x.system])
    check("every slot still covered exactly once",
          sorted(x.slot for x in final.values() if x.system)
          == sorted(roles.SLOTS))

    print()
    print("PASS" if FAILED == 0 else f"{FAILED} FAILED")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
