"""Step kind 7 — `subflow` (Extensions design §3.5.2, implementation task
63 `workflowsubflow`).

`{workflow, inputs}` — `workflow` names the child by slug, `inputs` is a
map of the child's own declared input names to the values (literal, or a
`{{...}}` reference the parent's data layer resolves — task 57's job, not
this module's) the parent binds them to.

**This module owns the real graph walk.** Task 56 (`workflowvalidate`)
names the entry point and the depth counter in its own task description
("the full graph-walk lands with task 63, but the entry point and the
depth counter belong here now") — `check_subflow_graph` below is that
walk: the target exists, the reference graph is acyclic, nesting depth is
at most `MAX_SUBFLOW_DEPTH`, and — the piece unique to this task — every
required input the child declares and does not default is bound by the
parent's step. Task 56 is running on a sibling branch and is not merged
onto this one (`vori/extensions/workflow_validate.py` does not exist
here); when it lands, its own enable-time pass should call into this
module rather than growing a second implementation of the same walk —
this file is written so that reconciliation is a one-line change, not a
rewrite: `check_subflow_graph(env, loader=...)` returns exactly the flat
list of problem strings a validation report wants to fold in.

**"A sub-workflow must never stop to interview" is enforced at THIS
layer, not the runtime's.** A child's `inputs` entry may declare `ask` —
the question the child asks when *something* starts it without a value
for that input — but a `subflow` step can never reach that path: if the
parent doesn't bind a required input and the child has no default for it,
`check_subflow_graph` refuses the save outright. There is no fallback to
asking, because there is nobody to ask from inside another workflow's
run.

## The checkpoint question — confirmed, nothing new built

The brief asks whether "a checkpoint inside a subflow surfaces normally
while the parent stays suspended" needs new machinery. It does not, and
the reason is structural rather than something this module has to
enforce: a `subflow` step is not a second run. It is the *same* run
recursing one level deeper — same `run_id`, same state file
(`~/.vori/workflows/runs/<run_id>.json`, task 65's `workflowrunner`), same
`status`/`checkpoint` keys task 60's `workflow_checkpoint.py` already
reads and writes. When the runner's step dispatcher (task 65, not yet
built) walks into a `subflow` step, it calls itself again against the
child's steps; if one of those is a `checkpoint`, that call sets
`status: "checkpoint"` on the very run the parent is also sitting inside
of — there is no separate parent process to notice the child suspended,
because they were never two processes. Ordinary recursion already
suspends the whole chain the moment the innermost frame does.

The one real obligation this places on task 65, named here so it is not
lost: **resuming after a restart needs the step *path*, not just the step
id**, because a bare `{{steps.<id>.text}}`-style id is only unique within
one scope (§3.5.2, and `workflow_data.py`'s own `Scope`) and a subflow's
steps are a different workflow's scope entirely. `step_path` below is the
minimal shape for that address — a tuple of step ids from the root down —
so that when task 65 persists "where a run paused," it has one field
whose shape already accounts for nesting instead of inventing one under
deadline. Building the persistence itself is task 65's job, not this
one; `scripts/test_extensions_workflow_subflow.py` proves the composition
claim with a small stand-in dispatcher rather than the real runner.
"""
from __future__ import annotations

from typing import Any, Callable, Mapping

KIND_SUBFLOW = "subflow"

#: WF-26, mirrored from task 56's own constant of the same name and value
#: (`workflow_validate.py`, not merged onto this branch) — counting the
#: root: `root → child → grandchild` is 3 and allowed, one more hop is
#: refused. Keep the two in sync until the branches merge and one of them
#: is deleted.
MAX_SUBFLOW_DEPTH = 3

Loader = Callable[[str], Mapping[str, Any] | None]


# ── the step's own shape ─────────────────────────────────────────────────

def validate_subflow_step(step: Mapping[str, Any]) -> list[str]:
    """The kind-specific shape of a `subflow` step: `workflow` and
    `inputs`. Does not walk the reference graph — that is
    `check_subflow_graph`'s job, and it needs the whole definition plus a
    loader, not one step in isolation."""
    problems: list[str] = []
    if step.get("kind") != KIND_SUBFLOW:
        problems.append(f"kind: expected {KIND_SUBFLOW!r}, got {step.get('kind')!r}")

    target = step.get("workflow")
    if not isinstance(target, str) or not target.strip():
        problems.append("workflow: required — a subflow step names the "
                        "child workflow by slug")

    inputs = step.get("inputs")
    if inputs is not None and not isinstance(inputs, dict):
        problems.append(
            "inputs: must be a map of the child workflow's input names to "
            "the values this step binds them to")

    return problems


# ── walking a workflow's own step list, including loop bodies ───────────

def _iter_steps(steps: Any):
    """Every step in one `steps` list, recursing into a `loop` step's
    contained `body` — the same shape `workflow_step_agent.py`'s own
    `_iter_steps` walks, kept local rather than shared because the two
    modules do not otherwise depend on each other."""
    for step in steps or []:
        if not isinstance(step, dict):
            continue
        yield step
        if step.get("kind") == "loop" and isinstance(step.get("body"), list):
            yield from _iter_steps(step["body"])


def _subflow_steps(steps: Any) -> list[dict[str, Any]]:
    return [s for s in _iter_steps(steps) if s.get("kind") == KIND_SUBFLOW]


