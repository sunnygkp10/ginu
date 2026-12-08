"""Triggers lifecycle verbs (Extensions design §3.4, implementation task 39
`triggerverbs`), built on task 33's store (`vori/extensions/triggers.py`).

`ext trigger create|edit|delete|enable|disable|list|show` are thin doors
onto `triggers.py` — the same shape `SurfaceVerbs` (`surface_verbs.py`)
already gives Surfaces. `list`/`show` are not printed in the shared index's
grammar (the generic `ext list --kind trigger` / `ext show trigger:slug`
already answer them, task 6) — they exist on this class for the caller that
already has a `TriggerVerbs` in hand and wants one door for the whole area,
`surface_verbs.SurfaceVerbs` again being the precedent.

Nothing here that CRUD does not already do: no scheduling, no probing, no
running a condition. That is task 34 onward (`vori/triggers.py`, which this
module never imports or edits).
"""
from __future__ import annotations

from typing import Any

from ..state.registry import HandlerError
from . import triggers

__all__ = ["TriggerVerbs"]


class TriggerVerbs:
    """The `ext trigger …` surface. Wraps the caller's `VaultWriter` —
    never owns one, the same convention `SurfaceVerbs` takes."""

    def __init__(self, *, writer):
        self.writer = writer

    def create(self, fields: dict[str, Any], *, actor: str = "user") -> dict[str, Any]:
        return triggers.create_trigger(fields, writer=self.writer, actor=actor)

    def edit(self, slug: str, patch: dict[str, Any], *,
             actor: str = "user") -> dict[str, Any]:
        return triggers.update_trigger(slug, patch, writer=self.writer, actor=actor)

    def delete(self, slug: str, *, actor: str = "user") -> None:
        triggers.delete_trigger(slug, writer=self.writer, actor=actor)

    def enable(self, slug: str, *, actor: str = "user") -> dict[str, Any]:
        return triggers.update_trigger(slug, {"enabled": True},
                                       writer=self.writer, actor=actor)

    def disable(self, slug: str, *, actor: str = "user") -> dict[str, Any]:
        return triggers.update_trigger(slug, {"enabled": False},
                                       writer=self.writer, actor=actor)

    def pause(self, slug: str, *, reason: str = "paused by hand") -> None:
        """The one phone exception (decision 17 §5.3): a failing-trigger
        row in the attention panel gets a pause button. This is the
        engine's own runtime pause (`vori/triggers.py:TriggerEngine.pause`)
        — `trigger_state.json`, not the vault — so it takes effect on the
        next tick with no edit and no `enabled` flip. `unavailable` when no
        engine is running this session (`CFG.TRIGGERS` off, or a session
        that never started one) rather than a silent no-op."""
        from .. import triggers as engine_mod

        eng = engine_mod.engine()
        if eng is None:
            raise HandlerError(
                "unavailable", "the trigger engine is not running this session")
        eng.pause(slug, reason)

    def list(self) -> list[dict[str, Any]]:
        return triggers.list_triggers()

    def show(self, slug: str) -> dict[str, Any] | None:
        return triggers.get_trigger(slug)
