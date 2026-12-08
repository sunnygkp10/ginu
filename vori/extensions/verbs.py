"""The `ext` verb branch (Extensions design §2.10) and its two cross-cutting
queries. This module never holds state of its own — it dispatches against
task 5's shared index (`vori/extensions/index.py`), which is the only place
that knows what is registered.

With zero areas registered — true of every build until task 9 lands the
first one — only two things make sense: `ext list [--kind]`, which is
truthfully empty, and `ext show <kind>:<slug>`, which is truthfully a miss.
`ext.read` and `ext.diff` are wired the same way: reachable, coded
correctly, and honest that there is nothing yet to read or diff.

One area has a verb here before its CRUD does: `ext integration secret`
(task 25). It is wired early because IN-12 — a credential value is never
accepted by voice — can only be enforced somewhere that knows which door a
call came through, and this is that place.

`ext integration probe|reconnect|repair` (task 26) is here for the mirror
reason: the **explicit retry** is one of the five occasions a probe may run,
and this door is where a person's ask becomes one.

`ext integration create|edit|delete|enable|disable` (the e2e report's B3,
`integration_verbs.IntegrationVerbs`) is `_integration_action`, wired the
same additive way `_trigger_action` is. It closes the last area reachable
through no door at all: `integrations.create_integration` had one caller
in the tree — the MCP adapter, adopting what Claude Code already ran — and
`update_integration`/`delete_integration` had none. The credential rule
(IN-12) lives on `IntegrationVerbs` rather than here, because the screen's
`integration_verb` act comes through this same `on_ext` and there must not
be a second rulebook for it.

`ext surface create|edit|delete|enable|disable` (task 23 `surfaceverbs`)
built `SurfaceVerbs` but never wired it to this socket — the gap task 24
(`surfaceui`) closes so the Surfaces designer's conversation can actually
call it, the same way `ext integration secret` already does for its area.
`_WRITER` is the vault's one `VaultWriter` (`vori/session.py` hands it in
at `register()` time, alongside `system.writer` going everywhere else that
writes the vault) — module-level because `on_ext` is a free function with
no request-scoped place to carry it.

`ext pack export|install|list|show|remove` (task 31 `packverbs`) is wired
the same additive way `_surface_action` is: one dispatch function,
`_pack_action`, added to `on_ext`'s action list, plus one
`ext_index.register_verb("pack", ...)` call in `register()` so the
grammar names it. All of the actual work is `packs.py`'s.

`ext trigger create|edit|delete|enable|disable` (task 39 `triggerverbs`)
is wired the same way as `_surface_action` — `_trigger_action`, using the
same `_WRITER`. `ext audit [--area <a>]…` (task 39, design §2.12) is
`_audit_action`: no writer needed, since `vori/extensions/audit.py` never
holds one — the whole point of a read-only-tier pass.

`ext migrate status|apply [--kind] [--dry-run]` (task 53 `migrateapply`,
design §2.2.4/§4.4) is `_migrate_action`: `status` needs no writer, the
same way `_audit_action` doesn't; `apply` — "migrate everything" — uses
the same `_WRITER` every other write action here does.

`ext hook create|edit|delete|enable|disable|list` (task 46 `hookui`,
`hook_verbs.HookVerbs`) is wired the same additive way `_trigger_action` is
— `_hook_action`, using the same `_WRITER`, plus one
`ext_index.register_verb("hook", ...)` call so the grammar names it. A
hook is not a second `register_kind` — it is still `KIND == "trigger"`
under the hood (HK-4), which is exactly why the Triggers list's `hooks`
filter needs no sixth tab to find it.

`vocab_verbs.register(reg, writer=writer)` (task 50 `vocabui`) wires
`ext.vocab_edit`, the Vocabulary screen's one write door, the same
additive way `surface_verbs.register(reg)` above wires Surfaces' preview
query — `vocab_verbs.py` owns the params and the call into `vocab.py`.

`ext workflow …` (task 67 `workflowverbs`, `workflow_verbs.WorkflowVerbs`)
is `_workflow_action`, dispatched on any `action` starting `workflow-`
rather than an explicit tuple the way `_trigger_action`/`_hook_action` are
— the area answers to over twenty sub-verbs (`step add|edit|delete|move`,
`connect`/`disconnect`, `input`/`output`/`var` each with their own
add/remove, `trigger set|clear`, `run`/`answer`/`resume`/`cancel`) and a
literal tuple that long would only drift out of sync with
`workflow_verbs.py` itself. `run`/`answer`/`resume`/`cancel` need no
`_WRITER` — they drive `workflow_runner`/`ask_slot`, never the vault.

`ext skill create|edit|delete|enable|disable|install|export|scan|adopt`
(task 17 `skillverbs`, `skill_verbs.SkillVerbs`) is `_skill_action`, wired
the same additive way `_surface_action` is. It is here because the module
it wraps was complete, tested and referenced by nothing at all: a skill
could be created through no door — not this socket, not the screen (which
renders `NotWiredButton` and honestly says so). `SkillVerbs` wraps a
`Skills` store rather than module functions, and a store needs the vault as
well as the writer, which is why `register()` takes `vault=` alongside
`writer=`. The store is stateless (`vault` + `writer` and nothing else), so
one is built per call here the same way `SurfaceVerbs(writer=_WRITER)` is —
boot's own `b.skills` stays the instance whose bound `rows`/`view` the
index and the façade hold.

`ext agent create|edit|body-edit|delete|enable|disable|install` (task 12's
`agent_verbs`) is `_agent_action`. Agents had screen acts
(`agent_propose`/`agent_create`/`agent_delete`/`agent_body_edit`, in
`vori/session.py`) and no spoken door at all. Both doors call `agent_verbs`
— there is one rulebook, and these two things are deliberately the same
two-step:

  * `agent-create` with no `accepted` returns the drafted use-when and body
    and writes NOTHING, exactly as the screen's `agent_propose` does;
    calling again with `accepted` is the acceptance, exactly as
    `agent_create` is.
  * `agent-body-edit` opens the body on the review surface — it does not
    write — because that is what the screen's "edit ›" does. The seam is
    `review_open=`, handed in by `vori/session.py` beside the identical
    `work_mod.register(reg, …, review_open=…)` one line above it. For the
    same reason `agent-edit` REFUSES a patch carrying `body`: writing it
    straight through `agents.update_agent` (which would accept it) is the
    second behaviour that must not exist, and silently discarding the text
    while opening an editor on the old body would be worse still.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..state.registry import HandlerError
from . import index as ext_index
from .envelope import SLUG_RE

_WRITER: Any = None

#: The vault itself. Only the Skills area needs it — its CRUD is a store
#: (`Skills(vault=…, writer=…)`), not module functions like every other
#: area's — so it is set beside `_WRITER` rather than threaded through.
_VAULT: Any = None

#: `Session._agent_review_open`, or None. An agent's body is edited on the
#: review surface rather than written by a patch (task 14), and that surface
#: belongs to the session; this is the same seam shape
#: `work_mod.register(reg, …, review_open=…)` already uses for Work's prose.
_REVIEW_OPEN: Any = None

#: The `ext` actions below that go through `_WRITER` — i.e. that would
#: reenter `VaultWriter.write` and deadlock on its own lock if named as a
#: `vault.pre_write` hook's own action (task 45 `hookreentry`, design §5.2).
#: One copy, so a new write verb only needs to be added here to be covered
#: by that save-time refusal too — `_trigger_action`'s `pause` is the one
#: sibling that deliberately stays out: its own docstring says it only
#: ever touches `trigger_state.json` through the running engine, never the
#: vault writer.
VAULT_WRITE_ACTIONS: frozenset[str] = frozenset({
    "surface-create", "surface-edit", "surface-delete",
    "surface-enable", "surface-disable",
    "trigger-create", "trigger-edit", "trigger-delete",
    "trigger-enable", "trigger-disable",
    "vocab-add", "vocab-edit", "vocab-remove",
    "pack-install", "pack-remove",
    "workflow-create", "workflow-edit", "workflow-delete",
    "workflow-enable", "workflow-disable",
    "workflow-step-add", "workflow-step-edit", "workflow-step-delete",
    "workflow-step-move", "workflow-connect", "workflow-disconnect",
    "workflow-input-add", "workflow-input-remove",
    "workflow-output-add", "workflow-output-remove",
    "workflow-var-add", "workflow-var-remove",
    "workflow-trigger-set", "workflow-trigger-clear",
    "skill-create", "skill-edit", "skill-delete",
    "skill-enable", "skill-disable", "skill-install", "skill-adopt",
    "agent-create", "agent-edit", "agent-delete",
    "agent-enable", "agent-disable", "agent-install",
    "integration-create", "integration-edit", "integration-delete",
    "integration-enable", "integration-disable",
})

#: The Skills doors, the Agents doors, and the Integrations doors. Named
#: once here so `on_ext`'s dispatch, the `actions=` each area advertises in
#: the grammar (`skills.py`/`agents.py`/`integrations.py`'s `register()`)
#: and `vori/taskctl.py`'s command line cannot drift apart — three lists of
#: the same verbs is how a door ends up advertised and unreachable.
SKILL_SUBS: tuple[str, ...] = (
    "create", "edit", "delete", "enable", "disable",
    "install", "export", "scan", "adopt",
)
AGENT_SUBS: tuple[str, ...] = (
    "create", "edit", "body-edit", "delete", "enable", "disable", "install",
)
#: `secret` and `probe|reconnect|repair` are deliberately NOT in here: they
#: are their own dispatch branches (`_secret_action`, `_probe_action`) with
#: their own action names, and `secret` in particular must never look like
#: an ordinary CRUD sub-verb.
INTEGRATION_SUBS: tuple[str, ...] = (
    "create", "edit", "delete", "enable", "disable",
)


def parse_ref(ref: str) -> tuple[str, str]:
    """`<kind>:<slug>` → (kind, slug). A malformed reference — no colon, an
    empty half, or a slug that fails `SLUG_RE` — is the caller's mistake,
    never the index's, so it raises `invalid` rather than becoming a miss."""
    kind, sep, slug = str(ref).partition(":")
    if not sep or not kind or not slug or not SLUG_RE.match(slug):
        raise HandlerError(
            "invalid",
            f"{ref!r} is not a reference; a reference is <kind>:<slug>")
    return kind, slug


