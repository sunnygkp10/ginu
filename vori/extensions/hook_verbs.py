"""Hooks lifecycle verbs (Extensions design §3.4.5, implementation task 46
`hookui`), built on task 42's store (`vori/extensions/hooks.py`).

`ext hook create|edit|delete|enable|disable|list` are thin doors onto
`hooks.py` — the same shape `TriggerVerbs` (`trigger_verbs.py`) already
gives Triggers, because a hook already *is* a trigger
(`trigger_source.kind: hook`, HK-4). This class exists only so the door has
a name of its own: `create`/`edit`/`delete` go through `hooks.py`'s
validated CRUD rather than `triggers.py`'s directly, so a save that isn't
shaped like a hook (a bad `event`, a `timeout_s` over the event's ceiling,
`may_change` on the wrong type) is refused with a hook-shaped reason, and
`list` never hands back the four watch sources sitting in the same file.

Nothing here that `hooks.py`'s CRUD does not already do: no dispatch, no
deadline, no depth guard. That is `vori/hooks.py` (task 42) and its
wiring into the gate (task 43, task 44), which this module never imports.
"""
from __future__ import annotations

from typing import Any

from . import hooks as hook_defs

__all__ = ["HookVerbs"]


class HookVerbs:
    """The `ext hook …` surface. Wraps the caller's `VaultWriter` — never
    owns one, the same convention `TriggerVerbs` and `SurfaceVerbs` take."""

    def __init__(self, *, writer):
        self.writer = writer

    def create(self, fields: dict[str, Any], *, actor: str = "user") -> dict[str, Any]:
        return hook_defs.create_hook(fields, writer=self.writer, actor=actor)

    def edit(self, slug: str, patch: dict[str, Any], *,
             actor: str = "user") -> dict[str, Any]:
        return hook_defs.update_hook(slug, patch, writer=self.writer, actor=actor)

    def delete(self, slug: str, *, actor: str = "user") -> None:
        hook_defs.delete_hook(slug, writer=self.writer, actor=actor)

    def enable(self, slug: str, *, actor: str = "user") -> dict[str, Any]:
        return hook_defs.update_hook(slug, {"enabled": True},
                                     writer=self.writer, actor=actor)

    def disable(self, slug: str, *, actor: str = "user") -> dict[str, Any]:
        return hook_defs.update_hook(slug, {"enabled": False},
                                     writer=self.writer, actor=actor)

    def list(self) -> list[dict[str, Any]]:
        return hook_defs.list_hooks()
