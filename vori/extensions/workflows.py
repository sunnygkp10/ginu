"""The Workflows area module — the definition half (Extensions design
§3.5, implementation task 55 `workflowdef`).

A workflow is `extensions/workflows/<slug>.yaml`: the envelope (task 1)
plus this area's own fields, all top-level keys — a `.yaml` item has no
body.

| field | what it is |
|---|---|
| `description` | free prose, longer than `use_when` |
| `inputs` | list of `{name, description, type, required, default, ask}` (WF-17) — what vori asks for when missing |
| `outputs` | list of `{name, description, type}` — what a run declares at the end |
| `vars` | list of `{name, description, type, default}` — **definitions only** |
| `trigger` | one entry point or none — the workflow's *declaration* |
| `settings` | `{timeout_s, concurrency: {max, on_busy}, on_error: {route}, retain_runs, max_step_runs}` |
| `start` | the id of the step to run first |
| `steps` | list of step maps (`{id, kind, ...}`) — a step whose `kind` is not one of the ten is refused by name; see `_validate_steps` |

**No draft/publish** (decision 10a): the file is the truth, git is the
history, and a run records the `def_hash` it ran (a later task). What
decision 10a substitutes for a draft state is two guards. This module
owns the first: **`enabled` is forced to `false` on every create** — not
read from `fields` at all, the same way a system trigger's own `system`
field is set here rather than accepted from a caller
(`triggers.py:544-551`). A caller handing over `enabled: true` at create
time is silently not honoured, because the second guard — save-time
validation re-run on every flip to `true` — is task 56
(`workflowvalidate`) and does not exist yet; honouring the flag now would
let an unvalidated workflow start disabled-in-name-only. `update_workflow`
does not re-apply this guard: task 56 is where enabling gets gated, not
here.

**Vars live twice, on purpose, and never in the same place.** This module
persists only the *definition* — `name`, `description`, `type`, `default`
— to the vault file. A var's *live* value belongs to the machine that ran
the workflow, at `~/.vori/workflows/vars/<slug>.json`
(`vori/storage/paths.py:workflow_vars_json`), and nothing in this module
ever opens that path — the boundary is enforced by this module simply
having no function that could write there, not by a flag someone could
flip.

**A step's `kind` must be one of the ten, and there is one list of the
ten** — `workflow_validate.STEP_KINDS` (WF-11, closed). A `create`/
`update` naming anything else is refused by name; accepting one and
silently dropping it would be a worse lie than refusing it outright. The
module that owns a kind registers its *semantics* through
`register_step_kind`, which is a door onto `workflow_validate`'s registry
rather than a second table here — a kind with nothing registered is still
legal, and still has to carry the fields it cannot run without. `start`,
when given, must name a step actually present in `steps`.

CRUD (`create/get/update/delete/list`) through `VaultWriter.write` — the
same shape `vori/extensions/surfaces.py` and `vori/extensions/triggers.py`
use. It holds no state of its own: every read walks
`extensions/workflows/*.yaml` fresh, and every write takes the caller's
`VaultWriter` rather than owning one.
"""
from __future__ import annotations

import os
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import Any

from ..state.registry import HandlerError
from ..storage import paths as storage_paths
from ..storage.schema import utcnow
from . import envelope
from . import index as ext_index
from . import last_used
from . import REQUIRED_ROW_KEYS, register_area

KIND = "workflow"

#: `settings.concurrency.on_busy` (§3.5.1) — a scheduled workflow that
#: stacks on itself is the failure every product ships without noticing.
ON_BUSY_VALUES: tuple[str, ...] = ("skip", "queue", "cancel_running")
DEFAULT_ON_BUSY = "skip"

#: `settings.on_error.route` (§3.5.1) — per-workflow, one route.
DEFAULT_ON_ERROR_ROUTE = "notify-and-stop"

#: What an area-only field defaults to when a fixture or a partial patch
#: omits it — used to fill out a row for `list()`/`get()`, never to decide
#: what a create/update actually persists.
_AREA_DEFAULTS: dict[str, Any] = {
    "description": "", "inputs": [], "outputs": [], "vars": [], "trigger": None,
    "settings": {}, "start": None, "steps": [],
}


# ── where the bytes live ─────────────────────────────────────────────────

def _dir() -> Path:
    return storage_paths.vault() / "extensions" / "workflows"


