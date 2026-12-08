#!/usr/bin/env python3
"""The worked example in docs/workflow-authoring.md:
`scripts/fixtures/workflows/design-build-parallel.yaml`, the design-build workflow with
its independent phases (3 and 4, then 12 and 13) run side by side and every
merge into `ds-build` taken under one lock.

It passes the engine's loader and full validation, and it goes through the
proposal store exactly as `taskctl ext workflow propose <path>` sends it
(the proposal store's own harness, as test_workflow_proposals.py does):
accepted as a proposal, stored outside the vault, inert, and visible in
the proposal list with the agents it uses.

Run:  python scripts/test_design_build_parallel.py
"""
from __future__ import annotations

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

EXAMPLE = os.path.join(HERE, "fixtures", "workflows", "design-build-parallel.yaml")
FAILED = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    os.environ.pop("VORI_WORKER", None)
    text = open(EXAMPLE, encoding="utf-8").read()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ["VORI_HOME"] = tmp
        from vori.extensions import agents, integrations, workflows
        from vori.extensions import verbs as ext_verbs
        from vori.extensions import workflow_fanout as fo
        from vori.extensions import workflow_proposals as wp
        from vori.extensions import workflow_validate as v
        from vori.state.registry import Registry
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        ext_verbs.register(Registry(), writer=VaultWriter(report.vault))
        workflows.register()
        agents.register()
        integrations.register()

        print("the example loads and validates")
        defn = wp.parse_definition(text=text)
        steps = defn["steps"]
        check("it has no trigger and is not switched on",
              not defn.get("trigger") and not defn.get("enabled"))
        fans = [s["id"] for s in steps if isinstance(s.get("next"), list)]
        check("two fan-outs: phases 3+4 and phases 12+13", fans == ["fan_a", "fan_b"], fans)
        merges = [s for s in steps if s["id"].startswith("m_p")]
        check("all twelve merges hold the same lock",
              len(merges) == 12 and {s.get("lock") for s in merges} == {"merge:ds-build"},
              [s["id"] for s in merges if s.get("lock") != "merge:ds-build"])
        check("every step in it that carries a phase also carries a title",
              all(s.get("title") for s in steps if s.get("phase")))
        env = wp._as_env(defn, wp._slug_for(defn))  # noqa: SLF001
        rep = v.validate(env)
        check("the full validation pass has no problems", not rep.problems, rep.problems)
        shapes = {f: fo.shape(steps, f) for f in fans}
        check("the fan-out shapes have no problems",
              all(not sh.problems for sh in shapes.values()),
              {f: sh.problems for f, sh in shapes.items()})
        check("each fan-out's join is its join step",
              [shapes[f].join for f in fans] == ["join_a", "join_b"],
              {f: shapes[f].join for f in fans})
        check("each fan-out has two branches",
              all(len(sh.branches) == 2 for sh in shapes.values()))

        print("\nthe proposal path (the store's own harness)")
        # The example names agents and a project a real vault already has; a
        # fresh home has none, so create the agents it uses.
        writer = VaultWriter(report.vault)
        for name in ("mechanical", "standard", "verify"):
            if agents.get_agent(name) is None:
                agents.create_agent({"name": name, "use_when": "stand-in for this test",
                                     "body": "Do the job."}, writer=writer, actor="user")
        r = ext_verbs.on_ext({"action": "workflow-propose", "caller": "lane:wfz", "text": text})
        check("a lane's propose is accepted", r.get("ok") is True, r)
        slug = r.get("slug")
        check("it is stored as a proposal", slug == "design-build-parallel"
              and any(p["slug"] == slug for p in wp.list_proposals()), r)
        check("nothing in the workflow store changed", workflows.get_workflow(slug) is None)
        shown = wp.show(slug) if slug else {}
        check("review lists the agents it uses",
              set(shown.get("uses", {}).get("agent", [])) == {"mechanical", "standard", "verify"},
              shown.get("uses"))
        r2 = ext_verbs.on_ext({"action": "workflow-propose", "caller": "lane:other", "text": text})
        check("another lane cannot replace it", r2.get("ok") is False, r2)

    print(f"\n{'FAILED: ' + str(FAILED) if FAILED else 'all passed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
