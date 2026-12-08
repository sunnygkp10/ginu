"""Failure policy, and WF-15's teeth (Extensions design §3.5.3/§3.5.4,
implementation task 66 `workflowfailure`).

Two rules, one marker.
**Never retry forever, never die silently** (WF-16). Per step: `retry`
and `on_error`. Per workflow: one `settings.on_error.route`, default
notify-and-stop. The user's sentence is the whole specification —

    "retry the fix twice, then hand back to me"

    steps:
      - id: fix
        kind: agent
        retry: {attempts: 2}       # two RETRIES, so at most three runs
        on_error: step
        on_error_step: hand-back
      - id: hand-back
        kind: checkpoint
        ...

— and everything below exists to make exactly that read the way it
sounds.
**Three consecutive failed runs flag the workflow for the audit. They do
not disable it.** Disabling something the user built without asking is worse
than a red mark; that is a decision, not an oversight. This module has no
writer at all — no `VaultWriter`, no `enabled` field, nothing that could
turn a workflow off even by mistake — the same way `audit.py` has none.

**`VORI_WORKER=1`** (WF-15): an agent inside a task never starts a
workflow. Prompt-only would be a rule with no teeth — the workflow verbs
are simply absent from the worker's prompt block, but the verb socket
cannot otherwise tell a worker's call from the session's. So every worker
process carries `WORKER_ENV_MARKER` in its environment
(`vori/workers.py:_worker_env`). That marker alone turned out to be inert:
`refuse_if_worker` runs inside Ginu, never in the worker, so it now reads
the caller the verb socket stamps from the peer's process tree
(`vori/origin.py`, workflow redesign plan §5.3 G1–G3) and is what
`ext workflow run|answer|resume|note` calls on the way in.

## The seams

| what | who calls it |
|---|---|
| `register()` → `workflow_runner.set_retry_policy` | whoever wires the workflow step kinds at boot — see the gap below |
| `refuse_if_worker(verb)` | task 67 `workflowverbs`, at the top of `run`/`answer`/`resume` |
| `validate_failure_fields(step, where=…)` | any step validator that wants a bad `retry`/`on_error` refused at save time rather than ignored at run time |
| `flags()` / `flag_for(slug)` | task 71 `auditall`, which adds the workflow rules to `ext audit` |

**A known gap, stated rather than papered over.** Nothing calls
`register()` yet, because nothing calls `workflow_checkpoint.register()`,
`workflow_stop.register()` or `workflow_runner.start()` either — the
workflow lanes all landed their `register()` and none of them landed a
caller (`boot.py`'s `AREAS` only lists modules that register a *kind* or
an *area*, which none of these do). Until that one assembly point exists,
retry is inert and a step is attempted once, which is the safe half:
never retry forever starts at never retry at all. The audit flag needs no
wiring — it is derived from the run log, so it is true the moment the
third run fails.

## Backoff blocks the beat, on purpose and with a ceiling

`WorkflowRunner.advance` holds one coarse lock and runs synchronous step
handlers inline, so waiting between two attempts of the same step costs
the same thing a slow step already costs: the beat, and whatever thread
called `begin()`. That is why every wait here is bounded twice over — a
single wait at `MAX_BACKOFF_S`, and everything one step may ever wait at
`MAX_TOTAL_BACKOFF_S`. Past the budget a retry still happens, it just
happens immediately: what is bounded is the waiting, never the retrying.
"""
from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from ..state.registry import HandlerError
from ..storage import logs
from ..storage import paths as storage_paths

# ── WF-15: the marker, and the guard that has teeth ──────────────────────

#: The environment variable every worker process carries. Read from the
#: environment of whichever process is making the call — a worker reaches
#: the verbs by running `python -m vori.taskctl …` from its own shell, and
#: that client inherits this.
WORKER_ENV = "VORI_WORKER"
WORKER_ENV_VALUE = "1"

#: What `vori/workers.py` merges into every worker's `env_extra`. One
#: definition, imported by the setter rather than retyped there, so the
#: marker and the guard can never drift apart.
WORKER_ENV_MARKER: dict[str, str] = {WORKER_ENV: WORKER_ENV_VALUE}

#: The verbs WF-15 forbids from inside a task. `cancel` is deliberately
#: absent: stopping something is not starting something, and a worker that
#: can see a runaway run should be able to say so.
GUARDED_VERBS: tuple[str, ...] = ("run", "answer", "resume")