def _rel_path(slug: str) -> str:
    return f"extensions/workflows/{slug}.yaml"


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
    """The envelope for one workflow's file, or `None` — missing, or
    unreadable (a broken or newer-format file), both read the same to a
    caller deciding whether the workflow exists."""
    p = _abs_path(slug)
    if not p.is_file():
        return None
    try:
        env, _body = envelope.read(p)
    except (envelope.EnvelopeRefused, OSError):
        return None
    return env


def _default_copy(v: Any) -> Any:
    if isinstance(v, dict):
        return dict(v)
    if isinstance(v, list):
        return list(v)
    return v


# ── reading ──────────────────────────────────────────────────────────────

def _row(env: dict[str, Any], path: Path) -> dict[str, Any]:
    """One workflow as every screen and the shared index read it: the full
    envelope and the derived facts (§2.2, §2.9). `enabled` defaults to
    `False` when absent — not `True` the way every other area's row
    defaults — because a workflow with no `enabled` key at all can only be
    a hand-authored file predating this module, and decision 10a's guard
    is that a workflow is inert unless something explicitly turned it on."""
    row = dict(env)
    row["kind"] = KIND
    row.setdefault("enabled", False)
    row.setdefault("system", False)
    row.setdefault("products", [])
    row.setdefault("source", None)
    row.setdefault("auto_update", "inherit")
    row["modified"] = envelope.is_modified(env, "")
    row["update_available"] = False  # no update machinery yet (task 44+)
    row["updated_at"] = _mtime(path)
    row["last_used_at"] = last_used.get(KIND, str(row.get("slug") or ""))
    for field, default in _AREA_DEFAULTS.items():
        if field not in row:
            row[field] = _default_copy(default)
    return row


