"""Step kind 10 (`stop`), the `set`/`append` envelope properties, and
`arms` (Extensions design §3.5.2, implementation task 64 `workflowstop`).

**`stop`** — `{status, message}`. An explicit terminus: not "the graph ran
out of steps" but "this run says it is done, on purpose", which is what
makes "the trigger goes silent" drawable as a real node rather than an
implicit fall-off-the-end. `STOP_STATUSES` is a scoped decision of this
task — neither design-FINAL.md nor the extension decisions enumerate what
`status` may be, only that it is carried. Two values, because a run's
outcome is binary at the point something chose to stop it early: it got
what it came for (`done`), or it is giving up (`failed`). `on_error`
routing (task 66, `workflowfailure`) is what happens when a step raises;
`stop` is a step **choosing** to end the run, which is a different event
and does not need a third value to express it.
**`set`/`append`** — properties on *any* step, not an eleventh kind (§3.5.2
says so explicitly): "persisted state with no writer is useless, and
keeping the kinds at ten is what the user agreed to." They write named **vars**
— `~/.vori/workflows/vars/<slug>.json` (task 55's boundary,
`vori/storage/paths.py:workflow_vars_json`) — never the vault, because a
var is machine-local runtime state, not a fact about the workflow.

This is deliberately not the same thing task 57's `Bag.with_output` /
`Bag.with_appended` already do. Those write a run's **declared outputs**,
which live only in that run's in-memory bag and vanish when the run ends.
`set`/`append` here write **vars**, which is the one piece of state a
workflow keeps *between* runs — the task brief's own reason for `append`
to exist at all: "accumulation across sweeps cannot be expressed by string
interpolation alone." A sweep is a separate run; only something that
outlives a run's bag can accumulate across sweeps, and vars are that thing.
`append` on an absent or non-list var starts a new list — the same
convention `Bag.with_appended` uses, so the two never disagree about what
"append" means, only about which store they write to.

Applied **after success** (§3.5.2): a step that raised never reaches its
`set`/`append`. Enforcing that ordering is the runner's job (task 65) —
the same division `workflow_step_agent.py` draws around `derive_output`:
this module hands back a pure function of (current vars, resolved values),
never a hook into when a step is considered to have succeeded.

**`arms`** — trigger slugs armed before a step runs, and the WF-24
invariant this task exists to make true: **every trigger a run armed is
disarmed when that run reaches any terminal state, including after a
crash.** That is the mechanical form of "when the window ends, the loop
closes and the inner trigger goes silent" (WF-7's on-call design: an outer
trigger's workflow arms an inner one for the duration of a window, and the
inner one must not outlive it).

**Why this is runtime state, not a vault flip.** The design is explicit
elsewhere that a trigger's `enabled` flag lives in the vault and toggling
it costs a commit (`workflows.py`, `triggers.py`) — exactly the "a trigger
firing every five minutes would commit 288 times a day" failure the whole
`trigger_state.py` module exists to avoid (its own docstring). Arming and
disarming happen at run-step cadence, potentially far more often than a
human edit, so this module never touches a trigger's vault file. It adds
one runtime field, `armed_by`, to `trigger_state.py`'s existing
machine-local store (`~/.vori/triggers.json`) — the owning run's id, or
absent when no run currently holds the trigger armed. **Wiring the
trigger engine's fire-gate to consult `armed_by`** (so an armed-only
trigger is actually silent while unarmed) is out of scope here: task 64's
brief is the arm/disarm bookkeeping and its crash-safety, the same way
task 61's brief is `call`'s own semantics and not the trigger-workflow
link it depends on. Whichever task teaches `vori/triggers.py` that some
triggers require arming reads `is_armed`/`armed_by_run` from here rather
than inventing a second store.

**Crash safety (WF-24's hard part).** `arm_triggers` records the owning
run id in `trigger_state.py` *before* a caller could plausibly crash
mid-step. `disarm_run` is the clean-exit path: the runner calls it the
moment a run reaches `done`/`failed`/`cancelled`. `reconcile_crashed_runs`
is the dirty-exit path: given the run ids a fresh process considers alive
(task 65's run-state directory scan, empty when that hasn't landed yet),
every armed record whose owner is not in that set is disarmed — a run
that armed a trigger and then the process died taking no cleanup with it
is exactly a run that is not "alive" from a fresh process's point of view.
Calling this once at startup with whatever the caller currently knows to
be live is what makes a leaked armed trigger impossible to leave behind
across a restart, not just improbable.
"""
from __future__ import annotations

