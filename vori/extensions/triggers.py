"""The Triggers area module — the definition half (Extensions design §3.4,
implementation task 33 `triggerdef`).

A trigger is `extensions/triggers/<slug>.yaml`: the envelope (task 1) plus
this area's fields, all top-level keys — a `.yaml` item has no body.

| field | what it is |
|---|---|
| `trigger_source` | `{kind: schedule\\|at\\|startup\\|task_finished\\|file_change, ...}` — what makes vori look |
| `condition` | optional `{kind: script\\|integration, ...}` — the cheap, deterministic check |
| `action` | `{kind: task\\|workflow\\|call, ...}` — what happens when it passes |
**A condition is never a model judgement (TR-7).** `agent`
used to be a third `condition.kind`; it is refused at save now, in both
`create_trigger` and `update_trigger` (`_validate_condition` below), with a
message that says why and points at the fix. The reasoning: a condition is
asked a question and the tick is over before a spawned check could answer
it back, so nothing was ever reading the "agent" kind's answer — an action,
by contrast, is already running when it fires, so it can spawn the agent
itself and decide there whether anything needs doing. Judgement moves to
the action; the condition stays a cheap gate. `vori/extensions/boot.py`'s
`_run_trigger_condition` keeps its own fire-time refusal of a `condition`
that somehow still carries `kind: agent` (a file written before this
landed, or hand-edited) as a belt-and-braces backstop — this is the one
that stops a bad definition from ever being *saved* in the first place.

**Why `trigger_source` and not `source`.** The design's prose calls this
field "source" throughout §3.4, but the envelope already owns `source` —
provenance, `{kind: repo|file|paste|voice|vori, url, origin_hash, ...}`
(`envelope.py` §2.1.1) — validated against its own fixed `SOURCE_KINDS`
regardless of area. The two cannot share a key without one of them
silently losing, so the area field moves, the same way `integrations.py`
renamed its discriminator to `integration_kind` for an identical collision
with the envelope's `kind` (`integrations.py:23-30`). A trigger keeps both:
`source` says where the *definition* came from (an install, a pack), and
`trigger_source` says what makes vori look.

**This module builds only the definition: CRUD, validation, and
registration with task 5's shared index under `[standing watches]`
(`vori/extensions/index.py:77`, `SECTIONS`).** The scheduler that actually
compares clocks, polls files or watches worker events is task 34
(`vori/triggers.py`) and does not exist yet. Nothing here spawns a thread,
fires an action, or reads a clock.

**Runtime state is not in the definition** (the point of this task). A
schedule's `next_due_at`, an error streak's `consecutive_errors`, a
`file_change` source's `last_seen_commit` — none of it belongs in
`extensions/triggers/<slug>.yaml`, because a trigger firing every five
minutes would otherwise commit 288 times a day to the vault. It lives in
`~/.vori/triggers.json` (`vori/extensions/trigger_state.py`), and
`create_trigger`/`update_trigger` refuse a field named after one of the six
runtime keys before a write is even attempted — the boundary is enforced,
not just documented.

**Reference fields degrade to "unknown, warns on save"** the same way
`agents.py` treats `skills`/`output_surface` before those areas exist
(`vori/extensions/agents.py:13-17`): `condition.integration` and
`action.agent` are checked against the shared index
(`ext_index.get(kind, slug)`) when the named area is registered, and warn
rather than refuse when the slug is not found — a trigger may be authored
before the thing it names, or point at something later deleted. `action`
naming a `workflow` is refused outright (task 36 `triggeraction`): task 61
(`workflowcall`) landed the `call` step kind and the step-level save-time
rules, but the thing that would actually run a fired `workflow` action is
task 65 (`workflowrunner`) — until that exists, unlike the other reference
fields, there is nothing honest a warning could say.

**`action.kind == "call"` is bounded to an `ext …` verb** (TR-14, design
§3.4.2) — `action.verb` must look like one (`ext <area> <action>`), never a
shell command. The verb dispatcher itself, and the depth-limited chain that
`task`/`call` actually fire through, belong to task 36; this module only
refuses the one shape that could never be a verb call.

**References scanner (task 14's mechanism).** `scan_references(kind, slug)`
answers "which triggers name `kind:slug`?" by walking every trigger's
`condition` and `action` for the field that names that kind (`agent`,
`integration`, `workflow`). `register()` registers it with
`vori/extensions/references.py` when that module exists; task 14 is landing
on a parallel lane and may not have merged yet, so the import is guarded —
this module never invents its own copy of that registry.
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
from . import trigger_state
from . import REQUIRED_ROW_KEYS, register_area

KIND = "trigger"

#: The five watch sources (TR-4, plus `at`, a one-shot wall-clock time, added
#: so a one-off stops being faked with an interval and a brief that disables
#: its own trigger). The hook kind, `hook`, is not in this tuple: it arrives as
#: a *variant* registered by `vori/extensions/hooks.py` (task 42
#: `hookcatalog`), so that a hook's own fields — the lifecycle event, the
#: deadline, `on_hang`, `may_change` — are validated by the module that owns
#: the catalogue rather than by a second copy of it here. Ask `source_kinds()`
#: for what is actually accepted right now; `SOURCE_KINDS` alone is only the watch half.
SOURCE_KINDS: tuple[str, ...] = ("schedule", "at", "startup", "task_finished", "file_change")

#: `kind -> (trigger_source) -> problems`. A setter seam rather than an
#: import, for the reason `vori/triggers.py`'s own `set_*` functions give:
#: the variant module imports *this* one for its storage, so importing it
#: back from here would be a cycle. Registration happens in the variant's
#: `register()`, never at import.
_SOURCE_VARIANTS: dict[str, Any] = {}

#: Top-level envelope keys a variant owns and this module must carry
#: through create/update untouched — it knows nothing about what they mean
#: and validates none of them itself.
_VARIANT_FIELDS: set[str] = set()


def register_source_variant(kind: str, validate, *, fields: tuple[str, ...] = ()) -> None:
    """Teach the definition half about a source kind it does not own.
    `validate(trigger_source, env) -> list[str]` returns problems, exactly
    like the built-in `_validate_trigger_source` branches. It is handed the
    whole envelope as well as the source block because a variant's fields
    need not all live under `trigger_source` — a hook's `may_change` is a
    fact about the definition, not about when it fires. `fields` names the
    extra top-level envelope keys the variant owns, so create/update carry
    them through — this module never learns what they mean."""
    _SOURCE_VARIANTS[kind] = validate
    _VARIANT_FIELDS.update(fields)


def source_kinds() -> tuple[str, ...]:
    """Every `trigger_source.kind` a create/update will accept today — the
    four watch sources plus whatever variants have registered. A hook
    saved before `hooks.register()` ran is refused, which is honest: the
    thing that would validate it is not there."""
    return SOURCE_KINDS + tuple(sorted(_SOURCE_VARIANTS))

CONDITION_KINDS: tuple[str, ...] = ("script", "integration")
ACTION_KINDS: tuple[str, ...] = ("task", "workflow", "call", "attention")

#: `condition.kind` values that exist in the wild (older files,
#: `trigger_condition.py`'s own runner) but are refused the moment anyone
#: tries to *save* one, because they express a model judgement rather than
#: a cheap deterministic check (TR-7, narrowed, see the module
#: docstring). Named separately from `CONDITION_KINDS` rather than folded
#: into the generic "must be one of" refusal, so the author who reaches for
#: `agent` gets told exactly why and what to do instead, not just that it
#: isn't on the list.
_JUDGEMENT_CONDITION_KINDS: tuple[str, ...] = ("agent",)

#: Which field on a condition/action names which kind of reference — the
#: table both `_validate_condition`/`_validate_action`'s warn-on-unknown
#: check and `scan_references` read.
_REF_FIELD: dict[str, str] = {"agent": "agent", "integration": "integration",
                              "workflow": "workflow"}

_SCHEDULE_INTERVAL_RANGE = (1, 7 * 86400)
#: How late an `at` trigger may still fire, by default, when it was due
#: while vori was off (or asleep, or backing off after an error). Fifteen
#: minutes: late enough to survive a restart, early enough that "post this
#: at 15:00" never quietly becomes "post this at teatime". The floor is a
#: minute so an ordinary 20-second tick can never read as missed.
DEFAULT_AT_GRACE_S = 900
_AT_GRACE_RANGE = (60, 7 * 86400)
_POLL_S_RANGE = (5, 86400)
DEFAULT_POLL_S = 300

#: What an area-only field defaults to when a fixture or a partial patch
#: omits it — used to fill out a row for `list()`/`get()`, never to decide
#: what a create/update actually persists.
_AREA_DEFAULTS: dict[str, Any] = {"trigger_source": {}, "condition": None, "action": {}}


# ── where the bytes live ─────────────────────────────────────────────────

def _dir() -> Path:
    return storage_paths.vault() / "extensions" / "triggers"


def _rel_path(slug: str) -> str:
    return f"extensions/triggers/{slug}.yaml"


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
    """The envelope for one trigger's file, or `None` — missing, or
    unreadable (a broken or newer-format file), both read the same to a
    caller deciding whether the trigger exists."""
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
    """One trigger as every screen and the shared index read it: the full
    envelope and the derived facts (§2.2, §2.9). `mode` is derived, never
    stored: `"hook"` when the source is a lifecycle event, `"watching"` for
    the four that wait for the world to move. It is what the Triggers list
    filters on and what the glyph column reads. Runtime state
    (`next_due_at` and the rest) is never merged in here: this row is the
    definition, and the engine's activity slice is a different area's
    contribution (§2.9 splits the two slices by volatility, not by kind)."""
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
        if field not in row:
            row[field] = dict(default) if isinstance(default, dict) else default
    src = row.get("trigger_source")
    row["mode"] = "hook" if isinstance(src, dict) and src.get("kind") == "hook" else "watching"
    return row


def list_triggers() -> list[dict[str, Any]]:
    """Every trigger on disk, in slug order. A file that fails to read (a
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


def get_trigger(slug: str) -> dict[str, Any] | None:
    env = _read_raw(slug)
    if env is None:
        return None
    return _row(env, _abs_path(slug))


# ── the one-shot time ────────────────────────────────────────────────────

def parse_at(value: Any) -> float | None:
    """An `at` source's time as an epoch timestamp, or `None` when it is
    not a readable ISO-8601 datetime **with** a UTC offset. A naive time
    is refused rather than guessed at: "15:00" read in whatever zone the
    machine happens to be in on the day it fires is exactly the fragility
    this source exists to remove. The engine calls this too, so save-time
    and fire-time can never disagree about what a string means."""
    if not isinstance(value, str) or not value.strip():
        return None
    from datetime import datetime

    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return None
    return dt.timestamp()


def at_grace_s(trigger_source: dict[str, Any]) -> float:
    g = trigger_source.get("grace_s", DEFAULT_AT_GRACE_S)
    return float(g) if _int_in(g, *_AT_GRACE_RANGE) else float(DEFAULT_AT_GRACE_S)


def _local_example() -> str:
    from datetime import datetime

    now = datetime.now().astimezone().replace(microsecond=0, second=0)
    return now.isoformat()


def _validate_at(trigger_source: dict[str, Any], *, check_past: bool) -> list[str]:
    problems: list[str] = []
    raw = trigger_source.get("at")
    when = parse_at(raw)
    if when is None:
        problems.append(
            f"trigger_source.at: {raw!r} is not a time Ginu can fire at — "
            f"it needs an ISO-8601 date and time with its UTC offset, "
            f"like {_local_example()!r} (a time with no offset is refused "
            f"rather than guessed at)")
    elif check_past:
        from .. import clock

        now = clock.wall()
        if when <= now:
            ago = int(now - when)
            problems.append(
                f"trigger_source.at: {raw} is already in the past "
                f"({ago // 60} min {ago % 60} s ago) — a one-shot trigger "
                f"only fires forwards; pick a time that is still to come")
    if "catch_up" in trigger_source and not isinstance(trigger_source["catch_up"], bool):
        problems.append("trigger_source.catch_up: must be true or false")
    if "grace_s" in trigger_source:
        if not _int_in(trigger_source["grace_s"], *_AT_GRACE_RANGE):
            problems.append(
                f"trigger_source.grace_s: must be a whole number of seconds "
                f"between {_AT_GRACE_RANGE[0]} and {_AT_GRACE_RANGE[1]} — how "
                f"late it may still fire (default {DEFAULT_AT_GRACE_S})")
        elif trigger_source.get("catch_up") is True:
            problems.append(
                "trigger_source.grace_s: means nothing beside catch_up: true, "
                "which fires however late — keep one or the other")
    return problems


# ── validation ───────────────────────────────────────────────────────────

def _blank(v: Any) -> bool:
    return not isinstance(v, str) or not v.strip()


def _int_in(value: Any, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _is_slug(v: Any) -> bool:
    return isinstance(v, str) and bool(envelope.SLUG_RE.match(v))


def _validate_trigger_source(trigger_source: Any, env: dict[str, Any], *,
                             previous: Any = None) -> list[str]:
    accepted = source_kinds()
    if not isinstance(trigger_source, dict):
        return ["trigger_source: required — a map with kind: "
                + "|".join(accepted)]
    problems: list[str] = []
    kind = trigger_source.get("kind")
    if kind not in accepted:
        problems.append(
            f"trigger_source.kind: {kind!r} must be one of "
            f"{', '.join(accepted)}")
        return problems

    variant = _SOURCE_VARIANTS.get(str(kind))
    if variant is not None:
        return list(variant(trigger_source, env))

    if kind == "schedule":
        if not _int_in(trigger_source.get("interval_s"), *_SCHEDULE_INTERVAL_RANGE):
            problems.append(
                f"trigger_source.interval_s: required — a whole number of "
                f"seconds between {_SCHEDULE_INTERVAL_RANGE[0]} and "
                f"{_SCHEDULE_INTERVAL_RANGE[1]}")
        if "catch_up" in trigger_source and not isinstance(trigger_source["catch_up"], bool):
            problems.append("trigger_source.catch_up: must be true or false")
    elif kind == "at":
        # The past-time refusal applies only when the time is being *set*:
        # a create, or an edit that changes it. An `at` trigger that has
        # already fired is, by construction, in the past — and disabling
        # it, renaming it or fixing its brief must not be refused for that.
        unchanged = (isinstance(previous, dict) and previous.get("kind") == "at"
                     and previous.get("at") == trigger_source.get("at"))
        problems.extend(_validate_at(trigger_source, check_past=not unchanged))
    elif kind == "file_change":
        if _blank(trigger_source.get("target")):
            problems.append(
                "trigger_source.target: required — a repo path (watched by "
                "`git rev-parse HEAD`) or a glob (watched by mtime and size)")
        poll = trigger_source.get("poll_s", DEFAULT_POLL_S)
        if not _int_in(poll, *_POLL_S_RANGE):
            problems.append(
                f"trigger_source.poll_s: must be a whole number of seconds "
                f"between {_POLL_S_RANGE[0]} and {_POLL_S_RANGE[1]}")
    return problems


def _check_ref(block: dict[str, Any], field: str, kind: str,
               warnings: list[str], problems: list[str], *, where: str,
               required: bool = True) -> None:
    slug = block.get(field)
    if slug is None or slug == "":
        if required:
            problems.append(f"{where}: required — the {kind} slug")
        return
    if not _is_slug(slug):
        problems.append(f"{where}: {slug!r} is not a slug")
        return
    if ext_index.get(kind, slug) is None:
        warnings.append(
            f"{where}: {slug!r} is not a known {kind} yet — it will be "
            f"checked for real once it exists")


def _validate_condition(condition: Any) -> tuple[list[str], list[str]]:
    problems: list[str] = []
    warnings: list[str] = []
    if not isinstance(condition, dict):
        return (["condition: must be a map with kind: "
                 + "|".join(CONDITION_KINDS)], [])

    kind = condition.get("kind")
    if kind in _JUDGEMENT_CONDITION_KINDS:
        problems.append(
            f"condition.kind: {kind!r} is a model judgement, not a cheap "
            f"deterministic check — a trigger condition can only be "
            f"{' or '.join(CONDITION_KINDS)}. Put the agent in the action "
            f"instead: the action is already running once the trigger "
            f"fires, so it can spawn the agent there and decide whether "
            f"anything needs doing — and stop if not. A condition only "
            f"gets asked a question, and the tick is over before a spawned "
            f"check could ever answer it back, so nothing would read the "
            f"answer anyway.")
        return problems, warnings
    if kind not in CONDITION_KINDS:
        problems.append(
            f"condition.kind: {kind!r} must be one of "
            f"{', '.join(CONDITION_KINDS)}")
        return problems, warnings

    if kind == "script":
        if _blank(condition.get("run")):
            problems.append("condition.run: required for a script condition")
    elif kind == "integration":
        _check_ref(condition, "integration", "integration", warnings, problems,
                   where="condition.integration")
    return problems, warnings


def _validate_action(action: Any) -> tuple[list[str], list[str]]:
    problems: list[str] = []
    warnings: list[str] = []
    if not isinstance(action, dict):
        return (["action: required — a map with kind: "
                 + "|".join(ACTION_KINDS)], [])

    kind = action.get("kind")
    if kind not in ACTION_KINDS:
        problems.append(
            f"action.kind: {kind!r} must be one of {', '.join(ACTION_KINDS)}")
        return problems, warnings

    if "act_now" in action and not isinstance(action["act_now"], bool):
        problems.append(
            "action.act_now: must be true or false — default is queue-and-"
            "tell, only act_now: true spawns without the user")

    if kind == "task":
        _check_ref(action, "agent", "agent", warnings, problems,
                   where="action.agent")
        if _blank(action.get("brief")):
            problems.append(
                "action.brief: required — what the filed task is asked to do")
        if action.get("project") is not None and not isinstance(action["project"], str):
            problems.append(
                "action.project: must be a project's name or slug — it picks "
                "which repo the filed task runs in")
    elif kind == "workflow":
        _check_ref(action, "workflow", "workflow", warnings, problems,
                   where="action.workflow")
    elif kind == "attention":
        # Raises an item for the user through the one door. The same shape
        # check the door runs, at save, so a trigger that could never raise is
        # refused now and not on the night it fires.
        from .. import attention
        text = action.get("action")
        if _blank(text):
            problems.append(
                "action.action: required — what the user must do, as an action "
                "sentence that starts with a verb (\"Review the weekly digest\")")
        else:
            why = attention.check_shape(str(text))
            if why:
                problems.append(f"action.action: {why}")
        goal = action.get("goal")
        if goal is not None:
            if not isinstance(goal, str) or not goal.strip():
                problems.append("action.goal: must be a stream or project slug")
            else:
                try:
                    known = attention.default_resolver().goal(goal.strip())
                except Exception:
                    known = ""
                if known not in ("stream", "project"):
                    problems.append(
                        f"action.goal: {goal!r} is not a known stream or "
                        "project — an id that does not resolve is refused")
    elif kind == "call":
        verb = action.get("verb")
        if _blank(verb) or not str(verb).strip().lower().startswith("ext "):
            problems.append(
                "action.verb: required — an `ext <area> <action>` verb "
                "call, bounded to the ext verb list; a call is never a "
                "shell command (TR-14)")
    return problems, warnings


def _validate_area_fields(env: dict[str, Any], *,
                         previous_source: Any = None) -> tuple[list[str], list[str]]:
    problems: list[str] = []
    warnings: list[str] = []

    problems.extend(_validate_trigger_source(env.get("trigger_source"), env,
                                             previous=previous_source))

    condition = env.get("condition")
    if condition is not None:
        cond_problems, cond_warnings = _validate_condition(condition)
        problems.extend(cond_problems)
        warnings.extend(cond_warnings)

    action_problems, action_warnings = _validate_action(env.get("action"))
    problems.extend(action_problems)
    warnings.extend(action_warnings)

    return problems, warnings


def _bind_task_placement(env: dict[str, Any]) -> None:
    """A trigger whose action files a task must say where it runs, now.
    Refuses when no repo resolves; otherwise stores the project's slug
    (not the name it was typed as). Only called on create and when the
    action changes, so enabling, disabling or renaming an older trigger is
    never refused for it."""
    action = env.get("action")
    if not isinstance(action, dict) or action.get("kind") != "task":
        return
    from . import trigger_action
    why, slug = trigger_action.placement_problem(action)
    if why:
        raise HandlerError("invalid", f"action: {why}")
    if slug:
        env["action"] = {**action, "project": slug}


def _refuse_runtime_fields(fields: dict[str, Any]) -> None:
    """The enforcement half of "runtime state is not in the definition":
    refuse a create/update patch that names one of the six runtime keys
    before anything is written, rather than silently dropping it — a caller
    handing over `next_due_at` has a bug worth surfacing, not hiding."""
    hit = set(fields) & (trigger_state.RUNTIME_FIELDS | trigger_state.WARNING_FIELDS)
    if hit:
        raise HandlerError(
            "invalid",
            f"{', '.join(sorted(hit))}: runtime state — it lives in "
            f"~/.vori/triggers.json, never a trigger's vault file "
            f"(a schedule firing every five minutes would otherwise commit "
            f"288 times a day)")


def _stamped(env: dict[str, Any], *, created: str | None) -> dict[str, Any]:
    out = dict(env)
    out["schema_version"] = envelope.EXT_SCHEMA
    now = utcnow()
    out["created"] = created or now
    out["updated"] = now
    return out


# ── CRUD ─────────────────────────────────────────────────────────────────

def create_trigger(fields: dict[str, Any], *, writer, actor: str) -> dict[str, Any]:
    """`fields`: `name` (required), `trigger_source` (required), `condition`
    (optional), `action` (required), `use_when`, `slug` (optional — derived
    from `name` when absent), `enabled`, `system`, `products`. Returns the
    created row plus `warnings` — non-fatal notes from the unknown-reference
    checks."""
    name = str(fields.get("name") or "").strip()
    if not name:
        raise HandlerError("invalid", "name: required")

    _refuse_runtime_fields(fields)

    slug = fields.get("slug") or ""
    existing_slugs = {str(r.get("slug")) for r in list_triggers()}
    if slug:
        if not envelope.SLUG_RE.match(slug):
            raise HandlerError(
                "invalid",
                f"slug: {slug!r} must be lowercase letters, digits and "
                f"hyphens, at most {envelope.SLUG_MAX} characters")
        if slug in existing_slugs:
            raise HandlerError(
                "conflict", f"a trigger slugged {slug!r} already exists")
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
        "trigger_source": fields.get("trigger_source"),
        "action": fields.get("action"),
    }
    if fields.get("condition") is not None:
        env["condition"] = fields["condition"]
    for key in _VARIANT_FIELDS:
        if key in fields:
            env[key] = fields[key]

    area_problems, warnings = _validate_area_fields(env)
    stamped = _stamped(env, created=None)
    problems = envelope.validate_common(stamped) + area_problems
    if problems:
        raise HandlerError("invalid", "; ".join(problems))
    _bind_task_placement(env)
    stamped = _stamped(env, created=None)

    text = envelope.render(stamped, "", "yaml")
    writer.write_sync([(_rel_path(slug), text)], actor=actor,
                      reason="trigger: create", summary=f"trigger: create {slug}")
    row = get_trigger(slug)
    assert row is not None
    row["warnings"] = warnings
    return row


def update_trigger(slug: str, patch: dict[str, Any], *, writer, actor: str) -> dict[str, Any]:
    """Merges `patch` over the stored envelope. `slug` in the patch is
    always refused — it is the item's identity, encoded in the path."""
    env = _read_raw(slug)
    if env is None:
        raise HandlerError("not_found", f"no trigger:{slug}")

    if "slug" in patch and str(patch["slug"]) != slug:
        raise HandlerError(
            "invalid", "slug: cannot be changed once created — it is the "
            "item's identity")

    _refuse_runtime_fields(patch)

    new_env = dict(env)
    for key, value in patch.items():
        if key in ("slug", "kind", "schema_version", "created", "updated"):
            continue
        new_env[key] = value

    if "name" in patch and not str(new_env.get("name") or "").strip():
        raise HandlerError("invalid", "name: required")

    area_problems, warnings = _validate_area_fields(
        new_env, previous_source=env.get("trigger_source"))
    stamped = _stamped(new_env, created=env.get("created"))
    problems = envelope.validate_common(stamped) + area_problems
    if problems:
        raise HandlerError("invalid", "; ".join(problems))
    if new_env.get("action") != env.get("action"):
        _bind_task_placement(new_env)
        stamped = _stamped(new_env, created=env.get("created"))

    text = envelope.render(stamped, "", "yaml")
    writer.write_sync([(_rel_path(slug), text)], actor=actor,
                      reason="trigger: update", summary=f"trigger: update {slug}")
    row = get_trigger(slug)
    assert row is not None
    row["warnings"] = warnings
    return row


# ── system triggers: the bootstrap exception (task 51 `updatecheck`) ─────

def ensure_system_trigger(fields: dict[str, Any], *,
                          vault_path: Path | None = None,
                          locked: bool = True) -> str | None:
    """Write a system-owned trigger's definition if it has no file yet.
    Returns the vault-relative path written, or `None` when it already
    existed.
    The same bootstrap exception `agents.ensure_system_agents` documents
    (`vori/extensions/agents.py:417-428`): this runs before there is a
    writer or a commit to join. `vori/triggers.py`'s
    `register_system_trigger` calls it at registration time, which can be
    long before a session has a `VaultWriter` — and it never overwrites a
    file that exists, so a trigger the user has since edited (or disabled) is
    untouched by a later restart.

    `fields`: `slug`, `name`, `trigger_source`, `action`, and optionally
    `condition`/`use_when`/`enabled`. `system: locked` and `products: []`
    are set here, not accepted from `fields` — a system trigger's system
    flag is not something its owner gets to opt out of. `locked` (default
    `True`) is vori's own, undeletable — `delete_trigger`'s lock. A caller
    that wants a seeded item the user can still delete (task 3.1's
    `update_check`) passes `locked=False`; `source.kind: "vori"` below is
    what still marks it as vori-authored either way.
    """
    slug = str(fields.get("slug") or "")
    if not envelope.SLUG_RE.match(slug):
        raise HandlerError("invalid", f"slug: {slug!r} is not a slug")
    root = vault_path or storage_paths.vault()
    rel = _rel_path(slug)
    path = root / rel
    if path.exists():
        return None

    env: dict[str, Any] = {
        "kind": KIND,
        "slug": slug,
        "name": str(fields.get("name") or slug),
        "use_when": str(fields.get("use_when") or ""),
        "enabled": bool(fields.get("enabled", True)),
        "system": bool(locked),
        "products": [],
        "trigger_source": fields.get("trigger_source"),
        "action": fields.get("action"),
    }
    if fields.get("condition") is not None:
        env["condition"] = fields["condition"]

    area_problems, _warnings = _validate_area_fields(env)
    stamped = _stamped(env, created=None)
    # Provenance: this ships with vori, so a later hand-edit reads as
    # `modified` rather than as nothing (the same reasoning task 10 gives
    # for the six system agents).
    stamped["source"] = {
        "kind": "vori",
        "origin_hash": envelope.hash_pair(stamped, ""),
        "origin_schema": envelope.EXT_SCHEMA,
        "installed_at": stamped["updated"],
    }
    problems = envelope.validate_common(stamped) + area_problems
    if problems:
        raise HandlerError("invalid", "; ".join(problems))

    text = envelope.render(stamped, "", "yaml")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    # A row just appeared in the vault without the writer seeing it, so
    # no post-commit hook will publish it: the Triggers screen, the
    # per-kind counts and the index's own cost would all keep the body
    # they had at boot. `boot.republish_after_direct_write` is a no-op
    # until boot has published once (so a seed inside `wire()` is still
    # carried by that one write), and this whole branch is once-ever per
    # slug — a restart finds the file and returns above.
    if vault_path is None:
        from . import boot as ext_boot
        ext_boot.republish_after_direct_write()
    return rel


def delete_trigger(slug: str, *, writer, actor: str) -> None:
    env = _read_raw(slug)
    if env is None:
        raise HandlerError("not_found", f"no trigger:{slug}")
    if env.get("system") is True:
        raise HandlerError(
            "invalid", f"trigger:{slug} is one of Ginu's own and cannot be deleted")
    writer.write_sync([(_rel_path(slug), None)], actor=actor,
                      reason="trigger: delete", summary=f"trigger: delete {slug}")
    # The definition is gone; its runtime record would otherwise linger in
    # triggers.json forever, keyed by a slug nothing can read back.
    trigger_state.clear(slug)
    last_used.clear(KIND, slug)


# ── references scanner (task 14's mechanism) ─────────────────────────────

def scan_references(target_kind: str, target_slug: str) -> list[str]:
    """`vori/extensions/references.py`'s scanner contract: every trigger
    that names `target_kind:target_slug` in its `condition` or `action`,
    as `["trigger:<slug>", ...]`. Only the kinds a trigger can actually name
    (`agent`, `integration`, `workflow`) are ever matched."""
    field = _REF_FIELD.get(target_kind)
    if field is None:
        return []
    out: list[str] = []
    for row in list_triggers():
        condition = row.get("condition")
        action = row.get("action")
        named = ((isinstance(condition, dict) and condition.get(field) == target_slug)
                 or (isinstance(action, dict) and action.get(field) == target_slug))
        if named:
            out.append(f"trigger:{row['slug']}")
    return out


def ensure_seeded_example(vault_path: Path | None = None) -> list[str]:
    """Write `extensions/triggers/vault-watch.yaml` if no trigger with that
    slug exists yet, and return the vault paths written (`[]` when it already
    existed).

    A simple, genuinely useful seed example: a file_change trigger that watches
    the vault's extensions/agents directory for changes. Runs daily (polled every
    5 minutes), performs no action, and exists to demonstrate the mechanism to
    a fresh user.
    """
    root = vault_path or storage_paths.vault()
    slug = "vault-watch"
    rel = _rel_path(slug)
    path = root / rel
    if path.exists():
        return []

    env: dict[str, Any] = {
        "kind": KIND,
        "slug": slug,
        "name": "Vault watch",
        "use_when": "Monitor the extensions/agents folder for changes",
        "enabled": False,
        "system": False,
        "products": [],
        "trigger_source": {
            "kind": "file_change",
            "target": str(root / "extensions" / "agents"),
            "poll_s": 300,
        },
        "action": {"kind": "call", "verb": "ext list --kind agent", "args": {}},
    }

    area_problems, _warnings = _validate_area_fields(env)
    stamped = _stamped(env, created=None)
    stamped["source"] = {
        "kind": "vori",
        "origin_hash": envelope.hash_pair(stamped, ""),
        "origin_schema": envelope.EXT_SCHEMA,
        "installed_at": stamped["updated"],
    }
    problems = envelope.validate_common(stamped) + area_problems
    if problems:
        raise HandlerError("invalid", "; ".join(problems))

    text = envelope.render(stamped, "", "yaml")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return [rel]


try:
    from . import references as _references  # noqa: F401
except ImportError:
    # TODO(task 14, `agentswrite`): references.py is landing on a parallel
    # lane and may not be merged onto this branch yet. Once it is, this
    # import resolves and register() below wires the scanner in; nothing
    # else needs to change.
    _references = None  # type: ignore[assignment]


# ── registration: task 5's index, task 4's façade ───────────────────────

def rows() -> list[dict[str, Any]]:
    """`ext_index.register_kind`'s callback — every field `index.py` reads
    (`kind, slug, name, use_when, enabled, system, products, mode`) plus the
    rest, carried through untouched."""
    return list_triggers()


def _facade_row(row: dict[str, Any]) -> dict[str, Any]:
    out = {k: row.get(k) for k in REQUIRED_ROW_KEYS}
    out["trigger_source"] = row.get("trigger_source")
    out["condition"] = row.get("condition")
    out["action"] = row.get("action")
    out["mode"] = row.get("mode", "watching")
    # Hook-only facts (task 46 `hookui`) — meaningless on the four watch
    # sources, harmless to default there: the Triggers detail modal only
    # reads them once `mode == "hook"`.
    out["on_hang"] = str(row.get("on_hang") or "allow").strip().lower()
    out["may_change"] = bool(row.get("may_change", False))
    return out


def view() -> dict[str, Any]:
    """The façade's `view()` contribution (task 4): `extensions.triggers`
    (definition fields only — the activity slice's `triggers` list is the
    engine's, a different area) and this area's slice of
    `extensions.counts`."""
    facade_rows = [_facade_row(r) for r in list_triggers()]
    return {"extensions": {"triggers": facade_rows,
                           "counts": {"trigger": len(facade_rows)}}}


def register() -> None:
    """Wire this area into the shared index and the façade. Not called at
    import — a module importing `triggers` for its CRUD functions (a test,
    say) must not have a side effect on either shared registry.

    `actions`: `create|edit|delete|enable|disable` — task 39's verb branch
    (`vori/extensions/trigger_verbs.py`, wired into `on_ext` by
    `vori/extensions/verbs.py`). `list`/`show` are not repeated here, the
    same way `surfaces.py` leaves them off: the shared index's own
    `ext list --kind trigger` / `ext show trigger:slug` already answer
    them (task 6).
    """
    ext_index.register_kind(
        KIND, rows, actions=("create", "edit", "delete", "enable", "disable"))
    register_area("triggers", view)
    if _references is not None:
        # Keyed by the kind a trigger can point AT (`_REF_FIELD`'s keys),
        # not by `KIND` ("trigger") itself — `references.what_references`
        # asks "who points at this", and `scan_references` already takes
        # the target kind as its first argument, so the same function
        # answers for all three without a closure per kind.
        for target_kind in _REF_FIELD:
            _references.register_referrer(target_kind, scan_references)
