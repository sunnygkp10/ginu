#!/usr/bin/env python3
"""extensions/19 — the Surfaces area module (`vori/extensions/surfaces.py`,
Extensions design §3.6.2, implementation task 19 `surfacedef`).

Guards, the spec's own list:
  - CRUD round-trips a definition with all five fields (inputs, template,
    styles, sample, notes)
  - a missing `inputs` type is rejected as a validation problem — the same
    `invalid` HandlerError path the other field checks use, not a
    save-time refusal (that mechanical scan is task 21's, not built here)

Plus the shape this module shares with `agents.py` (task 9): registering
with the shared index (task 5) and the façade (task 4), and that no fill
or sandboxing happens here — `template`/`styles` round-trip as opaque text.

Run:  python scripts/test_extensions_surface_def.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0

SAMPLE_TEMPLATE = "<h1>{{ title }}</h1><ul data-vori-each=\"tickets\" data-vori-as=\"t\"><li>{{ t.title }}</li></ul>"
SAMPLE_STYLES = "h1 { font-weight: bold; }"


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

        from vori.extensions import index as ext_index
        from vori.extensions import surfaces
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True, seed=False)
        w = VaultWriter(report.vault)

        full_inputs = {
            "tickets": {"type": "array", "required": True,
                        "description": "the tickets to report on",
                        "of": {"title": {"type": "string"}}},
            "window": {"type": "string", "description": "the on-call window"},
        }

        print("create / get round-trip with all five fields")
        row = surfaces.create_surface(
            {"name": "Ticket Report", "use_when": "reporting on several tickets at once",
             "inputs": full_inputs, "template": SAMPLE_TEMPLATE, "styles": SAMPLE_STYLES,
             "sample": {"tickets": [{"title": "one"}], "window": "last 24h"},
             "notes": "shows an on-call window's open tickets"},
            writer=w, actor="test")
        check("create returns the row", row["name"] == "Ticket Report", row)
        check("slug derived from name", row["slug"] == "ticket-report", row["slug"])
        check("kind is surface", row["kind"] == "surface")
        check("inputs persisted in full", row["inputs"] == full_inputs, row["inputs"])
        check("template persisted verbatim", row["template"] == SAMPLE_TEMPLATE)
        check("styles persisted verbatim", row["styles"] == SAMPLE_STYLES)
        check("sample persisted", row["sample"] == {"tickets": [{"title": "one"}],
                                                      "window": "last 24h"})
        check("notes persisted", row["notes"] == "shows an on-call window's open tickets")
        check("not modified (no source)", row["modified"] is None, str(row["modified"]))

        fetched = surfaces.get_surface("ticket-report")
        check("get finds it", fetched is not None)
        check("get agrees with create",
              fetched["template"] == SAMPLE_TEMPLATE and fetched["inputs"] == full_inputs)

        listed = [r["slug"] for r in surfaces.list_surfaces()]
        check("list includes it", "ticket-report" in listed, listed)

        print("update round-trip")
        updated = surfaces.update_surface(
            "ticket-report",
            {"use_when": "reporting on several tickets, one section per ticket",
             "notes": "updated notes"},
            writer=w, actor="test")
        check("use_when changed", updated["use_when"] ==
              "reporting on several tickets, one section per ticket")
        check("notes changed", updated["notes"] == "updated notes")
        check("template untouched by a partial patch", updated["template"] == SAMPLE_TEMPLATE)
        refetched = surfaces.get_surface("ticket-report")
        check("update persisted to disk", refetched["notes"] == "updated notes")

        print("delete round-trip")
        surfaces.delete_surface("ticket-report", writer=w, actor="test")
        check("get is None after delete", surfaces.get_surface("ticket-report") is None)
        check("list no longer has it",
              "ticket-report" not in [r["slug"] for r in surfaces.list_surfaces()])

        print("get/update/delete on a slug that never existed")
        check("get returns None", surfaces.get_surface("no-such-surface") is None)
        msg = refused(lambda: surfaces.update_surface(
            "no-such-surface", {"notes": "x"}, writer=w, actor="test"), "not_found")
        check("update refuses not_found", msg != "", msg)
        msg = refused(lambda: surfaces.delete_surface(
            "no-such-surface", writer=w, actor="test"), "not_found")
        check("delete refuses not_found", msg != "", msg)

        print("a missing inputs type is a validation problem, not a save-time refusal")
        msg = refused(lambda: surfaces.create_surface(
            {"name": "Bad Inputs", "inputs": {"window": {"description": "no type here"}},
             "template": "<p></p>", "styles": ""},
            writer=w, actor="test"), "invalid")
        check("missing type refused as invalid", msg != "", msg)
        check("names the offending field", "window" in msg, msg)
        check("names the missing thing", "type" in msg, msg)
        check("the surface was never written", surfaces.get_surface("bad-inputs") is None)

        print("inputs must be a map of field name to spec")
        msg = refused(lambda: surfaces.create_surface(
            {"name": "Inputs Not A Map", "inputs": ["tickets", "window"],
             "template": "<p></p>", "styles": ""},
            writer=w, actor="test"), "invalid")
        check("a list of names instead of a map is refused", msg != "", msg)

        msg = refused(lambda: surfaces.create_surface(
            {"name": "Field Spec Not A Map", "inputs": {"window": "string"},
             "template": "<p></p>", "styles": ""},
            writer=w, actor="test"), "invalid")
        check("a bare string spec instead of a map is refused", msg != "", msg)

        print("template/styles/sample must be their declared shape")
        msg = refused(lambda: surfaces.create_surface(
            {"name": "Bad Template", "template": 12345, "styles": ""},
            writer=w, actor="test"), "invalid")
        check("a non-text template is refused", msg != "", msg)

        msg = refused(lambda: surfaces.create_surface(
            {"name": "Bad Sample", "template": "<p></p>", "styles": "",
             "sample": ["not", "a", "map"]},
            writer=w, actor="test"), "invalid")
        check("a non-map sample is refused", msg != "", msg)

        print("a plain create with no inputs at all is legal (an empty schema)")
        bare = surfaces.create_surface(
            {"name": "Bare Surface", "template": "<p>hi</p>", "styles": ""},
            writer=w, actor="test")
        check("defaults to an empty inputs map", bare["inputs"] == {}, bare["inputs"])
        check("defaults to an empty sample map", bare["sample"] == {}, bare["sample"])
        check("notes defaults to empty text", bare["notes"] == "")

        print("a duplicate slug is refused at create")
        msg = refused(lambda: surfaces.create_surface(
            {"name": "Some Other Name", "slug": "bare-surface", "template": "", "styles": ""},
            writer=w, actor="test"), "conflict")
        check("colliding slug refused", msg != "", msg)

        print("registers with the shared index: name, use_when, and inputs by field name only")
        ext_index.reset()
        ext_index.register_kind("surface", surfaces.rows)
        indexed = ext_index.get("surface", "ticket-report")
        check("nothing indexed once the fixture was deleted", indexed is None)

        surfaces.create_surface(
            {"name": "Indexed Surface", "use_when": "showing something indexed",
             "inputs": {"a": {"type": "string"}, "b": {"type": "number"}},
             "template": "<p></p>", "styles": ""},
            writer=w, actor="test")
        indexed = ext_index.get("surface", "indexed-surface")
        check("the index sees the newly created surface", indexed is not None)
        check("the index row's inputs is field names, not the full type schema",
              indexed["inputs"] == ["a", "b"], indexed["inputs"])
        check("the full schema is still reachable through get_surface",
              surfaces.get_surface("indexed-surface")["inputs"] ==
              {"a": {"type": "string"}, "b": {"type": "number"}})
        ext_index.reset()

        print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
        return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