#: The exact refusal. Addressed to the agent that tried it, because that
#: is who reads it, and it names the way through rather than only the
#: wall.
WORKER_REFUSAL = (
    "an agent inside a task never starts a workflow — say what you need "
    "in your handover and Ginu starts it")


def is_worker(env: Mapping[str, str] | None = None) -> bool:
    """Is this process (or `env`) a worker's? Any non-empty value that is
    not `"0"` counts — a marker set at all is the fact, and a guard that
    could be defeated by a typo in the value would be theatre."""
    source = os.environ if env is None else env
    value = str(source.get(WORKER_ENV, "") or "").strip()
    return bool(value) and value != "0"


def refuse_if_worker(verb: str = "run", *, caller: Any = None) -> None:
    """WF-15's enforcement, now real (workflow redesign plan §5.3, G3).
    Raises `HandlerError("invalid", …)` when the call was stamped as coming
    from a lane; returns silently otherwise.

    `caller` is the stamp the verb socket put on the request
    (`vori/origin.py`: `session`, `lane:<label>`, `lane:?`) — the request
    itself or the bare string. It used to read `VORI_WORKER` out of
    `os.environ`, but this runs inside Ginu, whose environment never carries
    the marker, so over the socket it never fired. The stamp is read from
    the kernel's peer pid and the process tree, which a lane cannot set.

    This is the second check. The first is the lane allow-list at the top
    of `verbs.on_ext` (G2), which refuses these verbs for a lane before
    they get here; this one stays inside `run`, `answer`, `resume` and
    `note` so a future door that skips the gate still meets it.
    """
    from ..origin import is_lane_caller

    if is_lane_caller(caller):
        raise HandlerError("invalid", f"ext workflow {verb}: {WORKER_REFUSAL}")


# ── the shape of a step's failure policy ─────────────────────────────────

#: `on_error` on a step. Mirrors `workflow_runner.ON_ERROR_VALUES` — the
#: runner keeps its own reader on the hot path and this module owns the
#: canonical shape; `on_error_of` below and `workflow_runner._on_error_of`
#: must give the same answer for every shape, which
#: `scripts/test_extensions_workflow_failure.py` asserts directly.
ON_ERROR_VALUES: tuple[str, ...] = ("workflow", "stop", "continue", "step")
DEFAULT_ON_ERROR = "workflow"

#: `settings.on_error.route` — per workflow, one route (§3.5.1).
ROUTE_VALUES: tuple[str, ...] = ("notify-and-stop", "stop", "continue")
DEFAULT_ROUTE = "notify-and-stop"

#: The hard ceiling on retries, whatever a definition asks for. "Never
#: retry forever" cannot be left to the person writing the YAML — a
#: fat-fingered `attempts: 1000` against a step that spawns a task is a
#: thousand tasks. Anything above this is clamped, silently to the run and
#: loudly to `validate_failure_fields`, which refuses it at save time.
MAX_RETRIES = 10

#: Waiting between attempts, when a `retry` block does not say otherwise.
DEFAULT_BACKOFF_S = 1.0
DEFAULT_BACKOFF = "exponential"
BACKOFF_MODES: tuple[str, ...] = ("exponential", "fixed")

#: The two ceilings the module docstring argues for: one wait, and every
#: wait one step may ever spend.
MAX_BACKOFF_S = 20.0
MAX_TOTAL_BACKOFF_S = 60.0


@dataclass(frozen=True)
class RetryPlan:
    """One step's `retry` block, read once and answered from.
    `attempts` is the number of **retries**, not executions: the user's "retry
    the fix twice" is `attempts: 2` and at most three runs of the step.
    """

    attempts: int = 0
    backoff_s: float = DEFAULT_BACKOFF_S
    mode: str = DEFAULT_BACKOFF
    max_backoff_s: float = MAX_BACKOFF_S

    def delay_for(self, attempt: int) -> float:
        """How long to wait after the `attempt`-th failed execution
        (1-based), before the next one. Bounded per wait here and in
        total by `_budgeted_delay`."""
        if self.backoff_s <= 0:
            return 0.0
        if self.mode == "fixed":
            wait = self.backoff_s
        else:
            wait = self.backoff_s * (2 ** max(0, attempt - 1))
        return min(wait, self.max_backoff_s, MAX_BACKOFF_S)


def _nonneg_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value >= 0 else None


