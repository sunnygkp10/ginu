"""Step kinds 4 and 5 — `branch` and `loop` (Extensions design §3.5.2,
implementation task 59 `workflowcontrol`).

This module owns two things per kind: the shape it validates to, and the
pure evaluation mechanics a runner drives. It does **not** own the generic
step envelope every kind shares (`id`, `kind`, `title`, `next`, `retry`,
`timeout_s`, `on_error`, `set`/`append`, `arms`) — that dispatch, and the
save-time cross-checks that every `next`/`else`/case target actually names
a real step, are task 56's validator (`workflowvalidate`). What is checked
here is only the kind-specific shape.

**`branch`** — `{cases: [{when, next}], else}`. The condition lives **in
the node, not on the edge**: one step, several named outputs. First
matching case wins; `else` is the required fallback, so a branch always
resolves somewhere.

`when` is `{left, op, right}`. `op` is one of `vori.extensions.comparators`
NAMES — the **one** closed comparator set shared with a surface's
`{% if %}` (task 20's `comparators.py`, which already lives on this
branch). This module imports `comparators.evaluate` rather than
reimplementing it, per the task brief.

`left`/`right` may be literal values or a `{{...}}` reference string
(`{{steps.<id>.json.<field>}}` and friends, design §3.5.2) — but
*resolving* a reference against the per-run result bag is task 57's
expression layer (`workflowdata`), which is being built concurrently on a
sibling branch and is not present here yet. `resolve_branch` below takes
an already-resolved `left`/`right` (or a `resolve` callable a future
caller supplies); it never parses `{{...}}` itself. When task 57 lands,
the runner passes its resolver in — nothing here needs to change.

**`loop`** — `{over, body, mode, max, parallel_max, on_item_error}`. The
loop **contains** its body (a nested list of steps) rather than wiring a
back-edge, which is what keeps the graph top-to-bottom and drawable
(design §3.5.2 item 5). Actually *interpreting* the nested body steps —
dispatching each by its own `kind` — is the runner's job (task 65,
`workflowrunner`), because that needs every step kind to exist first. What
this module owns is the iteration mechanics around one opaque per-item
callable: honouring `mode`, `max`, `parallel_max`, and `on_item_error`.

**`on_item_error` is a scoped decision of this task**, since neither
design-FINAL.md nor the extension decisions enumerate it. Three policies,
chosen because each is a materially different, testable outcome:

- `stop` — the first item failure halts the loop; no further items start
  (parallel mode cannot cancel in-flight work, only refuse new work); the
  loop step itself is failed.
- `skip` — every item is attempted; a failed item's outcome is dropped
  entirely, as if it had not been on the list; the loop step succeeds.
- `collect` — every item is attempted; a failed item's outcome is kept
  alongside the successes (`ok=False`, carrying the error), so a later
  step can report on it; the loop step still succeeds.

Task 66 (`workflowfailure`) owns per-*step* retry/backoff/`on_error`; this
is the per-*item* analogue for the one step kind that has items.
"""
from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any

from . import comparators

KIND_BRANCH = "branch"
KIND_LOOP = "loop"

LOOP_MODES: tuple[str, ...] = ("sequential", "parallel")
DEFAULT_LOOP_MODE = "sequential"

ON_ITEM_ERROR_VALUES: tuple[str, ...] = ("stop", "skip", "collect")
DEFAULT_ON_ITEM_ERROR = "stop"

#: A `parallel` loop with no `parallel_max` given runs one item at a time —
#: the same conservative-default instinct as `settings.concurrency.max`
#: elsewhere in this area (`workflows.py`): a workflow author who wants
#: real fan-out says so explicitly.
DEFAULT_PARALLEL_MAX = 1


def _is_pos_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


# ── branch ────────────────────────────────────────────────────────────────

def _validate_when(when: Any, where: str) -> list[str]:
    if not isinstance(when, dict):
        return [f"{where}: must be a map of {{left, op, right}}"]
    problems: list[str] = []
    if "left" not in when:
        problems.append(f"{where}.left: required")
    op = when.get("op")
    if not isinstance(op, str) or op not in comparators.NAMES:
        problems.append(
            f"{where}.op: must be one of " + " · ".join(comparators.NAMES))
        return problems
    if op not in comparators.UNARY and "right" not in when:
        problems.append(f"{where}.right: required for {op!r}")
    return problems