def step_path(parent_path: tuple[str, ...], step_id: str) -> tuple[str, ...]:
    """The address of one step, root-down, across as many nested subflows
    and loop bodies as it takes to reach it. `parent_path` is `()` at the
    top of the root workflow. See the module docstring's note to task 65:
    this is the shape a persisted "where did this run pause" field needs,
    not a mechanism this module runs itself."""
    return parent_path + (step_id,)


# ── required child inputs the parent doesn't bind ────────────────────────

def missing_required_inputs(bound: Any, child_inputs: Any) -> list[str]:
    """Every name in `child_inputs` (the child workflow's own declared
    `inputs`, task 55's shape) that is `required`, has no `default`, and is
    not a key in `bound` (this step's own `inputs` map). `child_inputs`'
    `ask` field is deliberately never consulted here — see the module
    docstring: a subflow never falls back to asking."""
    bound_keys = set(bound) if isinstance(bound, dict) else set()
    missing: list[str] = []
    for item in child_inputs or []:
        if not isinstance(item, dict) or not item.get("required"):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name:
            continue
        if item.get("default") is not None:
            continue
        if name in bound_keys:
            continue
        missing.append(name)
    return missing


# ── the reference graph walk (WF-26 + this task's own rule) ─────────────

def _tick(s: Any) -> str:
    return f"`{s}`"


def check_subflow_graph(env: Mapping[str, Any], *, loader: Loader) -> list[str]:
    """The whole-definition pass: every `subflow` step in `env` (including
    ones nested inside a `loop` body), walked against `loader` for
    existence, cycles, depth, and unbound required child inputs — then
    recursed into the child's own steps, because a cycle or a depth
    overrun three hops down is still a property of THIS workflow's graph.

    `loader(slug) -> env | None` defaults to nothing here (unlike task
    56's `_default_loader`, which reads the vault) — a caller not yet
    wired to `workflows.get_workflow` still gets a real answer for a
    fixture set, which is what makes the graph walk testable without a
    vault.
    """
    problems: list[str] = []
    root_slug = str(env.get("slug") or "")
    _walk(env.get("steps"), (root_slug,), problems, loader)
    return problems


def _walk(steps: Any, chain: tuple[str, ...], problems: list[str],
         loader: Loader) -> None:
    for step in _subflow_steps(steps):
        step_id = step.get("id") or "?"
        where = f"step {_tick(step_id)}"
        target = step.get("workflow")
        if not isinstance(target, str) or not target:
            continue  # shape problem already named by validate_subflow_step

        if target in chain:
            loop = " → ".join(chain + (target,))
            problems.append(
                f"{where} calls the workflow {_tick(target)}, which comes "
                f"back round to itself: {loop}. A workflow cannot contain "
                f"itself")
            continue

        child = loader(target)
        if child is None:
            problems.append(
                f"{where} calls the workflow {_tick(target)}, which "
                f"doesn't exist")
            continue

        if len(chain) + 1 > MAX_SUBFLOW_DEPTH:
            problems.append(
                f"{where} calls the workflow {_tick(target)}, which nests "
                f"workflows {len(chain) + 1} deep. The limit is "
                f"{MAX_SUBFLOW_DEPTH} — past that nobody can hold what is "
                f"running in their head")
            continue

        bound = step.get("inputs") if isinstance(step.get("inputs"), dict) else {}
        for name in missing_required_inputs(bound, child.get("inputs")):
            problems.append(
                f"{where} calls {_tick(target)}, which requires the input "
                f"{_tick(name)} and has no default for it — a sub-workflow "
                f"must never stop to interview, so either bind {_tick(name)} "
                f"in this step's `inputs` or give {_tick(name)} a default "
                f"on {_tick(target)}")

        _walk(child.get("steps"), chain + (target,), problems, loader)


# ── the references scanner (task 14's mechanism) ─────────────────────────

def _scan_subflow_references(_target_kind: str, slug: str) -> list[str]:
    """`references.py`'s scanner contract: registered only under
    `"workflow"` (a `subflow` step can only ever name a workflow), so the
    target kind the registry hands back is always that and unused here."""
    from . import workflows
    out: list[str] = []
    for row in workflows.list_workflows():
        if any(s.get("workflow") == slug
               for s in _subflow_steps(row.get("steps"))):
            out.append(f"workflow:{row.get('slug')}")
    return out


# ── registration ─────────────────────────────────────────────────────────

try:
    from . import workflow_validate as _workflow_validate
except ImportError:
    # TODO(task 56, `workflowvalidate`): lands on a parallel branch and may
    # not be merged onto this one yet. Once it is, this import resolves
    # and register() below wires this kind's shape check into its pass;
    # the graph walk (`check_subflow_graph`) is called separately — see
    # the module docstring on reconciling the two branches' walks.
    _workflow_validate = None  # type: ignore[assignment]


def _check_subflow_step(step: dict[str, Any], where: str) -> tuple[list[str], list[str]]:
    return validate_subflow_step(step), []


def register() -> None:
    """Wire the references scanner into task 14's registry, and — once
    task 56 has landed — this kind's shape check into its validation pass.
    Not called at import, the same way every other area's `register()`
    isn't (a test importing this module for its pure functions must not
    have a side effect on either shared registry)."""
    from . import references as _references

    _references.register_referrer("workflow", _scan_subflow_references)

    if _workflow_validate is not None:
        _workflow_validate.register_step_kind(
            "subflow", _check_subflow_step, required=("workflow",))
