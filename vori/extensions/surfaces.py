"""The Surfaces area module (Extensions design §3.6.2, implementation task
19 `surfacedef`).

A surface is `extensions/surfaces/<slug>.yaml`: the envelope (task 1) plus
four area fields, all top-level keys — a `.yaml` item has no body
(`envelope.render`'s `.yaml` branch refuses a non-empty one), so nothing
here is markdown:

| field | what it is |
|---|---|
| `inputs` | the declared data shape: a map of field name to `{type, of, required, description}` |
| `template` | the HTML, as a block scalar |
| `styles` | the CSS, as a block scalar |
| `sample` | data satisfying `inputs` — hand-authored here; real generation is task 23 |
| `notes` | optional prose |

CRUD (`create/get/update/delete/list`) through `VaultWriter.write` (validate
→ stage → index → commit, rollback on failure, one commit per logical
change) — the same shape `vori/extensions/agents.py` uses. It holds no
state of its own: every read walks `extensions/surfaces/*.yaml` fresh, and
every write takes the caller's `VaultWriter` rather than owning one.

**No fill logic lives here.** The sandboxed Jinja2 engine that turns
`template` + pushed data into a document is task 20 (`surfacefill`).

**The save-time check does run here, and it is not implemented here.** The
mechanical reject-list over markup and CSS lives in `surfaces_check.py`
(task 21); `create`/`update` call `check(template, styles)` and refuse the
write when it returns anything. Two tiers, kept apart on purpose: this
module's own `_validate_area_fields` is envelope shape (`inputs` is a map
of specs, each naming a `type`), the checker's refusals are what would be
wrong on the screen or unsafe, and `surfaces_check.problems()` — advisory,
never blocking — is neither and is not consulted on a write.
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
from . import surfaces_check
from . import REQUIRED_ROW_KEYS, register_area

KIND = "surface"

#: What an area-only field defaults to when a fixture or a partial patch
#: omits it — used to fill out a row for `list()`/`get()`, never to decide
#: what a create/update actually persists.
_AREA_DEFAULTS: dict[str, Any] = {
    "inputs": {}, "template": "", "styles": "", "sample": {}, "notes": "",
}


# ── where the bytes live ─────────────────────────────────────────────────

def _dir() -> Path:
    return storage_paths.vault() / "extensions" / "surfaces"


def _rel_path(slug: str) -> str:
    return f"extensions/surfaces/{slug}.yaml"


def _abs_path(slug: str) -> Path:
    return storage_paths.vault() / _rel_path(slug)


def _files() -> list[Path]:
    d = _dir()
    if not d.is_dir():
        return []
    return sorted(p for p in d.glob("*.yaml") if p.is_file())


def _mtime(path: Path) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def _read_raw(slug: str) -> dict[str, Any] | None:
    """The envelope for one surface's file, or `None` — missing, or
    unreadable (a broken or newer-format file), both read the same to a
    caller deciding whether the surface exists."""
    p = _abs_path(slug)
    if not p.is_file():
        return None
    try:
        env, _body = envelope.read(p)
    except (envelope.EnvelopeRefused, OSError):
        return None
    return env


# ── reading ──────────────────────────────────────────────────────────────

def _row(env: dict[str, Any], path: Path) -> dict[str, Any]:
    """One surface as every screen and the shared index read it: the full
    envelope and the derived facts (§2.2, §2.9). A `.yaml` item has no
    body, so `modified` compares the envelope against an empty body —
    exactly what `envelope.write` hashed it against when there was one."""
    row = dict(env)
    row["kind"] = KIND
    row.setdefault("enabled", True)
    row.setdefault("system", False)
    row.setdefault("products", [])
    row.setdefault("source", None)
    row.setdefault("auto_update", "inherit")
    row["modified"] = envelope.is_modified(env, "")
    row["update_available"] = False  # no update machinery yet (task 44+)
    row["updated_at"] = _mtime(path)
    row["last_used_at"] = last_used.get(KIND, str(row.get("slug") or ""))
    for field, default in _AREA_DEFAULTS.items():
        row.setdefault(field, dict(default) if isinstance(default, dict) else default)
    return row


def list_surfaces() -> list[dict[str, Any]]:
    """Every surface on disk, in slug order. A file that fails to read (a
    hand-broken or newer-format item) is skipped rather than taking the
    whole list down — `ext.read` on that one slug still surfaces why."""
    out: list[dict[str, Any]] = []
    for p in _files():
        try:
            env, _body = envelope.read(p)
        except (envelope.EnvelopeRefused, OSError):
            continue
        out.append(_row(env, p))
    return out


def get_surface(slug: str) -> dict[str, Any] | None:
    env = _read_raw(slug)
    if env is None:
        return None
    return _row(env, _abs_path(slug))


# ── validation ───────────────────────────────────────────────────────────

def _slug_collision(slug: str, *, exclude_slug: str = "") -> bool:
    return any(str(r.get("slug")) == slug for r in list_surfaces()
               if str(r.get("slug")) != exclude_slug)


def _validate_inputs(inputs: Any) -> list[str]:
    """`inputs` (SU-5): a map of field name to `{type, of, required,
    description}`. Only the shape that later tasks depend on is checked
    here — a spec that is not a map, and a spec with no `type` — because a
    missing `inputs` type is a validation problem this task owns, not the
    save-time mechanical scan task 21 builds (that distinction is the
    task's own words)."""
    problems: list[str] = []
    if not isinstance(inputs, dict):
        return ["inputs: must be a map of field name to {type, of, required, description}"]
    for name, spec in inputs.items():
        if not isinstance(name, str) or not name:
            problems.append(f"inputs: {name!r} is not a valid field name")
            continue
        if not isinstance(spec, dict):
            problems.append(f"inputs.{name}: must be a map of type, of, required, description")
            continue
        field_type = spec.get("type")
        if not isinstance(field_type, str) or not field_type:
            problems.append(f"inputs.{name}: type is required")
        if "required" in spec and not isinstance(spec["required"], bool):
            problems.append(f"inputs.{name}.required: must be true or false")
        if "description" in spec and not isinstance(spec["description"], str):
            problems.append(f"inputs.{name}.description: must be text")
    return problems


def _validate_area_fields(env: dict[str, Any]) -> list[str]:
    """Area-specific problems (refuse the write). No warnings tier here —
    unlike agents' unknown-reference degrade, every field a surface names
    is checked against its own shape alone, nothing else needs to exist
    yet for that check to be meaningful."""
    problems: list[str] = []

    problems.extend(_validate_inputs(env.get("inputs", {})))

    for field in ("template", "styles", "notes"):
        val = env.get(field, "")
        if not isinstance(val, str):
            problems.append(f"{field}: must be text")

    sample = env.get("sample", {})
    if not isinstance(sample, dict):
        problems.append("sample: must be a map of field name to value")

    return problems


def _refusals(env: dict[str, Any]) -> list[str]:
    """Task 21's mechanical scan over the markup and the CSS, as sentences.
    Every one of them blocks the write — there is no warning tier in
    `check()`, and this module does not invent one.

    Run only once the shape checks pass: the checker takes two strings, and
    handing it a template that is a number would be a crash where the shape
    check already has the honest message.
    """
    template = env.get("template", "")
    styles = env.get("styles", "")
    if not isinstance(template, str) or not isinstance(styles, str):
        return []
    return [str(r) for r in surfaces_check.check(template, styles)]


def _stamped(env: dict[str, Any], *, created: str | None) -> dict[str, Any]:
    out = dict(env)
    out["schema_version"] = envelope.EXT_SCHEMA
    now = utcnow()
    out["created"] = created or now
    out["updated"] = now
    return out


# ── CRUD ─────────────────────────────────────────────────────────────────

def create_surface(fields: dict[str, Any], *, writer, actor: str) -> dict[str, Any]:
    """`fields`: `name` (required), `use_when`, `slug` (optional — derived
    from `name` when absent), `inputs`, `template`, `styles`, `sample`,
    `notes`, `enabled`, `system`, `products`. Returns the created row."""
    name = str(fields.get("name") or "").strip()
    if not name:
        raise HandlerError("invalid", "name: required")

    slug = fields.get("slug") or ""
    existing_slugs = {str(r.get("slug")) for r in list_surfaces()}
    if slug:
        if not envelope.SLUG_RE.match(slug):
            raise HandlerError(
                "invalid",
                f"slug: {slug!r} must be lowercase letters, digits and "
                f"hyphens, at most {envelope.SLUG_MAX} characters")
        if slug in existing_slugs:
            raise HandlerError(
                "conflict", f"a surface slugged {slug!r} already exists")
    else:
        slug = envelope.new_slug(name, existing_slugs)

    env: dict[str, Any] = {
        "kind": KIND,
        "slug": slug,
        "name": name,
        "use_when": str(fields.get("use_when") or ""),
        "enabled": bool(fields.get("enabled", True)),
        "system": bool(fields.get("system", False)),
        "products": list(fields.get("products") or []),
        "inputs": fields.get("inputs") if fields.get("inputs") is not None else {},
        "template": fields.get("template") if fields.get("template") is not None else "",
        "styles": fields.get("styles") if fields.get("styles") is not None else "",
        "sample": fields.get("sample") if fields.get("sample") is not None else {},
        "notes": fields.get("notes") if fields.get("notes") is not None else "",
    }

    area_problems = _validate_area_fields(env)
    stamped = _stamped(env, created=None)
    problems = envelope.validate_common(stamped) + area_problems
    if not problems:
        problems = _refusals(env)
    if problems:
        raise HandlerError("invalid", "; ".join(problems))

    text = envelope.render(stamped, "", "yaml")
    writer.write_sync([(_rel_path(slug), text)], actor=actor,
                      reason="surface: create", summary=f"surface: create {slug}")
    row = get_surface(slug)
    assert row is not None
    return row


def update_surface(slug: str, patch: dict[str, Any], *, writer, actor: str) -> dict[str, Any]:
    """Merges `patch` over the stored envelope. `slug` in the patch is
    always refused — it is the item's identity, encoded in the path."""
    env = _read_raw(slug)
    if env is None:
        raise HandlerError("not_found", f"no surface:{slug}")

    if "slug" in patch and str(patch["slug"]) != slug:
        raise HandlerError(
            "invalid", "slug: cannot be changed once created — it is the "
            "item's identity")

    new_env = dict(env)
    for key, value in patch.items():
        if key in ("slug", "kind", "schema_version", "created", "updated"):
            continue
        new_env[key] = value

    if "name" in patch:
        new_name = str(new_env.get("name") or "").strip()
        if not new_name:
            raise HandlerError("invalid", "name: required")

    area_problems = _validate_area_fields(new_env)
    stamped = _stamped(new_env, created=env.get("created"))
    problems = envelope.validate_common(stamped) + area_problems
    if not problems:
        # The merged envelope, not the patch: a patch that changes only the
        # CSS still has to be checked against the template it will sit with.
        problems = _refusals(new_env)
    if problems:
        raise HandlerError("invalid", "; ".join(problems))

    text = envelope.render(stamped, "", "yaml")
    writer.write_sync([(_rel_path(slug), text)], actor=actor,
                      reason="surface: update", summary=f"surface: update {slug}")
    row = get_surface(slug)
    assert row is not None
    return row


def delete_surface(slug: str, *, writer, actor: str) -> None:
    env = _read_raw(slug)
    if env is None:
        raise HandlerError("not_found", f"no surface:{slug}")
    writer.write_sync([(_rel_path(slug), None)], actor=actor,
                      reason="surface: delete", summary=f"surface: delete {slug}")
    last_used.clear(KIND, slug)


# ── registration: task 5's index, task 4's façade ───────────────────────

def _input_names(row: dict[str, Any]) -> list[str]:
    inputs = row.get("inputs")
    return list(inputs.keys()) if isinstance(inputs, dict) else []


def rows() -> list[dict[str, Any]]:
    """`ext_index.register_kind`'s callback — every field `index.py` reads
    (`kind, slug, name, use_when, enabled, system, products`), plus a
    surface's `inputs` collapsed to the list of field names `index.py`'s
    row line expects (§2.4.1's index costs a name and a use-when line, not
    the schema). The full `{type, of, required, description}` map is still
    on disk and reachable through `get_surface()` or `ext.read`, which
    re-parses the file directly rather than going through this row."""
    out: list[dict[str, Any]] = []
    for row in list_surfaces():
        r = dict(row)
        r["inputs"] = _input_names(row)
        out.append(r)
    return out


def _mobile_fit_problems(row: dict[str, Any]) -> list[str]:
    """`surfaces_host.mobile_problems`, run against this surface's own
    `sample` — the advisory, list-time use of the push-time-authoritative
    check, which that module's own docstring names as "task 23/24's call
    to make, not this module's." Task 24 (`surfaceui`) makes it here, for
    the Surfaces list's phone glyph.

    Lazily imported: `surfaces_fill`/`surfaces_host` sit above this module
    (`surfaces_host` imports `surfaces`), so a top-level import here would
    cycle. A fill that raises costs nothing — an advisory read must never
    take the list down over a broken template task 21 would refuse anyway.
    """
    from . import surfaces_fill
    from . import surfaces_host
    try:
        filled = surfaces_fill.fill(row, row.get("sample") or {})
        if not filled.strip():
            return []
        doc = surfaces_host.document(row, filled)
    except Exception:
        return []
    return surfaces_host.mobile_problems(doc)


def _facade_row(row: dict[str, Any]) -> dict[str, Any]:
    out = {k: row.get(k) for k in REQUIRED_ROW_KEYS}
    out["inputs"] = _input_names(row)
    # `problems()` (task 21, advisory — never blocking) plus the mobile-fit
    # check against the sample: the Surfaces list's warning triangle reads
    # `problems`, its phone glyph reads `phone_fit`.
    mobile = _mobile_fit_problems(row)
    out["problems"] = list(surfaces_check.problems(row)) + mobile
    out["phone_fit"] = not mobile
    return out


def view() -> dict[str, Any]:
    """The façade's `view()` contribution (task 4): `extensions.surfaces`
    and this area's slice of `extensions.counts`."""
    facade_rows = [_facade_row(r) for r in list_surfaces()]
    return {"extensions": {"surfaces": facade_rows, "counts": {"surface": len(facade_rows)}}}


def ensure_seeded_example(vault_path: Path | None = None) -> list[str]:
    """Write `extensions/surfaces/ticket-report.yaml` if no surface with that
    slug exists yet, and return the vault paths written (`[]` when it already
    existed).

    A simple, genuinely useful seed example: a surface for displaying ticket/issue
    information. Demonstrates a for-loop template and conditional rendering.
    Disabled by default so the user must enable it to learn what happens.
    """
    root = vault_path or storage_paths.vault()
    slug = "ticket-report"
    rel = _rel_path(slug)
    path = root / rel
    if path.exists():
        return []

    env: dict[str, Any] = {
        "kind": KIND,
        "slug": slug,
        "name": "Ticket report",
        "use_when": "Display a ticket or issue with summary and details",
        "enabled": False,
        "system": False,
        "products": [],
        "inputs": {
            "id": {"type": "string", "required": True, "description": "Ticket ID"},
            "title": {"type": "string", "required": True, "description": "Ticket title"},
            "status": {"type": "string", "required": True, "description": "Current status"},
            "priority": {"type": "string", "required": False, "description": "Priority level"},
        },
        "template": """<div class="ticket">
  <h2>{{ id }}: {{ title }}</h2>
  <p><strong>Status:</strong> {{ status }}</p>
  {% if priority %}
  <p><strong>Priority:</strong> {{ priority }}</p>
  {% endif %}
</div>""",
        "styles": """
.ticket {
  border: 1px solid var(--edge);
  border-radius: 4px;
  padding: 1rem;
  margin: 0.5rem 0;
}
.ticket h2 {
  margin: 0 0 0.5rem 0;
}
.ticket p {
  margin: 0.25rem 0;
}
""",
        "sample": {
            "id": "ISSUE-123",
            "title": "Add support for templates",
            "status": "in progress",
            "priority": "high",
        },
        "notes": "A simple ticket display template. Customize the HTML and styles to match your needs.",
    }

    stamped = _stamped(env, created=None)
    stamped["source"] = {
        "kind": "vori",
        "origin_hash": envelope.hash_pair(stamped, ""),
        "origin_schema": envelope.EXT_SCHEMA,
        "installed_at": stamped["updated"],
    }
    problems = envelope.validate_common(stamped) + _validate_area_fields(env)
    if problems:
        raise HandlerError("invalid", "; ".join(problems))

    text = envelope.render(stamped, "", "yaml")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return [rel]


def register() -> None:
    """Wire this area into the shared index and the façade. Not called at
    import — a module importing `surfaces` for its CRUD functions (a test,
    say) must not have a side effect on either shared registry.

    `ext surface create|edit|delete|enable|disable` is task 23's
    `SurfaceVerbs`, wired to this socket by task 24 (`verbs.py`'s
    `on_ext`) — advertised here now that it is actually reachable.
    """
    ext_index.register_kind(
        KIND, rows, actions=("create", "edit", "delete", "enable", "disable"))
    register_area("surfaces", view)