def _lookup_row(kind: str, slug: str) -> dict[str, Any]:
    """The index's row for one item, or `not_found`. This is the one
    existence check — `ext.read` and `ext.diff` both go through it rather
    than asking the filesystem directly, so an item no area currently
    exposes is a miss even if a stray file for it happens to sit on disk."""
    row = ext_index.get(kind, slug)
    if row is None:
        raise HandlerError("not_found", f"no {kind}:{slug}")
    return row


def _skill_resources(skill_path: Path) -> list[dict[str, Any]]:
    """A skill is a directory, not a file (§3.2.1) — the resource files
    sitting beside `SKILL.md` are part of it. Every other kind is a single
    file, so this is skill-only, the same way `index.py`'s `_row_line`
    already special-cases a surface's `inputs` and a trigger's `mode`
    inside an otherwise-shared function."""
    base = skill_path.parent
    return [
        {"path": str(p.relative_to(base)), "size": p.stat().st_size}
        for p in sorted(base.rglob("*"))
        if p.is_file() and p != skill_path
    ]


def read_item(kind: str, slug: str) -> dict[str, Any]:
    """`ext.read` (design §2.10): `{path, envelope, body, content_hash,
    modified}` for one item already known to the index, plus `resources`
    (`[{path, size}]`) when `kind` is `skill` — its resource files."""
    from . import envelope

    _lookup_row(kind, slug)
    try:
        path = ext_index.path_for(kind, slug)
    except ValueError as e:
        raise HandlerError("invalid", str(e))
    except ext_index.UnknownKind as e:
        # The index handed back a row for a kind `path_for` doesn't know —
        # an area registered something outside §2.3's fixed layout. That is
        # the area's bug, not the caller's request.
        raise HandlerError("internal", str(e))
    try:
        env, body = envelope.read(path)
    except FileNotFoundError:
        raise HandlerError(
            "not_found",
            f"{kind}:{slug} is registered but its file is gone: {path}")
    except envelope.EnvelopeRefused as e:
        raise HandlerError("conflict", str(e))
    result = {
        "path": str(path),
        "envelope": env,
        "body": body,
        "content_hash": envelope.hash_pair(env, body),
        "modified": envelope.is_modified(env, body),
    }
    if kind == "skill":
        result["resources"] = _skill_resources(path)
    return result


def diff_item(kind: str, slug: str, against: str) -> dict[str, Any]:
    """`ext.diff` (design §2.10): `{left, right, left_label, right_label}`.

    Existence is checked the same way `read_item` checks it — a miss is
    `not_found` before `against` is even looked at. Beyond that, there is
    truthfully nothing to diff yet: comparing against a source means
    fetching it (task 29's install path), and comparing against a pending
    migration means an item that isn't at `EXT_SCHEMA` (neither exists
    while every area is unbuilt). Rather than fabricate a comparison, this
    says so with `unavailable` — the code this module already uses for "not
    wired yet" (`index.py`'s `_rows_for`).
    """
    _lookup_row(kind, slug)
    raise HandlerError(
        "unavailable",
        f"diffing {kind}:{slug} against {against!r} needs the source/pack "
        f"machinery, which isn't built yet")


