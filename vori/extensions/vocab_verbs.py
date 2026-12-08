"""Vocabulary lifecycle verbs (Extensions design §4.2, implementation task
47 `vocabdef`), built on this task's own store (`vori/extensions/vocab.py`).

`ext vocab add|edit|remove|list` are thin doors onto `vocab.py` — CRUD and
the two VO-8 validations are built and tested there. This module is only
the one door, the same shape `SurfaceVerbs`/`TriggerVerbs` give their
areas, using the verb names the design itself picked for this area
(`add`/`edit`/`remove`, not `create`/`delete`).

`register()` (task 50 `vocabui`) adds one browser-callable door beside the
CLI verbs above: `ext.vocab_edit`, the same shape
`settings_updates.register()` gives `/extensions/settings`. It exists so
the Vocabulary screen's "raise its priority to include it" action — the
one control task 50 needs to actually do something, not just say-it-to-vori
like Skills' still-unwired edit — has somewhere real to call.
"""
from __future__ import annotations

from typing import Any

from . import vocab

__all__ = ["VocabVerbs"]


class VocabVerbs:
    """The `ext vocab …` surface. Wraps the caller's `VaultWriter` — never
    owns one, the same convention `SurfaceVerbs`/`TriggerVerbs` take."""

    def __init__(self, *, writer):
        self.writer = writer

    def add(self, fields: dict[str, Any], *, actor: str = "user") -> dict[str, Any]:
        return vocab.create_vocab(fields, writer=self.writer, actor=actor)

    def edit(self, slug: str, patch: dict[str, Any], *,
             actor: str = "user") -> dict[str, Any]:
        return vocab.update_vocab(slug, patch, writer=self.writer, actor=actor)

    def remove(self, slug: str, *, actor: str = "user") -> None:
        vocab.delete_vocab(slug, writer=self.writer, actor=actor)

    def list(self) -> list[dict[str, Any]]:
        return vocab.list_vocab()

    def show(self, slug: str) -> dict[str, Any] | None:
        return vocab.get_vocab(slug)


_WRITER: Any = None


def register(reg, *, writer: Any = None) -> None:
    """`ext.vocab_edit` — the one command the Vocabulary screen calls
    directly (task 50), the same shape `settings_updates.register()`
    already gives `/extensions/settings`. A plain patch through to
    `vocab.update_vocab`, not a `priority`-only door: the screen decides
    what to send, this just needs somewhere to send it."""
    global _WRITER
    if writer is not None:
        _WRITER = writer

    from pydantic import BaseModel

    class EditParams(BaseModel):
        slug: str
        patch: dict[str, Any]

    @reg.command("ext.vocab_edit", params=EditParams)
    def _vocab_edit(p: EditParams) -> dict[str, Any]:
        return vocab.update_vocab(p.slug, p.patch, writer=_WRITER, actor="user")
