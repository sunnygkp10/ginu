"""The Agents area module (Extensions design §3.1.2, implementation task 9
`agentdef`).

An agent is `extensions/agents/<slug>.md`: envelope in frontmatter (task 1),
prose body. This module owns that file's area-specific fields — `tier`,
`mandate`, `tools`, `integrations`, `skills`, `output_surface`, `spoken` —
and its CRUD, through `VaultWriter.write` (validate → stage → index → commit,
rollback on failure, one commit per logical change). It holds no state of
its own: every read walks `extensions/agents/*.md` fresh, and every write
takes the caller's `VaultWriter` rather than owning one, the same shape
`memory/propose.py` uses.

**`integrations`, `skills` and `output_surface` degrade to "unknown, warns
on save"** until tasks 25, 15 and 19 give those kinds something to register
with the shared index (`vori/extensions/index.py`). The check is generic —
`ext_index.get(kind, slug)` — so once those areas register, the same code
starts resolving real slugs with no change here.

**`system: true` items are locked (AG-6).** Only `name`, `spoken` and the
body may be edited; `tier`, `mandate`, `tools` and `slug` are refused on
edit. No system agent files exist yet — task 10 seeds the six spine agents
as ordinary files carrying `system: true` — this just writes the rule down
so that task has somewhere to land. `slug` is never editable on any agent,
system or not: it is the file's identity, encoded in the path.

Name uniqueness is enforced **case-insensitively across every agent file
that exists today**. The merged system+user table task 11 builds does not
exist yet, so this is uniqueness within what's on disk right now — task 11
does not need to revisit this rule, only widen what "on disk" means.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from ..state.registry import HandlerError
from ..storage import paths as storage_paths
from ..storage.schema import utcnow
from . import envelope
from . import index as ext_index
from . import last_used
from . import REQUIRED_ROW_KEYS, register_area

KIND = "agent"

TIERS: tuple[str, ...] = ("light", "standard", "deep")
#: Named, not just "not in TIERS", so the refusal can explain why (AG-11,
#: AG-30): an engine escalation, never a field on a definition.
REFUSED_TIER = "apex"
MANDATES: tuple[str, ...] = ("code", "tests", "read_only")

DEFAULT_TIER = "standard"
DEFAULT_MANDATE = "code"

#: The body is inlined into a worker's system prompt on every spawn, so its
#: length is a real, recurring cost (§3.1.2).
BODY_WARN_CHARS = 16_000
BODY_MAX_CHARS = 32_000

#: Fields a `system: true` item's edit may never touch (AG-6). `slug` is
#: refused on every agent's edit, named again here so the message is
#: specific to the system lock rather than borrowing the general one.
LOCKED_ON_SYSTEM: tuple[str, ...] = ("tier", "mandate", "tools", "ceiling", "slug")

#: Reference fields checked against the shared index, and the kind each
#: names — the seam that degrades to "unknown, warn on save" (§ above).
_REF_LIST_FIELDS: dict[str, str] = {"integrations": "integration", "skills": "skill"}
_REF_SCALAR_FIELDS: dict[str, str] = {"output_surface": "surface"}

#: What an area-only field defaults to when a fixture or a partial patch
#: omits it — used to fill out a row for `list()`/`get()`, never to decide
#: what a create/update actually persists.
_AREA_DEFAULTS: dict[str, Any] = {
    "tier": DEFAULT_TIER, "mandate": DEFAULT_MANDATE, "tools": [],
    "integrations": [], "skills": [], "output_surface": "", "spoken": "",
    "ceiling": "",
}


# ── where the bytes live ─────────────────────────────────────────────────

def _dir() -> Path:
    return storage_paths.vault() / "extensions" / "agents"


def _rel_path(slug: str) -> str:
    return f"extensions/agents/{slug}.md"


def _abs_path(slug: str) -> Path:
    return storage_paths.vault() / _rel_path(slug)


def _files() -> list[Path]:
    d = _dir()
    if not d.is_dir():
        return []
    return sorted(p for p in d.glob("*.md") if p.is_file())


def _mtime(path: Path) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def fingerprint() -> tuple:
    """A cheap value that changes whenever `list_agents()` would answer
    differently: the directory it reads, then every agent file's name, size
    and modification time, with nothing parsed. Role resolution
    (`vori/roles.py`) runs on every spawn and every status read, and this is
    what lets it reuse a built table without re-reading six YAML
    frontmatters each time. The directory is in there because `VORI_HOME`
    can move under a process (every test does it) and two vaults must never
    look like one.
    """
    out: list[tuple[str, int, int]] = []
    for p in _files():
        try:
            st = p.stat()
        except OSError:
            continue
        out.append((p.name, st.st_size, st.st_mtime_ns))
    return (str(_dir()), tuple(out))


def _read_raw(slug: str) -> tuple[dict[str, Any], str] | None:
    """`(envelope, body)` for one agent's file, or `None` — missing, or
    unreadable (a broken or newer-format file), both read the same to a
    caller deciding whether the agent exists."""
    p = _abs_path(slug)
    if not p.is_file():
        return None
    try:
        return envelope.read(p)
    except (envelope.EnvelopeRefused, OSError):
        return None


# ── reading ──────────────────────────────────────────────────────────────

def _row(env: dict[str, Any], body: str, path: Path) -> dict[str, Any]:
    """One agent as every screen and the shared index read it: the full
    envelope, the body, and the derived facts (§2.2, §2.9)."""
    row = dict(env)
    row["kind"] = KIND
    row.setdefault("enabled", True)
    row.setdefault("system", False)
    row.setdefault("products", [])
    row.setdefault("source", None)
    row.setdefault("auto_update", "inherit")
    row["body"] = body
    row["modified"] = envelope.is_modified(env, body)
    row["update_available"] = False  # no update machinery yet (task 44+)
    row["updated_at"] = _mtime(path)
    row["last_used_at"] = last_used.get(KIND, str(row.get("slug") or ""))
    for field, default in _AREA_DEFAULTS.items():
        row.setdefault(field, default if not isinstance(default, list) else list(default))
    return row


def list_agents() -> list[dict[str, Any]]:
    """Every agent on disk, in slug order. A file that fails to read (a
    hand-broken or newer-format item) is skipped rather than taking the
    whole list down — `ext.read` on that one slug still surfaces why."""
    out: list[dict[str, Any]] = []
    for p in _files():
        parsed = None
        try:
            parsed = envelope.read(p)
        except (envelope.EnvelopeRefused, OSError):
            continue
        env, body = parsed
        out.append(_row(env, body, p))
    return out


def get_agent(slug: str) -> dict[str, Any] | None:
    raw = _read_raw(slug)
    if raw is None:
        return None
    env, body = raw
    return _row(env, body, _abs_path(slug))


# ── validation ───────────────────────────────────────────────────────────

def _collision(name: str, slug: str, *, exclude_slug: str = "") -> str:
    """The slug of an existing agent whose slug or name collides
    case-insensitively, or `""`. `exclude_slug` lets an update compare
    against everything but itself."""
    name_l = name.strip().lower()
    slug_l = slug.lower()
    for row in list_agents():
        other = str(row.get("slug") or "")
        if other == exclude_slug:
            continue
        if other.lower() == slug_l:
            return other
        if str(row.get("name") or "").strip().lower() == name_l:
            return other
    return ""


def _validate_area_fields(env: dict[str, Any], body: str) -> tuple[list[str], list[str]]:
    """Area-specific problems (refuse the write) and warnings (write
    anyway, but say something) — the two-tier check the body-length and
    unknown-reference rules both need (§3.1.2)."""
    problems: list[str] = []
    warnings: list[str] = []

    tier = env.get("tier", DEFAULT_TIER)
    if tier == REFUSED_TIER:
        problems.append(
            "tier: 'apex' is not a field a definition can name — it is a "
            "spoken spawn-time override only (--model), reachable per "
            "request but never authored into an agent; see the engine "
            "table in Settings")
    elif tier not in TIERS:
        problems.append(f"tier: {tier!r} must be one of {', '.join(TIERS)}")

    mandate = env.get("mandate", DEFAULT_MANDATE)
    if mandate not in MANDATES:
        problems.append(f"mandate: {mandate!r} must be one of {', '.join(MANDATES)}")

    tools = env.get("tools", [])
    if not isinstance(tools, list) or not all(isinstance(t, str) for t in tools):
        problems.append("tools: must be a list of tool names")

    for field, kind in _REF_LIST_FIELDS.items():
        slugs = env.get(field, [])
        if not isinstance(slugs, list) or not all(isinstance(s, str) for s in slugs):
            problems.append(f"{field}: must be a list of {kind} slugs")
            continue
        for slug in slugs:
            if ext_index.get(kind, slug) is None:
                warnings.append(
                    f"{field}: {slug!r} is not a known {kind} yet — it will "
                    f"be checked for real once that area exists")

    for field, kind in _REF_SCALAR_FIELDS.items():
        val = env.get(field, "")
        if not isinstance(val, str):
            problems.append(f"{field}: must be text")
            continue
        if val and ext_index.get(kind, val) is None:
            warnings.append(
                f"{field}: {val!r} is not a known {kind} yet — it will be "
                f"checked for real once that area exists")

    spoken = env.get("spoken", "")
    if not isinstance(spoken, str):
        problems.append("spoken: must be text")

    # permission modes §3.2: "" is the mandate's default, else a Ginu mode id
    from .. import permissions
    ceiling = env.get("ceiling", "")
    if ceiling and ceiling not in permissions.MODES:
        problems.append(
            f"ceiling: {ceiling!r} must be one of {', '.join(permissions.MODES)}, "
            f"or empty for the mandate's default")

    if not isinstance(body, str):
        problems.append("body: must be text")
    elif len(body) > BODY_MAX_CHARS:
        problems.append(
            f"body: {len(body)} characters is over the {BODY_MAX_CHARS} "
            f"limit — it is inlined into every worker spawned with this "
            f"agent, so length is a real, recurring cost")
    elif len(body) > BODY_WARN_CHARS:
        warnings.append(
            f"body: {len(body)} characters is long for something inlined "
            f"into every spawn's system prompt")

    return problems, warnings


def _new_envelope(fields: dict[str, Any], slug: str, name: str) -> dict[str, Any]:
    """The full envelope for an agent being written for the first time —
    every common and area field, defaulted. One function so `create_agent`
    and the system-agent seed cannot drift on which fields exist."""
    return {
        "kind": KIND,
        "slug": slug,
        "name": name,
        "use_when": str(fields.get("use_when") or ""),
        "enabled": bool(fields.get("enabled", True)),
        "system": bool(fields.get("system", False)),
        "products": list(fields.get("products") or []),
        "tier": fields.get("tier", DEFAULT_TIER),
        "mandate": fields.get("mandate", DEFAULT_MANDATE),
        "tools": list(fields.get("tools") or []),
        "integrations": list(fields.get("integrations") or []),
        "skills": list(fields.get("skills") or []),
        "output_surface": str(fields.get("output_surface") or ""),
        "spoken": str(fields.get("spoken") or ""),
        "ceiling": str(fields.get("ceiling") or ""),
    }


def _stamped(env: dict[str, Any], *, created: str | None) -> dict[str, Any]:
    out = dict(env)
    out["schema_version"] = envelope.EXT_SCHEMA
    now = utcnow()
    out["created"] = created or now
    out["updated"] = now
    return out


# ── CRUD ─────────────────────────────────────────────────────────────────

def _retry_unresolved_agents() -> None:
    """A task `BLOCKED` on a role that didn't resolve gets one more look,
    now that the roster just changed. A `delete` can only ever make things
    worse, not better, so calling this after one too is harmless, not
    wrong — simpler than special-casing it out."""
    from .. import workers as workers_mod

    pool = workers_mod.current()
    if pool is not None:
        pool.retry_unresolved_agents()


def create_agent(fields: dict[str, Any], *, writer, actor: str) -> dict[str, Any]:
    """`fields`: `name` (required), `use_when`, `slug` (optional — derived
    from `name` when absent), `tier`, `mandate`, `tools`, `integrations`,
    `skills`, `output_surface`, `spoken`, `body`, `enabled`, `system`,
    `products`. Returns the created row plus `warnings` — non-fatal notes
    from the unknown-reference and body-length checks."""
    name = str(fields.get("name") or "").strip()
    if not name:
        raise HandlerError("invalid", "name: required")

    slug = fields.get("slug") or ""
    existing_slugs = {str(r.get("slug")) for r in list_agents()}
    if slug:
        if not envelope.SLUG_RE.match(slug):
            raise HandlerError(
                "invalid",
                f"slug: {slug!r} must be lowercase letters, digits and "
                f"hyphens, at most {envelope.SLUG_MAX} characters")
    else:
        slug = envelope.new_slug(name, existing_slugs)

    collision = _collision(name, slug)
    if collision:
        raise HandlerError(
            "conflict",
            f"an agent named {name!r} or slugged {slug!r} already exists "
            f"({collision}) — agent names are unique case-insensitively")

    body = str(fields.get("body") or "")
    env = _new_envelope(fields, slug, name)

    area_problems, warnings = _validate_area_fields(env, body)
    stamped = _stamped(env, created=None)
    problems = envelope.validate_common(stamped) + area_problems
    if problems:
        raise HandlerError("invalid", "; ".join(problems))

    text = envelope.render(stamped, body, "md")
    writer.write_sync([(_rel_path(slug), text)], actor=actor,
                      reason="agent: create", summary=f"agent: create {slug}")
    _retry_unresolved_agents()
    row = get_agent(slug)
    assert row is not None
    row["warnings"] = warnings
    return row


def update_agent(slug: str, patch: dict[str, Any], *, writer, actor: str) -> dict[str, Any]:
    """Merges `patch` over the stored envelope and body. `patch` may carry
    any area or common field plus `body`; a `system: true` item refuses a
    patch that names any of `LOCKED_ON_SYSTEM` (AG-6), and a `slug` in the
    patch is always refused, on any agent — it is the item's identity."""
    raw = _read_raw(slug)
    if raw is None:
        raise HandlerError("not_found", f"no agent:{slug}")
    env, body = raw

    if "slug" in patch and str(patch["slug"]) != slug:
        raise HandlerError(
            "invalid", "slug: cannot be changed once created — it is the "
            "item's identity")

    if env.get("system") is True:
        locked_hit = [f for f in LOCKED_ON_SYSTEM if f in patch and f != "slug"]
        if locked_hit:
            raise HandlerError(
                "invalid",
                f"{', '.join(locked_hit)}: this is one of Ginu's own agents "
                f"— only name, spoken and the body may be edited (AG-6)")

    new_env = dict(env)
    for key, value in patch.items():
        if key in ("body", "slug", "kind", "schema_version", "created", "updated"):
            continue
        new_env[key] = value
    new_body = patch.get("body", body)

    if "name" in patch or "slug" in patch:
        collision = _collision(str(new_env.get("name") or ""), slug, exclude_slug=slug)
        if collision:
            raise HandlerError(
                "conflict",
                f"an agent named {new_env.get('name')!r} already exists "
                f"({collision}) — agent names are unique case-insensitively")

    area_problems, warnings = _validate_area_fields(new_env, new_body)
    stamped = _stamped(new_env, created=env.get("created"))
    problems = envelope.validate_common(stamped) + area_problems
    if problems:
        raise HandlerError("invalid", "; ".join(problems))

    text = envelope.render(stamped, new_body, "md")
    writer.write_sync([(_rel_path(slug), text)], actor=actor,
                      reason="agent: update", summary=f"agent: update {slug}")
    _retry_unresolved_agents()
    row = get_agent(slug)
    assert row is not None
    row["warnings"] = warnings
    return row