def register(reg, *, writer: Any = None, vault: Any = None,
             review_open: Any = None) -> None:
    """Wire `ext.read` and `ext.diff` into the query registry (design
    §2.10), beside `docs.list`/`docs.get`'s registration in `docs.py`.
    `writer` is the vault's one `VaultWriter` — `on_ext`'s `surface-*`
    actions need it to actually persist a create/edit, and `vori/session.py`
    is the one place that has it (`system.writer`) when this runs at boot.
    Also registers `ext.surface_render` (task 24), the Surfaces preview
    query — `surface_verbs.py` owns its params, this just calls it.

    `vault` is the same `system.vault`, needed only by `_skill_action`:
    Skills' CRUD is a store taking both, where every other area's is module
    functions taking the writer alone.

    `review_open` is `Session._agent_review_open` — `agent-body-edit` opens
    an agent's body on the review surface rather than writing it, which is
    what the screen's own "edit ›" does, and the surface belongs to the
    session. Left None (a bare registry, a test) that one action answers
    `unavailable` and says so; nothing else changes.
    """
    global _WRITER, _VAULT, _REVIEW_OPEN
    _WRITER = writer
    _VAULT = vault
    _REVIEW_OPEN = review_open

    from pydantic import BaseModel

    class ReadParams(BaseModel):
        kind: str
        slug: str

    class DiffParams(BaseModel):
        kind: str
        slug: str
        against: str = ""

    @reg.query("ext.read", params=ReadParams)
    def ext_read(p: ReadParams):
        return read_item(p.kind, p.slug)

    @reg.query("ext.diff", params=DiffParams)
    def ext_diff(p: DiffParams):
        return diff_item(p.kind, p.slug, p.against)

    class NoParams(BaseModel):
        pass

    class ProposalParams(BaseModel):
        slug: str

    @reg.query("ext.workflow_proposals", params=NoParams)
    def ext_workflow_proposals(p: NoParams):
        """Workflows proposed by agents, for the list's "Proposed by agents"
        section (plan §4.6). Each row is re-checked now, so "passes every
        check" is true as of this read, not as of the proposal."""
        from . import workflow_proposals as wp

        return {"proposals": [dict(row, **wp.recheck(row["slug"]))
                              for row in wp.list_proposals()]}

    @reg.query("ext.workflow_proposal", params=ProposalParams)
    def ext_workflow_proposal(p: ProposalParams):
        """One proposal for the review page: definition, Uses, the hash the
        Accept button must carry, and a fresh check."""
        from . import workflow_proposals as wp

        return dict(wp.show(p.slug), **wp.recheck(p.slug))

    class WorkflowReportParams(BaseModel):
        slug: str

    @reg.query("ext.workflow_report", params=WorkflowReportParams)
    def ext_workflow_report(p: WorkflowReportParams):
        """The canvas's inline-validation query (task 70 `workflowedit`):
        `workflow_validate.report_for`, read rather than acted on — a
        workflow that doesn't exist comes back with one problem naming
        that, never a query error, the same honesty `report_for` itself
        promises the CLI."""
        from . import workflow_validate

        report = workflow_validate.report_for(p.slug)
        return {"problems": report.problems, "warnings": report.warnings}

    from . import surface_verbs
    surface_verbs.register(reg)

    from . import vocab_verbs
    vocab_verbs.register(reg, writer=writer)

    from . import runs as ext_runs
    ext_runs.register(reg)
    from . import workflow_runview
    workflow_runview.register(reg)
    from . import vocab_inbound as ext_vocab_inbound
    ext_vocab_inbound.register(reg)
    from . import hooks as ext_hooks
    ext_hooks.register(reg)
    from . import packs
    packs.register(reg, writer=writer)
    from . import settings_updates as ext_settings_updates
    ext_settings_updates.register(reg, writer=writer)

    ext_index.register_verb(
        "pack", "ext pack export|install|list|show|remove — bundle installed "
                "items in or out, and the receipt of what an install did")
    ext_index.register_verb(
        "audit", "ext audit [--area <a>]… — one read-only pass over every "
                 "area for what is stale, overlapping, forgotten or costly, "
                 "including items whose warnings were dismissed; changes "
                 "nothing")
    ext_index.register_verb(
        "migrate", "ext migrate status|apply [--kind] [--dry-run] — bring "
                  "your own items forward to the format this Ginu speaks; "
                  "'migrate everything' is the one action for every item "
                  "at once")
    ext_index.register_verb(
        "hook", "ext hook create|edit|delete|enable|disable|list — a hook "
                "is a trigger pointed inward: it pauses one of six "
                "lifecycle points and waits for allow, block or a change, "
                "instead of watching for something to fire on its own")
    ext_index.register_verb(
        "workflow", "ext workflow step add|edit|delete|move, "
                   "connect|disconnect, input|output|var, trigger "
                   "set|clear, run|answer|pause|resume|cancel — every node, wire "
                   "and running action a workflow needs, so nobody "
                   "hand-edits its YAML")


def _secret_action(action: str, req: dict) -> dict:
    """`ext integration secret status|set|clear` (design §2.7, IN-12).

    The origin is read off the request rather than passed in, because the
    door stamped it (`vori/origin.py`, `VerbServer._dispatch`) and nothing
    between there and here is entitled to change it.

    `set` carries **no value** — there is no argument for one, on this
    function or on the `taskctl` form. Every call reaching this socket is
    voice-origin, so a value here could only ever be a transcribed token on
    its way into the turn log; the refusal and the scratchpad push are the
    whole of what happens. The screen calls `integrations.set_secret`
    directly with `origin="screen"`.
    """
    from . import integrations
    from .. import origin as origin_mod

    slug = str(req.get("slug", ""))
    key = str(req.get("key", ""))
    if not slug:
        raise HandlerError("invalid", "which integration?")

    if action == "secret-status":
        return {"ok": True, **integrations.secret_status(slug)}
    if not key:
        raise HandlerError("invalid", "which credential?")
    if action == "secret-clear":
        return {"ok": True, **integrations.clear_secret(
            slug, key, origin=origin_mod.of(req))}
    return {"ok": True, **integrations.set_secret(
        slug, key, "", origin=origin_mod.of(req))}


def _probe_action(action: str, req: dict) -> dict:
    """`ext integration probe|reconnect|repair <slug>` (design §3.3.1,
    §3.3.3) — the **explicit retry**, which is one of the five occasions a
    probe may run and the only one a person triggers by asking.

    `reconnect` is armed rather than immediate: it takes processes down, so
    a bare ask gets told what it would do and asks for `confirm`. That gate
    is in front of the IN-16 check, not instead of it — a confirmed
    reconnect that would kill a live task's server still refuses and names
    the task.
    """
    from . import integration_probe

    slug = str(req.get("slug", ""))
    if not slug:
        raise HandlerError("invalid", "which integration?")

    if action == "probe":
        return {"ok": True, **integration_probe.probe(
            slug, reason=integration_probe.RETRY)}
    if action == "reconnect":
        if not req.get("confirm"):
            return {"ok": False, "code": "confirm",
                    "error": f"reconnecting {slug} takes its running servers "
                             f"down and starts a fresh one; say so again with "
                             f"confirm to go ahead"}
        return {"ok": True, **integration_probe.reconnect(slug)}
    if integration_probe.waiting_on(slug):
        # The user came back to say the browser half is done. The answer is
        # whatever the probe now finds, never the repair's own exit code.
        return {"ok": True, **integration_probe.finish_interactive(slug)}
    return {"ok": True, **integration_probe.repair(slug)}