def validate_branch_step(step: Mapping[str, Any]) -> list[str]:
    """The kind-specific shape of a `branch` step: `cases` and `else`. Does
    not check `step['kind'] == 'branch'` beyond a name check — a caller
    dispatching by kind is expected to only reach here for a branch step."""
    problems: list[str] = []
    if step.get("kind") != KIND_BRANCH:
        problems.append(f"kind: expected {KIND_BRANCH!r}, got {step.get('kind')!r}")

    cases = step.get("cases")
    if not isinstance(cases, list):
        problems.append("cases: must be a list of {when, next}")
    else:
        for i, case in enumerate(cases):
            where = f"cases[{i}]"
            if not isinstance(case, dict):
                problems.append(f"{where}: must be a map")
                continue
            problems.extend(_validate_when(case.get("when"), f"{where}.when"))
            nxt = case.get("next")
            if not isinstance(nxt, str) or not nxt.strip():
                problems.append(f"{where}.next: required")

    else_next = step.get("else")
    if not isinstance(else_next, str) or not else_next.strip():
        problems.append(
            "else: required — first-match-wins needs a fallback so a "
            "branch always resolves somewhere")

    return problems


def resolve_branch(
    step: Mapping[str, Any],
    *,
    resolve: Callable[[Any], Any] = lambda v: v,
) -> str:
    """Which step a `branch` step goes to next: the first case whose `when`
    holds, else the `else` target. `resolve` turns a `left`/`right` value
    into its final comparable form — the identity function for a literal,
    or task 57/65's expression resolver for a `{{...}}` reference. Assumes
    `step` already passed `validate_branch_step`."""
    for case in step.get("cases") or []:
        when = case["when"]
        op = when["op"]
        left = resolve(when["left"])
        right = resolve(when["right"]) if op not in comparators.UNARY else None
        if comparators.evaluate(left, op, right):
            return case["next"]
    return step["else"]


# ── loop ──────────────────────────────────────────────────────────────────

def validate_loop_step(step: Mapping[str, Any]) -> list[str]:
    """The kind-specific shape of a `loop` step: `over`, `body`, `mode`,
    `max`, `parallel_max`, `on_item_error`. `body`'s own steps are only
    checked for the bare minimum (`id`, `kind`, uniqueness) — validating
    each nested step against its own kind's rules is task 56's dispatch
    once every kind exists, not this module's job."""
    problems: list[str] = []
    if step.get("kind") != KIND_LOOP:
        problems.append(f"kind: expected {KIND_LOOP!r}, got {step.get('kind')!r}")

    over = step.get("over")
    if isinstance(over, str):
        if not over.strip():
            problems.append("over: a text reference must not be empty")
    elif not isinstance(over, list):
        problems.append(
            "over: must be a {{...}} reference to a list, or a literal list")

    body = step.get("body")
    if not isinstance(body, list) or not body:
        problems.append("body: must be a non-empty list of steps — the loop "
                        "contains its body rather than wiring a back-edge")
    else:
        seen_ids: set[str] = set()
        for i, sub in enumerate(body):
            where = f"body[{i}]"
            if not isinstance(sub, dict):
                problems.append(f"{where}: must be a map")
                continue
            sub_id = sub.get("id")
            if not isinstance(sub_id, str) or not sub_id.strip():
                problems.append(f"{where}.id: required")
            elif sub_id in seen_ids:
                problems.append(f"body: duplicate step id {sub_id!r}")
            else:
                seen_ids.add(sub_id)
            if not isinstance(sub.get("kind"), str) or not sub["kind"]:
                problems.append(f"{where}.kind: required")

    mode = step.get("mode", DEFAULT_LOOP_MODE)
    if mode not in LOOP_MODES:
        problems.append(f"mode: must be one of {', '.join(LOOP_MODES)}")

    if "max" in step and step["max"] is not None and not _is_pos_int(step["max"]):
        problems.append("max: must be a positive whole number")

    if "parallel_max" in step and step["parallel_max"] is not None \
            and not _is_pos_int(step["parallel_max"]):
        problems.append("parallel_max: must be a positive whole number")

    on_item_error = step.get("on_item_error", DEFAULT_ON_ITEM_ERROR)
    if on_item_error not in ON_ITEM_ERROR_VALUES:
        problems.append(
            f"on_item_error: must be one of {', '.join(ON_ITEM_ERROR_VALUES)}")

    return problems


