#!/usr/bin/env python3
"""extensions/6 — `vori/extensions/verbs.py`: the `ext` verb branch
(Extensions design §2.10).

Only two verbs make sense with zero areas registered — `ext list [--kind]`
and `ext show <kind>:<slug>` — so this is what the task builds properly:

  - `ext list` is cleanly empty with nothing registered, and stays cleanly
    empty (not an error) when a `--kind` is asked for that nobody provides
  - `ext show <kind>:<slug>` is a coded `not_found` miss, not a crash
  - a malformed reference (`show`'s `<kind>:<slug>` grammar broken) is a
    coded `invalid`, distinct from a miss
  - an unknown action is a coded `invalid`
  - `ext.read` / `ext.diff` are reachable through the query registry and
    coded the same way on a miss, and once a row exists but nothing backs
    it (no file, no source machinery) they say so with `not_found` /
    `unavailable` rather than fabricating an answer
  - `VerbServer._dispatch` routes `verb == "ext"` to `on_ext`, the same
    shape `on_work` / `on_docs` / `on_memory` already answer to

Run:  python scripts/test_extensions_verbs.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.extensions import index, verbs  # noqa: E402
from vori.state.registry import HandlerError, Registry  # noqa: E402

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    index.reset()

    print("ext list / ext show with nothing registered")
    r = verbs.on_ext({"action": "list"})
    check("list acks ok", r.get("ok") is True, str(r))
    check("…and is cleanly empty", r.get("items") == [], str(r))

    r = verbs.on_ext({"action": "list", "kind": "agent"})
    check("list --kind is empty too, not an error", r == {"ok": True, "items": []}, str(r))

    r = verbs.on_ext({"action": "show", "ref": "missing:slug"})
    check("show a nonexistent kind:slug fails", r.get("ok") is False, str(r))
    check("…coded not_found", r.get("code") == "not_found", str(r))

    print("\nmalformed references and actions")
    for bad in ("no-colon-here", ":slug", "agent:", "agent:Not_A_Slug!", ""):
        r = verbs.on_ext({"action": "show", "ref": bad})
        check(f"show {bad!r} is invalid, not a miss",
              r.get("ok") is False and r.get("code") == "invalid", str(r))

    r = verbs.on_ext({"action": "bogus"})
    check("an unknown action is invalid", r.get("ok") is False and r.get("code") == "invalid", str(r))

    print("\next.read / ext.diff, reachable and coded correctly")
    reg = Registry()
    verbs.register(reg)

    try:
        reg.run_query("ext.read", {"kind": "agent", "slug": "missing"})
        check("ext.read on a miss raises", False)
    except HandlerError as e:
        check("ext.read on a miss is not_found", e.code == "not_found", e.code)

    try:
        reg.run_query("ext.diff", {"kind": "agent", "slug": "missing", "against": "source"})
        check("ext.diff on a miss raises", False)
    except HandlerError as e:
        check("ext.diff on a miss is not_found", e.code == "not_found", e.code)

    print("\na registered row with nothing behind it")
    index.register_kind("agent", lambda: [
        {"slug": "scribe", "name": "Scribe", "use_when": "notes need writing up"},
    ])

    r = verbs.on_ext({"action": "list", "kind": "agent"})
    check("list now sees the registered row",
          [i["slug"] for i in r.get("items", [])] == ["scribe"], str(r))

    r = verbs.on_ext({"action": "show", "ref": "agent:scribe"})
    check("show finds the row", r.get("ok") is True and r["item"]["slug"] == "scribe", str(r))

    try:
        reg.run_query("ext.read", {"kind": "agent", "slug": "scribe"})
        check("ext.read on a row with no backing file raises", False)
    except HandlerError as e:
        check("…coded not_found, not a crash", e.code == "not_found", e.code)

    try:
        reg.run_query("ext.diff", {"kind": "agent", "slug": "scribe", "against": "source"})
        check("ext.diff on a real row raises", False)
    except HandlerError as e:
        check("…coded unavailable — nothing to diff against yet",
              e.code == "unavailable", e.code)

    index.reset()

    print("\nVerbServer._dispatch routes verb == 'ext' to on_ext")
    from vori import workers

    server = workers.VerbServer(None, on_ext=verbs.on_ext)
    r = server._dispatch({"verb": "ext", "action": "list"})
    check("dispatch reaches on_ext", r == {"ok": True, "items": []}, str(r))

    bare = workers.VerbServer(None)
    r = bare._dispatch({"verb": "ext", "action": "list"})
    check("…and refuses cleanly when on_ext isn't wired",
          r.get("ok") is False and "extensions" in r.get("error", ""), str(r))

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
