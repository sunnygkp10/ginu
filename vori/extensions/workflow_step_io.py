"""Step kinds 8 and 9 — `notify` and `wait` (Extensions design §3.5.2,
implementation task 62 `workflowio`).

## `notify` — `{message, channel, surface, data}`

Design §3.5.2 kind 8 is explicit that a notify step's voice half **rides
the existing outbound queue as a `REPORT`** — "inheriting the gap test,
the one-at-a-time rule, expiry and mute gating for free" is the design's
own claim, and `run_notify_step` below makes that literally true rather
than merely similar: it calls `OutboundQueue.push(text,
source=outbound.REPORT, ...)`, the exact call `vori/triggers.py`'s
`_say` already makes (`triggers.py:656`) and the exact `Item` shape
`vori/session.py` already pushes REPORTs with. There is no second queue,
no second TTL and no second delivery path — a notify step's `Item` is
indistinguishable from any other REPORT once it lands, because nothing
downstream (`OutboundQueue.take`/`user_turn`, `Pacing`,
`policy.when_to_speak`) reads *where* an `Item` came from; none of them
carry a notion of "workflow" at all. `scripts/test_extensions_workflow_
step_io.py` proves the four guarantees against the queue's own real
mechanics rather than asserting it from this module's source.

**`channel` is a scoped decision of this task**, the same kind of gap
task 59's `on_item_error` hit: neither design-FINAL.md nor
the extension decisions say what it selects between. The one axis
`outbound.Item` actually has for "how is this said" is `via_model`
(`outbound.py`'s own docstring: delivered "as context to the model ...
rather than read verbatim by the mouth") — so `channel: "direct"`
(default) maps to `via_model=False`, said or shown exactly as the
workflow author wrote it, the same posture `triggers.py`'s `_say` takes
for a status line; `channel: "model"` maps to `via_model=True`, folded
into the model's own words the way a finished task's report already is
(`session.py`'s "background task update — mention it naturally" wrapper).
Nothing else exists to pick between — there is one queue and one mouth.

`surface`+`data` is the OTHER half of a notify step: showing a component
alongside (or instead of) speaking. That push path
(`vori/extensions/surfaces_host.py`, task 22, already landed) is a
completely different mechanism from the outbound queue — a synchronous
render handed to whatever callback the session wired as `on_component`
(`vori/workers.py`'s `show-component` verb). Wiring a *live*
`on_component` into a running workflow is task 65's runner's job, not
this one's, so `run_notify_step` takes an optional `push_component`
callable for exactly that reason: its absence degrades to skipping the
component half, never to blocking the message half, because the message
is the part §3.5.2 makes a promise about.

## `wait` — `{for: trigger|duration|until}`

**Mid-flow only.** A `wait` in first position duplicates the workflow's
own `trigger` field and is refused at save time (`check_wait_position`
below); "first position" means the step named by the workflow's `start`
field, its one declared entry point (task 55, `workflows.py`). The three
payload shapes under `for` are this task's own scoped naming — nothing
upstream spells out `duration`/`until`/`trigger`'s concrete fields either:

| `for` | fields | satisfied when |
|---|---|---|
| `duration` | `seconds` | `seconds` after the step started |
| `until` | `at` | at or after an absolute timestamp |
| `trigger` | `trigger` | the named trigger has fired since the wait began |

This module owns the pure predicate a runner ticks against
(`is_satisfied`) — the same "runner drives it" shape as
`workflow_steps_control.py`'s `resolve_branch`/`run_loop`. *Actually*
blocking (the `threading.Event().wait(interval)` loop `vori/triggers.py`
already runs one of, and persisting a duration/until wait's absolute
deadline across a restart — a monotonic anchor does not survive one,
`vori/clock.py`'s own reasoning for why `wall()` is the durable clock) is
task 65's runner, which does not exist yet. `seconds`/`at` may each be a
literal or a `{{...}}` reference (`vori/extensions/workflow_data.py`, task
57, already landed) resolved by whatever `resolve` callable the caller
hands in — the same seam `workflow_step_agent.py`'s functions use.

A `for: trigger` wait's `trigger` field is a genuine cross-kind reference
(deleting that trigger should be flagged the way deleting a referenced
agent is), so it is registered into `workflow_step_agent.py`'s existing
references scanner rather than a second one here — see that module's
docstring for why one scanner answers "what references this" for every
target kind.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Mapping, Optional

from .workflow_data import has_reference

KIND_NOTIFY = "notify"
KIND_WAIT = "wait"

#: See the module docstring's "`channel` is a scoped decision" section.
NOTIFY_CHANNELS: tuple[str, ...] = ("direct", "model")
DEFAULT_NOTIFY_CHANNEL = "direct"

WAIT_FOR_VALUES: tuple[str, ...] = ("trigger", "duration", "until")

_Resolver = Callable[[str], str]


def _identity(text: str) -> str:
    return text


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


# ── notify: validation ───────────────────────────────────────────────────

def validate_notify_step(step: Mapping[str, Any]) -> list[str]:
    """The kind-specific shape of a `notify` step, the same convention
    `workflow_steps_control.py`'s `validate_branch_step`/`validate_loop_
    step` set: bare messages, no `where` prefix — a caller dispatching by
    kind supplies its own location."""
    problems: list[str] = []
    if step.get("kind") != KIND_NOTIFY:
        problems.append(f"kind: expected {KIND_NOTIFY!r}, got {step.get('kind')!r}")

    message = step.get("message")
    if not isinstance(message, str) or not message.strip():
        problems.append("message: required — what the notify step says")

    channel = step.get("channel", DEFAULT_NOTIFY_CHANNEL)
    if channel not in NOTIFY_CHANNELS:
        problems.append(f"channel: must be one of {', '.join(NOTIFY_CHANNELS)}")

    surface = step.get("surface")
    if surface is not None and (not isinstance(surface, str) or not surface.strip()):
        problems.append("surface: must be a surface slug")

    data = step.get("data")
    if data is not None and not isinstance(data, Mapping):
        problems.append("data: must be a map of field name to value")
    if data is not None and not surface:
        problems.append(
            "data: only meaningful alongside surface — there is nothing "
            "here to fill it into")

    return problems


@dataclass
class NotifyResult:
    """What one `run_notify_step` call did. `pushed` is false only when
    `message` resolved to nothing — task 56's validator refuses an empty
    `message` at save time, so this is a runtime `{{...}}` reference that
    resolved empty, not an authoring mistake this function should paper
    over with a fallback string."""

    pushed: bool
    component_pushed: bool = False
    warning: Optional[str] = None


def run_notify_step(
    step: Mapping[str, Any],
    *,
    outbound_queue: Any,
    workflow_slug: str,
    step_id: str = "",
    resolve: _Resolver | None = None,
    push_component: Callable[[dict[str, Any]], Any] | None = None,
) -> NotifyResult:
    """Kind 8. `outbound_queue` is the SAME `OutboundQueue` the session
    speaks from (`VoiceSession._outbound`) — this function constructs
    nothing of its own and opens no second delivery path, which is the
    whole of what "rides the existing outbound queue" means; see the
    module docstring for the four inherited guarantees this buys for
    free. `resolve` interpolates `{{...}}` (task 57's `workflow_data.
    resolve_text`, handed in by the runner exactly like `run_agent_
    step`'s `resolve`); it defaults to the identity function so this is
    callable standalone, the same convention `workflow_step_agent.py`
    uses.

    The tag is `workflow:<slug>:<step_id>` — the same "a step that runs a
    second time replaces its own entry" instinct `workflow_data.Bag.
    with_step` already holds to: a `notify` step re-run inside a loop
    iteration collapses to its newest wording on a user turn
    (`OutboundQueue.user_turn`) rather than piling up as N stale copies of
    the same announcement.
    """
    resolve = resolve or _identity
    message = resolve(str(step.get("message") or "")).strip()
    channel = step.get("channel") or DEFAULT_NOTIFY_CHANNEL

    from .. import outbound

    if message:
        tag = (f"workflow:{workflow_slug}:{step_id}" if step_id
               else f"workflow:{workflow_slug}")
        outbound_queue.push(message, source=outbound.REPORT, tag=tag,
                            via_model=(channel == "model"))

    component_pushed = False
    warning: str | None = None
    surface = step.get("surface")
    if surface and push_component is not None:
        obj: dict[str, Any] = {"type": "surface", "surface": surface,
                               "data": dict(step.get("data") or {})}
        try:
            component_pushed = bool(push_component(obj))
        except Exception as exc:  # noqa: BLE001 — the message half must
            # never go down with the component half; a surface that fails
            # to render degrades the same way `show-component` already
            # degrades a bad push (surfaces_host.py), never a crash.
            warning = f"surface {surface!r} did not render: {type(exc).__name__}: {exc}"

    return NotifyResult(pushed=bool(message), component_pushed=component_pushed,
                        warning=warning)


# ── wait: validation ─────────────────────────────────────────────────────

def _parse_wall(text: str) -> float | None:
    """`text` as an absolute epoch timestamp (`vori/clock.py`'s `wall()`
    clock — the durable one, since a duration/until wait must survive a
    restart), or `None` if it is not one. Accepts the envelope's own
    minted format (`vori/storage/schema.py`'s `utcnow`,
    `YYYY-MM-DDTHH:MM:SSZ`) and general ISO-8601 with a trailing `Z`."""
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.strip().replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return None


def validate_wait_step(step: Mapping[str, Any]) -> list[str]:
    """The kind-specific shape of a `wait` step, same bare-message
    convention as `validate_notify_step` above."""
    problems: list[str] = []
    if step.get("kind") != KIND_WAIT:
        problems.append(f"kind: expected {KIND_WAIT!r}, got {step.get('kind')!r}")

    for_ = step.get("for")
    if for_ not in WAIT_FOR_VALUES:
        problems.append(f"for: must be one of {', '.join(WAIT_FOR_VALUES)}")
        return problems  # nothing more to check without knowing the shape

    if for_ == "duration":
        seconds = step.get("seconds")
        if isinstance(seconds, str):
            if not has_reference(seconds):
                problems.append(
                    "seconds: a text value must be a {{...}} reference — a "
                    "fixed duration is a number")
        elif not (_is_number(seconds) and seconds > 0):
            problems.append("seconds: must be a positive number of seconds")
    elif for_ == "until":
        at = step.get("at")
        if not isinstance(at, str) or not at.strip():
            problems.append("at: required — an absolute time to wait until")
        elif not has_reference(at) and _parse_wall(at) is None:
            problems.append(
                f"at: {at!r} is not a recognised timestamp — use "
                f"YYYY-MM-DDTHH:MM:SSZ")
    elif for_ == "trigger":
        trigger = step.get("trigger")
        if not isinstance(trigger, str) or not trigger.strip():
            problems.append(
                "trigger: required — which trigger this step waits for")

    return problems


def _iter_all_steps(steps: Any):
    """Every step, top-level and nested inside a `loop` body. A two-line
    walk duplicated from `workflow_step_agent.py`'s private `_iter_steps`
    rather than imported — that one is that module's own implementation
    detail, not a shared mechanism task 14's registry (or anything else)
    exposes."""
    for step in steps or []:
        if not isinstance(step, Mapping):
            continue
        yield step
        if step.get("kind") == "loop" and isinstance(step.get("body"), list):
            yield from _iter_all_steps(step["body"])


def check_wait_position(env: Mapping[str, Any]) -> list[str]:
    """WF spec (§3.5.2 kind 9): a `wait` in first position is meaningless
    — that's the workflow's own `trigger` field. "First position" is the
    step the workflow's `start` names, its one declared entry point (task
    55's `workflows.py`); nothing runs before it, so a `wait` there can
    never be mid-flow.

    Task 56's validator should call this against the whole definition
    once it exists — there is no landed whole-workflow validation pass to
    wire it into yet (`workflow_data.check_workflow` is scoped to
    `{{...}}` references only, not step-kind placement rules, and
    `workflow_steps_control.py` has no such pass either). Reachable
    directly until then, the same way `workflows.py`'s own `_refuse_
    steps` means no workflow can carry a `wait` step at all yet."""
    start = env.get("start")
    if not isinstance(start, str) or not start:
        return []
    for step in _iter_all_steps(env.get("steps")):
        if step.get("id") == start:
            if step.get("kind") == KIND_WAIT:
                return [
                    "start: a workflow cannot begin on a wait step — "
                    "that is what the workflow's own trigger field is for"]
            return []
    return []


# ── wait: the pure predicate a runner ticks against ──────────────────────

def duration_deadline(step: Mapping[str, Any], *, started_at: float,
                      resolve: _Resolver | None = None) -> float:
    """The absolute wall-clock instant a `for: duration` wait resolves at.
    `started_at` is the wall-clock moment the step began — the runner's to
    supply and persist in the run-state file (design §3.5.3: "the run
    state file... holds the cursor"), never this module's to remember."""
    resolve = resolve or _identity
    seconds = step.get("seconds")
    if isinstance(seconds, str):
        seconds = resolve(seconds)
    try:
        seconds = float(seconds)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        # Fail OPEN, not closed: a wait that cannot compute its own
        # deadline must not hang a run forever on bad data — the same
        # "never die silently" instinct WF-16 states for step failure.
        seconds = 0.0
    return started_at + max(seconds, 0.0)


def until_deadline(step: Mapping[str, Any], *,
                   resolve: _Resolver | None = None) -> float | None:
    """The absolute wall-clock instant a `for: until` wait resolves at, or
    `None` when `at` does not resolve to a real timestamp."""
    resolve = resolve or _identity
    at = resolve(str(step.get("at") or ""))
    return _parse_wall(at)


def wait_trigger_slug(step: Mapping[str, Any]) -> str:
    """Which trigger a `for: trigger` wait blocks on — the runner's cue
    for what to watch (`vori/extensions/trigger_state.py`) or arm (task
    64's `arms`)."""
    return str(step.get("trigger") or "")


def is_satisfied(
    step: Mapping[str, Any],
    *,
    now_wall: float,
    started_at_wall: float | None = None,
    resolve: _Resolver | None = None,
    trigger_fired: bool = False,
) -> bool:
    """Has this `wait` step's condition been met? Pure — no clock of its
    own and no trigger-state lookup of its own, the same "runner drives
    it" shape as `workflow_steps_control.py`'s `resolve_branch`/
    `run_loop`. `trigger_fired` is the caller's own answer to "has the
    named trigger fired since this wait began" — `trigger_state.py`'s
    business, not this module's. `for: until`'s `None` deadline (an
    unresolvable `at`) reads as already satisfied — the same fail-open
    call `duration_deadline` makes, for the same reason."""
    for_ = step.get("for")
    if for_ == "duration":
        anchor = started_at_wall if started_at_wall is not None else now_wall
        deadline = duration_deadline(step, started_at=anchor, resolve=resolve)
        return now_wall >= deadline
    if for_ == "until":
        deadline = until_deadline(step, resolve=resolve)
        return deadline is None or now_wall >= deadline
    if for_ == "trigger":
        return bool(trigger_fired)
    raise ValueError(
        f"wait step 'for' must be one of {WAIT_FOR_VALUES}, not {for_!r}")