def _integration_action(action: str, req: dict) -> dict:
    """`ext integration create|edit|delete|enable|disable` — the e2e
    report's B3, wired the same way `_trigger_action` wires `TriggerVerbs`.

    Unlike `_secret_action` this reads no origin, and that is the point:
    IN-12 is not "voice may not, the screen may" for a definition — a
    credential value is refused **through the verb layer**, whichever door
    the call arrived through, because the screen's own `integration_verb`
    act lands on this exact function. The one door that takes a value is
    `integrations.set_secret(..., origin=SCREEN)`, which is not on this
    socket at all. The refusal itself is `IntegrationVerbs`', so there is
    one copy of it and not one per caller.

    `integration_kind` is fixed at create: `update_integration` refuses a
    change of it, on the grounds that an MCP server and a shell command
    share nothing but a name. `delete` is not armed here — it is armed on
    the screen, the same place every other area's is; the verb layer keeps
    parity with `surface-delete`/`trigger-delete`/`skill-delete` rather
    than growing a confirm gate none of its siblings has.
    """
    from . import integration_verbs

    sub = action.split("-", 1)[1]

    # The request itself, before anything else at all: a hopeful `token`
    # alongside the payload is the same mistake one level out, and it gets
    # the credential sentence rather than whatever the next check happens
    # to say first.
    integration_verbs.refuse_credential_value(req, "the request")

    if _WRITER is None:
        raise HandlerError(
            "unavailable",
            "integrations cannot be written this session — the vault writer "
            "never came up")
    verbs = integration_verbs.IntegrationVerbs(writer=_WRITER)

    if sub == "create":
        fields = req.get("fields")
        if not isinstance(fields, dict):
            raise HandlerError(
                "invalid", "fields: an integration create wants a JSON object")
        return {"ok": True, "item": verbs.create(fields)}

    slug = str(req.get("slug", ""))
    if not slug:
        raise HandlerError("invalid", "which integration?")
    if sub == "edit":
        patch = req.get("patch")
        if not isinstance(patch, dict):
            raise HandlerError(
                "invalid", "patch: an integration edit wants a JSON object")
        return {"ok": True, "item": verbs.edit(slug, patch)}
    if sub == "delete":
        verbs.delete(slug)
        return {"ok": True}
    if sub == "enable":
        return {"ok": True, "item": verbs.enable(slug)}
    if sub == "disable":
        return {"ok": True, "item": verbs.disable(slug)}
    raise HandlerError("invalid", f"unknown ext integration action: {sub}")


def _surface_action(action: str, req: dict) -> dict:
    """`ext surface create|edit|delete|enable|disable` (task 23's
    `SurfaceVerbs`, wired here). Unlike `_secret_action`, nothing here is
    credential-shaped, so there is no IN-12 origin check — a surface's
    template and styles are exactly what the conversation is FOR (decision
    12), whichever door the call arrived through.
    """
    from . import surface_verbs

    if _WRITER is None:
        raise HandlerError(
            "unavailable",
            "surfaces cannot be written this session — the vault writer "
            "never came up")
    verbs = surface_verbs.SurfaceVerbs(writer=_WRITER)
    sub = action.split("-", 1)[1]

    if sub == "create":
        fields = req.get("fields")
        if not isinstance(fields, dict):
            raise HandlerError("invalid", "fields: a surface create wants a JSON object")
        return {"ok": True, "item": verbs.create(fields)}

    slug = str(req.get("slug", ""))
    if not slug:
        raise HandlerError("invalid", "which surface?")
    if sub == "edit":
        patch = req.get("patch")
        if not isinstance(patch, dict):
            raise HandlerError("invalid", "patch: a surface edit wants a JSON object")
        return {"ok": True, "item": verbs.edit(slug, patch)}
    if sub == "delete":
        verbs.delete(slug)
        return {"ok": True}
    if sub == "enable":
        return {"ok": True, "item": verbs.enable(slug)}
    if sub == "disable":
        return {"ok": True, "item": verbs.disable(slug)}
    raise HandlerError("invalid", f"unknown ext surface action: {sub}")


def _trigger_action(action: str, req: dict) -> dict:
    """`ext trigger create|edit|delete|enable|disable` (task 39's
    `TriggerVerbs`, wired here the same way `_surface_action` wires
    `SurfaceVerbs`). `pause` (task 41 `runhistory`) is the runtime pause
    the attention panel's failing-trigger row calls — it needs no writer,
    unlike the rest of this dispatch, since it only ever touches
    `trigger_state.json` through the running engine."""
    from . import trigger_verbs

    sub = action.split("-", 1)[1]
    if sub == "pause":
        slug = str(req.get("slug", ""))
        if not slug:
            raise HandlerError("invalid", "which trigger?")
        trigger_verbs.TriggerVerbs(writer=_WRITER).pause(
            slug, reason=str(req.get("reason") or "paused by hand"))
        return {"ok": True}

    if _WRITER is None:
        raise HandlerError(
            "unavailable",
            "triggers cannot be written this session — the vault writer "
            "never came up")
    verbs = trigger_verbs.TriggerVerbs(writer=_WRITER)

    if sub == "create":
        fields = req.get("fields")
        if not isinstance(fields, dict):
            raise HandlerError("invalid", "fields: a trigger create wants a JSON object")
        return {"ok": True, "item": verbs.create(fields)}

    slug = str(req.get("slug", ""))
    if not slug:
        raise HandlerError("invalid", "which trigger?")
    if sub == "edit":
        patch = req.get("patch")
        if not isinstance(patch, dict):
            raise HandlerError("invalid", "patch: a trigger edit wants a JSON object")
        return {"ok": True, "item": verbs.edit(slug, patch)}
    if sub == "delete":
        verbs.delete(slug)
        return {"ok": True}
    if sub == "enable":
        return {"ok": True, "item": verbs.enable(slug)}
    if sub == "disable":
        return {"ok": True, "item": verbs.disable(slug)}
    raise HandlerError("invalid", f"unknown ext trigger action: {sub}")


def _hook_action(action: str, req: dict) -> dict:
    """`ext hook create|edit|delete|enable|disable|list` (task 46 `hookui`'s
    `HookVerbs`, wired here the same way `_trigger_action` wires
    `TriggerVerbs`). `list` needs no writer, the same way `_pack_action`'s
    `list`/`show` don't — reading never does."""
    from . import hook_verbs

    sub = action.split("-", 1)[1]

    if sub == "list":
        return {"ok": True, "items": hook_verbs.HookVerbs(writer=_WRITER).list()}

    if _WRITER is None:
        raise HandlerError(
            "unavailable",
            "hooks cannot be written this session — the vault writer "
            "never came up")
    verbs = hook_verbs.HookVerbs(writer=_WRITER)

    if sub == "create":
        fields = req.get("fields")
        if not isinstance(fields, dict):
            raise HandlerError("invalid", "fields: a hook create wants a JSON object")
        return {"ok": True, "item": verbs.create(fields)}

    slug = str(req.get("slug", ""))
    if not slug:
        raise HandlerError("invalid", "which hook?")
    if sub == "edit":
        patch = req.get("patch")
        if not isinstance(patch, dict):
            raise HandlerError("invalid", "patch: a hook edit wants a JSON object")
        return {"ok": True, "item": verbs.edit(slug, patch)}
    if sub == "delete":
        verbs.delete(slug)
        return {"ok": True}
    if sub == "enable":
        return {"ok": True, "item": verbs.enable(slug)}
    if sub == "disable":
        return {"ok": True, "item": verbs.disable(slug)}
    raise HandlerError("invalid", f"unknown ext hook action: {sub}")


