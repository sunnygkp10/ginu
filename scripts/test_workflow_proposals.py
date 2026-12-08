#!/usr/bin/env python3
"""Workflows proposed by agents (workflow redesign plan §5.3, phase S4–S9).

`vori/extensions/workflow_proposals.py`, driven through `verbs.on_ext` with
requests stamped the way the verb socket stamps them (`caller`), plus the
store functions directly. The socket's own stamping is proved in
`scripts/test_ext_caller_identity.py`; here a stamped request is the input.

Run:  python scripts/test_workflow_proposals.py
"""
from __future__ import annotations

import copy
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

FAILED = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def wf(name: str, **extra) -> dict:
    d = {"name": name, "use_when": "when testing proposals", "start": "tell",
         "steps": [{"id": "tell", "kind": "notify", "message": "done"}]}
    d.update(extra)
    return d


def main() -> int:
    os.environ.pop("VORI_WORKER", None)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ["VORI_HOME"] = tmp
        from vori.extensions import agents, integrations, skills, workflows
        from vori.extensions import index as ext_index
        from vori.extensions import verbs as ext_verbs
        from vori.extensions import workflow_proposals as wp
        from vori.extensions import workflow_runner
        from vori.state.registry import Registry
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        writer = VaultWriter(report.vault)
        reg = Registry()
        ext_verbs.register(reg, writer=writer)
        workflows.register()
        agents.register()
        integrations.register()

        def ext(action: str, caller: str | None, **kw) -> dict:
            req = {"action": action, **kw}
            if caller is not None:
                req["caller"] = caller
            return ext_verbs.on_ext(req)

        A, B = "lane:alpha", "lane:beta"

        # ── S4: the store, G6 G7 G11 ──────────────────────────────────────
        print("S4: propose, replace-own, withdraw-own, list, show")
        r = ext("workflow-propose", A, definition=wf("Nightly Tidy"))
        check("a lane can propose", r.get("ok") is True and r.get("slug") == "nightly-tidy", r)
        first_hash = r.get("hash")
        r = ext("workflow-proposals", A)
        check("it is listed as a proposal, with the task named",
              [p["slug"] for p in r.get("proposals", [])] == ["nightly-tidy"]
              and r["proposals"][0]["task"] == "alpha", r)
        r = ext("workflow-proposal-show", B, slug="nightly-tidy")
        check("anyone may read it, definition included",
              r.get("ok") and r["proposal"]["definition"]["name"] == "Nightly Tidy", r)

        print("\nG6: a proposal is inert by where it lives")
        listed = [i["slug"] for i in ext_verbs.on_ext(
            {"action": "list", "kind": "workflow"}).get("items", [])]
        check("ext list --kind workflow does not see it",
              "nightly-tidy" not in listed, listed)
        check("the workflow store does not see it",
              workflows.get_workflow("nightly-tidy") is None)
        check("the runner's run files do not see it",
              workflow_runner.all_runs() == [])
        check("it is not under the vault",
              not str(wp.proposals_dir()).startswith(str(report.vault.path)),
              wp.proposals_dir())
        r = ext("workflow-run", None, slug="nightly-tidy")
        check("ext workflow run cannot find it", r.get("ok") is False
              and r.get("code") in ("not_found", "unavailable"), r)
        r = ext("workflow-enable", None, slug="nightly-tidy")
        check("ext workflow enable cannot find it", r.get("ok") is False, r)

        print("\nG7: only the proposer replaces or withdraws")
        r = ext("workflow-propose", B, definition=wf("Nightly Tidy", description="mine now"))
        check("a second task cannot replace it", r.get("ok") is False
              and r.get("code") == "conflict" and "lane:alpha" in r.get("error", ""), r)
        r = ext("workflow-propose", "lane:?", definition=wf("Nightly Tidy"))
        check("an unknown lane cannot replace it", r.get("ok") is False, r)
        r = ext("workflow-proposal-withdraw", B, slug="nightly-tidy")
        check("a second task cannot withdraw it", r.get("ok") is False
              and "only they can withdraw" in r.get("error", ""), r)
        r = ext("workflow-proposal-withdraw", None, slug="nightly-tidy")
        check("…nor can the session (that is reject, not withdraw)",
              r.get("ok") is False, r)
        check("it is untouched", wp.show("nightly-tidy")["hash"] == first_hash)
        r = ext("workflow-propose", A, definition=wf("Nightly Tidy", description="v2"))
        check("the proposer can replace its own", r.get("ok") is True
              and r.get("replaced") is True and r.get("hash") != first_hash, r)
        r = ext("workflow-proposal-withdraw", A, slug="nightly-tidy")
        check("the proposer can withdraw its own", r.get("ok") is True, r)
        check("…and it is gone", ext("workflow-proposals", A).get("proposals") == [])

        print("\nG11: limits refuse by name")
        for i in range(3):
            ext("workflow-propose", A, definition=wf(f"Alpha {i}"))
        r = ext("workflow-propose", A, definition=wf("Alpha 3"))
        check("a fourth open proposal from one task is refused",
              r.get("ok") is False and "at most 3 per task" in r.get("error", "")
              and "alpha-0" in r.get("error", ""), r)
        r = ext("workflow-propose", A, definition=wf("Alpha 1", description="again"))
        check("…but replacing one of its three is fine", r.get("ok") is True, r)
        for i in range(17):
            ext("workflow-propose", f"lane:t{i}", definition=wf(f"Other {i}"))
        r = ext("workflow-propose", "lane:late", definition=wf("Too Many"))
        check("a 21st open proposal is refused", r.get("ok") is False
              and "at most 20" in r.get("error", ""), r)
        for p in wp.list_proposals():
            wp._remove(p["slug"])  # noqa: SLF001 — test reset
        big = wf("Huge", steps=[{"id": f"s{i}", "kind": "notify", "message": "x"}
                                for i in range(201)], start="s0")
        r = ext("workflow-propose", A, definition=big)
        check("more than 200 steps is refused", r.get("ok") is False
              and "at most 200" in r.get("error", ""), r)
        fat = wf("Fat", description="x" * (wp.MAX_BYTES + 10))
        r = ext("workflow-propose", A, definition=fat)
        check("more than 256 KB is refused", r.get("ok") is False
              and "256 KB" in r.get("error", ""), r)
        r = ext("workflow-propose", A, text="name: Yaml One\nstart: tell\n"
                "use_when: from a file\nsteps:\n  - {id: tell, kind: notify, message: hi}\n")
        check("the CLI's file text (YAML) is accepted", r.get("ok") is True
              and r.get("slug") == "yaml-one", r)
        wp._remove("yaml-one")  # noqa: SLF001

        # ── S5: content checks, G4 G5 ────────────────────────────────────
        print("\nS5 / G4: what a proposal may not contain")
        def refused(defn: dict, needle: str, name: str) -> None:
            r = ext("workflow-propose", A, definition=defn)
            check(name, r.get("ok") is False and needle in r.get("error", ""), r)
            check(f"…and nothing was stored ({name})",
                  wp._read(wp._slug_for(defn)) is None)  # noqa: SLF001

        refused(wf("With Trigger", trigger={"kind": "schedule", "interval_s": 60}),
                "may not carry a trigger", "a trigger block is refused")
        refused(wf("With Arms", steps=[{"id": "tell", "kind": "stop",
                                        "arms": ["vault-watch"]}]),
                "arms a trigger", "a step with arms is refused")
        refused(wf("With Call", steps=[{"id": "tell", "kind": "call",
                                        "integration": "x", "run": "ls"}]),
                "is a call step", "a call step is refused")
        refused(wf("Nested Call", steps=[{"id": "tell", "kind": "loop",
                                          "over": "[1]", "body": [
                    {"id": "inner", "kind": "call", "integration": "x", "run": "ls"}]}]),
                "step `inner` is a call step", "a call step inside a loop body is refused")
        refused(wf("Demo", slug="demo-two-step"),
                "already names a workflow", "a slug naming an existing workflow is refused")
        refused(wf("Ghost Agent", steps=[{"id": "tell", "kind": "agent",
                                          "agent": "no-such-agent", "prompt": "go"}]),
                "agent `no-such-agent`, which doesn't exist", "a missing agent is refused")
        refused(wf("Ghost Flow", steps=[{"id": "tell", "kind": "subflow",
                                         "workflow": "no-such-flow"}]),
                "workflow `no-such-flow`", "a missing subflow target is refused")
        refused(wf("Ghost Skill", steps=[{"id": "tell", "kind": "skill",
                                          "skill": "whatever"}]),
                "skill", "a skill that cannot be confirmed is refused")
        refused(wf("Switched On", enabled=True), "enabled:", "enabled set by the caller is refused")
        refused(wf("Sys", system=True), "system:", "system set by the caller is refused")
        refused(wf("Sourced", source={"kind": "repo", "url": "x"}), "source:",
                "source set by the caller is refused")

        print("\nS5 / G5: a proposal is a valid workflow")
        refused(wf("No Start", start="nowhere"), "`start` names", "a broken start is refused")
        refused(wf("Bad Kind", steps=[{"id": "tell", "kind": "teleport"}]),
                "teleport", "an unknown step kind is refused")
        many = wf("Many Wrongs", trigger={"kind": "schedule"}, enabled=True,
                  steps=[{"id": "tell", "kind": "call", "integration": "x", "run": "ls",
                          "arms": ["t"]}])
        r = ext("workflow-propose", A, definition=many)
        err = r.get("error", "")
        check("every problem comes back at once",
              all(n in err for n in ("trigger", "enabled", "call step", "arms")), err)
        r = ext("workflow-propose", A, definition=wf(
            "Uses Things", steps=[{"id": "tell", "kind": "agent", "agent": "standard",
                                   "prompt": "go", "next": "flow"},
                                  {"id": "flow", "kind": "subflow",
                                   "workflow": "demo-two-step"}]))
        check("existing agents and a subflow to an existing workflow are fine",
              r.get("ok") is True, r)
        check("…and review lists them under Uses",
              wp.show("uses-things")["uses"] == {"agent": ["standard"],
                                                 "workflow": ["demo-two-step"]},
              wp.show("uses-things").get("uses"))
        wp._remove("uses-things")  # noqa: SLF001

        # ── S6: accept and reject, G8 G9 G10 ─────────────────────────────
        print("\nS6: accept and reject")
        from types import SimpleNamespace
        pushed: list[tuple] = []
        workflow_runner._runner = SimpleNamespace(_outbound=SimpleNamespace(
            push=lambda line, **kw: pushed.append((line, kw))))
        try:
            r = ext("workflow-propose", A, definition=wf("Keep Me"))
            h = r["hash"]
            r = ext("workflow-proposal-accept", A, slug="keep-me", hash=h)
            check("G8: a lane calling accept is refused", r.get("ok") is False
                  and ext_verbs.LANE_REFUSAL in r.get("error", ""), r)
            try:
                wp.accept("keep-me", hash=h, caller="lane:alpha", writer=writer)
                check("G8: …and accept refuses a lane on its own", False)
            except Exception as e:
                check("G8: …and accept refuses a lane on its own",
                      ext_verbs.LANE_REFUSAL in str(e), e)
            r = ext("workflow-proposal-reject", A, slug="keep-me")
            check("G8: a lane calling reject is refused", r.get("ok") is False, r)

            ext("workflow-propose", A, definition=wf("Keep Me", description="swapped"))
            r = ext("workflow-proposal-accept", None, slug="keep-me", hash=h)
            check("G10: a stale hash refuses", r.get("ok") is False
                  and "this proposal changed, review it again" in r.get("error", ""), r)
            check("…and nothing was created", workflows.get_workflow("keep-me") is None)
            r = ext("workflow-proposal-accept", None, slug="keep-me", hash="")
            check("G10: no hash refuses too", r.get("ok") is False, r)

            h2 = wp.show("keep-me")["hash"]
            r = ext("workflow-proposal-accept", None, slug="keep-me", hash=h2)
            check("the user accepts with the hash they reviewed", r.get("ok") is True, r)
            row = workflows.get_workflow("keep-me") or {}
            check("G9: the accepted workflow is off", row.get("enabled") is False, row)
            check("…sourced to the lane", (row.get("source") or {}).get("kind") == "lane"
                  and row["source"].get("task") == "alpha"
                  and row["source"].get("hash") == h2, row.get("source"))
            check("…and the proposal is gone", wp._read("keep-me") is None)  # noqa: SLF001
            r = ext("workflow-run", None, slug="keep-me")
            check("G9: run refuses it", r.get("ok") is False
                  and "switched off" in r.get("error", ""), r)
            r = ext("workflow-propose", A, definition=wf("Keep Me"))
            check("re-proposing the accepted slug is refused (it names a workflow now)",
                  r.get("ok") is False and "already names a workflow" in r.get("error", ""), r)

            ext("workflow-propose", B, definition=wf("Not This"))
            pushed.clear()
            r = ext("workflow-proposal-reject", None, slug="not-this",
                    reason="too broad, split it")
            check("the user rejects", r.get("ok") is True and wp._read("not-this") is None, r)  # noqa: SLF001
            check("…and the reason goes to the task's news",
                  len(pushed) == 1 and pushed[0][0].startswith("beta:")
                  and "too broad, split it" in pushed[0][0], pushed)
            check("…nothing was created", workflows.get_workflow("not-this") is None)

            # ── S7: audit rows, attention, news (G12) ────────────────────
            print("\nS7: everything is on the record, and the user is told once")
            from vori import attention
            store = attention.AttentionStore()

            def items_for(slug: str, state: str = "open") -> list:
                return [i for i in store.list(state=state)
                        if f"workflow {slug}" in i.action]

            pushed.clear()
            r1 = ext("workflow-propose", A, definition=wf("Audit Me"))
            check("a new proposal raises one attention item",
                  len(items_for("audit-me")) == 1
                  and items_for("audit-me")[0].action == "Review the proposed workflow audit-me",
                  [i.action for i in store.list(state="open")])
            check("…and one news line naming the task",
                  len(pushed) == 1 and pushed[0][0].startswith("alpha: proposed a workflow, audit-me"),
                  pushed)
            pushed.clear()
            r2 = ext("workflow-propose", A, definition=wf("Audit Me", description="v2"))
            check("a replacement raises nothing new",
                  len(items_for("audit-me")) == 1 and pushed == [], pushed)
            ext("workflow-proposal-accept", None, slug="audit-me", hash=r2["hash"])
            check("accepting closes the item", items_for("audit-me") == []
                  and len(items_for("audit-me", "done")) == 1)
            ext("workflow-propose", B, definition=wf("Audit Two"))
            ext("workflow-proposal-withdraw", B, slug="audit-two")
            check("withdrawing drops its item", items_for("audit-two") == []
                  and len(items_for("audit-two", "dropped")) == 1)

            rows = [x for x in wp.audit_rows() if x["slug"] in ("audit-me", "audit-two")]
            got = [(x["event"], x["by"], x["hash"][:8]) for x in rows]
            want = [("propose", "lane:alpha", r1["hash"][:8]),
                    ("replace", "lane:alpha", r2["hash"][:8]),
                    ("accept", "user", r2["hash"][:8]),
                    ("propose", "lane:beta", rows[3]["hash"][:8] if len(rows) > 3 else ""),
                    ("withdraw", "lane:beta", rows[3]["hash"][:8] if len(rows) > 3 else "")]
            check("G12: propose, replace, accept, propose, withdraw — each a row "
                  "with the stamped caller and the hash", got == want, got)
            rej = [x for x in wp.audit_rows() if x["slug"] == "not-this"]
            check("G12: reject is on the record with its reason",
                  [x["event"] for x in rej] == ["propose", "reject"]
                  and rej[-1]["by"] == "user" and rej[-1].get("reason") == "too broad, split it", rej)
        finally:
            workflow_runner._runner = None

        # ── S9: the CLI doors and the screen's queries ───────────────────
        print("\nS9: taskctl ext workflow propose|proposals|proposal-*")
        import contextlib, io, json
        from vori import taskctl
        sent: list[dict] = []
        orig = taskctl.request
        taskctl.request = lambda payload, *a, **k: (sent.append(payload) or {"ok": True})

        def ctl(*argv: str):
            sent.clear()
            with contextlib.redirect_stdout(io.StringIO()) as out:
                rc = taskctl.main(list(argv))
            return rc, (sent[-1] if sent else None), out.getvalue()

        try:
            f = os.path.join(tmp, "flow.yaml")
            with open(f, "w") as fh:
                fh.write("name: From A File\nstart: tell\nuse_when: x\nsteps:\n"
                         "  - {id: tell, kind: notify, message: hi}\n")
            rc, p, _ = ctl("ext", "workflow", "propose", f)
            check("propose reads the file in the caller and sends its text",
                  p and p["action"] == "workflow-propose" and "From A File" in p["text"]
                  and "path" not in p, p)
            rc, p, out = ctl("ext", "workflow", "propose", os.path.join(tmp, "nope.yaml"))
            check("an unreadable file is refused locally", rc == 2 and p is None, out)
            rc, p, _ = ctl("ext", "workflow", "proposals")
            check("proposals", p and p["action"] == "workflow-proposals", p)
            rc, p, _ = ctl("ext", "workflow", "proposal-show", "x")
            check("proposal-show <slug>", p and p["action"] == "workflow-proposal-show"
                  and p["slug"] == "x", p)
            rc, p, _ = ctl("ext", "workflow", "proposal-withdraw", "x")
            check("proposal-withdraw <slug>", p and p["slug"] == "x", p)
            rc, p, _ = ctl("ext", "workflow", "proposal-accept", "x", "--hash", "abc")
            check("proposal-accept carries the hash", p and p["action"] ==
                  "workflow-proposal-accept" and p["hash"] == "abc", p)
            rc, p, _ = ctl("ext", "workflow", "proposal-accept", "x")
            check("proposal-accept without --hash is refused locally", rc == 2 and p is None)
            rc, p, _ = ctl("ext", "workflow", "proposal-reject", "x", "too", "broad")
            check("proposal-reject carries the reason", p and p["reason"] == "too broad", p)
            check("usage text documents the doors", all(
                f"ext workflow {w}" in (taskctl.__doc__ or "") for w in (
                    "propose", "proposals", "proposal-show", "proposal-withdraw",
                    "proposal-accept", "proposal-reject")))
        finally:
            taskctl.request = orig

        print("\nS9: the screen's two queries")
        ext("workflow-propose", A, definition=wf("Screen One"))
        rows = reg.run_query("ext.workflow_proposals", {})["proposals"]
        row = next((x for x in rows if x["slug"] == "screen-one"), None)
        check("ext.workflow_proposals lists it with a fresh check",
              row is not None and row["problems"] == [] and row["by"] == "lane:alpha"
              and row["steps"] == 1 and isinstance(row["proposed_at"], float), row)
        one = reg.run_query("ext.workflow_proposal", {"slug": "screen-one"})
        check("ext.workflow_proposal carries definition, hash and Uses",
              one["definition"]["name"] == "Screen One" and len(one["hash"]) == 64
              and "uses" in one, one)
        from vori.state.registry import HandlerError
        try:
            reg.run_query("ext.workflow_proposal", {"slug": "none-such"})
            check("an unknown proposal is not_found", False)
        except HandlerError as e:
            check("an unknown proposal is not_found", e.code == "not_found", e.code)
        wp._remove("screen-one")  # noqa: SLF001

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
