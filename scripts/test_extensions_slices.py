#!/usr/bin/env python3
"""extensions/4 — the two Extensions state slices and the façade
(`vori/extensions/__init__.py`, Extensions design §2.9).

What a person would notice if these broke:
  - a second claim on either pen is refused and names both sides — the
    double claim is what half-booted Work
  - with no area registered the screens get a well-shaped empty pair
    (every field present, lists `[]`, maps `{}`), never a missing key
  - one `register_area` line puts an area's rows on the right slice, and
    nothing else moves
  - an unchanged slice is never re-published: the relay pushes whole slice
    bodies, so a trigger fire must not re-broadcast every definition
  - a mistake in an area is refused by name: an unknown field, two areas
    on one field, a row missing the keys every screen reads, a `view()`
    that raises
  - `python vori-types/generate.py` — the stale-check `pnpm generate`
    runs — passes with both new interfaces present

Run:  python scripts/test_extensions_slices.py
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori import extensions  # noqa: E402
from vori.extensions import AreaConflict, AreaViewInvalid  # noqa: E402
from vori.state import runtime  # noqa: E402

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def fresh() -> None:
    """A session that has never booted Extensions."""
    extensions.reset_for_tests()
    runtime.reset()


def row(kind: str, slug: str, name: str, **extra) -> dict:
    r = {"kind": kind, "slug": slug, "name": name, "use_when": f"when {name}",
         "enabled": True, "products": [], "system": False, "source": None,
         "modified": None, "update_available": False, "auto_update": "inherit",
         "updated_at": 1787640000.0}
    r.update(extra)
    return r


EMPTY_DEFINITIONS = {
    "agents": [], "skills": [], "triggers": [], "integrations": [],
    "workflows": [], "surfaces": [], "vocabulary": {}, "packs": [],
    "counts": {}, "policy": {},
}
EMPTY_ACTIVITY = {
    "triggers": [], "runs": [], "awaiting": {}, "pending_install": {},
    "probing": [], "hooks_wired": False,
}


def refused(fn, exc) -> str:
    """Run `fn` and return the refusal's message, or '' if it didn't refuse."""
    try:
        fn()
    except exc as e:
        return str(e)
    return ""


# ── the empty pair ───────────────────────────────────────────────────────

def test_empty_pair() -> None:
    print("\nthe empty pair")
    fresh()
    bodies = extensions.compose()
    check("two slices, no more", set(bodies) == {"extensions", "ext_activity"},
          f"got {sorted(bodies)}")
    check("definitions: every field present and empty",
          bodies["extensions"] == EMPTY_DEFINITIONS, f"got {bodies['extensions']}")
    check("activity: every field present and empty",
          bodies["ext_activity"] == EMPTY_ACTIVITY, f"got {bodies['ext_activity']}")

    written = extensions.refresh()
    check("nothing registered → nothing to publish", written == {}, f"got {written}")
    held = extensions.snapshot("extensions")
    check("the store holds the empty definitions body",
          all(held.get(k) == v for k, v in EMPTY_DEFINITIONS.items()), f"got {held}")
    held_act = extensions.snapshot("ext_activity")
    check("the store holds the empty activity body",
          all(held_act.get(k) == v for k, v in EMPTY_ACTIVITY.items()), f"got {held_act}")


# ── the two pens, claimed once ───────────────────────────────────────────

def test_pens_claimed_once() -> None:
    print("\nthe two pens")
    fresh()
    extensions.refresh()          # the façade claims both, here and nowhere else
    rt = runtime.get()

    for slice_name in ("extensions", "ext_activity"):
        msg = refused(lambda: rt.claim(slice_name, by="agents-area"), RuntimeError)
        check(f"a second claim on {slice_name!r} is refused", bool(msg))
        check(f"…and names both sides for {slice_name!r}",
              "extensions" in msg and "agents-area" in msg and slice_name in msg,
              f"message was {msg!r}")

    # the façade itself may re-derive its pens without contesting anything
    again = extensions.refresh()
    check("the façade's own second refresh does not re-claim", again == {},
          f"got {again}")


# ── one line per area ────────────────────────────────────────────────────

def test_register_area() -> None:
    print("\nregister_area")
    fresh()
    agent_rows = [row("agent", "lead", "lead")]

    extensions.register_area("agents", lambda: {
        "extensions": {"agents": agent_rows, "counts": {"agent": len(agent_rows)}},
    })
    extensions.register_area("triggers", lambda: {
        "extensions": {"triggers": [row("trigger", "morning-brief", "morning brief")]},
        "ext_activity": {"triggers": [{"slug": "morning-brief", "status": "waiting"}],
                         "hooks_wired": True},
    })

    check("both areas registered", extensions.registered_areas() == ("agents", "triggers"),
          f"got {extensions.registered_areas()}")

    written = extensions.refresh()
    check("both slices written", set(written) == {"extensions", "ext_activity"},
          f"got {written}")

    defs = extensions.snapshot("extensions")
    check("the agents area's rows are on the slice",
          [r["slug"] for r in defs["agents"]] == ["lead"], f"got {defs['agents']}")
    check("its counts came with them", defs["counts"] == {"agent": 1}, f"got {defs['counts']}")
    check("the triggers area's definition rows landed",
          [r["slug"] for r in defs["triggers"]] == ["morning-brief"])
    check("an area nobody registered stays empty",
          defs["skills"] == [] and defs["surfaces"] == [] and defs["policy"] == {})

    act = extensions.snapshot("ext_activity")
    check("the same area's live rows went to the other slice",
          [t["slug"] for t in act["triggers"]] == ["morning-brief"], f"got {act['triggers']}")
    check("and its runtime fact with them", act["hooks_wired"] is True)
    check("activity fields nobody wrote stay empty",
          act["runs"] == [] and act["awaiting"] == {} and act["probing"] == [])

    # an area is dropped when it stops registering — the slices are computed
    # from what is registered now, never accumulated
    fresh()
    extensions.refresh()
    check("a session without that area shows no rows",
          extensions.snapshot("extensions")["agents"] == [])


# ── the volatility split ─────────────────────────────────────────────────

def test_only_what_changed_is_published() -> None:
    print("\nwhat gets re-published")
    fresh()
    agent_rows = [row("agent", "lead", "lead")]
    probing = ["linear"]
    extensions.register_area("agents", lambda: {"extensions": {"agents": agent_rows}})
    extensions.register_area("integrations", lambda: {"ext_activity": {"probing": probing}})

    first = extensions.refresh()
    check("the first refresh writes both", set(first) == {"extensions", "ext_activity"},
          f"got {first}")
    check("unchanged → nothing re-published", extensions.refresh() == {})

    probing.append("github")
    written = extensions.refresh()
    check("a probe starting rewrites only the activity slice",
          set(written) == {"ext_activity"}, f"got {written}")

    agent_rows.append(row("agent", "reviewer", "reviewer"))
    written = extensions.refresh("extensions")
    check("a named slice is the only one written",
          set(written) == {"extensions"}, f"got {written}")
    check("versions move forward", written["extensions"] > first["extensions"])

    msg = refused(lambda: extensions.refresh("agents"), AreaViewInvalid)
    check("refreshing something that isn't a slice is refused",
          "agents" in msg and "extensions" in msg and "ext_activity" in msg,
          f"message was {msg!r}")


# ── refusals, each naming what went wrong ────────────────────────────────

def test_refusals() -> None:
    print("\nrefusals")

    fresh()
    extensions.register_area("agents", lambda: {"extensions": {"agents": []}})
    msg = refused(lambda: extensions.register_area("agents", lambda: {}), AreaConflict)
    check("registering one name twice is refused", bool(msg))
    check("…naming the area and both registrations",
          "agents" in msg and msg.count("<lambda>") >= 2, f"message was {msg!r}")

    fresh()
    extensions.register_area("agents", lambda: {"extensions": {"agentz": []}})
    msg = refused(extensions.compose, AreaViewInvalid)
    check("a field that isn't on the slice is refused",
          "agents" in msg and "agentz" in msg, f"message was {msg!r}")

    fresh()
    extensions.register_area("agents", lambda: {"ext_definitions": {"agents": []}})
    msg = refused(extensions.compose, AreaViewInvalid)
    check("a slice that doesn't exist is refused",
          "agents" in msg and "ext_definitions" in msg, f"message was {msg!r}")

    # `counts` is the one field every area writes into — each contributes
    # its own kind's number. Ownership is checked per KEY there, not per
    # field: refusing the second area outright (which this asserted until) is
    # what made assembling all six impossible, and it was invisible for as long
    # as nothing registered more than one of them.
    fresh()
    extensions.register_area("agents", lambda: {"extensions": {"counts": {"agent": 1}}})
    extensions.register_area("skills", lambda: {"extensions": {"counts": {"skill": 2}}})
    body = extensions.compose()["extensions"]
    check("two areas both contribute to counts",
          body["counts"] == {"agent": 1, "skill": 2}, str(body["counts"]))

    fresh()
    extensions.register_area("agents", lambda: {"extensions": {"counts": {"agent": 1}}})
    extensions.register_area("skills", lambda: {"extensions": {"counts": {"agent": 2}}})
    msg = refused(extensions.compose, AreaConflict)
    check("…but two areas on one counts KEY is refused",
          "counts" in msg and "agent" in msg and "agents" in msg and "skills" in msg,
          f"message was {msg!r}")

    fresh()
    extensions.register_area("agents", lambda: {"extensions": {"agents": []}})
    extensions.register_area("skills", lambda: {"extensions": {"agents": []}})
    msg = refused(extensions.compose, AreaConflict)
    check("two areas on one ordinary field is still refused",
          "agents" in msg and "skills" in msg, f"message was {msg!r}")

    fresh()
    thin = row("agent", "lead", "lead")
    del thin["modified"]
    del thin["update_available"]
    extensions.register_area("agents", lambda: {"extensions": {"agents": [thin]}})
    msg = refused(extensions.compose, AreaViewInvalid)
    check("a row missing what every screen reads is refused",
          "lead" in msg and "modified" in msg and "update_available" in msg,
          f"message was {msg!r}")

    fresh()

    def broken() -> dict:
        raise KeyError("slug")

    extensions.register_area("workflows", broken)
    msg = refused(extensions.compose, AreaViewInvalid)
    check("an area that raises is named, not anonymous",
          "workflows" in msg and "slug" in msg, f"message was {msg!r}")
    msg = refused(extensions.refresh, AreaViewInvalid)
    check("…through refresh too", "workflows" in msg, f"message was {msg!r}")

    fresh()
    extensions.register_area("surfaces", lambda: ["not", "a", "map"])
    msg = refused(extensions.compose, AreaViewInvalid)
    check("an area that returns the wrong shape is refused",
          "surfaces" in msg and "list" in msg, f"message was {msg!r}")


# ── the store off is the old program ─────────────────────────────────────

def test_flag_off() -> None:
    print("\nwith the state store off")
    fresh()
    CFG.STATE_STORE = False
    try:
        extensions.register_area("agents", lambda: {
            "extensions": {"agents": [row("agent", "lead", "lead")]}})
        check("refresh is a no-op, not a crash", extensions.refresh() == {})
        check("a reader still gets a well-shaped body",
              extensions.snapshot("extensions") == EMPTY_DEFINITIONS)
    finally:
        CFG.STATE_STORE = True
        fresh()


# ── the three files that move together ───────────────────────────────────

def test_types_in_sync() -> None:
    print("\nvori-types")
    proc = subprocess.run([sys.executable, str(ROOT / "vori-types" / "generate.py")],
                          cwd=ROOT, capture_output=True, text=True)
    check("the stale-check passes with both interfaces present",
          proc.returncode == 0, (proc.stdout + proc.stderr).strip())

    ts = (ROOT / "vori-types" / "src" / "schema.ts").read_text()
    check("both interfaces are hand-written in schema.ts",
          "export interface ExtensionsSlice" in ts and "export interface ExtActivitySlice" in ts)
    check("both slices are in the SliceName union",
          "'extensions'" in ts and "'ext_activity'" in ts)

    # applyPatch drops a patch for a slice the client has no store for, so
    # the routing table has to name both or the screens never update.
    stores = (ROOT / "vori-web" / "src" / "store" / "slices.ts").read_text()
    check("the web store routes patches for both slices",
          "extensions: useExtensions" in stores and "ext_activity: useExtActivity" in stores)


def main() -> int:
    print("\nextensions/4 — the two slices and the façade")
    test_empty_pair()
    test_pens_claimed_once()
    test_register_area()
    test_only_what_changed_is_published()
    test_refusals()
    test_flag_off()
    test_types_in_sync()
    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
