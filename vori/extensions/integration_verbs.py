"""Integrations lifecycle verbs (Extensions design §3.3, §8.1/§8.3/§8.4, the B3
gap), built on task 25's module (`vori/extensions/integrations.py`).

`ext integration create|edit|delete|enable|disable` are thin doors onto
`integrations.py` — the same shape `TriggerVerbs` (`trigger_verbs.py`)
already gives Triggers. Until this module existed, `create_integration`
had exactly one caller in the whole tree (`adapters/claude_mcp.py`,
silently adopting Claude Code's own user-scope MCP servers) and
`update_integration`/`delete_integration` had none at all: an integration
could come into being only by vori noticing one that already existed
somewhere else, and could never be changed or removed by anybody.

Nothing here that CRUD does not already do. Probing, repairing and
reconnecting are `integration_probe.py`'s and reach the same socket
through `verbs._probe_action`; keeping Claude Code in sync is the
adapter's. This module never spawns a process.

## The one rule that is not CRUD

**A credential value is never accepted here** (IN-12, design §4.2). The
guard is `refuse_credential_value`, and it lives on this class rather than
inside the verb dispatch so that the spoken door and the screen's own act
— which both arrive through `verbs.on_ext` — cannot end up with two
different answers, and so a third caller inherits it by construction
rather than by being remembered.

What a create or an edit may carry is a credential **declaration**:
`{key, env_var, required, hint}`, which says a slot exists and which
environment variable it fills. What is refused, by name and whatever the
origin, is every spelling of the value itself — `CREDENTIAL_WORDS` below —
on the request, on `fields`/`patch`, and on any declaration inside them.

Refusing **by name** rather than dropping the key is the whole point. A
silently-ignored `token:` reads to its caller as acceptance, and the next
thing that caller does is stop wondering where the value went.

Three further guards sit behind this one and none of them replaces it:
`integrations._normalise_secrets` refuses an unknown key on a declaration;
`integrations._validate_refs` refuses a literal on an `mcp` header
outright and lints one on `mcp.env` through `vori/storage/secrets.py`; and
`VaultWriter` lints every byte it writes with that same linter
(`vori/memory/system.py`'s `content_lint=`), which is what catches a token
pasted into a `probe.run` command line.

The value's own door is unchanged and deliberately narrow:
`integrations.set_secret(..., origin=SCREEN)`, called by the screen and by
nothing at all on this socket.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from typing import Any

from ..state.registry import HandlerError
from . import integrations

__all__ = ["IntegrationVerbs", "CREDENTIAL_WORDS", "refuse_credential_value"]

#: Every spelling of *"…and here is the credential"* this door refuses.
#: The first six are the ones case 5.1 of the e2e pass fires at
#: `ext integration secret set`; the rest are the obvious neighbours,
#: added here because a list that only covers what one test tried is a
#: list that invites the seventh spelling.
#:
#: `key` is deliberately absent: it is a declaration's own identity field.
#: So is `secrets` (plural) — the declarations list itself.
CREDENTIAL_WORDS: tuple[str, ...] = (
    "value", "secret", "token", "credential", "password", "arg",
    "passphrase", "api_key", "apikey", "auth", "bearer",
)


def refuse_credential_value(doc: Any, where: str) -> None:
    """Raise `invalid` if `doc` carries a credential value under any name
    in `CREDENTIAL_WORDS`. A non-mapping is nothing to check, not an
    error — the shape complaint belongs to whoever validates the shape."""
    if not isinstance(doc, Mapping):
        return
    named = [w for w in CREDENTIAL_WORDS if w in doc]
    if not named:
        return
    raise HandlerError(
        "invalid",
        f"{where}.{named[0]}: a credential value is never accepted through a "
        f"verb — {integrations.SAY_IT_ON_THE_SCREEN}. What belongs here is the "
        f"declaration of a slot ({', '.join(integrations.SECRET_FIELDS)}); the "
        f"value is pasted into it on the integration's own screen.")


def refuse_credential_values(doc: Any, where: str) -> None:
    """`refuse_credential_value` over a create's `fields` or an edit's
    `patch`, and over each credential declaration inside it. Two levels is
    all there is: a declaration has no children, and everything nested
    under `mcp` is governed by `integrations._validate_refs`, which allows
    exactly one literal — a non-credential `mcp.env` value, linted — and
    refuses the rest."""
    refuse_credential_value(doc, where)
    if not isinstance(doc, Mapping):
        return
    entries = doc.get("secrets")
    if isinstance(entries, list):
        for i, entry in enumerate(entries):
            refuse_credential_value(entry, f"{where}.secrets[{i}]")


@contextmanager
def _lint_refusal_is_the_callers():
    """`VaultWriter`'s content lint is the last guard between a token and
    git, and it fires from inside the write rather than from validation —
    a credential pasted into a `probe.run` command line reaches it and
    nothing earlier. Left alone it surfaces through `on_ext`'s catch-all as
    `internal`, which reads as *vori broke*. It is the caller's data, so it
    is `invalid`, the same code every other refusal on this door carries."""
    from ..storage import secrets as secrets_store

    try:
        yield
    except secrets_store.SecretRefused as e:
        raise HandlerError("invalid", str(e))


class IntegrationVerbs:
    """The `ext integration create|edit|delete|enable|disable` surface.
    Wraps the caller's `VaultWriter` — never owns one, the same convention
    `TriggerVerbs` and `SurfaceVerbs` take."""

    def __init__(self, *, writer):
        self.writer = writer

    def create(self, fields: dict[str, Any], *, actor: str = "user") -> dict[str, Any]:
        refuse_credential_values(fields, "fields")
        with _lint_refusal_is_the_callers():
            return integrations.create_integration(
                fields, writer=self.writer, actor=actor)

    def edit(self, slug: str, patch: dict[str, Any], *,
             actor: str = "user") -> dict[str, Any]:
        refuse_credential_values(patch, "patch")
        with _lint_refusal_is_the_callers():
            return integrations.update_integration(
                slug, patch, writer=self.writer, actor=actor)

    def delete(self, slug: str, *, actor: str = "user") -> None:
        integrations.delete_integration(slug, writer=self.writer, actor=actor)

    def enable(self, slug: str, *, actor: str = "user") -> dict[str, Any]:
        return integrations.update_integration(
            slug, {"enabled": True}, writer=self.writer, actor=actor)

    def disable(self, slug: str, *, actor: str = "user") -> dict[str, Any]:
        return integrations.update_integration(
            slug, {"enabled": False}, writer=self.writer, actor=actor)

    def list(self) -> list[dict[str, Any]]:
        return integrations.list_integrations()

    def show(self, slug: str) -> dict[str, Any] | None:
        return integrations.get_integration(slug)
