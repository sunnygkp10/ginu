"""The browser's door to standing permission grants (Settings > Permissions).

The same `Grants` the `permctl` verb and the gate use — the browser is a
surface, not a second brain, so every act here ends in a `Grants` method and
inherits what it refuses (`GRANTABLE`, `tool_grantable`, `server_grantable`).
Nothing here widens what the backend allows; it only narrows.

One thing it adds: an ASK-tier class (push, history, delete, outside, network,
publish, sudo, system) turns a question into silence for an action that may
have no undo. `permctl` discharges that by having the model state the grant in
text; a button has no such step, so the browser must send `confirm: true` —
the form's explicit second click — or the grant is refused. Revoking never
needs one: withdrawal always works.
"""

from __future__ import annotations

from .. import permissions
from ..permctl import _ASK_TIER
from ..permissions import (GRANTABLE, Grants, server_grantable,
                           tool_grantable)

ORIGIN = "app"


def _name(p: dict, key: str) -> str:
    v = p.get(key)
    return v.strip() if isinstance(v, str) else ""


def register(server, grants_factory=Grants, *, set_mode=None,
             agent_writer=None, engine=None) -> None:
    """`set_mode(mode)` switches the session's Ginu mode (the session's
    own door, `_set_permission`, so every side effect is the same as the
    spoken switch); `agent_writer()` is the vault writer an agent edit
    goes through, or None when the vault is not open; `engine()` names the
    main engine, whose limits a mode request is checked against."""

    def perm_grant_class(p):
        cls = _name(p, "cls")
        if cls not in GRANTABLE:
            return False, f"{cls or 'that'!s} is not a grantable class"
        if cls in _ASK_TIER and p.get("confirm") is not True:
            return False, (f"{cls} runs without asking once granted — "
                           f"confirm to grant it")
        changed = grants_factory().add(cls, origin=ORIGIN)
        return True, f"granted: {cls}" if changed else f"already granted: {cls}"

    def perm_revoke_class(p):
        cls = _name(p, "cls")
        if not cls:
            return False, "no class named"
        gone = grants_factory().remove(cls)
        return True, f"revoked: {cls}" if gone else f"was not granted: {cls}"

    def perm_revoke_tool(p):
        tool = _name(p, "tool")
        if not tool_grantable(tool):
            return False, "not a grantable tool name"
        gone = grants_factory().remove_tool(tool)
        return True, (f"revoked tool: {tool}" if gone
                      else f"was not granted as a tool: {tool}")

    def perm_revoke_server(p):
        srv = _name(p, "server")
        if not server_grantable(srv):
            return False, "not an MCP server name"
        gone = grants_factory().remove_server(srv)
        return True, (f"revoked server: {srv}" if gone
                      else f"was not granted as a server: {srv}")

    def set_permission_mode(p):
        """Settings › Permissions' mode rows (permission-modes design §7.2).
        Refusals come back verbatim — the row snaps back and says why."""
        mode = _name(p, "mode")
        if mode not in permissions.MODES:
            return False, (f"{mode or 'that'!s} is not a permission mode — "
                           f"read_only, ask, edit or full_auto")
        eng = ""
        try:
            eng = engine() if engine is not None else ""
        except Exception:
            eng = ""
        why = permissions.mode_unavailable(eng or "", mode)
        if why:
            return False, why
        if set_mode is None:
            return False, "this server cannot switch the permission mode"
        set_mode(mode)
        if permissions.current_mode() != mode:
            return False, f"{permissions.MODES[mode]} could not be applied"
        return True, permissions.MODE_LINES[mode]

    def set_agent_ceiling(p):
        """Agents › <agent> › Permissions ceiling (§3.2). Only a user agent
        has one; "" puts it back on its mandate's default."""
        from ..extensions import agents as ext_agents
        from .registry import HandlerError
        slug, ceiling = _name(p, "slug"), _name(p, "ceiling")
        if ceiling and ceiling not in permissions.MODES:
            return False, (f"{ceiling!s} is not a permission mode — "
                           f"read_only, ask, edit or full_auto")
        row = ext_agents.get_agent(slug) if slug else None
        if row is None:
            return False, f"no agent called {slug or 'that'}"
        if row.get("system") is True:
            return False, ("Ginu's own agents have a fixed ceiling — read-only "
                           "roles stay read-only, the rest follow your mode")
        writer = agent_writer() if agent_writer is not None else None
        if writer is None:
            return False, "the vault is not open this session"
        try:
            ext_agents.update_agent(slug, {"ceiling": ceiling},
                                    writer=writer, actor="user")
        except HandlerError as e:
            return False, e.message
        label = permissions.MODES.get(ceiling, "its role's default")
        return True, f"{row.get('name') or slug}: ceiling {label}"

    server.register_act("set_permission_mode", set_permission_mode)
    server.register_act("set_agent_ceiling", set_agent_ceiling)
    server.register_act("perm_grant_class", perm_grant_class)
    server.register_act("perm_revoke_class", perm_revoke_class)
    server.register_act("perm_revoke_tool", perm_revoke_tool)
    server.register_act("perm_revoke_server", perm_revoke_server)