def _vocab_action(action: str, req: dict) -> dict:
    """`ext vocab add|edit|remove|list` (task 47's `VocabVerbs`, wired here
    the same way `_surface_action` wires `SurfaceVerbs`). Verb names differ
    from the other areas' CRUD — `add`/`edit`/`remove`, not `create`/
    `delete` — because that is what the design itself calls them (§4.2).
    """
    from . import vocab_verbs

    sub = action.split("-", 1)[1]

    if sub == "list":
        return {"ok": True, "items": vocab_verbs.VocabVerbs(writer=_WRITER).list()}

    if _WRITER is None:
        raise HandlerError(
            "unavailable",
            "vocabulary cannot be written this session — the vault writer "
            "never came up")
    verbs = vocab_verbs.VocabVerbs(writer=_WRITER)

    if sub == "add":
        fields = req.get("fields")
        if not isinstance(fields, dict):
            raise HandlerError("invalid", "fields: a vocab add wants a JSON object")
        return {"ok": True, "item": verbs.add(fields)}

    slug = str(req.get("slug", ""))
    if not slug:
        raise HandlerError("invalid", "which vocabulary entry?")
    if sub == "edit":
        patch = req.get("patch")
        if not isinstance(patch, dict):
            raise HandlerError("invalid", "patch: a vocab edit wants a JSON object")
        return {"ok": True, "item": verbs.edit(slug, patch)}
    if sub == "remove":
        verbs.remove(slug)
        return {"ok": True}
    raise HandlerError("invalid", f"unknown ext vocab action: {sub}")


def _workflow_action(action: str, req: dict) -> dict:
    """`ext workflow …` (task 67's `workflow_verbs.WorkflowVerbs`, wired
    here). `sub` keeps its inner hyphens (`"step-add"`, `"trigger-set"`) —
    every branch below matches on the full `sub` string rather than
    splitting further. `run`/`answer`/`resume`/`cancel` are dispatched
    before the `_WRITER` check: they never touch the vault, so a session
    with no writer can still drive a run."""
    from . import workflow_verbs

    sub = action.split("-", 1)[1]

    if sub in ("runs", "status"):
        # Read-only: the run-state files on disk, no runner and no writer.
        from . import workflow_runner

        if sub == "runs":
            slug = str(req.get("slug") or "")
            rows = [r for r in workflow_runner.all_runs()
                    if not slug or r.workflow == slug]
            return {"ok": True, "runs": [
                {"run_id": r.run_id, "workflow": r.workflow, "status": r.status,
                 "by": r.by, "started_at": r.started_at,
                 "finished_at": r.finished_at, "cursor": r.cursor,
                 "error": r.error}
                for r in reversed(rows)]}
        run_id = str(req.get("run_id") or req.get("run") or "")
        if not run_id:
            raise HandlerError("invalid", "which run?")
        run = workflow_runner.load_run(run_id)
        if run is None:
            raise HandlerError("not_found", f"no run {run_id!r}")
        d = run.as_dict()
        d.pop("definition", None)
        return {"ok": True, "run": d}

    if sub in ("propose", "proposals", "proposal-show", "proposal-withdraw"):
        # Workflows proposed by agents (plan §5.3). None of these touch the
        # vault — the store is outside it — so no writer is needed.
        from . import workflow_proposals as wp

        if sub == "proposals":
            return {"ok": True, "proposals": wp.list_proposals()}
        if sub == "propose":
            definition = wp.parse_definition(definition=req.get("definition"),
                                             text=req.get("text"))
            return wp.propose(definition, caller=req.get("caller"))
        slug = str(req.get("slug") or "")
        if not slug:
            raise HandlerError("invalid", "which proposal?")
        if sub == "proposal-show":
            return {"ok": True, "proposal": wp.show(slug)}
        return wp.withdraw(slug, caller=req.get("caller"))

    if sub in ("proposal-accept", "proposal-reject"):
        # The user's two exits (G8). Not on the lane allow-list; `wp` checks
        # the stamp again on its own.
        from . import workflow_proposals as wp

        slug = str(req.get("slug") or "")
        if not slug:
            raise HandlerError("invalid", "which proposal?")
        if sub == "proposal-reject":
            return wp.reject(slug, reason=str(req.get("reason") or ""),
                             caller=req.get("caller"))
        if _WRITER is None:
            raise HandlerError(
                "unavailable", "workflows cannot be written this session — the "
                               "vault writer never came up")
        return wp.accept(slug, hash=str(req.get("hash") or ""),
                         caller=req.get("caller"), writer=_WRITER)

    if sub in ("run", "answer", "resume", "cancel", "note", "pause"):
        verbs = workflow_verbs.WorkflowVerbs(writer=_WRITER)
        if sub == "pause":
            run_id = str(req.get("run_id") or req.get("run") or "")
            if not run_id:
                raise HandlerError("invalid", "which run?")
            run = verbs.pause(run_id, now=bool(req.get("now")),
                              caller=str(req.get("caller") or ""))
            run.pop("definition", None)
            return {"ok": True, "run": run}
        if sub == "note":
            run_id = str(req.get("run_id") or req.get("run") or "")
            if not run_id:
                raise HandlerError("invalid", "which run?")
            run = verbs.note(run_id, str(req.get("text", "")),
                             caller=str(req.get("caller") or ""))
            run.pop("definition", None)
            return {"ok": True, "run": run}
        if sub == "run":
            slug = str(req.get("slug", ""))
            if not slug:
                raise HandlerError("invalid", "which workflow?")
            inputs = req.get("inputs")
            if inputs is not None and not isinstance(inputs, dict):
                raise HandlerError("invalid", "inputs: must be a JSON object")
            return {"ok": True, "run": verbs.run(
                slug, inputs, by=str(req.get("by") or "voice"),
                caller=str(req.get("caller") or ""))}
        if sub == "answer":
            run_id = str(req.get("run_id") or req.get("run") or "")
            return {"ok": True, **verbs.answer(
                str(req.get("answer", "")), run_id=run_id,
                caller=str(req.get("caller") or ""))}
        if sub == "resume":
            run_id = str(req.get("run_id") or req.get("run") or "")
            if not run_id:
                raise HandlerError("invalid", "which run?")
            return {"ok": True, "run": verbs.resume(
                run_id, next_step=req.get("next_step"),
                caller=str(req.get("caller") or ""))}
        if sub == "cancel":
            run_id = str(req.get("run_id") or req.get("run") or "")
            if not run_id:
                raise HandlerError("invalid", "which run?")
            return {"ok": True, "run": verbs.cancel(
                run_id, reason=str(req.get("reason") or "cancelled"))}

    if _WRITER is None:
        raise HandlerError(
            "unavailable",
            "workflows cannot be written this session — the vault writer "
            "never came up")
    verbs = workflow_verbs.WorkflowVerbs(writer=_WRITER)

    if sub == "create":
        fields = req.get("fields")
        if not isinstance(fields, dict):
            raise HandlerError("invalid", "fields: a workflow create wants a JSON object")
        return {"ok": True, "item": verbs.create(fields)}

    slug = str(req.get("slug", ""))
    if not slug:
        raise HandlerError("invalid", "which workflow?")

    if sub == "edit":
        patch = req.get("patch")
        if not isinstance(patch, dict):
            raise HandlerError("invalid", "patch: a workflow edit wants a JSON object")
        return {"ok": True, "item": verbs.edit(slug, patch)}
    if sub == "delete":
        verbs.delete(slug)
        return {"ok": True}
    if sub == "enable":
        return {"ok": True, "item": verbs.enable(slug)}
    if sub == "disable":
        return {"ok": True, "item": verbs.disable(slug)}

    if sub == "step-add":
        step = req.get("step")
        if not isinstance(step, dict):
            raise HandlerError("invalid", "step: a step add wants a JSON object")
        return {"ok": True, "item": verbs.step_add(slug, step, after=req.get("after"))}
    if sub == "step-edit":
        step_id = str(req.get("step_id", ""))
        patch = req.get("patch")
        if not step_id:
            raise HandlerError("invalid", "which step?")
        if not isinstance(patch, dict):
            raise HandlerError("invalid", "patch: a step edit wants a JSON object")
        return {"ok": True, "item": verbs.step_edit(slug, step_id, patch)}
    if sub == "step-delete":
        step_id = str(req.get("step_id", ""))
        if not step_id:
            raise HandlerError("invalid", "which step?")
        return {"ok": True, "item": verbs.step_delete(slug, step_id)}
    if sub == "step-move":
        step_id = str(req.get("step_id", ""))
        if not step_id:
            raise HandlerError("invalid", "which step?")
        return {"ok": True, "item": verbs.step_move(slug, step_id, after=req.get("after"))}

    if sub == "connect":
        from_id, to_id = str(req.get("from", "")), str(req.get("to", ""))
        if not from_id or not to_id:
            raise HandlerError("invalid", "from and to: which two steps?")
        return {"ok": True, "item": verbs.connect(slug, from_id, to_id)}
    if sub == "disconnect":
        from_id, to_id = str(req.get("from", "")), str(req.get("to", ""))
        if not from_id or not to_id:
            raise HandlerError("invalid", "from and to: which two steps?")
        return {"ok": True, "item": verbs.disconnect(slug, from_id, to_id)}

    if sub in ("input-add", "output-add", "var-add"):
        spec = req.get("spec")
        if not isinstance(spec, dict):
            raise HandlerError("invalid", "spec: wants a JSON object")
        return {"ok": True, "item": getattr(verbs, sub.split("-")[0])(slug, spec)}
    if sub in ("input-remove", "output-remove", "var-remove"):
        name = str(req.get("name", ""))
        if not name:
            raise HandlerError("invalid", "which name?")
        field = sub.split("-")[0]
        return {"ok": True, "item": getattr(verbs, f"{field}_remove")(slug, name)}

    if sub == "trigger-set":
        trigger = req.get("trigger")
        if not isinstance(trigger, dict):
            raise HandlerError("invalid", "trigger: a trigger set wants a JSON object")
        return {"ok": True, "item": verbs.trigger_set(slug, trigger)}
    if sub == "trigger-clear":
        return {"ok": True, "item": verbs.trigger_clear(slug)}

    raise HandlerError("invalid", f"unknown ext workflow action: {sub}")


