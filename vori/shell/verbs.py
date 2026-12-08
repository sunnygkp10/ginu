"""shell.* — the verbs (side-navigation design.md §3, step 8): the six
registry commands that change the durable set, the one query that reads a
pane's text, and the three client acts that bind to one connection's byte
stream. All reachable through `vori.state.registry.Registry` and
`vori.state.server.StateServer` with no browser involved — a raw WebSocket
client sending `{"type": "act", ...}` / `{"type": "query", ...}` frames
gets everything here.

**Consequence.** `shell.close` is the one verb of the seven registry-shaped
names in `commands.CONSEQUENTIAL_ACTS`: it runs `tmux kill-session`, which
ends whatever is running in the pane — a build, a REPL, an unsaved
`$EDITOR` buffer — with no undo. `state/server.py`'s `_command_adapter` is
the enforcement already built for the memory project: the browser must
arm-then-confirm (`confirm: true` in the act's params), and an assistant
driving it through a `taskctl`-style door would park at the permission
gate the same way `dreamer.run` does. `shell.create`, `.rename`, `.group`,
`.group_create` and `.reorder` only ever touch a row in `shells.json` —
reversible in a few clicks — so they stay FREE, the registry's default.
`shell.capture` is a read. `shell.attach` / `.detach` / `.resize` are
CLIENT acts, registered through `register_client_act` rather than the
registry, because a detach or a resize is not "the user would want a say
in this" in the first place — it never outlives the connection that
asked for it.
**`shell.group_create`.** design.md §3's original five omitted a
standalone "make a group" verb on purpose — `_find_or_create_group`
finds-or-creates one, driven off `shell.create`/`shell.group_create`, so
naming a group anywhere used to be enough to make it exist. The nav's
two-way "+" (side-navigation) needs a group before any shell
is in it, so this is the thin wrapper that does only that:
`_find_or_create_group` plus a name, nothing a shell-touching verb
doesn't already do.
"""
from __future__ import annotations

import os

from pydantic import BaseModel

from ..config import CFG
from ..state.registry import HandlerError, Registry
from . import registry as shell_registry
from . import tmux
from .manager import ShellManager

DEFAULT_COLS, DEFAULT_ROWS = 80, 24


# -- params -------------------------------------------------------------

class CreateParams(BaseModel):
    name: str = ""
    cwd: str = "~"
    group: str = ""     # an existing group's id or name, or a new name; "" is ungrouped


class ShellIdParams(BaseModel):
    id: str


class RenameParams(BaseModel):
    id: str
    name: str


class GroupParams(BaseModel):
    id: str
    group: str = ""


class GroupCreateParams(BaseModel):
    name: str


class GroupIdParams(BaseModel):
    id: str


class GroupRenameParams(BaseModel):
    id: str
    name: str


class ReorderParams(BaseModel):
    ids: list[str]


class DismissLostParams(BaseModel):
    ids: list[str]


class CaptureParams(BaseModel):
    id: str


# -- helpers --------------------------------------------------------------

def _find_group(reg: shell_registry.Registry, group: str) -> str | None:
    """Resolve an id or an existing name (case-insensitive). None on a
    miss — never creates."""
    group = (group or "").strip()
    if not group:
        return ""
    if reg.get_group(group) is not None:
        return group
    for g in reg.list_groups():
        if g.name.lower() == group.lower():
            return g.id
    return None


def _find_or_create_group(reg: shell_registry.Registry, group: str) -> str:
    found = _find_group(reg, group)
    return found if found is not None else reg.add_group(name=group).id


# -- registration -----------------------------------------------------------