def retry_plan(step: Mapping[str, Any] | None) -> RetryPlan:
    """A step's `retry`, tolerant of the two shapes a person writes:
    `retry: 2` and `retry: {attempts: 2, backoff_s: 5, backoff: fixed}`.
    Absent, malformed or zero all read the same — no retry — because a
    step whose retry block is gibberish must not quietly become one that
    retries ten times."""
    raw = (step or {}).get("retry")
    if isinstance(raw, bool):
        return RetryPlan(attempts=1 if raw else 0)
    if isinstance(raw, (int, float)):
        return RetryPlan(attempts=_clamped_attempts(raw))
    if not isinstance(raw, Mapping):
        return RetryPlan()

    attempts = _clamped_attempts(raw.get("attempts"))
    if attempts <= 0:
        return RetryPlan()
    backoff_s = _nonneg_number(raw.get("backoff_s"))
    mode = str(raw.get("backoff") or DEFAULT_BACKOFF)
    ceiling = _nonneg_number(raw.get("max_backoff_s"))
    return RetryPlan(
        attempts=attempts,
        backoff_s=DEFAULT_BACKOFF_S if backoff_s is None else backoff_s,
        mode=mode if mode in BACKOFF_MODES else DEFAULT_BACKOFF,
        max_backoff_s=MAX_BACKOFF_S if ceiling is None else min(ceiling, MAX_BACKOFF_S),
    )