import os
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from . import trigger_state
from ..storage import paths as storage_paths

KIND_STOP = "stop"

#: See the module docstring's `stop` section — a scoped decision, not
#: named by either source document.
STOP_STATUSES: tuple[str, ...] = ("done", "failed")
DEFAULT_STOP_STATUS = "done"

_Resolver = Callable[[Any], Any]


def _identity(value: Any) -> Any:
    return value


# ── stop ──────────────────────────────────────────────────────────────────

def validate_stop_step(step: Mapping[str, Any]) -> list[str]:
    """The kind-specific shape of a `stop` step: `status`, `message`. Does
    not check `step['kind'] == 'stop'` beyond a name check — a caller
    dispatching by kind is expected to only reach here for a stop step,
    the same convention `workflow_steps_control.py`'s validators use."""
    problems: list[str] = []
    if step.get("kind") != KIND_STOP:
        problems.append(f"kind: expected {KIND_STOP!r}, got {step.get('kind')!r}")

    status = step.get("status", DEFAULT_STOP_STATUS)
    if status not in STOP_STATUSES:
        problems.append(
            f"status: must be one of {', '.join(STOP_STATUSES)}")

    if "message" in step and not isinstance(step["message"], str):
        problems.append("message: must be text")

    return problems


class StopResult:
    """What a `stop` step resolves to: the run's terminus. `status` is
    always one of `STOP_STATUSES`; `message` is `''` when the step gave
    none, never `None` — a run record's message field is always text."""

    __slots__ = ("status", "message")

    def __init__(self, status: str, message: str) -> None:
        self.status = status
        self.message = message

    def __repr__(self) -> str:  # debugging only
        return f"StopResult(status={self.status!r}, message={self.message!r})"

    def __eq__(self, other: object) -> bool:
        return (isinstance(other, StopResult) and self.status == other.status
                and self.message == other.message)


def resolve_stop(step: Mapping[str, Any], *, resolve: _Resolver = _identity) -> StopResult:
    """A `stop` step's terminus, with `message` run through `resolve` —
    task 57/65's `{{...}}` resolver, or the identity for a literal message.
    Assumes `step` already passed `validate_stop_step`."""
    status = step.get("status", DEFAULT_STOP_STATUS)
    message = resolve(step.get("message") or "")
    return StopResult(status=str(status), message=str(message) if message is not None else "")


# ── set / append: the persisted vars file ───────────────────────────────

_vars_lock = threading.RLock()


def _vars_path(slug: str) -> Path:
    return storage_paths.workflow_vars_json(slug)


def read_vars(slug: str) -> dict[str, Any]:
    """One workflow's persisted var values, or `{}` — never run, or never
    written a var yet. Never raises on a missing or corrupt file: a var
    that hasn't been written is indistinguishable from one that has no
    value, the same discipline `workflow_data.py`'s runtime lookups hold
    to."""
    import json

    try:
        with open(_vars_path(slug), encoding="utf-8") as f:
            d = json.load(f)
            return dict(d) if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def write_vars(slug: str, values: Mapping[str, Any]) -> None:
    """Overwrite one workflow's persisted var file in full. Callers read
    with `read_vars`, merge, and write back — `apply_step_vars` below is
    that read-modify-write, done under a lock so two steps of the same run
    (or two concurrent runs of the same workflow) never race each other's
    write."""
    from ..state.disk import write_json_atomic

    path = _vars_path(slug)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write_json_atomic(str(path), dict(values))