# ── skills (task 17 `skillverbs`, wired here) ────────────────────────────

#: What `Skills.update` will take. A key outside this is refused by name
#: rather than passed on as a `TypeError` the caller has to decode.
_SKILL_PATCH_KEYS: frozenset[str] = frozenset({
    "name", "use_when", "body", "native_updates", "products", "enabled",
})

#: …and what `Skills.create` will take, on top of `name`/`use_when`.
_SKILL_CREATE_KEYS: frozenset[str] = frozenset({
    "body", "native_name", "native_extra", "products", "enabled", "source",
})


def _skill_store():
    """One `SkillVerbs` over a fresh `Skills`. The store holds nothing but
    the vault and the writer, so building one per call is the same trade
    `_surface_action` makes with `SurfaceVerbs(writer=_WRITER)` — and it
    keeps this dispatch from depending on boot having run first."""
    from .skill_verbs import SkillVerbs
    from .skills import Skills

    if _WRITER is None or _VAULT is None:
        raise HandlerError(
            "unavailable",
            "skills cannot be reached this session — the vault never came up")
    return SkillVerbs(store=Skills(vault=_VAULT, writer=_WRITER))


def _skill_done(ok: bool, out: str, slug: str = "") -> str:
    """`Skills`' CRUD answers `(ok, slug-or-why)` rather than raising, the
    one area that does. A miss is `not_found` — the same code every other
    kind's miss already carries — and anything else is the caller's data."""
    if ok:
        return out
    if out.startswith("no skill"):
        raise HandlerError("not_found", f"no skill:{slug}" if slug else out)
    raise HandlerError("invalid", out)


def _skill_summary(verbs, slug: str) -> dict:
    """The compact row a write answers with: what changed, not the whole
    body the caller just sent."""
    shown = verbs.show(slug) or {}
    return {k: shown.get(k) for k in ("slug", "name", "use_when", "enabled")}


def _skill_action(action: str, req: dict) -> dict:
    """`ext skill create|edit|delete|enable|disable|install|export|scan|
    adopt` — task 17's `SkillVerbs`, which until now was referenced by
    nothing outside its own module.

    `install` and `adopt` are the two doors that are not plain CRUD, and
    both keep the module's own gate: a source carrying no use-when comes
    back `status: "proposed"` with a drafted one and writes nothing, and
    the second call — same source, `use_when` set — is the acceptance.
    `scan` and `export` write nothing to the vault at all.
    """
    from .skills import SkillRefused

    sub = action.split("-", 1)[1]
    verbs = _skill_store()

    if sub == "create":
        fields = req.get("fields")
        if not isinstance(fields, dict):
            raise HandlerError("invalid", "fields: a skill create wants a JSON object")
        name = str(fields.get("name") or "").strip()
        if not name:
            raise HandlerError("invalid", "name: a skill needs one")
        use_when = str(fields.get("use_when") or "").strip()
        if not use_when:
            raise HandlerError(
                "invalid",
                "use_when: a skill with no use-when is a skill nothing will "
                "ever find (SK-13)")
        extra = {k: v for k, v in fields.items() if k in _SKILL_CREATE_KEYS}
        unknown = set(fields) - _SKILL_CREATE_KEYS - {"name", "use_when"}
        if unknown:
            raise HandlerError(
                "invalid", f"a skill has no field {sorted(unknown)[0]!r}")
        try:
            ok, out = verbs.create(name=name, use_when=use_when, **extra)
        except SkillRefused as e:
            raise HandlerError("invalid", "; ".join(e.problems))
        slug = _skill_done(ok, out)
        return {"ok": True, "item": _skill_summary(verbs, slug)}

    if sub == "install":
        source = {k: req[k] for k in ("text", "url", "path") if req.get(k)}
        if len(source) != 1:
            raise HandlerError(
                "invalid",
                "an install names exactly one source: text, url or path")
        extra = {}
        if req.get("use_when"):
            extra["use_when"] = str(req["use_when"])
        if isinstance(req.get("products"), list):
            extra["products"] = req["products"]
        try:
            return {"ok": True, **verbs.install(**source, **extra)}
        except SkillRefused as e:
            raise HandlerError("invalid", "; ".join(e.problems))
        except (ValueError, OSError) as e:
            raise HandlerError("invalid", str(e))

    if sub == "scan":
        roots = req.get("roots") or req.get("root")
        if isinstance(roots, str):
            roots = [roots]
        if roots is None:
            # `skill_verbs.scan` takes its roots as an argument on purpose
            # — it never imports `Work` — so the default is decided here,
            # and it is the workspace. Pass `roots` explicitly (a caller
            # holding `Work.artifact_paths()`) to sweep more than one.
            from ..config import CFG
            import os as _os
            roots = [CFG.WORKDIR or _os.getcwd()]
        if not isinstance(roots, list):
            raise HandlerError("invalid", "roots: a path, or a list of paths")
        return {"ok": True, "found": verbs.scan(roots)}

    if sub == "adopt":
        repo = str(req.get("repo", ""))
        slug = str(req.get("slug", ""))
        if not repo or not slug:
            raise HandlerError("invalid", "adopt wants a repo and a skill slug")
        try:
            ok, out = verbs.adopt(repo=repo, slug=slug)
        except SkillRefused as e:
            raise HandlerError("invalid", "; ".join(e.problems))
        if not ok:
            raise HandlerError("not_found", out)
        return {"ok": True, "item": _skill_summary(verbs, out)}

    slug = str(req.get("slug", ""))
    if not slug:
        raise HandlerError("invalid", "which skill?")

    if sub == "export":
        made = verbs.export(slug)
        if made is None:
            raise HandlerError("not_found", f"no skill:{slug}")
        filename, blob = made
        to = str(req.get("to") or "")
        if to:
            dest = Path(to).expanduser()
            if dest.is_dir():
                dest = dest / filename
            try:
                dest.write_bytes(blob)
            except OSError as e:
                raise HandlerError("invalid", f"{dest}: {e}")
            return {"ok": True, "filename": filename, "path": str(dest),
                    "bytes": len(blob)}
        if not filename.endswith(".md"):
            # A skill with resource files exports as a zip, and a zip is not
            # something to hand back down a JSON socket. Say where to put it
            # rather than inventing a location.
            raise HandlerError(
                "invalid",
                f"{slug} has resource files beside its SKILL.md, so its "
                f"export is {filename} — say where to write it (`to`)")
        return {"ok": True, "filename": filename, "bytes": len(blob),
                "text": blob.decode("utf-8")}

    if sub == "edit":
        patch = req.get("patch")
        if not isinstance(patch, dict):
            raise HandlerError("invalid", "patch: a skill edit wants a JSON object")
        unknown = set(patch) - _SKILL_PATCH_KEYS
        if unknown:
            raise HandlerError(
                "invalid", f"a skill has no field {sorted(unknown)[0]!r}")
        try:
            ok, out = verbs.edit(slug, **patch)
        except SkillRefused as e:
            raise HandlerError("invalid", "; ".join(e.problems))
        _skill_done(ok, out, slug)
        return {"ok": True, "item": _skill_summary(verbs, slug)}

    if sub in ("delete", "enable", "disable"):
        ok, out = getattr(verbs, sub)(slug)
        _skill_done(ok, out, slug)
        if sub == "delete":
            return {"ok": True}
        return {"ok": True, "item": _skill_summary(verbs, slug)}

    raise HandlerError("invalid", f"unknown ext skill action: {sub}")