def validate_edit(text: str, *, slug: str, previous_text: str | None) -> list[str]:
    """B3: the raw-file counterpart to `update_agent`'s checks, for a body
    review's "edit ›" — which hands back a whole edited file, not a patch.
    `slug` is the identity the file was opened under (its own name on
    disk), checked the same way `update_agent` refuses a `slug` in the
    patch outright, on any agent — it is never editable, system or not.
    The rest of the AG-6 system lock is checked by diffing the edited
    envelope against `previous_text` (the file as it stood when the
    review opened) rather than against a patch dict — a field's value
    differing from that snapshot is what "named in the patch" means when
    there is no patch. `previous_text=None` (nothing to compare, e.g. a
    brand new file) skips that comparison; everything else still runs.
    Returns problem strings, empty when the edit may commit."""
    try:
        env, body = envelope.split(text, "md")
    except envelope.EnvelopeRefused as e:
        return [str(e)]

    area_problems, _warnings = _validate_area_fields(env, body)
    problems = envelope.validate_common(env) + area_problems

    if str(env.get("slug") or "") != slug:
        problems.append(
            "slug: cannot be changed once created — it is the item's identity")

    if previous_text is not None:
        try:
            prev_env, _prev_body = envelope.split(previous_text, "md")
        except envelope.EnvelopeRefused:
            prev_env = {}
        if prev_env.get("system") is True:
            locked_hit = [f for f in LOCKED_ON_SYSTEM
                         if f != "slug" and env.get(f) != prev_env.get(f)]
            if locked_hit:
                problems.append(
                    f"{', '.join(locked_hit)}: this is one of Ginu's own "
                    f"agents — only name, spoken and the body may be "
                    f"edited (AG-6)")

    return problems


