#!/usr/bin/env python3
"""workprod (2.4) — the one thing Work
owes Extensions (decision 18): `Work.product()` gains an `extensions`
field, a pure read of every agent, skill, surface or workflow whose own
`products` list names this product — no second store, no schema change.

Guards:
  - a product with two agents and one workflow naming it lists exactly
    those three, sorted by kind then name
  - a skill and a surface naming a product show up too — all four areas
    are read, not just the two the brief's own example names
  - an item naming a different product, or naming none, never leaks in
  - a product nothing names renders `[]`, present and empty — never a
    missing key, and never a `NotWired` stand-in

Run:  python scripts/test_work_product_extensions.py
"""
from __future__ import annotations

import os
import sys
import tempfile

# Verification is off — this suite is about the `products` field, not the
# network (scripts/test_work.py does the same for the same reason).
os.environ["VORI_VERIFY"] = "0"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori import work as work_mod
        from vori.extensions import agents, surfaces, workflows
        from vori.extensions.skills import Skills
        from vori.storage import bootstrap, secrets
        from vori.storage.index import Index
        from vori.storage.writer import VaultWriter

        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx, content_lint=secrets.lint_content)
        skills_store = Skills(vault=v, writer=w)

        work = work_mod.Work(vault=v, writer=w, index=idx)

        print("products")
        ok, billing = work.product_create(name="billing-core", description="Payments.")
        check("billing-core created", ok and billing == "billing-core", str(billing))
        ok, everywhere = work.product_create(name="wired-everywhere", description="")
        check("wired-everywhere created", ok, str(everywhere))
        ok, other = work.product_create(name="some-other-product", description="")
        check("some-other-product created", ok, str(other))
        ok, empty = work.product_create(name="truly-empty", description="")
        check("truly-empty created", ok, str(empty))

        print("naming rows across all four areas")
        reviewer = agents.create_agent(
            {"name": "Billing Reviewer", "use_when": "reviewing billing diffs",
             "products": [billing]}, writer=w, actor="test")
        aardvark = agents.create_agent(
            {"name": "Aardvark", "use_when": "an agent that sorts first alphabetically",
             "products": [billing]}, writer=w, actor="test")
        train = workflows.create_workflow(
            {"name": "Release Train", "use_when": "cutting a release",
             "products": [billing]}, writer=w, actor="test")
        # a different product, and no product at all — neither may leak
        # into billing-core's list
        agents.create_agent(
            {"name": "Unrelated Agent", "use_when": "names a different product",
             "products": [other]}, writer=w, actor="test")
        agents.create_agent(
            {"name": "Nameless Agent", "use_when": "names no product at all"},
            writer=w, actor="test")

        # the two areas the brief's own example doesn't mention, proved on
        # a second product so billing-core's expected list stays exactly
        # the three the brief names
        ok, runbook_slug = skills_store.create(
            name="Runbook", use_when="on-call reference", products=[everywhere],
            actor="test")
        check("skill created", ok, runbook_slug)
        report_surface = surfaces.create_surface(
            {"name": "Status Report", "use_when": "a weekly status surface",
             "products": [everywhere]}, writer=w, actor="test")

        print("product() lists exactly what names it")
        p = work.product(billing)
        assert p is not None
        got = [(r["kind"], r["slug"], r["name"]) for r in p["extensions"]]
        expected = [("agent", aardvark["slug"], "Aardvark"),
                    ("agent", reviewer["slug"], "Billing Reviewer"),
                    ("workflow", train["slug"], "Release Train")]
        check("exactly the two agents and one workflow, kind then name order",
              got == expected, got)

        p_everywhere = work.product(everywhere)
        assert p_everywhere is not None
        got_everywhere = [(r["kind"], r["slug"], r["name"]) for r in p_everywhere["extensions"]]
        expected_everywhere = [("skill", runbook_slug, "Runbook"),
                               ("surface", report_surface["slug"], "Status Report")]
        check("the skill and surface naming the other product also read through",
              got_everywhere == expected_everywhere, got_everywhere)

        print("a product nothing names renders the empty state, not a missing key")
        p_empty = work.product(empty)
        assert p_empty is not None
        check("`extensions` key present", "extensions" in p_empty, str(p_empty.keys()))
        check("empty list — present, not None, not omitted",
              p_empty["extensions"] == [], p_empty["extensions"])

        print(f"\n{'FAILED' if FAILED else 'passed'}: {FAILED} check(s) failed")
        return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
