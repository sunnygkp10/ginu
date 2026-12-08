"""`ext agent` verbs and voice-first creation (Extensions design §3.1.2,
decisions §6-7, implementation task 12 `agentverbs`), built on task 9's CRUD
(`vori/extensions/agents.py`) and task 10's vault-backed spine
(`vori/roles.py`).

**Creation is a conversation, never a silent write** (PR-12/PR-13/AG-20).
`create()` called without `accepted=True` never touches the vault — it
returns the drafted `use_when` and `body` (the caller's own draft when it
already composed one while talking to the user, a plain heuristic fallback
otherwise) as a `status: "proposed"` reply for whoever is driving to show
before anything is saved. Calling `create()` again — same fields, now with
`accepted=True` — is the acceptance, and is what actually writes, through
`agents.create_agent`, unchanged.

**Tier and mandate are two independent fields, not a slot picker**
(decision 7/7a). Every one of the nine pairs `agents.create_agent`/
`update_agent` already accepts is legal — nothing here narrows that. What
this module adds on top is `slot_label()`: the spine slot a pair happens to
land on, read back through the vault's *current* names (`vori.roles`, so a
rename shows immediately), or `"—"` for one of the three pairs that
deliberately isn't one of the six spine slots.

**Install** (a pasted block, a fetched URL, or a file — PR-15) writes
straight through `agents.create_agent` once it has a use-when, the same
proposal gate as `create()` when the source doesn't carry one. The fourth
door PR-15 names, describing the agent aloud with no document in hand, has
no bytes to parse — it IS `create()`'s own name+description flow, not a
second code path.

A name/slug collision on install is refused outright — see the `TODO` at
its call to `agents.create_agent` below. Task 29 (`installcore`) is the
shared replace/keep/rename seam every kind's install will eventually call
into instead; it does not exist yet, so this module does not build its own
copy of it.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Callable

from .. import roles
from ..config import CFG
from ..state.registry import HandlerError
from . import agents
from . import envelope

__all__ = [
    "create", "edit", "delete", "enable", "disable", "list_agents", "show",
    "install", "slot_label",
]

_HEADING_RE = re.compile(r"^#\s+(.+)$", re.MULTILINE)


# ── decision 7a: the computed slot label ───────────────────────────────────

def slot_label(tier: str, mandate: str) -> str:
    """What the create form shows next to a chosen tier×mandate pair: the
    vault's *current* name for the spine slot that pair fixes to, or `"—"`
    for one of the three legal pairs that deliberately isn't one of the six
    spine slots — e.g. `light`+`read_only`, the cheap read-only checker that
    is the concrete reason all nine are allowed (decision 7).

    Never the slug itself: the slot's *name* is whatever the user has
    renamed it to today, and showing `"writeup"` instead of what the vault
    actually calls that slot would be exactly the stale label decision 6
    exists to rule out.
    """
    slot = roles.slot_for(tier, mandate)
    if not slot:
        # Off the spine (decision 7). Guard it here or the lookup below
        # matches the first USER agent, whose own `slot` is empty too.
        return "—"
    table = roles.for_workspace(CFG.WORKDIR or os.getcwd())
    for role in table.values():
        if role.slot == slot:
            return role.word
    return "—"


# ── decision 7a / AG-20: the conversational create ─────────────────────────

def _draft_use_when(name: str, description: str) -> str:
    """A first-draft use-when line from a bare name+description — the
    heuristic `create()` falls back to when the caller hasn't already
    composed one while talking to the user. The first real sentence of the
    description, not a restatement of the name."""
    text = (description or "").strip()
    if not text:
        return f"Use for {name}."[:envelope.USE_WHEN_MAX]
    first = re.split(r"(?<=[.!?])\s+", text, maxsplit=1)[0].strip()
    return (first or text)[:envelope.USE_WHEN_MAX]


def _draft_body(name: str, description: str) -> str:
    text = (description or "").strip()
    return text or f"You help with {name}."


def create(fields: dict[str, Any], *, accepted: bool = False,
          writer=None, actor: str = "user") -> dict[str, Any]:
    """`fields`: `name` (required) and `description` (free text used only
    to derive a draft) plus anything `agents.create_agent` takes —
    `use_when`, `body`, `tier`, `mandate`, `tools`, `integrations`,
    `skills`, `output_surface`, `spoken`, `products`.

    Without `accepted=True` this never calls `writer` — creation is a
    conversation, never a silent write. It returns
    `{"status": "proposed", "name", "use_when", "body", "tier", "mandate"}`:
    the caller's own `use_when`/`body` when it supplied them (it composed
    the draft itself and is showing it for confirmation), the heuristic
    fallback above otherwise. Calling `create()` again with the SAME
    fields plus `accepted=True` is the acceptance, and is what writes,
    unchanged, through `agents.create_agent`.
    """
    name = str(fields.get("name") or "").strip()
    if not name:
        raise HandlerError("invalid", "name: required")

    description = str(fields.get("description") or "")
    use_when = str(fields.get("use_when") or "").strip() or _draft_use_when(name, description)
    body = str(fields.get("body") or "").strip() or _draft_body(name, description)
    tier = fields.get("tier", agents.DEFAULT_TIER)
    mandate = fields.get("mandate", agents.DEFAULT_MANDATE)

    if not accepted:
        return {
            "status": "proposed", "name": name, "use_when": use_when,
            "body": body, "tier": tier, "mandate": mandate,
            "slot": slot_label(tier, mandate),
        }

    if writer is None:
        raise HandlerError("invalid", "writer: required to save an accepted draft")

    create_fields = {k: v for k, v in fields.items() if k != "description"}
    create_fields["use_when"] = use_when
    create_fields["body"] = body
    row = agents.create_agent(create_fields, writer=writer, actor=actor)
    row["slot"] = slot_label(row.get("tier", agents.DEFAULT_TIER),
                             row.get("mandate", agents.DEFAULT_MANDATE))
    return row


# ── plain CRUD doors — thin, `agents.py` already does the work ─────────────

def edit(slug: str, patch: dict[str, Any], *, writer, actor: str = "user") -> dict[str, Any]:
    return agents.update_agent(slug, patch, writer=writer, actor=actor)


def delete(slug: str, *, writer, actor: str = "user") -> None:
    agents.delete_agent(slug, writer=writer, actor=actor)


def enable(slug: str, *, writer, actor: str = "user") -> dict[str, Any]:
    """Flips `enabled` only — nothing else in the stored definition moves."""
    return agents.update_agent(slug, {"enabled": True}, writer=writer, actor=actor)


def disable(slug: str, *, writer, actor: str = "user") -> dict[str, Any]:
    return agents.update_agent(slug, {"enabled": False}, writer=writer, actor=actor)


def list_agents() -> list[dict[str, Any]]:
    return agents.list_agents()


def show(slug: str) -> dict[str, Any] | None:
    row = agents.get_agent(slug)
    if row is None:
        return None
    row = dict(row)
    row["slot"] = slot_label(row.get("tier", agents.DEFAULT_TIER),
                             row.get("mandate", agents.DEFAULT_MANDATE))
    return row


# ── install — PR-15's three document-bearing doors ─────────────────────────

def _title_from_body(body: str) -> str | None:
    m = _HEADING_RE.search(body)
    return m.group(1).strip() or None if m else None


def _parse_source(text: str) -> tuple[dict[str, Any], str]:
    """Pasted/fetched/read text → (envelope-fields, body). A source that
    already carries a frontmatter fence round-trips its own fields; a bare
    paste (no fence) has none to carry — the whole text is the body, the
    same reading `skill_verbs._split_source` gives a fenceless skill."""
    if text.startswith("---\n"):
        return envelope.split(text, "md")
    return {}, text


def _http_get(url: str) -> str:
    """The default URL door. A test injects `fetch_url=` on `install()`
    instead of patching this, matching `skill_verbs.py`'s own convention."""
    import urllib.request

    with urllib.request.urlopen(url, timeout=10) as resp:  # noqa: S310 — an explicit fetch door, PR-15
        return resp.read().decode("utf-8")