def delete_agent(slug: str, *, writer, actor: str) -> None:
    raw = _read_raw(slug)
    if raw is None:
        raise HandlerError("not_found", f"no agent:{slug}")
    env, _body = raw
    if env.get("system") is True:
        raise HandlerError(
            "invalid",
            f"agent:{slug} is one of Ginu's own agents and cannot be "
            f"deleted (AG-6)")
    writer.write_sync([(_rel_path(slug), None)], actor=actor,
                      reason="agent: delete", summary=f"agent: delete {slug}")
    last_used.clear(KIND, slug)
    # Its model override goes with it, so a new agent that reuses the slug
    # never inherits a choice made for a different one (0035).
    from .. import agent_models
    agent_models.clear(slug)
    _retry_unresolved_agents()


# ── the six system agents (task 10) ──────────────────────────────────────

def ensure_system_agents(definitions: list[dict[str, Any]], *,
                         vault_path: Path | None = None) -> list[str]:
    """Write any of `definitions` that has no file yet; returns the vault
    paths written, oldest-first, or `[]` when all six were already there.

    The one exception to "every write goes through `VaultWriter`" in this
    module, and it is deliberate: this runs while the vault skeleton is
    being laid down — before there is a writer, an index or a commit to
    join — and again at startup to backfill a vault created before the
    Agents area existed. The caller owns the commit, exactly as the rest of
    the skeleton does (`vori/storage/vault.py`). Nothing is ever
    overwritten: a file that exists is the user's, renames and all.

    Definitions come from `vori.roles.system_agent_seeds()`; the argument
    is passed in rather than imported so the spine's table stays in
    `roles.py` and this module keeps no opinion about what the six are.
    """
    root = vault_path or storage_paths.vault()
    written: list[str] = []
    for fields in definitions:
        slug = str(fields.get("slug") or "")
        if not envelope.SLUG_RE.match(slug):
            raise HandlerError("invalid", f"slug: {slug!r} is not a slug")
        rel = _rel_path(slug)
        path = root / rel
        if path.exists():
            continue
        body = str(fields.get("body") or "")
        env = _new_envelope(fields, slug, str(fields.get("name") or ""))
        stamped = _stamped(env, created=None)
        # Provenance: these ship with vori, so a later rename or body edit
        # reads as `modified` on the Agents screen rather than as nothing.
        # `hash_pair` excludes `source`, so hashing before attaching it is
        # the same hash `is_modified` recomputes afterwards.
        stamped["source"] = {
            "kind": "vori",
            "origin_hash": envelope.hash_pair(stamped, body),
            "origin_schema": envelope.EXT_SCHEMA,
            "installed_at": stamped["updated"],
        }
        problems = (envelope.validate_common(stamped)
                    + _validate_area_fields(stamped, body)[0])
        if problems:
            raise HandlerError("invalid", "; ".join(problems))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(envelope.render(stamped, body, "md"), encoding="utf-8")
        written.append(rel)
    return written