@dataclass
class LoopItemOutcome:
    index: int
    item: Any
    ok: bool
    result: Any = None
    error: str | None = None


@dataclass
class LoopRunResult:
    """What one `run_loop` call produced. `outcomes` holds only the items a
    caller should see, in ascending `index` order — under `on_item_error:
    skip` that excludes failed items entirely (see module docstring)."""
    outcomes: list[LoopItemOutcome] = field(default_factory=list)
    attempted: int = 0
    truncated_by_max: int = 0
    stopped_early: bool = False
    failed: bool = False

    @property
    def errors(self) -> list[LoopItemOutcome]:
        return [o for o in self.outcomes if not o.ok]


def _run_one(run_item: Callable[[Any, int], Any], item: Any, index: int) \
        -> tuple[bool, Any, str | None]:
    try:
        return True, run_item(item, index), None
    except Exception as exc:  # noqa: BLE001 — an item's own failure, not ours
        return False, None, str(exc)


def run_loop(
    step: Mapping[str, Any],
    items: Sequence[Any],
    run_item: Callable[[Any, int], Any],
) -> LoopRunResult:
    """Iterate `items` through `run_item(item, index)`, honouring `step`'s
    `mode`/`max`/`parallel_max`/`on_item_error`. `run_item` is the caller's
    stand-in for "execute the loop's contained body against this item" —
    what that actually does (dispatch each nested step by kind) belongs to
    the runner (task 65), not here. Assumes `step` already passed
    `validate_loop_step`.
    """
    mode = step.get("mode") or DEFAULT_LOOP_MODE
    max_items = step.get("max")
    parallel_max = step.get("parallel_max") or DEFAULT_PARALLEL_MAX
    on_item_error = step.get("on_item_error") or DEFAULT_ON_ITEM_ERROR

    all_items = list(items)
    capped = all_items if max_items is None else all_items[:max_items]
    truncated = len(all_items) - len(capped)

    out = LoopRunResult(truncated_by_max=truncated)
    raw: list[LoopItemOutcome] = []

    if mode == "sequential":
        for i, item in enumerate(capped):
            ok, result, error = _run_one(run_item, item, i)
            raw.append(LoopItemOutcome(i, item, ok, result=result, error=error))
            out.attempted += 1
            if not ok and on_item_error == "stop":
                out.stopped_early = True
                out.failed = True
                break
    else:  # parallel
        # A bounded in-flight window rather than "submit everything, then
        # wait": with a thread pool, submitting is not the same as
        # starting, so submitting all `capped` items up front and only
        # checking `stop_flag` afterwards would let every item already
        # queued behind `parallel_max` run anyway — `stop` would stop
        # nothing. Only ever `parallel_max` items are in flight, and a new
        # one is submitted only after checking the flag.
        stop_flag = threading.Event()
        with ThreadPoolExecutor(max_workers=max(1, parallel_max)) as pool:
            in_flight: dict[Any, tuple[int, Any]] = {}
            next_i = 0
            while next_i < len(capped) or in_flight:
                while (len(in_flight) < parallel_max and next_i < len(capped)
                       and not stop_flag.is_set()):
                    item = capped[next_i]
                    in_flight[pool.submit(_run_one, run_item, item, next_i)] = (next_i, item)
                    next_i += 1
                if not in_flight:
                    break
                done, _pending = wait(in_flight, return_when=FIRST_COMPLETED)
                for fut in done:
                    i, item = in_flight.pop(fut)
                    ok, result, error = fut.result()
                    raw.append(LoopItemOutcome(i, item, ok, result=result, error=error))
                    out.attempted += 1
                    if not ok and on_item_error == "stop":
                        stop_flag.set()
                        out.stopped_early = True
                        out.failed = True
        raw.sort(key=lambda o: o.index)

    if on_item_error == "skip":
        out.outcomes = [o for o in raw if o.ok]
    else:
        out.outcomes = raw

    return out