def register(reg: Registry, manager: ShellManager) -> None:
    registry = manager.registry
    host = manager.host

    @reg.command("shell.create", params=CreateParams)
    def shell_create(p: CreateParams):
        if not manager.preflight.ok:
            raise HandlerError("unavailable", manager.preflight.hint)
        cwd = os.path.expanduser(p.cwd.strip() or "~") or os.path.expanduser("~")
        slug = shell_registry.new_id()
        # Held across the real tmux session coming into existence and this
        # registry recording it: `reconcile()` takes the same lock, and
        # without this a reconcile queued from an earlier refresh could run
        # in the gap, see the session `list-sessions` now reports, and adopt
        # it as an orphan under a second id — this test's own second shell
        # (test_shell_verbs.py, "created in order") ended up with three
        # records instead of two under the CPU contention of a concurrent
        # test suite.
        with registry.hold():
            # Only running shells count: a dead record is history, not a
            # terminal. `status` is written by the queued reconcile, so
            # settle it here rather than trust a stale flag.
            registry.reconcile()
            if sum(1 for r in registry.list_shells()
                   if r.status == shell_registry.RUNNING) >= CFG.SHELL_MAX:
                raise HandlerError(
                    "invalid", f"{CFG.SHELL_MAX} shells is the cap — close one first")
            try:
                host.create(slug, cols=DEFAULT_COLS, rows=DEFAULT_ROWS, cwd=cwd)
            except RuntimeError as e:
                raise HandlerError("invalid", str(e))
            name = p.name.strip()
            user_named = bool(name)
            if not name:
                name = shell_registry.unique_name(
                    shell_registry.folder_name(cwd),
                    (r.name for r in registry.list_shells()))
            gid = _find_or_create_group(registry, p.group)
            rec = registry.add_shell(name=name, tmux_session=host.session_name(slug),
                                     cwd=cwd, group=gid, user_named=user_named)
        manager.refresh(reconcile=True)
        return {"id": rec.id}

    @reg.command("shell.close", params=ShellIdParams)
    def shell_close(p: ShellIdParams):
        """CONSEQUENTIAL (`commands.CONSEQUENTIAL_ACTS`) — kills the tmux
        session. `manager.py`'s reader threads notice the EOF this causes
        on their own and tear any attachment down; nothing here has to."""
        rec = registry.get_shell(p.id)
        if rec is None:
            raise HandlerError("not_found", f"no shell {p.id!r}")
        host.kill(host.slug_of(rec.tmux_session))
        registry.remove_shell(p.id)
        manager.refresh(reconcile=True)
        return {"id": p.id}

    @reg.command("shell.restart", params=ShellIdParams)
    def shell_restart(p: ShellIdParams):
        """FREE. Brings a stopped or lost shell back under the SAME id, name
        and group: a stopped one is respawned in its pane (output kept), a
        lost one gets a new tmux session under the record. It starts a fresh
        shell in the old folder and never re-runs anything."""
        if not manager.preflight.ok:
            raise HandlerError("unavailable", manager.preflight.hint)
        with registry.hold():
            rec = registry.get_shell(p.id)
            if rec is None:
                raise HandlerError("not_found", f"no shell {p.id!r}")
            registry.reconcile()
            rec = registry.get_shell(p.id)
            if rec.state == shell_registry.RUNNING:
                raise HandlerError("invalid", f"{rec.name!r} is already running")
            if sum(1 for r in registry.list_shells()
                   if r.state == shell_registry.RUNNING) >= CFG.SHELL_MAX:
                raise HandlerError(
                    "invalid", f"{CFG.SHELL_MAX} shells is the cap — end one first")
            slug = host.slug_of(rec.tmux_session)
            live = next((s for s in host.list() if s.slug == slug), None)
            # `last_path` was read off the live pane while it ran; a dead
            # pane's own `pane_current_path` is only where it was spawned.
            path = rec.last_path or (live.cwd if live is not None else "") or rec.cwd
            if not os.path.isdir(os.path.expanduser(path)):
                path = rec.cwd if os.path.isdir(os.path.expanduser(rec.cwd)) \
                    else os.path.expanduser("~")
            try:
                if rec.state == shell_registry.STOPPED:
                    host.respawn(slug, cwd=path)
                else:
                    host.create(slug, cols=DEFAULT_COLS, rows=DEFAULT_ROWS, cwd=path)
            except RuntimeError as e:
                raise HandlerError("invalid", str(e))
        manager.refresh(reconcile=True)
        return {"id": p.id}

    @reg.command("shell.close_idle", params=ShellIdParams)
    def shell_close_idle(p: ShellIdParams):
        """FREE — it can never end running work, which is why it needs no
        confirm. The host reads `pane_current_command` right now (the
        browser's copy can be seconds old) and ends the shell only if it is
        idle at the prompt, stopped, or already lost. Otherwise it refuses
        with `conflict: busy: <cmd>` and the caller asks the person, then
        sends the confirmed `shell.close`."""
        rec = registry.get_shell(p.id)
        if rec is None:
            raise HandlerError("not_found", f"no shell {p.id!r}")
        slug = host.slug_of(rec.tmux_session)
        live = next((s for s in host.list() if s.slug == slug), None)
        if live is not None and not live.dead and shell_registry.is_busy(live.cmd):
            raise HandlerError("conflict", f"busy: {live.cmd}")
        host.kill(slug)
        registry.remove_shell(p.id)
        manager.refresh(reconcile=True)
        return {"id": p.id}

    @reg.command("shell.dismiss_lost", params=DismissLostParams)
    def shell_dismiss_lost(p: DismissLostParams):
        """FREE — forgets lost shells' records (their sessions are already
        gone, so nothing running can end). Ids are resolved here, at the door
        (docs/decisions/0035): every id must name a shell that is lost right
        now, or the whole call refuses and nothing is dismissed — an id that
        is unknown, or names a shell that is running or stopped, is never
        quietly skipped and never widened to something else."""
        if not p.ids:
            raise HandlerError("invalid", "no shells named")
        with registry.hold():
            registry.reconcile()
            recs = []
            for sid in p.ids:
                rec = registry.get_shell(sid)
                if rec is None:
                    raise HandlerError("not_found", f"no shell {sid!r}")
                if rec.state != shell_registry.LOST:
                    raise HandlerError(
                        "invalid", f"{rec.name!r} is not lost — only a shell the "
                        f"host lost can be dismissed")
                recs.append(rec)
            for rec in recs:
                registry.remove_shell(rec.id)
        manager.refresh()
        return {"ids": [r.id for r in recs]}

    @reg.command("shell.rename", params=RenameParams)
    def shell_rename(p: RenameParams):
        name = p.name.strip()
        if not name:
            raise HandlerError("invalid", "a shell needs a name")
        if not registry.rename_shell(p.id, name):
            raise HandlerError("not_found", f"no shell {p.id!r}")
        manager.refresh()
        return {"id": p.id, "name": name}

    @reg.command("shell.group", params=GroupParams)
    def shell_group(p: GroupParams):
        group = (p.group or "").strip()
        gid = ""
        if group:
            found = _find_group(registry, group)
            if found is None:
                names = ", ".join(sorted(g.name for g in registry.list_groups()))
                raise HandlerError(
                    "invalid", f"no group called {group!r} — one of "
                    f"{names or 'none yet'}, or make one with shell.group_create")
            gid = found
        if not registry.set_group(p.id, gid):
            raise HandlerError("not_found", f"no shell {p.id!r}")
        manager.refresh()
        return {"id": p.id, "group": gid}

    @reg.command("shell.group_create", params=GroupCreateParams)
    def shell_group_create(p: GroupCreateParams):
        name = p.name.strip()
        if not name:
            raise HandlerError("invalid", "a group needs a name")
        gid = _find_or_create_group(registry, name)
        manager.refresh()
        group = registry.get_group(gid)
        return {"id": gid, "name": group.name if group else name}

    @reg.command("shell.group_rename", params=GroupRenameParams)
    def shell_group_rename(p: GroupRenameParams):
        """FREE. The group is named by its id only — never matched by name
        (docs/decisions/0035): an id that resolves to nothing is `not_found`,
        not a guess at a similarly named group. A name another group already
        holds is refused, since `shell.group` and `shell.create` find groups
        by name and two of the same would make that ambiguous."""
        group = registry.get_group(p.id)
        if group is None:
            raise HandlerError("not_found", f"no group {p.id!r}")
        name = p.name.strip()
        if not name:
            raise HandlerError("invalid", "a group needs a name")
        if any(g.id != group.id and g.name.lower() == name.lower()
               for g in registry.list_groups()):
            raise HandlerError("conflict", f"there is already a group called {name!r}")
        registry.rename_group(group.id, name)
        manager.refresh()
        return {"id": group.id, "name": name}

    @reg.command("shell.group_remove", params=GroupIdParams)
    def shell_group_remove(p: GroupIdParams):
        """FREE. Removes the group and ungroups its shells. It never ends a
        shell — only `shell.close` / `shell.close_idle` do, so there is
        nothing here to confirm."""
        if registry.get_group(p.id) is None:
            raise HandlerError("not_found", f"no group {p.id!r}")
        registry.remove_group(p.id)
        manager.refresh()
        return {"id": p.id}

    @reg.command("shell.reorder", params=ReorderParams)
    def shell_reorder(p: ReorderParams):
        registry.reorder_shells(p.ids)
        manager.refresh()
        return {"ids": p.ids}

    @reg.query("shell.capture", params=CaptureParams)
    def shell_capture(p: CaptureParams):
        try:
            text = manager.capture(p.id)
        except KeyError:
            raise HandlerError("not_found", f"no shell {p.id!r}")
        except tmux.TmuxUnavailable as e:
            raise HandlerError("unavailable", str(e))
        except RuntimeError as e:
            raise HandlerError("internal", str(e))
        return {"id": p.id, "text": text}


def register_client_acts(server, manager: ShellManager) -> None:
    """`shell.attach` / `.detach` / `.resize` — bound to one connection's
    byte stream, so `register_client_act` rather than the registry
    (design.md §3). `ShellManager`'s own methods already speak the
    `(client, params) -> (ok, why)` shape; these are just the unpack."""

    def attach(client, p: dict):
        return manager.attach(client, str(p.get("id", "")),
                              p.get("cols", DEFAULT_COLS), p.get("rows", DEFAULT_ROWS))

    def detach(client, p: dict):
        return manager.detach(client, str(p.get("id", "")))

    def resize(client, p: dict):
        return manager.resize(client, str(p.get("id", "")),
                              p.get("cols", DEFAULT_COLS), p.get("rows", DEFAULT_ROWS))

    server.register_client_act("shell.attach", attach)
    server.register_client_act("shell.detach", detach)
    server.register_client_act("shell.resize", resize)
    server.register_binary_handler(manager.on_binary)
    server.register_client_gone(manager.detach_all)