def validate_set_append(step: Mapping[str, Any]) -> list[str]:
    """The shape of `set`/`append` on *any* step (§3.5.2 envelope
    properties, not a kind-specific field — unlike `validate_stop_step`,
    this has nothing to do with `step['kind']`). Each, when present, must
    be a map of var name to a value; the value's own `{{...}}` references
    are checked by task 57's `check_workflow`, which already walks every
    string field of every step generically, `set`/`append` included."""
    problems: list[str] = []
    for field in ("set", "append"):
        if field not in step:
            continue
        value = step[field]
        if not isinstance(value, Mapping):
            problems.append(f"{field}: must be a map of {{var_name: value}}")
            continue
        for name in value:
            if not isinstance(name, str) or not name.strip():
                problems.append(f"{field}: every var name must be non-empty text")
    return problems


def _appended(current: Any, value: Any) -> list[Any]:
    """The one list-building rule `append` uses — identical to
    `workflow_data.Bag.with_appended`'s, so a workflow author never has to
    remember two different meanings of "append" depending on whether the
    target is an output or a var."""
    if current is None:
        items: list[Any] = []
    elif isinstance(current, list):
        items = list(current)
    else:
        items = [current]
    items.append(value)
    return items


def apply_step_vars(slug: str, step: Mapping[str, Any], *,
                     resolve: _Resolver = _identity) -> dict[str, Any]:
    """Apply one step's `set`/`append` to `slug`'s persisted vars file,
    under the run-state lock, and return the full resulting var mapping.
    Assumes the caller already confirmed the step succeeded (§3.5.2:
    applied after success) — this function has no notion of failure, it
    only ever writes.

    `set` entries are applied before `append` entries when a step
    (unusually) names the same var in both, so `append` sees the value
    `set` just wrote rather than racing it — an explicit tie-break rather
    than leaving it to dict ordering."""
    set_map = step.get("set") if isinstance(step.get("set"), Mapping) else {}
    append_map = step.get("append") if isinstance(step.get("append"), Mapping) else {}
    if not set_map and not append_map:
        return read_vars(slug)

    with _vars_lock:
        current = read_vars(slug)
        for name, expr in set_map.items():
            current[str(name)] = resolve(expr)
        for name, expr in append_map.items():
            current[str(name)] = _appended(current.get(str(name)), resolve(expr))
        write_vars(slug, current)
        return current


def apply_vars_to_bag(bag: Any, changes: Mapping[str, Any]) -> Any:
    """Fold `apply_step_vars`'s result into a run's in-memory `Bag`
    (`workflow_data.py`, task 57), so a later step's `{{vars.*}}` sees the
    new value within the same run rather than only on the next run once
    the file is re-read. `bag` is duck-typed to `Bag.with_var` on purpose
    — this module does not import `workflow_data` at module scope, so a
    caller with no bag at all (a save-time check, say) never pays for it."""
    for name, value in changes.items():
        bag = bag.with_var(name, value)
    return bag


# ── arms: arm/disarm, and the WF-24 crash-safety invariant ─────────────

#: See the module docstring's `arms` section: one field added to
#: `trigger_state.py`'s existing runtime-state store, holding the run id
#: currently holding a trigger armed (or absent). Not itself a
#: `RUNTIME_FIELDS` entry here — `trigger_state.py` owns that frozenset;
#: this name must match the one added there.
ARMED_BY_FIELD = "armed_by"