def _clamped_attempts(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return max(0, min(int(value), MAX_RETRIES))


def on_error_of(step: Mapping[str, Any] | None) -> str:
    """A step's `on_error` route, tolerant of both shapes the design's own
    prose uses — `on_error: "step"` beside `on_error_step`, and
    `on_error: {route: "step", step: …}`. Anything unrecognised reads as
    `workflow`, which defers to the workflow's route, which defaults to
    notify-and-stop: an unreadable policy must never be quieter than no
    policy."""
    raw = (step or {}).get("on_error")
    if isinstance(raw, Mapping):
        raw = raw.get("route")
    value = str(raw or DEFAULT_ON_ERROR)
    return value if value in ON_ERROR_VALUES else DEFAULT_ON_ERROR


def on_error_step_of(step: Mapping[str, Any] | None) -> str:
    """Where `on_error: step` hands back to — `on_error.step` or the flat
    `on_error_step`, whichever the author wrote."""
    raw = (step or {}).get("on_error")
    if isinstance(raw, Mapping) and raw.get("step"):
        return str(raw["step"])
    return str((step or {}).get("on_error_step") or "")


def workflow_route(definition: Mapping[str, Any] | None) -> str:
    """`settings.on_error.route` for a whole workflow. Default, and the
    reading of anything unrecognised, is notify-and-stop — never die
    silently means the fallback has to be the loud one."""
    settings = (definition or {}).get("settings")
    on_error = settings.get("on_error") if isinstance(settings, Mapping) else None
    route = on_error.get("route") if isinstance(on_error, Mapping) else None
    value = str(route or DEFAULT_ROUTE)
    return value if value in ROUTE_VALUES else DEFAULT_ROUTE


# ── save-time validation (the seam a step validator may call) ────────────

def validate_failure_fields(step: Mapping[str, Any], *, where: str,
                            step_ids: list[str] | None = None) -> list[str]:
    """Problems with a step's `retry`/`on_error`, in the shape
    `workflows.register_step_kind`'s validators return
    (`f"{where}.field: …"`).

    Not called from anywhere yet — it is offered to whichever validator
    wants it, because the alternative is a `retry: "twice"` that saves
    fine and then silently never retries. A wrong policy that reads as no
    policy is the failure mode this whole module exists to prevent.
    """
    problems: list[str] = []

    raw = step.get("retry")
    if raw is not None:
        if isinstance(raw, bool):
            pass                      # `retry: true` — one retry, nothing to check
        elif isinstance(raw, (int, float)):
            problems.extend(_attempts_problems(raw, f"{where}.retry"))
        elif isinstance(raw, Mapping):
            if "attempts" in raw:
                problems.extend(_attempts_problems(raw.get("attempts"),
                                                   f"{where}.retry.attempts"))
            if "backoff_s" in raw and _nonneg_number(raw.get("backoff_s")) is None:
                problems.append(f"{where}.retry.backoff_s: must be a number of "
                                f"seconds, zero or more")
            mode = raw.get("backoff")
            if mode is not None and str(mode) not in BACKOFF_MODES:
                problems.append(f"{where}.retry.backoff: {mode!r} must be one of "
                                f"{', '.join(BACKOFF_MODES)}")
        else:
            problems.append(f"{where}.retry: must be a number of retries or a "
                            f"map of {{attempts, backoff_s, backoff}}")

    raw_route = step.get("on_error")
    route = raw_route.get("route") if isinstance(raw_route, Mapping) else raw_route
    if route is not None and str(route) not in ON_ERROR_VALUES:
        problems.append(f"{where}.on_error: {route!r} must be one of "
                        f"{', '.join(ON_ERROR_VALUES)}")

    if str(route or "") == "step":
        target = on_error_step_of(step)
        if not target:
            problems.append(f"{where}.on_error: routes to a step but names "
                            f"none — say which step to hand back to")
        elif step_ids is not None and target not in step_ids:
            problems.append(f"{where}.on_error: hands back to {target!r}, "
                            f"which doesn't exist")
    return problems


def _attempts_problems(value: Any, label: str) -> list[str]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return [f"{label}: must be a whole number of retries, zero or more"]
    if int(value) > MAX_RETRIES:
        return [f"{label}: {int(value)} is more than the {MAX_RETRIES} this "
                f"will ever do — nothing retries forever"]
    return []


# ── the retry policy itself ──────────────────────────────────────────────

#: A failure a retry must never touch, matched on the runner's own words
#: because nothing else distinguishes them at this seam.
#:
#: The first two are the load-bearing ones. `WorkflowRunner._readopt_running`
#: fails a step whose process died mid-execution *precisely because
#: re-running it is unsafe* — whether its side effects happened is
#: unknowable — and a `retry` on that step would undo the invariant the
#: whole runner is built around. The rest are failures that a second
#: attempt cannot change: the graph is wrong, or the kind does not exist.
#: `scripts/test_extensions_workflow_failure.py` drives the first case
#: through the real runner, so a reworded sentence fails a test rather
#: than quietly re-running a step.
NEVER_RETRY: tuple[str, ...] = (
    "it is not re-run",                       # died mid-step; unknowable
    "did not survive the restart",            # its task's record is gone
    "is not built yet",                       # an unregistered step kind
    "not a step kind this workflow knows",
    "has no step called",                     # the cursor names nothing
    "is not closing",                         # the max_step_runs ceiling
)

_Sleeper = Callable[[float], None]
_sleep: _Sleeper = time.sleep


def set_sleeper(fn: _Sleeper | None) -> None:
    """Swap what the backoff waits with. For tests, and for anything that
    wants the waiting recorded rather than spent — the runner's own
    `now`/`sleeper` are injected for the same reason."""
    global _sleep
    _sleep = fn if fn is not None else time.sleep


def retryable(error: str) -> bool:
    """Is this failure the kind a second attempt could fix?"""
    text = str(error or "")
    return not any(phrase in text for phrase in NEVER_RETRY)


def _budgeted_delay(plan: RetryPlan, attempt: int) -> float:
    """`plan.delay_for(attempt)`, minus whatever the earlier waits for
    this same step already spent of `MAX_TOTAL_BACKOFF_S`. Derived from
    the plan rather than remembered, so it survives a restart and needs no
    state of its own."""
    spent = sum(plan.delay_for(i) for i in range(1, attempt))
    remaining = MAX_TOTAL_BACKOFF_S - spent
    if remaining <= 0:
        return 0.0
    return min(plan.delay_for(attempt), remaining)


def should_retry(run: Any, step: Mapping[str, Any] | None,
                 attempt: int, error: str) -> bool:
    """`workflow_runner.set_retry_policy`'s function. True re-runs the
    step with the cursor untouched; False sends the failure on to
    `on_error`.

    `attempt` is how many times the step has executed, so the first
    failure arrives as 1 and `attempts: 2` retries on 1 and 2 and gives up
    on 3 — three executions, two retries, which is what "retry the fix
    twice" means.

    Waits before answering True. It never raises: the runner catches, but
    a policy that threw would fail every step in the run for a reason that
    has nothing to do with the run.
    """
    try:
        if not retryable(error):
            return False
        plan = retry_plan(step)
        if plan.attempts <= 0 or int(attempt) < 1:
            return False
        if int(attempt) > plan.attempts:
            return False
        delay = _budgeted_delay(plan, int(attempt))
        if delay > 0:
            _sleep(delay)
        return True
    except Exception:
        # Never retry forever includes never retry by accident.
        return False


def register() -> None:
    """Hand the retry policy to the runner. Called from wherever the
    workflow step kinds are wired — see the module docstring's gap. Not
    called at import, the same discipline every `register()` in this
    package follows."""
    from . import workflow_runner

    workflow_runner.set_retry_policy(should_retry)


# ── the audit flag: three consecutive failed runs ────────────────────────

#: How many consecutive failed runs earn the flag (§3.5.3).
FAILURE_STREAK = 3


def _runs_dir(slug: str):
    return storage_paths.logs() / "workflows" / slug


def _run_id_key(name: str) -> tuple[int, str]:
    """Run ids are `<slug>@<epoch-ms>` (`WorkflowRunner.begin`), so the
    milliseconds sort them; a hand-made file with no `@` sorts by name and
    comes first."""
    _, _, tail = name.rpartition("@")
    return (int(tail) if tail.isdigit() else 0, name)


def run_outcomes(slug: str, limit: int = 20) -> list[dict[str, Any]]:
    """The last `limit` **finished** runs of `slug`, oldest first, as
    `{run_id, status, at}`.

    Read back from the run log (`logs/workflows/<slug>/<run_id>.jsonl`,
    the record §2.5 defines) rather than from a counter this module keeps.
    One source, nothing to wire, nothing to reset, and no way for the flag
    to disagree with the history page a person is looking at. A run still
    in flight has no `run_finished` row and is simply not here yet.
    """
    d = _runs_dir(slug)
    if not d.is_dir():
        return []
    files = sorted((p for p in d.glob("*.jsonl") if p.is_file()),
                   key=lambda p: _run_id_key(p.stem))
    out: list[dict[str, Any]] = []
    for p in files[-max(1, limit):]:
        finished = _finished_event(f"workflows/{slug}/{p.name}")
        if finished is None:
            continue
        out.append({"run_id": p.stem,
                    "status": str(finished.get("status") or ""),
                    "at": finished.get("ts")})
    return out


def _finished_event(rel: str) -> dict[str, Any] | None:
    """`run_finished` is the last row a run ever writes (`_finish` logs it
    after the disarms), so the tail is enough — a run log can be long and
    reading it whole to learn one word would be the wrong shape."""
    for line in reversed(logs.tail(rel, 5)):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("ev") == "run_finished":
            return row
    return None


def failure_streak(slug: str) -> int:
    """How many of the most recent runs failed in a row.
    A **cancelled** run neither adds to the streak nor clears it: the user
    stopped it, so it is not evidence either way, and letting a cancel
    reset the count would hide a workflow that fails every time it is left
    alone. Only a run that finished `done` clears it.
    """
    streak = 0
    for row in reversed(run_outcomes(slug)):
        status = row.get("status")
        if status == "failed":
            streak += 1
        elif status == "cancelled":
            continue
        else:
            break
    return streak


def flag_for(slug: str) -> dict[str, Any] | None:
    """The audit flag for one workflow, or `None`.

    `{slug, streak, runs, message}` — and nothing else, because there is
    nothing else to do. **It does not disable the workflow, and this
    module could not disable one if it tried**: no writer is imported
    here, the `enabled` field is never read or written, and the flag is a
    derived fact about the log rather than a state anybody has to clear.
    """
    runs = run_outcomes(slug)
    streak = failure_streak(slug)
    if streak < FAILURE_STREAK:
        return None
    failed = [r["run_id"] for r in runs if r.get("status") == "failed"][-streak:]
    return {
        "slug": slug,
        "streak": streak,
        "runs": failed,
        "message": (f"workflow {slug!r} has failed its last {streak} runs — "
                    f"it is still switched on, and stays on until you say "
                    f"otherwise"),
    }


def is_flagged(slug: str) -> bool:
    return failure_streak(slug) >= FAILURE_STREAK


def flags() -> list[dict[str, Any]]:
    """Every workflow currently carrying the flag, in slug order — what
    task 71 `auditall` turns into `ext audit` findings, and what a list
    card's red mark reads off."""
    root = storage_paths.logs() / "workflows"
    if not root.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for d in sorted(p for p in root.iterdir() if p.is_dir()):
        flag = flag_for(d.name)
        if flag is not None:
            out.append(flag)
    return out