# ── agents (task 12 `agentverbs`, wired here) ────────────────────────────

def _agent_action(action: str, req: dict) -> dict:
    """`ext agent create|edit|body-edit|delete|enable|disable|install` —
    the spoken half of an area that had screen acts and nothing else.

    `create` is the same two-step the screen is: no `accepted`, nothing is
    written and the drafted use-when and body come back to be shown;
    `accepted` on the second call is what writes. `body-edit` opens the
    review surface, which is what "edit ›" does, and `edit` therefore
    refuses a `body` in its patch rather than becoming a second way to
    change one.
    """
    from . import agent_verbs

    sub = action.split("-", 1)[1]

    if sub == "create":
        fields = req.get("fields")
        if not isinstance(fields, dict):
            raise HandlerError("invalid", "fields: an agent create wants a JSON object")
        accepted = bool(req.get("accepted"))
        if accepted and _WRITER is None:
            raise HandlerError(
                "unavailable",
                "agents cannot be written this session — the vault writer "
                "never came up")
        # Unaccepted, this never reaches the writer — the draft is the whole
        # answer, and it works on a session with no vault at all.
        return {"ok": True, "item": agent_verbs.create(
            fields, accepted=accepted, writer=_WRITER)}

    if sub == "install":
        source = {k: req[k] for k in ("text", "url", "path") if req.get(k)}
        if len(source) != 1:
            raise HandlerError(
                "invalid",
                "an install names exactly one source: text, url or path")
        if _WRITER is None:
            raise HandlerError(
                "unavailable",
                "agents cannot be written this session — the vault writer "
                "never came up")
        extra = {"use_when": str(req["use_when"])} if req.get("use_when") else {}
        try:
            return {"ok": True, "item": agent_verbs.install(
                **source, **extra, writer=_WRITER)}
        except OSError as e:
            raise HandlerError("invalid", str(e))

    slug = str(req.get("slug", ""))
    if not slug:
        raise HandlerError("invalid", "which agent?")

    if sub == "body-edit":
        if _REVIEW_OPEN is None:
            raise HandlerError(
                "unavailable",
                "an agent's body opens on the review surface, and it is not "
                "up this session")
        ok, why = _REVIEW_OPEN(slug)
        if not ok:
            # `_agent_review_open` answers a miss and a shut surface with
            # the same shape; they are not the same code to a caller
            # deciding whether to retry or to correct the name.
            raise HandlerError(
                "not_found" if why.startswith("no such agent") else "unavailable",
                why)
        return {"ok": True, "review": why}

    if _WRITER is None:
        raise HandlerError(
            "unavailable",
            "agents cannot be written this session — the vault writer "
            "never came up")

    if sub == "edit":
        patch = req.get("patch")
        if not isinstance(patch, dict):
            raise HandlerError("invalid", "patch: an agent edit wants a JSON object")
        if "body" in patch:
            raise HandlerError(
                "invalid",
                "body: an agent's body is not written by an edit — it opens "
                "on the review surface to be changed and accepted, which is "
                "what the screen's 'edit ›' does. Say `ext agent body-edit "
                f"{slug}` for that, and edit the other fields on their own.")
        return {"ok": True, "item": agent_verbs.edit(slug, patch, writer=_WRITER)}
    if sub == "delete":
        agent_verbs.delete(slug, writer=_WRITER)
        return {"ok": True}
    if sub == "enable":
        return {"ok": True, "item": agent_verbs.enable(slug, writer=_WRITER)}
    if sub == "disable":
        return {"ok": True, "item": agent_verbs.disable(slug, writer=_WRITER)}

    raise HandlerError("invalid", f"unknown ext agent action: {sub}")


def _audit_action(req: dict) -> dict:
    """`ext audit [--area <a>]…` (design §2.12, task 39's `audit.py`). No
    writer, no side effect — `audit.run` is read-only by construction, so
    there is nothing here to gate. `--area` may repeat (a list) or be one
    string; either lands in `req["area"]`/`req["areas"]` depending on how
    the CLI parsed it, so both are accepted."""
    from . import audit as audit_mod

    areas = req.get("area")
    if areas is None:
        areas = req.get("areas")
    if isinstance(areas, str):
        areas = [areas]
    if areas is not None and not isinstance(areas, list):
        raise HandlerError("invalid", "area: must be a name or a list of names")
    return {"ok": True, **audit_mod.run(areas)}


def _migrate_action(action: str, req: dict) -> dict:
    """`ext migrate status|apply [--kind] [--dry-run]` (design §2.2.4,
    §4.4; task 53 `migrateapply`, `migrate_apply.py`). `status` is
    read-only, the same shape `_audit_action` already answers to. `apply`
    is "migrate everything" — one vault commit for every outstanding item
    (or one `kind`'s), or, with `dry_run`, a preview that writes nothing.
    """
    from . import migrate_apply

    sub = action.split("-", 1)[1]
    kind = req.get("kind") or None
    if kind is not None and not isinstance(kind, str):
        raise HandlerError("invalid", "kind: must be text")

    if sub == "status":
        return {"ok": True, **migrate_apply.status(kind=kind)}

    if sub == "apply":
        if _WRITER is None:
            raise HandlerError(
                "unavailable",
                "migrations cannot be written this session — the vault "
                "writer never came up")
        dry_run = bool(req.get("dry_run") or req.get("dry-run"))
        out = migrate_apply.apply(kind=kind, writer=_WRITER, actor="user",
                                  dry_run=dry_run)
        return {"ok": True, **out.as_dict()}

    raise HandlerError("invalid", f"unknown ext migrate action: {sub}")


