"""Standing permission grants, as a shell verb the model can run.

Same shape as taskctl and for the same reason (decision 0013): the smallest
common denominator across agent CLIs is a shell command, so "always allow
commits without telling me" said out loud becomes the model running
`python -m vori.permctl grant commit` — and then STATING the grant in text,
which is the confirmed-once-in-text rule from proposal §2 discharged by the
prompt that describes this tool.

No socket, deliberately: grants are a file (permissions.Grants), and the
gates re-read it on every check, so a grant added here is live in the same
session without any process talking to any other. The registry of legal
classes is the classifier's own vocabulary — a grant for a class no
classification ever emits would be a lie that listed forever.
THREE tiers, listed separately and revoked separately, because they are not
the same size:

  grant <class>          the deliberate, coarse one. Unchanged.
  grant-server <name>    every tool from one MCP server — the tier that
                         actually ends a run of prompts from one
                         browser server.
  grant-tool <name>      one named tool. The narrowest thing there is.
`list` shows all three, distinctly, widest first. That is not cosmetic: a
user who cannot enumerate what they have granted cannot withdraw it, and the
three tiers mean very different things — "every network send in this
session" versus "every chrome-devtools tool" versus "this one browser
tool". The server tier additionally prints what it has actually
auto-approved so far, because it is the one tier whose contents cannot be
listed in advance.
"""
from __future__ import annotations

import os
import sys

from .permissions import GRANTABLE as CLASSES
from .permissions import (SERIOUS, Grants, covered_tools, friendly_tool,
                          server_grantable, tool_grantable)

# The grantable classes and their meanings live in vori.permissions.GRANTABLE
# — one table, imported here and by /permissions, so "what can I grant?" has
# exactly one answer. (The classifier also emits mandate/unknown/read, which
# are decisions, not grantable allowances; Grants.add refuses them.)

_ASK_TIER = {"push", "history", "delete", "outside", "network", "publish",
             "sudo", "system"}

USAGE = ("usage: permctl list | grant <class> | revoke <class>\n"
         "               | grant-server <server> | revoke-server <server>\n"
         "               | grant-tool <tool> | revoke-tool <tool>\n"
         "       (`revoke <name>` also accepts a server or a tool — "
         "withdrawal never fails on a verb mix-up)")


def _list(g: Grants) -> int:
    active = g.effective()
    tools = g.active_tools()
    servers = g.active_servers()
    print("standing grants (classes): "
          + (", ".join(active) if active else "none"))
    print("standing grants (MCP servers): "
          + (", ".join(servers) if servers else "none"))
    for s in servers:
        # The widest of the three tiers gets the most words, because it is
        # the one whose contents cannot be stated in advance. What CAN be
        # stated is what it has actually covered so far — read back out of
        # the permissions log — and it is labelled as exactly that, never as
        # a complete inventory.
        print(f"  {s} — EVERY tool this server offers runs without asking, "
              f"including ones it has not used yet")
        seen = covered_tools(s)
        if seen:
            print(f"    auto-approved so far ({len(seen)}): "
                  + ", ".join(seen[:8])
                  + (f", +{len(seen) - 8} more" if len(seen) > 8 else ""))
        else:
            print("    auto-approved so far: nothing yet")
        print(f"    revoke: permctl revoke-server {s}")
    print("standing grants (single tools): "
          + (", ".join(tools) if tools else "none"))
    if tools:
        # Spelled out rather than listed inline: the whole point of this
        # tier is that it is narrow, and a bare list of MCP identifiers
        # does not make "narrow" legible.
        print("  each of these runs without asking — that tool alone:")
        for t in tools:
            print(f"    {t}  ({friendly_tool(t)})"
                  f"   revoke: permctl revoke-tool {t}")
    print("grantable classes:")
    for name, what in CLASSES.items():
        mark = "  [granted] " if name in active else "  "
        print(f"{mark}{name} — {what}")
    print("always asks, in every mode (never grantable): "
          + ", ".join(SERIOUS))
    inert = g.inert()
    if inert:
        print("no longer grantable: always asks — still in the file, "
              "ignored: " + ", ".join(inert))
    return 0


def _origin() -> str:
    """Where this grant is being made: a VS Code tab's own process carries
    `VORI_IDE`; anything else is the app or a lane."""
    tab = os.environ.get("VORI_IDE", "").strip()
    return f"ide:{tab}" if tab else "app"


def main(argv: list[str]) -> int:
    g = Grants()
    verb = argv[0] if argv else "list"
    if verb == "list":
        return _list(g)

    if verb in ("grant-tool", "revoke-tool") and len(argv) >= 2:
        tool = argv[1]
        if not tool_grantable(tool):
            # Bash/Edit/Write are refused by name, and the message says why
            # rather than just "no": "always allow Bash" is a blanket grant
            # wearing a tool name, and the person typing it deserves to know
            # that is what they asked for.
            print(f"refused: {tool!r} cannot be granted as a single tool — "
                  f"its danger is in its arguments, not its name (Bash, "
                  f"Edit, Write, NotebookEdit), or the name is not a plain "
                  f"identifier. Grant the action class instead if you really "
                  f"mean it: `permctl list`.")
            return 1
        if verb == "grant-tool":
            if g.add_tool(tool, origin=_origin()):
                print(f"granted tool: {tool}. Confirm this to the user in text — "
                      f"one line, stating that this ONE tool now runs "
                      f"without asking and nothing else in its class does.")
            else:
                print(f"already granted: {tool}")
        else:
            print(f"revoked tool: {tool}" if g.remove_tool(tool)
                  else f"was not granted as a tool: {tool}")
        return 0

    if verb in ("grant-server", "revoke-server") and len(argv) >= 2:
        server = argv[1]
        if not server_grantable(server):
            print(f"refused: {server!r} is not an MCP server name — servers "
                  f"come from tool names shaped mcp__<server>__<tool>")
            return 1
        if verb == "grant-server":
            if g.add_server(server, origin=_origin()):
                print(f"granted server: {server}. Confirm this to the user in "
                      f"text — one line, stating that EVERY tool from this "
                      f"server now runs without asking, including ones it "
                      f"has not used yet, and nothing outside it.")
            else:
                print(f"already granted: {server}")
        else:
            print(f"revoked server: {server}" if g.remove_server(server)
                  else f"was not granted as a server: {server}")
        return 0

    if verb in ("grant", "revoke") and len(argv) >= 2:
        cls = argv[1]
        if cls not in CLASSES:
            # Revoking is the one place to be forgiving. Withdrawal must
            # never fail on a verb mix-up: if the name is a granted TOOL or
            # SERVER, revoke that. (Granting stays strict — never widen on
            # a guess.)
            if verb == "revoke" and cls in g.active_tools():
                g.remove_tool(cls)
                print(f"revoked tool: {cls}")
                return 0
            if verb == "revoke" and cls in g.active_servers():
                g.remove_server(cls)
                print(f"revoked server: {cls}")
                return 0
            print(f"unknown class {cls!r} — run `list` for the vocabulary")
            return 1
        if verb == "grant":
            changed = g.add(cls, origin=_origin())
            note = (" NOTE: this class is ask-tier — granting it means the "
                    "action runs without a question. Say so plainly when "
                    "you confirm the grant." if cls in _ASK_TIER else "")
            print((f"granted: {cls}. Confirm this to the user in text — one "
                   f"line, stating exactly what is now automatic.{note}")
                  if changed else f"already granted: {cls}")
        else:
            print(f"revoked: {cls}" if g.remove(cls)
                  else f"was not granted: {cls}")
        return 0
    print(USAGE)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