def validate_arms(step: Mapping[str, Any]) -> list[str]:
    """The shape of `arms` on *any* step: a list of non-empty trigger
    slugs. Whether each slug actually names a trigger is a save-time
    cross-check (task 56's job, the same way a `branch` case's `next`
    naming a real step is), not this module's — this only checks the
    field's own shape."""
    if "arms" not in step:
        return []
    arms = step["arms"]
    if not isinstance(arms, list):
        return ["arms: must be a list of trigger slugs"]
    problems: list[str] = []
    for i, slug in enumerate(arms):
        if not isinstance(slug, str) or not slug.strip():
            problems.append(f"arms[{i}]: must be a trigger slug")
    return problems


def arm_triggers(run_id: str, trigger_slugs: list[str]) -> None:
    """Mark every slug in `trigger_slugs` as armed by `run_id`, before the
    step that declared `arms` actually runs (§3.5.2: "arms — the trigger
    slugs armed before this step runs"). A trigger already armed by a
    different run is reassigned to this one — the design's "disarmable by
    exactly one owner" (TR-18, WF-24) means the current owner is always
    the most recent arm, not that a second arm is refused; two workflows
    racing to arm the same trigger is a save-time / authoring concern for
    a later task, not a runtime one this module manufactures an error
    for."""
    for slug in trigger_slugs:
        trigger_state.update(slug, **{ARMED_BY_FIELD: run_id})


def disarm_run(run_id: str) -> list[str]:
    """The clean-exit half of WF-24: every trigger `run_id` currently
    holds armed is disarmed. Called the moment a run reaches `done`,
    `failed` or `cancelled` — any terminal state, per the task's own test
    list. Returns the slugs actually disarmed, for a caller that wants to
    log or announce it."""
    disarmed: list[str] = []
    for slug, rec in trigger_state.all_state().items():
        if rec.get(ARMED_BY_FIELD) == run_id:
            trigger_state.update(slug, **{ARMED_BY_FIELD: None})
            disarmed.append(slug)
    return disarmed


def reconcile_crashed_runs(live_run_ids: set[str]) -> list[str]:
    """The dirty-exit half of WF-24. Called once at startup with whichever
    run ids the caller currently believes are alive (task 65's run-state
    directory scan; an empty set when that scan doesn't exist yet, which
    correctly disarms everything — a process that just started has no
    live runs by definition). Every armed record whose owner is not in
    `live_run_ids` is disarmed: that owner is either finished-and-failed-
    to-clean-up or gone in a crash, and from a fresh process's point of
    view those look identical, which is exactly why this path exists
    rather than trusting the clean-exit path alone. Returns the slugs
    disarmed."""
    disarmed: list[str] = []
    for slug, rec in trigger_state.all_state().items():
        owner = rec.get(ARMED_BY_FIELD)
        if owner and owner not in live_run_ids:
            trigger_state.update(slug, **{ARMED_BY_FIELD: None})
            disarmed.append(slug)
    return disarmed


def is_armed(slug: str) -> bool:
    return bool(trigger_state.get(slug).get(ARMED_BY_FIELD))


def armed_by(slug: str) -> str | None:
    return trigger_state.get(slug).get(ARMED_BY_FIELD) or None


# ── registration ─────────────────────────────────────────────────────────

try:
    from . import workflow_validate as _workflow_validate
except ImportError:
    # TODO(task 56, `workflowvalidate`): lands on a parallel branch and may
    # not be merged onto this one yet. Once it is, this import resolves
    # and register() below wires the `stop`-kind check into its dispatch
    # table; nothing else needs to change. `validate_set_append` and
    # `validate_arms` are exported for task 56 to call on *every* step
    # regardless of kind (they are envelope properties, not kind-specific
    # — see the module docstring) — there is no per-kind hook to register
    # them under here.
    _workflow_validate = None  # type: ignore[assignment]


def register() -> None:
    """Wire this kind's validation into task 56's dispatch table once it
    exists. Not called at import — a module importing this one for its
    execution functions (a test, say) must not have a side effect on a
    shared registry."""
    if _workflow_validate is not None:
        _workflow_validate.register_step_kind(
            KIND_STOP, lambda step, where: (validate_stop_step(step), []))
