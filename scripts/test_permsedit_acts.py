#!/usr/bin/env python3
"""Settings > Permissions acts: grant/revoke through the one Grants door,
and the REFUSAL side — an ask-tier class never lands without `confirm`.

    python scripts/test_permsedit_acts.py
"""

from __future__ import annotations

import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.permissions import Grants  # noqa: E402
from vori.state import permsedit  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    print(f"  {'ok' if ok else 'FAIL'}  {what}")
    if not ok:
        FAILS.append(what)


class FakeServer:
    def __init__(self) -> None:
        self.acts: dict = {}

    def register_act(self, name, handler) -> None:
        self.acts[name] = handler


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        path = f"{tmp}/permissions.toml"
        g = Grants(path)
        srv = FakeServer()
        permsedit.register(srv, grants_factory=lambda: Grants(path))
        a = srv.acts

        check(set(a) == {"perm_grant_class", "perm_revoke_class",
                         "set_permission_mode", "set_agent_ceiling",
                         "perm_revoke_tool", "perm_revoke_server"},
              "all six acts registered")

        ok, _ = a["perm_grant_class"]({"cls": "commit"})
        check(ok and g.allows("commit"), "a safe class grants without confirm")
        check(g.origins().get("class:commit") == "app", "origin recorded as app")

        # refusal side: every ask-tier class, no confirm / false / truthy-not-True
        for cls in ("push", "delete", "sudo", "history", "publish",
                    "outside", "network", "system"):
            for params in ({"cls": cls}, {"cls": cls, "confirm": False},
                           {"cls": cls, "confirm": "true"}):
                ok, why = a["perm_grant_class"](params)
                check(not ok and not g.allows(cls),
                      f"{cls} refused with {params.get('confirm', 'no confirm')!r}")
        ok, _ = a["perm_grant_class"]({"cls": "network", "confirm": True})
        check(ok and g.allows("network"), "network grants once confirmed")
        # The serious list (permissions.SERIOUS) always asks: no confirm
        # makes it grantable.
        for cls in ("push", "delete", "sudo", "history", "publish", "system"):
            ok, why = a["perm_grant_class"]({"cls": cls, "confirm": True})
            check(not ok and not g.allows(cls),
                  f"serious {cls} refused even confirmed")

        for bad in ("mandate", "unknown", "read", "session", "harmless",
                    "", "Bash", None):
            ok, _ = a["perm_grant_class"]({"cls": bad, "confirm": True})
            check(not ok and (bad is None or not g.allows(bad)),
                  f"non-grantable class {bad!r} refused even confirmed")

        g.add_tool("mcp__chrome-devtools__navigate_page", origin="ide:t1")
        g.add_server("chrome-devtools", origin="app")
        ok, _ = a["perm_revoke_tool"]({"tool": "mcp__chrome-devtools__navigate_page"})
        check(ok and not g.active_tools(), "tool revoked")
        ok, _ = a["perm_revoke_server"]({"server": "chrome-devtools"})
        check(ok and not g.active_servers(), "server revoked")
        ok, _ = a["perm_revoke_class"]({"cls": "network"})
        check(ok and not g.allows("network"), "class revoked")
        ok, _ = a["perm_revoke_class"]({"cls": "commit"})
        check(ok and not g.active(), "revoking leaves nothing")

        for tool in ("Bash", "Edit", 'x"\nevil', "", 5):
            ok, _ = a["perm_revoke_tool"]({"tool": tool})
            check(not ok, f"revoke_tool refuses malformed {tool!r}")
        ok, _ = a["perm_revoke_server"]({"server": "bad name"})
        check(not ok, "revoke_server refuses malformed name")

    modes_and_ceilings()
    print("FAILED" if FAILS else "all passed")
    return 1 if FAILS else 0


