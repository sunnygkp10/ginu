#!/usr/bin/env python3
"""Settings > Shortcuts, server side (`vori/keybindings.py`).

The refusal side first: the server will not store a binding for an action id
it does not know (ADR 0035), a fixed row, a malformed chord, a chord outside a
restricted row's guard list, or an unknown platform — and a refusal writes
nothing. Then the round trip: what is accepted survives a restart, shows on
the `settings` slice, and an id that stopped existing is dropped and reported.
Last, the duplicated tables cannot drift from the web registry.

Run:  python scripts/test_keybindings.py
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class FakeServer:
    def __init__(self):
        self.acts = {}

    def register_act(self, name, fn):
        self.acts[name] = fn


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        from vori import keybindings as kb
        from vori.config import CFG
        from vori.state import runtime

        CFG.STATE_STORE = True
        CFG.STATE_DIR = os.path.join(tmp, "state")
        runtime.reset()
        rt = runtime.get()
        srv = FakeServer()
        kb.register(srv)
        acts = srv.acts
        path = kb._path()

        def slice_value() -> dict:
            data, _v = rt.snapshot("settings")
            return data.get("keybindings", {})

        print("\n  the three acts exist\n")
        for name in ("set_keybinding", "reset_keybinding", "reset_all_keybindings"):
            check(f"{name} is registered", name in acts)

        print("\n  refusals write nothing\n")
        refusals = {
            "an unknown action id": {"id": "app.mut", "platform": "mac", "chord": "Mod+KeyJ"},
            "a near-miss id (trailing space)": {"id": "app.mute ", "platform": "mac", "chord": "Mod+KeyJ"},
            "no id at all": {"platform": "mac", "chord": "Mod+KeyJ"},
            "a non-string id": {"id": ["app.mute"], "platform": "mac", "chord": "Mod+KeyJ"},
            "a fixed row": {"id": "app.quit", "platform": "mac", "chord": "Mod+KeyJ"},
            "Escape-closes (fixed)": {"id": "overlay.close", "platform": "win", "chord": "Mod+KeyW"},
            "an unknown platform": {"id": "app.mute", "platform": "beos", "chord": "Mod+KeyJ"},
            "a malformed chord": {"id": "app.mute", "platform": "mac", "chord": "Hyper+KeyJ"},
            "an empty chord": {"id": "app.mute", "platform": "mac", "chord": ""},
            "Mod with Ctrl": {"id": "app.mute", "platform": "mac", "chord": "Mod+Ctrl+KeyJ"},
            "a repeated modifier": {"id": "app.mute", "platform": "mac", "chord": "Shift+Shift+KeyJ"},
            "a modifier with no key": {"id": "app.mute", "platform": "mac", "chord": "Mod+Shift"},
            "a non-string chord": {"id": "app.mute", "platform": "mac", "chord": 7},
            "a chord outside a restricted row's guard": {"id": "conversation.send", "platform": "mac", "chord": "Mod+KeyJ"},
            "a missing chord key (null must be explicit)": {"id": "app.mute", "platform": "mac"},
        }
        for label, params in refusals.items():
            ok, why = acts["set_keybinding"](params)[:2]
            check(f"refused: {label}", ok is False and bool(why), f"{ok} {why}")
        check("none of that touched the disk", not os.path.exists(path))
        check("nor the slice", slice_value().get("overrides", {}) == {}, str(slice_value()))
        ok, why = acts["reset_keybinding"]({"id": "app.mut"})[:2]
        check("reset of an unknown id is refused", ok is False, why)
        check("still nothing on disk", not os.path.exists(path))

        print("\n  accepted bindings round-trip\n")
        ok, why = acts["set_keybinding"]({"id": "app.mute", "platform": "mac", "chord": "Shift+Mod+KeyJ"})[:2]
        check("a free row takes a valid chord", ok is True, why)
        check("stored in canonical order", kb.view()["overrides"] == {"app.mute": {"mac": "Mod+Shift+KeyJ"}}, str(kb.view()))
        check("the slice shows it", slice_value().get("overrides") == {"app.mute": {"mac": "Mod+Shift+KeyJ"}}, str(slice_value()))
        acts["set_keybinding"]({"id": "app.mute", "platform": "win", "chord": None})
        acts["set_keybinding"]({"id": "conversation.send", "platform": "linux", "chord": "Mod+Enter"})
        want = {"app.mute": {"mac": "Mod+Shift+KeyJ", "win": None}, "conversation.send": {"linux": "Mod+Enter"}}
        check("null unbinds, a guarded row takes a guarded chord", kb.view()["overrides"] == want, str(kb.view()))
        # "restart": a fresh read from disk through a fresh module state
        runtime.reset()
        check("it survives a restart", kb.view()["overrides"] == want, str(kb.view()))
        rt = runtime.get()
        from vori.state import settingspen
        settingspen.note_keybindings(kb.view())
        check("and the slice carries it again after the restart", slice_value().get("overrides") == want, str(slice_value()))

        print("\n  reset\n")
        ok, _ = acts["reset_keybinding"]({"id": "app.mute"})[:2]
        check("reset one action", ok and kb.view()["overrides"] == {"conversation.send": {"linux": "Mod+Enter"}}, str(kb.view()))
        ok, _ = acts["reset_all_keybindings"]({})[:2]
        check("reset all", ok and kb.view()["overrides"] == {}, str(kb.view()))

        print("\n  what is on disk is not trusted\n")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "overrides": {
                "app.mute": {"mac": "Mod+Alt+KeyJ", "beos": "Mod+KeyX", "win": "nonsense"},
                "gone.action": {"mac": "Mod+KeyG"},          # an id that no longer exists
                "app.quit": {"mac": "Mod+KeyJ"},             # a fixed row
                "conversation.send": {"mac": "Mod+KeyJ"},    # outside the guard
                "terminal.paste": "not a table",
            }}, fh)
        view = kb.view()
        check("only the well-formed override of a known, free row survives",
              view["overrides"] == {"app.mute": {"mac": "Mod+Alt+KeyJ"}}, str(view))
        check("the rest are dropped and reported, not applied to anything",
              view["dropped"] == ["app.quit", "conversation.send", "gone.action", "terminal.paste"], str(view["dropped"]))
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{ not json")
        check("an unreadable file means defaults, not a crash", kb.view() == {"version": 1, "overrides": {}, "dropped": []})

    print("\n  the duplicated tables match the web registry\n")
    reg = os.path.join(ROOT, "vori-web", "src", "keys", "registry.ts")
    defaults = os.path.join(ROOT, "vori-web", "src", "keys", "defaults.json")
    if not (os.path.exists(reg) and os.path.exists(defaults)):
        check("web registry present (skipped in a build without vori-web)", True)
    else:
        from vori import keybindings as kb
        with open(defaults, encoding="utf-8") as fh:
            ids = set(json.load(fh))
        check("ACTION_IDS == defaults.json", kb.ACTION_IDS == ids, str(kb.ACTION_IDS ^ ids))
        text = open(reg, encoding="utf-8").read()
        rows = re.findall(r"\{ id: '([^']+)'.*?rebind: '(\w+)'(?:, guard: (\w+))?", text)
        reg_ids = {r[0] for r in rows}
        check("registry.ts rows == ACTION_IDS", reg_ids == set(kb.ACTION_IDS), str(reg_ids ^ set(kb.ACTION_IDS)))
        reg_fixed = {r[0] for r in rows if r[1] == "fixed"}
        check("FIXED == the fixed rows", reg_fixed == set(kb.FIXED), str(reg_fixed ^ set(kb.FIXED)))
        reg_guarded = {r[0] for r in rows if r[2]}
        check("GUARDS names the restricted rows", reg_guarded == set(kb.GUARDS), str(reg_guarded ^ set(kb.GUARDS)))
        guard = re.search(r"SEND_GUARD = \[([^\]]*)\]", text)
        reg_guard = tuple(re.findall(r"'([^']+)'", guard.group(1))) if guard else ()
        check("the send guard list matches", reg_guard == kb._SEND_GUARD, f"{reg_guard} vs {kb._SEND_GUARD}")

    print(f"\n{'FAILED' if FAILED else 'all ok'}: {FAILED} failure(s)")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