def list_workflows() -> list[dict[str, Any]]:
    """Every workflow on disk, in slug order. A file that fails to read (a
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


def get_workflow(slug: str) -> dict[str, Any] | None:
    env = _read_raw(slug)
    if env is None:
        return None
    return _row(env, _abs_path(slug))


# ── validation ───────────────────────────────────────────────────────────

def _is_str(v: Any) -> bool:
    return isinstance(v, str)


def _is_pos_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def _is_nonneg_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _validate_named_list(items: Any, label: str, *,
                         extra_bool: tuple[str, ...] = (),
                         extra_text: tuple[str, ...] = ()) -> list[str]:
    """The shape `inputs`/`outputs`/`vars` share: a list of maps, each
    naming a unique `name` and a `type`. A `default` value, when present,
    is carried through unchecked — it is not validated against `type`
    here, the same way a surface's `sample` is hand-authored trust
    (`surfaces.py`'s own docstring, §"No fill logic lives here")."""
    problems: list[str] = []
    if not isinstance(items, list):
        return [f"{label}: must be a list of {{name, description, type, ...}}"]
    seen: set[str] = set()
    for i, item in enumerate(items):
        where = f"{label}[{i}]"
        if not isinstance(item, dict):
            problems.append(f"{where}: must be a map")
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            problems.append(f"{where}.name: required")
        elif name in seen:
            problems.append(f"{label}: duplicate name {name!r}")
        else:
            seen.add(name)
        field_type = item.get("type")
        if not isinstance(field_type, str) or not field_type:
            problems.append(f"{where}.type: required")
        if "description" in item and not isinstance(item["description"], str):
            problems.append(f"{where}.description: must be text")
        for f in extra_bool:
            if f in item and not isinstance(item[f], bool):
                problems.append(f"{where}.{f}: must be true or false")
        for f in extra_text:
            if f in item and not isinstance(item[f], str):
                problems.append(f"{where}.{f}: must be text")
    return problems


def _validate_inputs(inputs: Any) -> list[str]:
    return _validate_named_list(inputs, "inputs", extra_bool=("required",),
                                extra_text=("ask",))


def _validate_outputs(outputs: Any) -> list[str]:
    return _validate_named_list(outputs, "outputs")


def _validate_vars(vars_: Any) -> list[str]:
    return _validate_named_list(vars_, "vars")


def _validate_trigger(trigger: Any) -> list[str]:
    """One entry point or none (WF-14). This module checks only that a
    given `trigger` names a kind — the deeper cross-checks (WF-25: a
    trigger entry point with a required input lacking a default is
    refused) are task 56's validation pass, not this one."""
    if trigger is None:
        return []
    if not isinstance(trigger, dict):
        return ["trigger: must be a map naming what makes this workflow's "
                "declared entry point fire, or null for none"]
    kind = trigger.get("kind")
    if not isinstance(kind, str) or not kind:
        return ["trigger.kind: required"]
    return []


def _validate_settings(settings: Any) -> list[str]:
    if not isinstance(settings, dict):
        return ["settings: must be a map"]
    problems: list[str] = []
    if "timeout_s" in settings and settings["timeout_s"] is not None \
            and not _is_pos_int(settings["timeout_s"]):
        problems.append("settings.timeout_s: must be a positive whole number of seconds")

    concurrency = settings.get("concurrency")
    if concurrency is not None:
        if not isinstance(concurrency, dict):
            problems.append("settings.concurrency: must be a map")
        else:
            if "max" in concurrency and not _is_pos_int(concurrency["max"]):
                problems.append("settings.concurrency.max: must be a positive whole number")
            on_busy = concurrency.get("on_busy", DEFAULT_ON_BUSY)
            if on_busy not in ON_BUSY_VALUES:
                problems.append(
                    f"settings.concurrency.on_busy: {on_busy!r} must be one of "
                    f"{', '.join(ON_BUSY_VALUES)}")

    on_error = settings.get("on_error")
    if on_error is not None:
        if not isinstance(on_error, dict):
            problems.append("settings.on_error: must be a map")
        elif "route" in on_error and not (_is_str(on_error["route"]) and on_error["route"]):
            problems.append("settings.on_error.route: must be text")

    if "retain_runs" in settings and settings["retain_runs"] is not None \
            and not _is_nonneg_int(settings["retain_runs"]):
        problems.append("settings.retain_runs: must be a whole number, zero or more")
    if "max_step_runs" in settings and settings["max_step_runs"] is not None \
            and not _is_pos_int(settings["max_step_runs"]):
        problems.append("settings.max_step_runs: must be a positive whole number")
    return problems


def _settings_with_defaults(settings: Any) -> dict[str, Any]:
    """Fill `concurrency.on_busy` and `on_error.route` with §3.5.1's stated
    defaults when the caller left them out, so a stored workflow always
    shows a real value rather than one a reader has to know from memory.
    Anything else is passed through as given — `_validate_settings` is
    what refuses a bad shape, not this."""
    src = settings if isinstance(settings, dict) else {}
    out: dict[str, Any] = dict(src)
    concurrency = dict(src["concurrency"]) if isinstance(src.get("concurrency"), dict) else {}
    concurrency.setdefault("on_busy", DEFAULT_ON_BUSY)
    out["concurrency"] = concurrency
    on_error = dict(src["on_error"]) if isinstance(src.get("on_error"), dict) else {}
    on_error.setdefault("route", DEFAULT_ON_ERROR_ROUTE)
    out["on_error"] = on_error
    return out


def _validate_area_fields(env: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    problems.extend(_validate_inputs(env.get("inputs", [])))
    problems.extend(_validate_outputs(env.get("outputs", [])))
    problems.extend(_validate_vars(env.get("vars", [])))
    problems.extend(_validate_trigger(env.get("trigger")))
    problems.extend(_validate_settings(env.get("settings", {})))
    problems.extend(_validate_steps(env))
    if not isinstance(env.get("description", ""), str):
        problems.append("description: must be text")
    return problems


_StepValidator = Callable[..., list[str]]


def register_step_kind(kind: str, validate_fn: _StepValidator) -> None:
    """This module's door onto the one step-kind registry, which lives in
    `workflow_validate`. **There is no second table here.**

    There used to be, and the two disagreed: this one decided whether a
    kind *existed at all* ("`agent` is not built yet"), while
    `workflow_validate` already held the closed set of ten and their
    required fields. A workflow made of two perfectly ordinary steps was
    refused by the first while the second thought it fine. The ten kinds
    are closed (WF-11), so existence is `workflow_validate.STEP_KINDS` and
    nothing else; what a module registers is *semantics on top* of a kind
    that already exists.
    `validate_fn(step, *, where: str) -> list[str]`. `where` is this
    step's own `"steps[i] (id)"` label — the same shape
    `_validate_named_list` already uses for `inputs`/`outputs`/`vars` —
    so a validator can prefix its own field-level problems with it
    (`f"{where}.run: required"`) the same way every other area validator
    in this file does. It is a *label a validator may use*, not a prefix
    `_validate_steps` applies for it: a problem that is already a
    complete, addressed-to-the user sentence — a save-time refusal a design
    section gives exact wording for, say — is returned exactly as given,
    unprefixed, because rewrapping it would break the "exactly that
    sentence" contract those refusals are written to keep.

    The adapter below is what reconciles that keyword-`where`,
    problems-only shape with the registry's positional
    `(step, where) -> (problems, warnings)` one. `functools.wraps` is not
    decoration here: it carries the wrapped function's identity across, so
    the registry can tell a re-registration from a second, different
    check (`workflow_validate._identity_of`).
    """
    from . import workflow_validate

    @wraps(validate_fn)
    def _adapt(step: dict[str, Any], where: str) -> tuple[list[str], list[str]]:
        return list(validate_fn(step, where=where)), []

    workflow_validate.register_step_kind(kind, _adapt)


def _article(word: str) -> str:
    """"a" or "an", agreeing with `word` — a refusal reaches the user
    verbatim, and "a agent step" reads as broken as any other typo."""
    return "an" if word[:1].lower() in "aeiou" else "a"


def _validate_steps(env: dict[str, Any]) -> list[str]:
    """Every step's own shape, on every write — enabled or not.

    Three layers, in the order a person would meet them: the kind has to
    be one of the ten (WF-11, refused by name — never silently dropped,
    never silently accepted, the same discipline `triggers.py`'s
    `_refuse_runtime_fields` uses for the runtime-state boundary); the
    fields that kind cannot run without have to be there; and whatever
    the module owning that kind registered has its say. All three read
    `workflow_validate`, so the write path and the enable gate cannot
    drift apart into two opinions about what a step is.

    Only `problems` from a registered validator are collected here.
    Warnings are cross-item references to things that do not exist *yet*,
    and those refuse an enable, not a save — `_gate` is where they bite.
    """
    from . import workflow_validate

    steps = env.get("steps")
    start = env.get("start")
    if steps in (None, []):
        if start not in (None, ""):
            return ["start: no steps exist yet for it to name"]
        return []
    if not isinstance(steps, list):
        return ["steps: must be a list of step maps"]

    problems: list[str] = []
    seen_ids: set[str] = set()
    for i, step in enumerate(steps):
        if not isinstance(step, dict):
            problems.append(f"steps[{i}]: must be a map")
            continue
        sid = step.get("id")
        where = f"steps[{i}]" + (f" ({sid})" if isinstance(sid, str) and sid else "")
        if not isinstance(sid, str) or not sid.strip():
            problems.append(f"{where}.id: required")
        elif sid in seen_ids:
            problems.append(f"steps: duplicate step id {sid!r}")
        else:
            seen_ids.add(sid)
        kind = step.get("kind")
        if not isinstance(kind, str) or not kind:
            problems.append(f"{where}.kind: required")
            continue
        if kind not in workflow_validate.STEP_KINDS:
            problems.append(
                f"{where}.kind: {kind!r} is not something a workflow can do "
                f"— the ten kinds are "
                f"{', '.join(workflow_validate.STEP_KINDS)}")
            continue
        for required in workflow_validate.required_fields(kind):
            if step.get(required) in (None, "", [], {}):
                problems.append(
                    f"{where}.{required}: required — {_article(kind)} {kind} "
                    f"step cannot run without one")
        for validate_fn in workflow_validate.step_validators(kind):
            step_problems, _warnings = validate_fn(step, where)
            problems.extend(step_problems)

    if start is not None and start != "" and start not in seen_ids:
        problems.append(f"start: {start!r} does not name a step in steps")
    return problems


def _gate(env: dict[str, Any]) -> None:
    """Task 56's pass, run on every write that gets this far (see
    `vori/extensions/workflow_validate.py`).

    **One rule: a write that would leave this workflow ON has to pass
    everything; a write that leaves it OFF is never refused by this
    check.** Both halves are load-bearing.

    A disabled workflow is inert, so nothing it gets wrong can happen to
    anybody, and two things depend on being able to save one anyway:
    creating by voice is an interview of one question at a time (§3.5.5),
    where a step naming the step you have not added yet is the normal
    state of every workflow halfway through being described; and **turning
    a broken workflow off must always work** — a switch that can jam in
    the on position is worse than anything validation prevents. Their
    problems are not swallowed, they are reported: `workflow_validate.
    report_for` is what the builder reads to render them inline on the
    offending node, which is the design's "an invalid graph is never
    silently unsaveable".

    The gate keys off the *resulting* state rather than off a false→true
    flip, so editing an already-on workflow into a broken shape is refused
    by the same check that refuses turning a broken one on, and a
    hand-written or pack-installed file arriving with `enabled: true` has
    to pass before this module will write it.

    Imported inside the function because `workflow_validate` reads
    workflows back through this module for its `subflow` walk.
    """
    if not env.get("enabled"):
        return
    steps = env.get("steps")
    if not steps:
        name = env.get("name") or env.get("slug") or "this workflow"
        raise HandlerError(
            "invalid", f"{name} can't be turned on yet: it has no steps yet")
    from . import workflow_validate

    workflow_validate.check_enable(env)


def _stamped(env: dict[str, Any], *, created: str | None) -> dict[str, Any]:
    out = dict(env)
    out["schema_version"] = envelope.EXT_SCHEMA
    now = utcnow()
    out["created"] = created or now
    out["updated"] = now
    return out


# ── CRUD ─────────────────────────────────────────────────────────────────

def create_workflow(fields: dict[str, Any], *, writer, actor: str,
                    source: dict[str, Any] | None = None) -> dict[str, Any]:
    """`fields`: `name` (required), `use_when`, `slug` (optional — derived
    from `name` when absent), `description`, `inputs`, `outputs`, `vars`,
    `trigger`, `settings`, `steps`, `start`, `enabled`, `system`,
    `products`. Returns the created row.

    `steps`/`start` are validated by `_validate_steps` like every other
    area field — a step naming a kind outside the closed ten is refused by
    name, not silently dropped.

    `enabled` is never read from `fields` (decision 10a) — every new
    workflow is created disabled, full stop; see the module docstring.

    `source` is provenance the CALLER of this function vouches for (an
    accepted proposal passes `{kind: "lane", …}`); it is never read from
    `fields`, so nothing a definition says about itself becomes its
    recorded origin."""
    name = str(fields.get("name") or "").strip()
    if not name:
        raise HandlerError("invalid", "name: required")

    slug = fields.get("slug") or ""
    existing_slugs = {str(r.get("slug")) for r in list_workflows()}
    if slug:
        if not envelope.SLUG_RE.match(slug):
            raise HandlerError(
                "invalid",
                f"slug: {slug!r} must be lowercase letters, digits and "
                f"hyphens, at most {envelope.SLUG_MAX} characters")
        if slug in existing_slugs:
            raise HandlerError(
                "conflict", f"a workflow slugged {slug!r} already exists")
    else:
        slug = envelope.new_slug(name, existing_slugs)

    env: dict[str, Any] = {
        "kind": KIND,
        "slug": slug,
        "name": name,
        "use_when": str(fields.get("use_when") or ""),
        "enabled": False,
        "system": bool(fields.get("system", False)),
        "products": list(fields.get("products") or []),
        "description": str(fields.get("description") or ""),
        "inputs": fields.get("inputs") if fields.get("inputs") is not None else [],
        "outputs": fields.get("outputs") if fields.get("outputs") is not None else [],
        "vars": fields.get("vars") if fields.get("vars") is not None else [],
        "trigger": fields.get("trigger"),
        "settings": _settings_with_defaults(fields.get("settings")),
        "start": fields.get("start"),
        "steps": fields.get("steps") if fields.get("steps") is not None else [],
    }
    if source is not None:
        env["source"] = dict(source)

    area_problems = _validate_area_fields(env)
    stamped = _stamped(env, created=None)
    problems = envelope.validate_common(stamped) + area_problems
    if problems:
        raise HandlerError("invalid", "; ".join(problems))
    _gate(stamped)

    text = envelope.render(stamped, "", "yaml")
    writer.write_sync([(_rel_path(slug), text)], actor=actor,
                      reason="workflow: create", summary=f"workflow: create {slug}")
    row = get_workflow(slug)
    assert row is not None
    return row


def update_workflow(slug: str, patch: dict[str, Any], *, writer, actor: str) -> dict[str, Any]:
    """Merges `patch` over the stored envelope. `slug` in the patch is
    always refused — it is the item's identity, encoded in the path.
    `steps`/`start`, when present in the patch, replace the stored value
    and are validated by `_validate_steps` like any other area field;
    when absent, the stored value is left untouched.

    A patch that would leave the workflow **enabled** — flipping it on, or
    editing one that is already on — is put through task 56's full
    validation pass by `_gate` before anything is written. That is decision
    10a's second guard, and it lives on the write path rather than on the
    `enable` verb so that there is no way round it."""
    env = _read_raw(slug)
    if env is None:
        raise HandlerError("not_found", f"no workflow:{slug}")

    if "slug" in patch and str(patch["slug"]) != slug:
        raise HandlerError(
            "invalid", "slug: cannot be changed once created — it is the "
            "item's identity")

    new_env = dict(env)
    for key, value in patch.items():
        if key in ("slug", "kind", "schema_version", "created", "updated"):
            continue
        new_env[key] = value

    if "settings" in patch:
        new_env["settings"] = _settings_with_defaults(patch["settings"])
    new_env.setdefault("settings", {})

    if "name" in patch and not str(new_env.get("name") or "").strip():
        raise HandlerError("invalid", "name: required")

    area_problems = _validate_area_fields(new_env)
    stamped = _stamped(new_env, created=env.get("created"))
    problems = envelope.validate_common(stamped) + area_problems
    if problems:
        raise HandlerError("invalid", "; ".join(problems))
    _gate(stamped)

    text = envelope.render(stamped, "", "yaml")
    writer.write_sync([(_rel_path(slug), text)], actor=actor,
                      reason="workflow: update", summary=f"workflow: update {slug}")
    row = get_workflow(slug)
    assert row is not None
    return row


def delete_workflow(slug: str, *, writer, actor: str) -> None:
    env = _read_raw(slug)
    if env is None:
        raise HandlerError("not_found", f"no workflow:{slug}")
    writer.write_sync([(_rel_path(slug), None)], actor=actor,
                      reason="workflow: delete", summary=f"workflow: delete {slug}")
    last_used.clear(KIND, slug)


# ── registration: task 5's index, task 4's façade ───────────────────────

def rows() -> list[dict[str, Any]]:
    """`ext_index.register_kind`'s callback — every field `index.py` reads
    (`kind, slug, name, use_when, enabled, system, products`), plus the
    rest, carried through untouched."""
    return list_workflows()


def _facade_row(row: dict[str, Any]) -> dict[str, Any]:
    out = {k: row.get(k) for k in REQUIRED_ROW_KEYS}
    out["description"] = row.get("description", "")
    out["trigger"] = row.get("trigger")
    out["step_count"] = len(row.get("steps") or [])
    return out


def view() -> dict[str, Any]:
    """The façade's `view()` contribution (task 4): `extensions.workflows`
    and this area's slice of `extensions.counts`."""
    facade_rows = [_facade_row(r) for r in list_workflows()]
    return {"extensions": {"workflows": facade_rows,
                           "counts": {"workflow": len(facade_rows)}}}


def ensure_seeded_example(vault_path: Path | None = None) -> list[str]:
    """Write `extensions/workflows/demo-two-step.yaml` if no workflow with that
    slug exists yet, and return the vault paths written (`[]` when it already
    existed).

    A simple, genuinely useful seed example: a two-step workflow that demonstrates
    the mechanism. First step notifies, second step waits. Disabled by default so
    the user must enable it to learn what happens.
    """
    root = vault_path or storage_paths.vault()
    slug = "demo-two-step"
    rel = _rel_path(slug)
    path = root / rel
    if path.exists():
        return []

    env: dict[str, Any] = {
        "kind": KIND,
        "slug": slug,
        "name": "Demo: Two-step workflow",
        "use_when": "A simple two-step workflow: notify and wait",
        "description": "This is a demonstration workflow showing how two steps can work together. The first step notifies the user, and the second step waits for confirmation.",
        "enabled": False,
        "system": False,
        "products": [],
        "inputs": [],
        "outputs": [],
        "vars": [],
        "trigger": None,
        "settings": {
            "timeout_s": 3600,
            "concurrency": {"max": 1, "on_busy": "skip"},
            "on_error": {"route": "notify-and-stop"},
            "retain_runs": 7,
        },
        "start": "step1",
        "steps": [
            {
                "id": "step1",
                "kind": "notify",
                "title": "Notify user — step one",
                "message": "Workflow has started",
                "next": "step2",
            },
            {
                "id": "step2",
                "kind": "notify",
                "title": "Notify user — step two",
                "message": "Workflow is finishing",
                "next": None,
            },
        ],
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
    import — a module importing `workflows` for its CRUD functions (a
    test, say) must not have a side effect on either shared registry.

    `ext workflow create|edit|delete|enable|disable` is a later task's verb
    branch, wired into `on_ext` the same way `trigger_verbs.py` is
    (`vori/extensions/verbs.py`); `run`/`answer`/`resume`/`cancel` land
    with the runner (tasks 58+). `list`/`show` are not repeated here — the
    shared index's own `ext list --kind workflow` / `ext show
    workflow:slug` already answer them (task 6).
    """
    ext_index.register_kind(
        KIND, rows, actions=("create", "edit", "delete", "enable", "disable"))
    register_area("workflows", view)