def modes_and_ceilings() -> None:
    """T14: set_permission_mode and set_agent_ceiling."""
    import os
    from vori import permissions
    from vori.config import CFG
    from vori.extensions import agents as ext_agents
    print("\n  the mode and ceiling acts (permission modes T14)\n")
    tmp = tempfile.mkdtemp()
    os.environ.pop("VORI_PERMISSION_MODE", None)
    saved_path = CFG.PERMISSION_MODE_PATH
    CFG.PERMISSION_MODE_PATH = f"{tmp}/permission-mode.json"
    permissions._mode_cache.clear()
    engine = {"e": "claude"}
    switched: list = []

    def set_mode(m):
        switched.append(m)
        permissions.set_mode(m, set_by="settings")
    srv = FakeServer()
    permsedit.register(srv, grants_factory=lambda: Grants(f"{tmp}/g.toml"),
                       set_mode=set_mode, engine=lambda: engine["e"],
                       agent_writer=lambda: "WRITER")
    a = srv.acts
    try:
        for bad in ("yolo", "", "bypassPermissions", None, 3):
            ok, why = a["set_permission_mode"]({"mode": bad})
            check(not ok and "not a permission mode" in why and not switched,
                  f"set_permission_mode refuses {bad!r}")
        engine["e"] = "gemini"
        ok, why = a["set_permission_mode"]({"mode": "ask"})
        check(not ok and why == permissions.GEMINI_REASON and not switched,
              "Gemini + Ask is refused with the engine's reason, verbatim")
        engine["e"] = "claude"
        ok, line = a["set_permission_mode"]({"mode": "edit"})
        import json
        with open(CFG.PERMISSION_MODE_PATH) as fh:
            saved = json.load(fh)
        check(ok and switched == ["edit"] and saved["mode"] == "edit"
              and saved["set_by"] == "settings"
              and line == permissions.MODE_LINES["edit"],
              "the ok path switches through the session and writes the file")

        rows = {"artlead": {"slug": "artlead", "name": "art lead",
                            "system": False},
                "analyst": {"slug": "analyst", "name": "analyst",
                            "system": True}}
        updates: list = []
        saved_get, saved_update = ext_agents.get_agent, ext_agents.update_agent
        ext_agents.get_agent = lambda slug: rows.get(slug)
        ext_agents.update_agent = lambda slug, patch, *, writer, actor: (
            updates.append((slug, patch, writer, actor)) or rows[slug])
        try:
            ok, why = a["set_agent_ceiling"]({"slug": "artlead", "ceiling": "yolo"})
            check(not ok and "not a permission mode" in why and not updates,
                  "a ceiling that is not a mode is refused")
            ok, why = a["set_agent_ceiling"]({"slug": "nobody", "ceiling": "edit"})
            check(not ok and "no agent" in why, "an unknown agent is refused")
            ok, why = a["set_agent_ceiling"]({"slug": "analyst", "ceiling": "edit"})
            check(not ok and "fixed ceiling" in why and not updates,
                  "Ginu's own agents keep their fixed ceiling")
            ok, line = a["set_agent_ceiling"]({"slug": "artlead", "ceiling": "edit"})
            check(ok and updates == [("artlead", {"ceiling": "edit"}, "WRITER",
                                      "user")]
                  and "Edit automatically" in line,
                  "a user agent's ceiling is written through the agents door")
            ok, line = a["set_agent_ceiling"]({"slug": "artlead", "ceiling": ""})
            check(ok and updates[-1][1] == {"ceiling": ""},
                  "\"\" puts it back on its role's default")
            srv2 = FakeServer()
            permsedit.register(srv2, agent_writer=lambda: None)
            ok, why = srv2.acts["set_agent_ceiling"]({"slug": "artlead",
                                                      "ceiling": "edit"})
            check(not ok and "vault is not open" in why,
                  "no vault: refused, nothing written")
        finally:
            ext_agents.get_agent, ext_agents.update_agent = saved_get, saved_update
    finally:
        CFG.PERMISSION_MODE_PATH = saved_path
        permissions._mode_cache.clear()


if __name__ == "__main__":
    sys.exit(main())