def install(*, text: str | None = None, url: str | None = None,
           path: str | Path | None = None, use_when: str | None = None,
           fetch_url: Callable[[str], str] | None = None,
           writer, actor: str = "user") -> dict[str, Any]:
    """One of `text=`, `url=`, or `path=` names the source document. The
    fourth PR-15 door — describing the agent aloud, with no document at
    all — has nothing for this function to parse; that case is `create()`'s
    own name+description flow, not this one.

    Returns `{"status": "proposed", "name", "proposed_use_when"}` — nothing
    written — when the source has no use-when and `use_when=` wasn't given;
    call again with `use_when=` set (the accepted or edited proposal) to
    finish, the same gate `create()` enforces for a hand-authored agent.
    """
    given = [s for s in (text, url, path) if s is not None]
    if len(given) != 1:
        raise HandlerError(
            "invalid", "install needs exactly one of text=, url=, or path=")

    if text is not None:
        source_text = text
    elif url is not None:
        fetch = fetch_url or _http_get
        source_text = fetch(url)
    else:
        source_text = Path(path).read_text(encoding="utf-8")

    fields, body = _parse_source(source_text)
    name = str(fields.get("name") or _title_from_body(body) or "untitled-agent")
    existing_use_when = fields.get("use_when")
    has_use_when = isinstance(existing_use_when, str) and existing_use_when.strip()

    if not has_use_when and not (use_when or "").strip():
        return {
            "status": "proposed", "name": name,
            "proposed_use_when": _draft_use_when(name, body),
        }

    create_fields = dict(fields)
    create_fields["name"] = name
    create_fields["use_when"] = existing_use_when if has_use_when else use_when
    create_fields["body"] = body
    # The shared dedup seam now exists — `vori/extensions/install.py`
    # (task 29): `plan([{kind, slug, format, body}])` gives the verdict and
    # `PlanRow.options()` gives replace/keep-mine/install-alongside, and
    # `apply(plan, {ref: answer}, writer=…, actor=…)` carries it out.
    # Wiring it here is deliberately *not* done in task 29: offering the
    # three answers turns this verb's refusal into a question, which is a
    # change to its public shape and needs somewhere to answer it — the
    # scratchpad `choice` surface, task 32. Until then `create_agent`
    # refuses on collision (`HandlerError("conflict", …)`), which is the
    # honest default; this call site is where the seam plugs in.
    row = agents.create_agent(create_fields, writer=writer, actor=actor)
    row["slot"] = slot_label(row.get("tier", agents.DEFAULT_TIER),
                             row.get("mandate", agents.DEFAULT_MANDATE))
    return row
