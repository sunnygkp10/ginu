"""Save-time validation and the enable gate for workflows (Extensions
design §3.5.2/§3.5.3, implementation task 56 `workflowvalidate`).

**This module is the safety mechanism decision 10a substitutes for a
draft/published lifecycle.** There is no draft state; the file is the
truth. What stands in its place is two guards, and the second one lives
here: a workflow is created disabled (`workflows.create_workflow`, task
55), and **flipping `enabled` false→true re-runs this entire pass and
refuses, naming what is missing, if anything fails**. The risk the user named
was a half-written graph switching itself on, so the gate is on the write
path itself (`set_enabled`, and `workflows.update_workflow` when a patch
carries `enabled: true`) rather than on a UI button somebody could route
around.

**Nothing is ever cached as "already checked."** There is no memo, no
`validated_at` stamp and no fast path keyed on the definition hash. A
definition names agents, skills, integrations, surfaces, triggers and
other workflows, all of which can be deleted while this workflow sits
disabled — so a verdict reached five minutes ago is not evidence about
now. Every enable pays for a full walk; the walk is cheap and the wrong
answer is not.

## Where the pass bites, and where it only speaks

**A write that would leave a workflow ON has to pass everything. A write
that leaves it OFF is never refused.** That is the whole enforcement rule,
deliberately one sentence: every extra branch in a safety mechanism is
somewhere it can be wrong.

Nothing is lost by not refusing a disabled save, because a disabled
workflow cannot run, and two things need it. Creating by voice is an
interview of one question at a time (§3.5.5) — a step naming the step you
have not described yet is the normal state of every workflow halfway
through being built, and refusing that save ends the interview. And
**turning a broken workflow off must always work**: a switch that can jam
in the on position is worse than anything validation prevents.

Those saves are not silent. `report_for` returns the same pass for the
builder to render inline on the offending node, which is the design's own
"an invalid graph is never silently unsaveable" (§3.5.5). The design also
calls WF-25, the `mcp` refusal and the `subflow` graph checks "save-time"
errors; they are, in the sense that matters — caught before anything can
run, never a runtime surprise — and here that moment is the enable.

The two lists differ in what a person should do about them, not in what
they block. `problems` are wrong now: an unknown step kind, a `next`
naming a step that is not in the file, a cycle through `subflow`, an `mcp`
integration in a `call` step, a trigger entry point that would have to
interview somebody at 3am (WF-25). `warnings` are **cross-item references
to something that does not exist yet** — an `agent` step naming an agent
nobody has created — which is what "every step resolves to something real"
comes to in practice: you may write it down before it exists, you may not
switch it on before it exists. `triggers.py:_check_ref` already draws that
line in the same place, and this file keeps the two areas consistent
rather than inventing a second rule.

## What this file owns and what it defers

The common step envelope (`id`, `kind`, `title`, `phase`, `next`, `retry`,
`timeout_s`, `on_error`, `set`/`append`, `arms`), the whole graph — edge
resolution, scope, the top-to-bottom rule and its one checkpoint
exception, the `subflow` reference walk with its cycle and depth
counters — and the two named rules that must exist from day one (WF-25 and
the `mcp`-in-`call` refusal).

The **per-kind** field tables below are the design's own required fields
(§3.5.2), stated here so that no step kind can arrive validated by nothing
at all. Tasks 58-64 own the real semantics of each kind and extend their
own entry through `register_step_kind` — the same seam
`triggers.register_source_variant` gives trigger sources — rather than
editing this file's table. Task 57's `{{…}}` expression resolution folds
in through `register_expression_checker` for the same reason: it is a
save-time error there too, and it belongs in this one pass, not a second
one somebody could forget to run.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

from ..state.registry import HandlerError
from . import index as ext_index

#: The ten step kinds (§3.5.2, WF-11). A workflow may contain nothing
#: else — an unknown kind is refused rather than carried, because a step
#: nothing can execute is a hang dressed up as a graph.
STEP_KINDS: tuple[str, ...] = (
    "agent", "skill", "checkpoint", "branch", "loop", "call", "subflow",
    "notify", "wait", "stop",
)

#: `on_error` per step (§3.5.2). `step` additionally needs a target — see
#: `_error_route`.
ON_ERROR_ROUTES: tuple[str, ...] = ("workflow", "stop", "continue", "step")

#: `agent` step `mode` (§3.5.2 kind 1).
AGENT_MODES: tuple[str, ...] = ("worker", "inline")

#: WF-26. The chain of workflows reachable through `subflow`, **counting
#: the root**: `root → child → grandchild` is 3 and allowed; one more hop
#: is refused. Stated as a count of workflows rather than of hops because
#: that is the number a person can see on the canvas.
MAX_SUBFLOW_DEPTH = 3

#: WF-O2, converged — the exact sentence from the design, used verbatim so
#: the refusal a person hears is the one the design promised.
MCP_CALL_REFUSAL = (
    "an `mcp`-kind integration cannot be reached by a `call` step at all "
    "— it is reached through an `agent` step, which is where the MCP "
    "client actually lives"
)

#: A step id has to survive being interpolated into `{{steps.<id>.text}}`
#: (§3.5.2's data-flow grammar, task 57), so a dot, a space or a brace in
#: one would make an expression unparseable. Constrained here rather than
#: discovered there.
STEP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

#: Which kind of item each per-kind reference field points at, for the
#: cross-item existence check. `subflow.workflow` is deliberately absent:
#: a missing subflow target is a *problem*, not a warning, because the
#: cycle and depth walk cannot run through a workflow that is not there
#: (§3.5.2 kind 7, "the target exists").
_REF_FIELDS: dict[str, tuple[tuple[str, str], ...]] = {
    "agent": (("agent", "agent"), ("surface", "surface")),
    "skill": (("skill", "skill"), ("surface", "surface")),
    "checkpoint": (("surface", "surface"),),
    "call": (("integration", "integration"),),
    "notify": (("surface", "surface"),),
}

#: The design's own required fields per kind (§3.5.2). Extended, never
#: replaced, by `register_step_kind`.
_REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "agent": ("agent", "prompt"),
    "skill": ("skill",),
    "checkpoint": ("ask",),
    "branch": ("cases",),
    "loop": ("over", "body"),
    "call": ("integration", "run"),
    "subflow": ("workflow",),
    "notify": ("message",),
    "wait": ("for",),
    "stop": (),
}


# ── the report ───────────────────────────────────────────────────────────

@dataclass
class Report:
    """What one validation pass found. `problems` refuse a save;
    `warnings` refuse an *enable* and nothing else."""

    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        """Nothing outstanding at all."""
        return not self.problems and not self.warnings

    #: A workflow may be switched on only when the pass is clean — both
    #: lists, not just the loud one.
    enableable = clean

    def all_messages(self) -> list[str]:
        """Everything found, problems first, in the order a person would
        want to fix them."""
        return list(self.problems) + list(self.warnings)

    def merge(self, other: "Report") -> None:
        self.problems.extend(other.problems)
        self.warnings.extend(other.warnings)


# ── seams for tasks 57-64 ────────────────────────────────────────────────

StepValidator = Callable[[dict[str, Any], str], tuple[list[str], list[str]]]
ExpressionChecker = Callable[[dict[str, Any]], tuple[list[str], list[str]]]

_STEP_VALIDATORS: dict[str, list[StepValidator]] = {}
_EXPRESSION_CHECKERS: list[ExpressionChecker] = []


def _identity_of(fn: Any) -> tuple[str, str]:
    """What makes two registrations *the same* registration.

    Not the function object: `boot.wire()` is called twice in one process
    (an e2e test boots a session, tears it down and boots another) and a
    module's `register()` may hand over a freshly built closure or lambda
    each time, so `is` would see two strangers and stack two copies of the
    same check — every problem reported twice, in the one place a person
    is reading a refusal carefully. Where the function was *defined* does
    not change between calls, and that is what this keys on.
    """
    return (getattr(fn, "__module__", ""), getattr(fn, "__qualname__", ""))


def register_step_kind(kind: str, validator: StepValidator, *,
                       required: tuple[str, ...] | None = None) -> None:
    """Tasks 58-64: register the real semantics of one step kind.

    `validator(step, where) -> (problems, warnings)`, where `where` is the
    human anchor for messages (`"step `triage`"`). `required`, when given,
    replaces this file's placeholder required-field list for that kind —
    the task that owns a kind owns its fields.

    **This is the one step-kind registry.** `workflows.register_step_kind`
    is a door onto it, not a rival: registering here adds *semantics* to a
    kind that already exists, and never grants a kind existence. The ten
    are closed (WF-11), so `STEP_KINDS` alone decides what a workflow may
    contain and an eleventh arriving here is a bug in the caller, not an
    extension point.

    Idempotent: registering the same validator twice is the second call
    doing nothing. See `_identity_of`.
    """
    if kind not in STEP_KINDS:
        raise ValueError(
            f"{kind!r} is not one of the ten step kinds: {', '.join(STEP_KINDS)}")
    seen = _STEP_VALIDATORS.setdefault(kind, [])
    if not any(_identity_of(v) == _identity_of(validator) for v in seen):
        seen.append(validator)
    if required is not None:
        _REQUIRED_FIELDS[kind] = tuple(required)


def register_expression_checker(checker: ExpressionChecker) -> None:
    """Task 57: fold `{{…}}` reference resolution into this pass.

    `checker(env) -> (problems, warnings)` over the whole definition, since
    a reference's legality depends on which steps precede the one making
    it. An unresolved reference is a save-time error (§3.5.2), so it belongs
    in this pass rather than in a second one a caller could skip.

    Idempotent on the same terms as `register_step_kind`.
    """
    if any(_identity_of(c) == _identity_of(checker) for c in _EXPRESSION_CHECKERS):
        return
    _EXPRESSION_CHECKERS.append(checker)


def registered_step_kinds() -> tuple[str, ...]:
    """Which of the ten have real semantics wired in, in `STEP_KINDS`
    order. A kind absent from this is still legal in a definition — it is
    simply validated by nothing beyond its required fields, which is the
    state `scripts/test_extensions_boot.py` asserts nobody is in."""
    return tuple(k for k in STEP_KINDS if _STEP_VALIDATORS.get(k))


def step_validators(kind: str) -> tuple[StepValidator, ...]:
    """Every validator registered for one kind — read-only, for a caller
    running the same per-kind semantics outside this pass
    (`workflows._validate_steps` does, on the write path)."""
    return tuple(_STEP_VALIDATORS.get(kind, ()))


def required_fields(kind: str) -> tuple[str, ...]:
    """The fields a step of this kind cannot run without, after whichever
    task owns the kind has had its say through `register_step_kind`."""
    return tuple(_REQUIRED_FIELDS.get(kind, ()))


# ── small predicates ─────────────────────────────────────────────────────

def _is_text(v: Any) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _pos_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def _nonneg_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0


def _tick(s: Any) -> str:
    return f"`{s}`"


# ── the step scope: a flat list, or a loop's contained body ──────────────

@dataclass
class _Scope:
    """One `steps` list — the workflow's own, or the `body` a `loop`
    contains. Edges may only name a step in the same scope, which is the
    mechanical form of "the loop **contains** its body rather than wiring a
    back-edge" (§3.5.2 kind 5): a body step cannot jump out of the loop and
    an outside step cannot jump into it."""

    label: str
    ids: list[str] = field(default_factory=list)
    #: id → position, for the top-to-bottom rule.
    order: dict[str, int] = field(default_factory=dict)
    #: id → the step map itself, so an edge's source kind can be checked.
    steps: dict[str, dict[str, Any]] = field(default_factory=dict)


def _collect_scope(steps: Any, label: str, report: Report,
                   taken: set[str]) -> _Scope | None:
    """Build one scope's id table, refusing duplicate and malformed ids.
    Returns `None` when `steps` is not a list of maps at all — there is no
    graph to walk in that case and every later message would be noise.

    `taken` spans the **whole workflow**, not this scope: the per-run
    result bag is keyed by step id (§3.5.2), so a step inside a loop body
    reusing an id from outside it would overwrite that step's result and
    make `{{steps.<id>.text}}` mean two different things. Edges are scoped;
    identity is not.
    """
    scope = _Scope(label=label)
    if not isinstance(steps, list):
        report.problems.append(
            f"{label}: must be a list of steps, each a map with an `id` and a `kind`")
        return None
    for i, step in enumerate(steps):
        where = f"{label}[{i}]"
        if not isinstance(step, dict):
            report.problems.append(f"{where}: must be a map")
            continue
        step_id = step.get("id")
        if not isinstance(step_id, str) or not STEP_ID_RE.match(step_id):
            report.problems.append(
                f"{where}.id: required — letters, digits, hyphens and "
                f"underscores, so it can be named in a {{{{steps.<id>}}}} "
                f"reference")
            continue
        if step_id in taken:
            report.problems.append(
                f"two steps are both called {_tick(step_id)} — a step id is "
                f"how everything else names it, and how its result is "
                f"filed, so it has to be unique across the whole workflow")
            continue
        taken.add(step_id)
        scope.order[step_id] = i
        scope.ids.append(step_id)
        scope.steps[step_id] = step
    return scope


# ── edges ────────────────────────────────────────────────────────────────

def _edge_targets(value: Any) -> list[str]:
    """`next` is a step id, or a list of them for parallel fan-out
    (§3.5.2)."""
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str)]
    return []


def _check_edge(source_id: str, source_kind: str, target: Any, scope: _Scope,
                report: Report, *, where: str, back_edge_ok: bool) -> None:
    """One edge. Three ways it can be wrong, in the order a person would
    notice them: it names nothing, it names something that is not here, or
    it points backwards.

    The backwards rule is §3.5.2's "strictly top-to-bottom with one
    exception": only a `checkpoint`'s own outputs may name an earlier step,
    because "draft → show me → revise → show me again" is a real shape and
    a human plus `max_step_runs` bound it. Every other back-edge is an
    unbounded loop with nobody watching, which is the out-of-control case
    that made validation the price of enabling at all.
    """
    if not isinstance(target, str) or not target.strip():
        report.problems.append(f"{where}: must name a step by its id")
        return
    if target not in scope.order:
        report.problems.append(
            f"{_tick(source_id)} sends to {_tick(target)}, which doesn't exist"
            + (f" in {scope.label}" if scope.label != "steps" else ""))
        return
    if target == source_id and not back_edge_ok:
        report.problems.append(
            f"{_tick(source_id)} sends to itself, which would never finish")
        return
    if scope.order[target] <= scope.order[source_id] and not back_edge_ok:
        report.problems.append(
            f"{_tick(source_id)} sends backwards to {_tick(target)} — a "
            f"workflow runs top to bottom, and only a checkpoint may send "
            f"back to an earlier step, because only a checkpoint waits for "
            f"a person")
        return


# ── per-kind checks ──────────────────────────────────────────────────────

def _missing(ref_kind: str, slug: str) -> bool:
    """Whether `ref_kind:slug` is genuinely not there.

    `ext_index.knows` is the guard, and it is the difference between an
    accusation and a wiring bug: an area that has not registered answers
    `None` to every lookup, so without this a session that had not yet
    wired up Agents would refuse to enable every workflow that names one,
    naming agents that are sitting right there in the vault. Silence about
    a kind we cannot see beats a confident wrong refusal — and the enable
    gate is exactly the place a confident wrong refusal costs the most
    trust.
    """
    return ext_index.knows(ref_kind) and ext_index.get(ref_kind, slug) is None


def _check_refs(step: dict[str, Any], kind: str, where: str,
                report: Report) -> None:
    """Cross-item references — a warning while the named item does not
    exist, promoted to a refusal at enable (see the module docstring)."""
    for field_name, ref_kind in _REF_FIELDS.get(kind, ()):
        slug = step.get(field_name)
        if slug is None or slug == "":
            continue
        if not isinstance(slug, str):
            report.problems.append(f"{where}.{field_name}: must be a slug")
            continue
        if _missing(ref_kind, slug):
            report.warnings.append(
                f"{where} names the {ref_kind} {_tick(slug)}, which doesn't "
                f"exist — create it before turning this workflow on")


def _check_call_step(step: dict[str, Any], where: str, report: Report) -> None:
    """The `mcp` refusal (WF-O2). The real `call` semantics — probe,
    repair once, retry once — land with task 61; this check exists now
    because the rule has to hold from the first workflow anyone writes,
    not from the day the runner can execute one.

    A `call` naming an integration that does not exist yet stays a warning
    like every other cross-item reference; it is only when the integration
    IS there and IS `mcp`-kind that this is a hard refusal, because then
    the answer is known and it is no."""
    slug = step.get("integration")
    if not isinstance(slug, str) or not slug:
        return
    row = ext_index.get("integration", slug)
    if row is None:
        return
    if row.get("integration_kind") == "mcp":
        report.problems.append(
            f"{where} calls the integration {_tick(slug)}: {MCP_CALL_REFUSAL}")


def _check_agent_step(step: dict[str, Any], where: str, report: Report) -> None:
    mode = step.get("mode")
    if mode is not None and mode not in AGENT_MODES:
        report.problems.append(
            f"{where}.mode: {mode!r} must be {' or '.join(AGENT_MODES)}")
    # WF-27 — a workflow never names a model or a tier; the agent
    # definition decides, so that model churn lands in one table.
    for banned in ("model", "tier"):
        if step.get(banned) not in (None, ""):
            report.problems.append(
                f"{where} names a {banned} — a workflow never picks one. The "
                f"agent it names decides, so there is one place model changes "
                f"land")


def _check_branch_step(step: dict[str, Any], step_id: str, scope: _Scope,
                       where: str, report: Report) -> None:
    cases = step.get("cases")
    if not isinstance(cases, list) or not cases:
        report.problems.append(
            f"{where}.cases: required — at least one `{{when, next}}` case")
    else:
        for i, case in enumerate(cases):
            case_where = f"{where}.cases[{i}]"
            if not isinstance(case, dict):
                report.problems.append(f"{case_where}: must be a map")
                continue
            if "when" not in case:
                report.problems.append(f"{case_where}.when: required")
            _check_edge(step_id, "branch", case.get("next"), scope, report,
                        where=f"{case_where}.next", back_edge_ok=False)
    if step.get("else") is not None:
        _check_edge(step_id, "branch", step.get("else"), scope, report,
                    where=f"{where}.else", back_edge_ok=False)


def _check_checkpoint_step(step: dict[str, Any], step_id: str, scope: _Scope,
                           where: str, report: Report) -> None:
    options = step.get("options")
    if options is not None and not isinstance(options, list):
        report.problems.append(f"{where}.options: must be a list of options")
    outputs = step.get("outputs")
    if outputs is None:
        return
    if not isinstance(outputs, dict):
        report.problems.append(
            f"{where}.outputs: must map each option to the step it goes to")
        return
    # An option is a bare word or a `{id, label}` map
    # (`workflow_checkpoint._options`); an output is keyed by the id.
    known = ({str(o.get("id") or "") if isinstance(o, dict) else str(o)
              for o in options} if isinstance(options, list) else None)
    for option, target in outputs.items():
        out_where = f"{where}.outputs[{option!r}]"
        if known is not None and str(option) not in known:
            report.problems.append(
                f"{out_where}: {option!r} is not one of the options this "
                f"checkpoint offers")
        # The one back-edge exception in the whole model (§3.5.2).
        _check_edge(step_id, "checkpoint", target, scope, report,
                    where=out_where, back_edge_ok=True)


def _check_step_common(step: dict[str, Any], step_id: str, scope: _Scope,
                       where: str, report: Report) -> None:
    if "title" in step and not isinstance(step["title"], str):
        report.problems.append(f"{where}.title: must be text")
    # `phase` is a label the author writes, and the run timeline groups
    # consecutive steps that share one. Never parsed from the step id.
    if "phase" in step and step["phase"] is not None and not isinstance(step["phase"], str):
        report.problems.append(f"{where}.phase: must be text — a label such as `Phase 2`")
    # `fail: true` marks a step inside a parallel branch as that branch's
    # failure (§5.2 of the workflow redesign). Only its type is checked
    # here; where it may appear is the fan-out shape check's business.
    if "fail" in step and not isinstance(step["fail"], bool):
        report.problems.append(f"{where}.fail: must be true or false")
    # `lock: <name>` — the step starts only while it holds that name,
    # machine-wide (workflow redesign §5.2, D19).
    if "lock" in step and step["lock"] is not None:
        from .workflow_locks import LOCK_NAME_RE

        lock = step["lock"]
        if not isinstance(lock, str) or not (
                LOCK_NAME_RE.match(lock) or ("{{" in lock and lock.strip())):
            report.problems.append(
                f"{where}.lock: must be a name — letters, digits and `-_.:/`, "
                f"such as `merge:ds-build`")

    retry = step.get("retry")
    if retry is not None:
        if not isinstance(retry, dict):
            report.problems.append(
                f"{where}.retry: must be a map of `{{attempts, backoff_s}}`")
        else:
            if "attempts" in retry and not (
                    isinstance(retry["attempts"], int)
                    and not isinstance(retry["attempts"], bool)
                    and retry["attempts"] >= 0):
                report.problems.append(
                    f"{where}.retry.attempts: must be a whole number, zero or more")
            if "backoff_s" in retry and not _nonneg_num(retry["backoff_s"]):
                report.problems.append(
                    f"{where}.retry.backoff_s: must be a number of seconds, "
                    f"zero or more")

    if step.get("timeout_s") is not None and not _pos_int(step["timeout_s"]):
        report.problems.append(
            f"{where}.timeout_s: must be a positive whole number of seconds")

    _check_error_route(step, step_id, scope, where, report)

    for prop in ("set", "append"):
        if prop in step and not isinstance(step[prop], dict):
            report.problems.append(
                f"{where}.{prop}: must be a map of var name to value")

    arms = step.get("arms")
    if arms is not None:
        if not isinstance(arms, list):
            report.problems.append(
                f"{where}.arms: must be a list of trigger slugs")
        else:
            for slug in arms:
                if not isinstance(slug, str) or not slug:
                    report.problems.append(
                        f"{where}.arms: every entry must be a trigger slug")
                elif _missing("trigger", slug):
                    report.warnings.append(
                        f"{where} arms the trigger {_tick(slug)}, which doesn't "
                        f"exist — create it before turning this workflow on")


def _error_route(step: dict[str, Any]) -> tuple[Any, Any]:
    """`on_error` is either the route itself or `{route, step}` — the map
    form is what "`on_error: step` routing to a checkpoint" (§3.5.3) needs
    somewhere to put the target."""
    on_error = step.get("on_error")
    if isinstance(on_error, dict):
        return on_error.get("route"), on_error.get("step")
    return on_error, step.get("on_error_step")


def _check_error_route(step: dict[str, Any], step_id: str, scope: _Scope,
                       where: str, report: Report) -> None:
    route, target = _error_route(step)
    if route is None:
        return
    if route not in ON_ERROR_ROUTES:
        report.problems.append(
            f"{where}.on_error: {route!r} must be one of "
            f"{', '.join(ON_ERROR_ROUTES)}")
        return
    if route != "step":
        return
    if target is None:
        report.problems.append(
            f"{where}.on_error: routing to a step means naming which one — "
            f"`on_error: {{route: step, step: <id>}}`")
        return
    # An error route is allowed to point backwards: it is not the normal
    # path, it is where a failure hands back, and "retry the fix twice then
    # hand back to me" (§3.5.3) is exactly a backward hand-off.
    _check_edge(step_id, str(step.get("kind")), target, scope, report,
                where=f"{where}.on_error.step", back_edge_ok=True)


# ── walking one scope ────────────────────────────────────────────────────

def _walk_scope(steps: Any, label: str, report: Report,
                subflows: list[tuple[str, str]], *,
                taken: set[str] | None = None,
                extra_kinds: tuple[str, ...] = ()) -> _Scope | None:
    """Validate every step in one `steps` list and recurse into any loop
    body. `subflows` collects `(step_id, workflow_slug)` for the reference
    walk, which happens once at the top rather than per scope; `taken`
    carries step-id uniqueness across every scope in the workflow."""
    taken = taken if taken is not None else set()
    scope = _collect_scope(steps, label, report, taken)
    if scope is None:
        return None

    for step_id in scope.ids:
        step = scope.steps[step_id]
        where = f"step {_tick(step_id)}"
        kind = step.get("kind")
        if kind not in STEP_KINDS and kind not in extra_kinds:
            report.problems.append(
                f"{where}: {kind!r} is not something a workflow can do. The "
                f"ten kinds are {', '.join(STEP_KINDS)}")
            continue

        for required in _REQUIRED_FIELDS.get(kind, ()):
            if step.get(required) in (None, "", [], {}):
                report.problems.append(
                    f"{where} is a {kind} step with no `{required}` — a {kind} "
                    f"step cannot run without one")

        _check_step_common(step, step_id, scope, where, report)
        _check_refs(step, kind, where, report)

        # `next` — every kind carries it except the ones that own their own
        # outgoing edges (`branch` through its cases, `checkpoint` through
        # its outputs) and `stop`, which is a terminus by definition.
        nxt = step.get("next")
        if kind == "stop" and nxt is not None:
            report.problems.append(
                f"{where} is a stop, so nothing follows it — remove its `next`")
        elif nxt is not None and not isinstance(nxt, (str, list)):
            report.problems.append(
                f"{where}.next: must name a step by its id, or list several "
                f"to run them in parallel")
        elif isinstance(nxt, list) and any(not isinstance(t, str) for t in nxt):
            report.problems.append(
                f"{where}.next: every entry must be a step id")
        elif label != "steps" and isinstance(nxt, list) and len(nxt) > 1:
            report.problems.append(
                f"{where} fans out inside a loop body — a loop runs its body "
                f"one step after another, so parallel steps cannot sit in it")
        else:
            for target in _edge_targets(nxt):
                _check_edge(step_id, str(kind), target, scope, report,
                            where=f"{where}.next", back_edge_ok=False)

        if kind in ("agent", "skill") and step.get("project") is not None \
                and not isinstance(step["project"], str):
            report.problems.append(
                f"{where}.project: must be a project's name or slug — it picks "
                f"which repo the step's worker runs in")
        if kind == "agent":
            _check_agent_step(step, where, report)
        elif kind == "call":
            _check_call_step(step, where, report)
        elif kind == "branch":
            _check_branch_step(step, step_id, scope, where, report)
        elif kind == "checkpoint":
            _check_checkpoint_step(step, step_id, scope, where, report)
        elif kind == "subflow":
            target = step.get("workflow")
            if isinstance(target, str) and target:
                subflows.append((step_id, target))
        elif kind == "loop":
            if step.get("body") is not None:
                _walk_scope(step["body"], f"step {_tick(step_id)} body",
                            report, subflows, taken=taken,
                            extra_kinds=extra_kinds)

        for validator in _STEP_VALIDATORS.get(str(kind), ()):
            extra_problems, extra_warnings = validator(step, where)
            report.problems.extend(extra_problems)
            report.warnings.extend(extra_warnings)

    return scope


def _check_reachable(scope: _Scope, start: Any, report: Report) -> None:
    """Anything the run can never arrive at. A warning, never a refusal:
    a step parked mid-build is a normal state during a voice interview,
    and refusing to save it would make the interview impossible."""
    if not scope.ids or not isinstance(start, str) or start not in scope.order:
        return
    seen: set[str] = set()
    frontier = [start]
    while frontier:
        step_id = frontier.pop()
        if step_id in seen:
            continue
        seen.add(step_id)
        step = scope.steps[step_id]
        outgoing = list(_edge_targets(step.get("next")))
        if step.get("kind") == "branch":
            for case in step.get("cases") or []:
                if isinstance(case, dict):
                    outgoing.extend(_edge_targets(case.get("next")))
            outgoing.extend(_edge_targets(step.get("else")))
        if step.get("kind") == "checkpoint" and isinstance(step.get("outputs"), dict):
            for target in step["outputs"].values():
                outgoing.extend(_edge_targets(target))
        _route, error_target = _error_route(step)
        outgoing.extend(_edge_targets(error_target))
        frontier.extend(t for t in outgoing if t in scope.order)
    for step_id in scope.ids:
        if step_id not in seen:
            report.warnings.append(
                f"nothing reaches step {_tick(step_id)} — it will never run")


# ── parallel fan-out (workflow redesign §5.2) ───────────────────────────

def _check_fan_outs(steps: list[Any], report: Report) -> None:
    """The one fan-out shape this version accepts, and the fields that
    only mean something inside it (`workflow_fanout` does the graph
    work; the runner reads the same answer, so they cannot disagree)."""
    from . import workflow_fanout as fanout

    fans = fanout.fan_outs(steps)
    in_branch: set[str] = set()
    firsts: set[str] = set()
    for fan_id in fans:
        found = fanout.shape(steps, fan_id)
        report.problems.extend(found.problems)
        report.warnings.extend(found.warnings)
        firsts.update(found.branches)
        for members in found.branches.values():
            in_branch.update(members)
    for step in steps if isinstance(steps, list) else []:
        if not isinstance(step, dict) or not isinstance(step.get("id"), str):
            continue
        sid, where = step["id"], f"step {_tick(step['id'])}"
        if "on_branch_error" in step:
            value = step["on_branch_error"]
            if sid not in fans:
                report.problems.append(
                    f"{where}.on_branch_error: only a step that fans out to "
                    f"parallel branches has branches to fail")
            elif value not in fanout.BRANCH_POLICIES:
                report.problems.append(
                    f"{where}.on_branch_error: {value!r} must be one of "
                    f"{', '.join(fanout.BRANCH_POLICIES)}")
        if step.get("fail") is True and sid not in in_branch:
            report.problems.append(
                f"{where}.fail: only means something inside a parallel branch — "
                f"outside one, end the run with a `stop` step")
        if "touches" in step and sid not in firsts:
            report.problems.append(
                f"{where}.touches: goes on the first step of a parallel branch")


# ── the subflow reference graph (WF-26) ─────────────────────────────────

def _walk_subflows(subflows: list[tuple[str, str]], report: Report,
                   *, chain: tuple[str, ...], loader) -> None:
    """The cycle and depth counter. The full graph walk lands with task 63
    (`workflowsubflow`) which owns the step's real semantics — the entry
    point and the counters belong here now, because a cycle discovered at
    run time is the out-of-control case, and by then it is running.

    `chain` is the workflows entered so far, root first. A slug already in
    it is a cycle and is named as the loop it is, not as a depth failure.
    """
    for step_id, target in subflows:
        where = f"step {_tick(step_id)}"
        if target in chain:
            loop = " → ".join(chain + (target,))
            report.problems.append(
                f"{where} calls the workflow {_tick(target)}, which comes back "
                f"round to itself: {loop}. A workflow cannot contain itself")
            continue
        child = loader(target)
        if child is None:
            report.problems.append(
                f"{where} calls the workflow {_tick(target)}, which doesn't exist")
            continue
        if len(chain) + 1 > MAX_SUBFLOW_DEPTH:
            report.problems.append(
                f"{where} calls the workflow {_tick(target)}, which nests "
                f"workflows {len(chain) + 1} deep. The limit is "
                f"{MAX_SUBFLOW_DEPTH} — past that nobody can hold what is "
                f"running in their head")
            continue
        _check_child_inputs(step_id, target, child, report)
        child_subflows: list[tuple[str, str]] = []
        child_report = Report()
        _walk_scope(child.get("steps") or [], "steps", child_report, child_subflows)
        # Only the reference graph travels up: a child's own field problems
        # are its own file's business and are reported when that file is
        # saved. A cycle or a depth overrun, though, is a property of THIS
        # workflow's graph and has to refuse THIS save.
        _walk_subflows(child_subflows, report,
                       chain=chain + (target,), loader=loader)


def _check_child_inputs(step_id: str, target: str, child: dict[str, Any],
                        report: Report) -> None:
    """Placeholder for §3.5.2 kind 7's "missing required child inputs the
    parent does not bind are a save-time error, not a runtime ask."

    TODO(task 63, `workflowsubflow`): the binding half needs the step's
    `inputs` map, whose shape that task owns. The rule is recorded here so
    that the check has one home when it lands, rather than being invented
    somewhere else.
    """
    return


# ── WF-25 ────────────────────────────────────────────────────────────────

def _check_trigger_inputs(env: dict[str, Any], report: Report) -> None:
    """A trigger- or hook-started run has no conversation to draw an input
    from, so a workflow with a trigger entry point and a required input
    with no default is refused at save time (WF-25). An unanswerable ask at
    3am is a hang, not a question.

    A `default` present but null counts as absent: `default:` on its own
    line in YAML reads as None, and treating that as "has a default" would
    hand the runner a null it would then have to ask about anyway."""
    if env.get("trigger") in (None, {}, ""):
        return
    inputs = env.get("inputs")
    if not isinstance(inputs, list):
        return
    for item in inputs:
        if not isinstance(item, dict) or not item.get("required"):
            continue
        if item.get("default") is not None:
            continue
        name = item.get("name") or "?"
        report.problems.append(
            f"input {_tick(name)} is required and has no default, but this "
            f"workflow starts from a trigger. There would be nobody to ask "
            f"at the moment it fires — give it a default, or make it not "
            f"required")


# ── the pass ─────────────────────────────────────────────────────────────

def _default_loader(slug: str) -> dict[str, Any] | None:
    from . import workflows

    return workflows.get_workflow(slug)


def validate(env: dict[str, Any], *, loader=None,
             extra_kinds: tuple[str, ...] = ()) -> Report:
    """One full pass over a workflow definition. `env` is the row/envelope
    shape `workflows.get_workflow` returns.

    `loader(slug) -> env | None` resolves a `subflow` target; it exists so
    the graph walk can be tested against a fixture set without a vault, and
    defaults to reading the vault.

    `extra_kinds` are step kinds beyond the ten that the caller can
    execute — only the runner's preflight passes any, and only the kinds
    in its own step-runner registry, which in production is exactly the
    ten (a test registers its own probe kinds there).
    """
    report = Report()
    loader = loader or _default_loader
    slug = str(env.get("slug") or "")

    steps = env.get("steps") or []
    start = env.get("start")
    subflows: list[tuple[str, str]] = []
    scope = _walk_scope(steps, "steps", report, subflows,
                        extra_kinds=tuple(extra_kinds))

    if scope is not None:
        if not scope.ids:
            if start not in (None, ""):
                report.problems.append(
                    f"`start` names {_tick(start)}, but this workflow has no steps")
        elif not _is_text(start):
            report.problems.append(
                "this workflow has steps but no `start`, so nothing says "
                "which one runs first")
        elif start not in scope.order:
            report.problems.append(
                f"`start` names {_tick(start)}, which doesn't exist")
        _check_reachable(scope, start, report)
        _check_fan_outs(steps, report)
    parallel_max = (env.get("settings") or {}).get("parallel_max") \
        if isinstance(env.get("settings"), dict) else None
    if parallel_max is not None and not _pos_int(parallel_max):
        report.problems.append(
            "settings.parallel_max: must be a whole number of branch steps, 1 or more")

    _walk_subflows(subflows, report, chain=(slug,) if slug else (),
                   loader=loader)
    _check_trigger_inputs(env, report)

    for checker in _EXPRESSION_CHECKERS:
        extra_problems, extra_warnings = checker(env)
        report.problems.extend(extra_problems)
        report.warnings.extend(extra_warnings)

    return report


def report_for(slug: str, *, loader=None) -> Report:
    """The pass over a stored workflow, for a caller that wants to *show*
    the result rather than act on it — the builder rendering problems
    inline on the offending node (§3.5.5, "an invalid graph is never
    silently unsaveable"). Raises nothing; a workflow that is not there
    comes back as one problem saying so."""
    loader = loader or _default_loader
    env = loader(slug)
    if env is None:
        return Report(problems=[f"there is no workflow called {_tick(slug)}"])
    return validate(env, loader=loader)


def enable_problems(env: dict[str, Any], *, loader=None) -> list[str]:
    """Every reason this workflow may not be switched on — `[]` when it
    may. Run fresh every time; see the module docstring on why nothing is
    cached."""
    return validate(env, loader=loader).all_messages()


def check_enable(env: dict[str, Any], *, loader=None) -> None:
    """Raise `HandlerError("invalid", …)` naming everything wrong, or
    return. The one function every write path that can set `enabled: true`
    has to call."""
    problems = enable_problems(env, loader=loader)
    if not problems:
        return
    name = env.get("name") or env.get("slug") or "this workflow"
    raise HandlerError(
        "invalid",
        f"{name} can't be turned on yet: " + "; ".join(problems))


# ── the gated verb ───────────────────────────────────────────────────────

def set_enabled(slug: str, enabled: bool, *, writer, actor: str) -> dict[str, Any]:
    """`ext workflow enable|disable`, and the gate itself.

    Turning one **off** is never refused — a switch that can jam in the on
    position is worse than anything validation prevents. Turning one **on**
    re-runs the whole pass against what is on disk right now.

    **The gate is not here.** It is `workflows._gate`, on the write path
    this delegates to, so that `update_workflow` flipping `enabled` gets
    exactly the same treatment as this verb and there is only one place to
    keep right. This function is the named verb, not the enforcement.
    """
    from . import workflows

    env = workflows.get_workflow(slug)
    if env is None:
        raise HandlerError("not_found", f"no workflow:{slug}")
    return workflows.update_workflow(slug, {"enabled": bool(enabled)},
                                     writer=writer, actor=actor)


# ── the `call` step's own save-time rule (task 61, folded in here) ──────────
#
# Task 61 (`workflowcall`) wrote this pair into a 54-line stub of this same
# module while task 56 was still running in a sibling worktree, with a note
# saying it should be absorbed into the real pass rather than kept as a rival
# validator. This is that absorption — same names, same behaviour, now living
# beside the rest of the save-time checks instead of shadowing them.

#: WF-O2 / IN-7 (design §2.8 kind 6, §12.2): the exact sentence a `call`
#: step's save-time refusal must carry when it names an `mcp`-kind
#: integration. Task 61's test asserts this string verbatim, so it is a
#: constant rather than assembled prose — nothing downstream may reword it.
MCP_IN_CALL_MESSAGE = (
    "an mcp integration is only reachable through an agent step, because "
    "that's where the MCP client actually lives.")


def check_call_integration(slug: str) -> str | None:
    """Is naming `slug` from a `call` step refused at SAVE time? `None`
    when it is not — which now includes an integration that does not exist
    yet: that is a cross-item reference like the one `agent`/`skill`/
    `subflow` steps carry, and it warns at enable through this module's own
    generic pass (`_check_refs`/`_missing`, `_REF_FIELDS["call"]`), not here
    (§3.5.5 — "creating by voice is an interview of one question at a
    time"). Only an integration that DOES exist and IS `mcp`-kind is
    refused here, because then the answer is already known and it is no.

    The import is function-local, matching `enable()` below it: an
    integration row is only needed when a `call` step is actually being
    checked, and keeping it out of the module's import graph avoids a cycle
    with the areas that import this one.
    """
    from . import integrations

    row: dict[str, Any] | None = integrations.get_integration(slug)
    if row is None:
        return None
    if row.get("integration_kind") == integrations.MCP:
        return MCP_IN_CALL_MESSAGE
    return None
