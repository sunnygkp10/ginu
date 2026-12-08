#!/usr/bin/env python3
"""extensions/23 — Surfaces backend verbs and sample-data generation
(`vori/extensions/surface_verbs.py`, Extensions design §3.6.2, §3.6.7,
implementation task 23 `surfaceverbs`), built on task 19's store
(`vori/extensions/surfaces.py`).

Guards, the task's own list:
  - creating a surface produces a schema-satisfying sample
  - changing `inputs` regenerates the sample; a patch that does not touch
    `inputs` leaves the existing sample alone
  - export round-trips byte-identically for an unmodified surface

Plus the plain CRUD doors (create/edit/delete/enable/disable/list/show)
are thin, working delegations onto `surfaces.py`, the same shape
`skill_verbs.py`'s test checks for Skills.

Run:  python scripts/test_extensions_surface_verbs.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0

TEMPLATE = ("<h1>{{ title }}</h1><ul>{% for t in tickets %}"
           "<li>{{ t.title }}</li>{% endfor %}</ul>")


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

        from vori.extensions import index as ext_index
        from vori.extensions import surfaces
        from vori.extensions import surfaces_check
        from vori.extensions.surface_verbs import SurfaceVerbs, generate_sample
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True, seed=False)
        w = VaultWriter(report.vault)
        verbs = SurfaceVerbs(writer=w)

        inputs_v1 = {
            "title": {"type": "string", "required": True, "description": "the report title"},
            "tickets": {"type": "array", "required": True,
                        "description": "the tickets to report on",
                        "of": {"title": {"type": "string"}}},
            "window": {"type": "string", "description": "the on-call window"},
        }

        # ── generate_sample, as a unit ───────────────────────────────────
        print("generate_sample — every declared field, typed right, arrays carry more than one item")
        sample = generate_sample(inputs_v1)
        check("every field is present", set(sample) == set(inputs_v1), sample)
        check("a string field is a string", isinstance(sample["title"], str), sample)
        check("an array field is a list", isinstance(sample["tickets"], list), sample)
        check("the array has more than one item", len(sample["tickets"]) > 1, sample)
        check("each array item is an object with the declared sub-field",
              all(isinstance(t, dict) and isinstance(t.get("title"), str)
                  for t in sample["tickets"]), sample)
        check("generate_sample on a non-mapping is a clean empty dict",
              generate_sample(["not", "a", "map"]) == {})

        scalars = generate_sample({
            "n": {"type": "number"}, "i": {"type": "integer"}, "b": {"type": "boolean"},
            "u": {"type": "url"}, "d": {"type": "date"}, "s": {"type": "string"},
        })
        check("number is numeric", isinstance(scalars["n"], (int, float)), scalars)
        check("integer is numeric", isinstance(scalars["i"], (int, float)), scalars)
        check("boolean is a bool", isinstance(scalars["b"], bool), scalars)
        check("url looks like a url", scalars["u"].startswith("http"), scalars)
        check("date is text", isinstance(scalars["d"], str), scalars)

        # ── create — a schema-satisfying sample, generated not passed in ─
        print("create — produces a schema-satisfying sample regardless of what was passed in")
        row = verbs.create({
            "name": "Ticket Report", "use_when": "reporting on several tickets at once",
            "inputs": inputs_v1, "template": TEMPLATE, "styles": "",
            "sample": {"bogus": "this should never survive"},
        })
        slug = row["slug"]
        check("slug derived from name", slug == "ticket-report", slug)
        check("the passed-in bogus sample was replaced",
              "bogus" not in row["sample"], row["sample"])
        check("the generated sample satisfies inputs",
              surfaces_check._sample_problems(inputs_v1, row["sample"]) == [],
              row["sample"])
        check("the surface actually fills against its own sample",
              "<li>" in _fill(row, row["sample"]))

        # ── edit — inputs change regenerates, other edits leave it alone ─
        print("edit — a patch touching inputs regenerates the sample")
        inputs_v2 = dict(inputs_v1)
        inputs_v2["priority"] = {"type": "number", "description": "escalation priority"}
        updated = verbs.edit(slug, {"inputs": inputs_v2})
        check("the new field is in the regenerated sample",
              "priority" in updated["sample"], updated["sample"])
        check("the regenerated sample still satisfies the new schema",
              surfaces_check._sample_problems(inputs_v2, updated["sample"]) == [],
              updated["sample"])

        print("edit — a patch that does not touch inputs leaves the sample alone")
        sample_before = surfaces.get_surface(slug)["sample"]
        updated2 = verbs.edit(slug, {"notes": "just some notes"})
        check("sample is untouched", updated2["sample"] == sample_before, updated2["sample"])
        check("the notes patch landed", updated2["notes"] == "just some notes")

        # ── export — plain YAML, no resources, byte-identical twice ──────
        print("export — plain YAML, source/created/updated stripped, byte-identical for an unmodified surface")
        exported1 = verbs.export(slug)
        check("export returns (filename, bytes)", exported1 is not None)
        name1, bytes1 = exported1
        check("filename is <slug>.yaml", name1 == f"{slug}.yaml", name1)
        text1 = bytes1.decode("utf-8")
        check("created is stripped", "created:" not in text1, text1)
        check("updated is stripped", "updated:" not in text1, text1)
        check("source is stripped", "source:" not in text1, text1)
        check("the template survived", "data-vori" not in text1 and "{{ title }}" in text1, text1)
        check("slug is still present (identity, not provenance)", f"slug: {slug}" in text1, text1)

        exported2 = verbs.export(slug)
        check("exporting an unmodified surface twice is byte-identical",
              exported2 is not None and exported2[1] == bytes1)

        check("export of a nonexistent surface is a clean miss",
              verbs.export("does-not-exist") is None)

        # ── plain CRUD doors — thin, working delegations ─────────────────
        print("list/show/enable/disable/delete — thin doors onto surfaces.py")
        rows = verbs.list()
        check("list() surfaces the created surface",
              any(r["slug"] == slug for r in rows), [r["slug"] for r in rows])
        shown = verbs.show(slug)
        check("show() returns the surface's row",
              shown is not None and shown["slug"] == slug)
        check("show() of a missing slug is a clean None", verbs.show("nope-nope") is None)

        disabled = verbs.disable(slug)
        check("disable delegates", disabled["enabled"] is False)
        enabled = verbs.enable(slug)
        check("enable delegates", enabled["enabled"] is True)

        verbs.delete(slug)
        check("delete delegates", verbs.show(slug) is None)

        print("edit/delete on a slug that never existed")
        msg = refused(lambda: verbs.edit("no-such-surface", {"notes": "x"}), "not_found")
        check("edit refuses not_found", msg != "", msg)
        msg = refused(lambda: verbs.delete("no-such-surface"), "not_found")
        check("delete refuses not_found", msg != "", msg)

        ext_index.reset()
        print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
        return 1 if FAILED else 0


def _fill(row, data) -> str:
    from vori.extensions import surfaces_fill

    return surfaces_fill.fill(row, data)


if __name__ == "__main__":
    sys.exit(main())