def _pack_action(action: str, req: dict) -> dict:
    """`ext pack export|install|list|show|remove` (task 31 `packverbs`,
    `packs.py`). `export`/`list`/`show` need no writer; `install`/`remove`
    do, the same `_WRITER` `_surface_action` already uses.
    """
    from . import packs

    sub = action.split("-", 1)[1]

    if sub == "list":
        return {"ok": True, "packs": packs.list_packs()}

    if sub == "show":
        slug = str(req.get("slug", ""))
        if not slug:
            raise HandlerError("invalid", "which pack?")
        return {"ok": True, "pack": packs.show_pack(slug)}

    if sub == "export":
        fields = req.get("fields")
        if not isinstance(fields, dict):
            raise HandlerError("invalid", "fields: a pack export wants a JSON object")
        name = str(fields.get("name") or "").strip()
        if not name:
            raise HandlerError("invalid", "name: a pack export needs one")
        selection = fields.get("selection")
        ex = packs.export(selection, name=name,
                          description=str(fields.get("description") or ""),
                          source=str(fields.get("source") or ""))
        return {"ok": True, "pack": ex.doc,
                "struck": [s.as_dict() for s in ex.struck]}

    if _WRITER is None:
        raise HandlerError(
            "unavailable",
            "packs cannot be written this session — the vault writer "
            "never came up")

    if sub == "install":
        fields = req.get("fields")
        if not isinstance(fields, dict):
            raise HandlerError("invalid", "fields: a pack install wants a JSON object")
        doc = fields.get("pack")
        if not isinstance(doc, dict):
            raise HandlerError("invalid", "pack: a pack install wants the bundle as a JSON object")
        resolutions = fields.get("resolutions") or {}
        if not isinstance(resolutions, dict):
            raise HandlerError("invalid", "resolutions: must be a JSON object")
        receipt = packs.install_pack(doc, resolutions=resolutions, writer=_WRITER,
                                     actor="user")
        return {"ok": True, "pack": receipt.as_dict()}

    if sub == "remove":
        slug = str(req.get("slug", ""))
        if not slug:
            raise HandlerError("invalid", "which pack?")
        result = packs.remove_pack(
            slug, items=bool(req.get("items")), confirm=bool(req.get("confirm")),
            writer=_WRITER, actor="user")
        return {"ok": True, **result}

    raise HandlerError("invalid", f"unknown ext pack action: {sub}")


#: G2 (workflow redesign plan §5.3, D27): everything a LANE may call on
#: `ext`. Reads, and the proposal verbs — a task can propose a workflow and
#: manage its own proposal; nothing else. One list, at the one door, so a
#: verb added later is refused for lanes until someone decides otherwise.
#: Beyond the plan's list this admits the other pure reads `on_ext` answers
#: (`hook-list`, `vocab-list`, `pack-list`, `pack-show`, `migrate-status`,
#: `secret-status`): D27 says reads, and none of them writes or reveals a
#: credential's value.
LANE_ALLOWED_ACTIONS: frozenset[str] = frozenset({
    "list", "show", "audit",
    "workflow-runs", "workflow-status",
    "workflow-propose", "workflow-proposals", "workflow-proposal-show",
    "workflow-proposal-withdraw",
    "hook-list", "vocab-list", "pack-list", "pack-show", "migrate-status",
    "secret-status",
})

#: The one sentence a lane gets for anything else on `ext`. Also what
#: `permissions.py` says when it stops the same command earlier (G13).
LANE_REFUSAL = ("a task can propose a workflow; only you can change, "
                "switch on or run extensions")


def lane_refusal(action: str, req: dict) -> dict | None:
    """The G2 gate. A reply refusing `action` when the socket stamped this
    request as a lane's and the action is not on `LANE_ALLOWED_ACTIONS`;
    `None` to let it through. A request with no stamp is in-process (the
    screen, the trigger engine, a test) and is not a lane — the socket door
    always stamps (`vori/origin.py`)."""
    from .. import origin

    if not origin.is_lane_caller(req) or action in LANE_ALLOWED_ACTIONS:
        return None
    shown = action.replace("-", " ", 1) if action else "that"
    return {"ok": False, "code": "invalid",
            "error": f"ext {shown}: {LANE_REFUSAL}"}


def on_ext(req: dict) -> dict:
    """The voice door into the shared index — `taskctl ext list|show`
    (design §2.10), the same shape `on_work`/`on_docs`/`on_memory` answer
    to (`vori/workers.py`). One JSON dict back, made for the model that
    called it and not for eyes.
    """
    action = str(req.get("action", "list"))
    refusal = lane_refusal(action, req)
    if refusal is not None:
        return refusal
    try:
        if action == "list":
            kind = req.get("kind") or None
            if kind is not None and not isinstance(kind, str):
                return {"ok": False, "error": "kind must be text", "code": "invalid"}
            return {"ok": True, "items": ext_index.list(kind)}
        if action == "show":
            kind, slug = parse_ref(str(req.get("ref", "")))
            row = _lookup_row(kind, slug)
            return {"ok": True, "item": row}
        if action in ("secret-status", "secret-set", "secret-clear"):
            return _secret_action(action, req)
        if action in ("probe", "reconnect", "repair"):
            return _probe_action(action, req)
        if action in tuple(f"integration-{s}" for s in INTEGRATION_SUBS):
            return _integration_action(action, req)
        if action in ("surface-create", "surface-edit", "surface-delete",
                      "surface-enable", "surface-disable"):
            return _surface_action(action, req)
        if action in ("trigger-create", "trigger-edit", "trigger-delete",
                      "trigger-enable", "trigger-disable", "trigger-pause"):
            return _trigger_action(action, req)
        if action in ("hook-create", "hook-edit", "hook-delete",
                      "hook-enable", "hook-disable", "hook-list"):
            return _hook_action(action, req)
        if action in ("vocab-add", "vocab-edit", "vocab-remove", "vocab-list"):
            return _vocab_action(action, req)
        if action in tuple(f"skill-{s}" for s in SKILL_SUBS):
            return _skill_action(action, req)
        if action in tuple(f"agent-{s}" for s in AGENT_SUBS):
            return _agent_action(action, req)
        if action.startswith("workflow-"):
            return _workflow_action(action, req)
        if action == "audit":
            return _audit_action(req)
        if action in ("migrate-status", "migrate-apply"):
            return _migrate_action(action, req)
        if action in ("pack-export", "pack-install", "pack-list",
                      "pack-show", "pack-remove"):
            return _pack_action(action, req)
        return {"ok": False, "error": f"unknown ext action: {action}",
                "code": "invalid"}
    except HandlerError as e:
        return {"ok": False, "error": e.message, "code": e.code}
    except Exception as e:
        return {"ok": False, "error": f"{e.__class__.__name__}: {e}",
                "code": "internal"}