# ── registration: task 5's index, task 4's façade ───────────────────────

def rows() -> list[dict[str, Any]]:
    """`ext_index.register_kind`'s callback — every field `index.py` reads
    (`kind, slug, name, use_when, enabled, system, products`) plus the rest,
    carried through untouched."""
    return list_agents()


def _facade_row(row: dict[str, Any]) -> dict[str, Any]:
    out = {k: row.get(k) for k in REQUIRED_ROW_KEYS}
    out["tier"] = row.get("tier", DEFAULT_TIER)
    out["mandate"] = row.get("mandate", DEFAULT_MANDATE)
    out["spoken"] = row.get("spoken", "")
    # permission modes §3.2: a user agent's ceiling, "" = its mandate default
    out["ceiling"] = row.get("ceiling", "") or ""
    return out


def view() -> dict[str, Any]:
    """The façade's `view()` contribution (task 4): `extensions.agents` and
    this area's slice of `extensions.counts`."""
    facade_rows = [_facade_row(r) for r in list_agents()]
    return {"extensions": {"agents": facade_rows, "counts": {"agent": len(facade_rows)}}}


def register() -> None:
    """Wire this area into the shared index and the façade. Not called at
    import — a module importing `agents` for its CRUD functions (a test,
    say) must not have a side effect on either shared registry. Whoever
    assembles a session's extension areas calls this once, the same way
    `vori/session.py` already calls `ext_verbs.register(reg)`.

    `ext agent create|edit|body-edit|delete|enable|disable|install` is task
    12's `agent_verbs`, wired onto the socket by `verbs.py`'s
    `_agent_action` — advertised now that it is actually reachable. Before
    that this area had screen acts (`agent_propose`/`agent_create`/
    `agent_delete`/`agent_body_edit`) and no spoken door at all.

    The names come from `verbs.AGENT_SUBS` rather than a second literal
    list, so the grammar cannot drift from the dispatch: advertising a
    verb before it is wired is a verb the model will call and fail.
    """
    from .verbs import AGENT_SUBS

    ext_index.register_kind(KIND, rows, actions=AGENT_SUBS)
    register_area("agents", view)
