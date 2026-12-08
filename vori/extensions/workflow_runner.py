"""The workflow runner — the daemon, the run-state file, and resumability
(Extensions design §3.5.3, implementation task 65 `workflowrunner`).

This is the piece a bug in silently reposts finished work, so the whole
module is arranged around one invariant:

    **A completed step is never re-executed.**

Everything else here is in service of that. The run-state file
(`~/.vori/workflows/runs/<run_id>.json`) is written after *every* step
transition and holds the cursor, the whole result bag, loop positions,
armed trigger slugs, the declared outputs so far, and the labels of any
tasks the run spawned. That is enough to answer "where was I" without
replaying anything, which is the difference between a workflow and a
runbook that infers which step you are on from which files exist (WF-22).

Resume is therefore **cursor-driven, never start-driven**. Nothing in
this module can walk a run from its first step a second time: `advance()`
only ever begins at `run.cursor`, and the cursor only ever moves forward
across a persisted transition.

**No voice and no attention rights of its own.** Everything the runner
wants to say goes through the outbound queue as a `REPORT`
(`_say` below), so the gap test, the one-at-a-time rule, expiry and mute
gating apply to it exactly as they apply to a finished task. There is no
path from here to `Mouth`.

**Behind `CFG.WORKFLOWS`.** Flag off means `start()` returns `None`: no
thread, no slice writer, no registration, nothing constructed. The flag
is checked in exactly one place (`start()`) so there is no second way in.

## The beat

The runner's pump is **task 34's tick** (`vori/triggers.py`): the trigger
engine calls `subscribe_tick`'s listeners at the end of every pass, and
this module's listener wakes the runner's own `threading.Event`. The
runner keeps its own thread rather than doing the work on the engine's,
because a workflow step can spawn a task and poll it for minutes and the
trigger engine's fire lock must not be held for that — the same reasoning
`TriggerEngine.on_source_event_async` already states for its own hot path.

Its `wait()` timeout is the tick interval as well, so a machine with
`CFG.TRIGGERS` off but `CFG.WORKFLOWS` on still beats. The subscription
is what makes the beat *prompt*; the timeout is what makes it *exist*.

## The seams, and who fills them

Every step kind's own module was built on its own branch, so none of
them is imported from here at module scope: each is reached through a
thin adapter at the bottom of this file, and all ten adapters are
registered in one pass by `_register_step_runners`, which
`vori/extensions/boot.py:_register_step_kinds` calls at boot.

| kind | the module that owns it |
|---|---|
| 1 `agent`, 2 `skill` | `workflow_step_agent` (task 58) |
| 3 `checkpoint` | `workflow_checkpoint` + `ask_slot` (task 60) |
| 4 `branch`, 5 `loop` | `workflow_steps_control` (task 59) |
| 6 `call` | `workflow_call` (task 61) |
| 7 `subflow` | `workflow_step_subflow` (task 63) |
| 8 `notify`, 9 `wait` | `workflow_step_io` (task 62) |
| 10 `stop`, `set`/`append`, `arms` | `workflow_stop` (task 64) |
| retry / backoff / the audit flag | `workflow_failure` (task 66), through `set_retry_policy` |

The adapters are adapters, not implementations — this module calls
`workflow_step_agent.run_agent_step` and `workflow_steps_control.run_loop`,
it does not contain a second copy of either. `register_step_runner` stays
public and stays replace-on-re-register, so a kind that later grows its own
`register()` takes its adapter's place with no other change here.
**Six of the ten were registered by nobody** — built, tested, merged, and
unreachable — and the step that met one failed
saying *"the 'checkpoint' step kind is not built yet"*, which was not
true. There is no owner table any more: a kind with no runner is now
only ever a kind this workflow does not know, which is what
`_register_step_runners` plus `scripts/test_extensions_boot.py`'s
runner guard makes true.

## What this task deliberately does not do

- **Parallel fan-out** (`next` listing several steps) runs each listed
  step as a branch with its own cursor in `run.fans`, and the join is a
  condition over saved branch states, never a step that waits — so it
  cannot release early (workflow redesign §5.2). The shapes it accepts
  are the validator's (`workflow_fanout`), enforced at switch-on and at
  every start.
- **A worker-mode or suspending step inside a `loop` body** is refused
  the same way: `workflow_steps_control.run_loop` drives its body
  synchronously, and suspending one item of a parallel sweep needs
  per-item resumable state that no design settles yet.

That refusal is loud, names itself, and cannot be reached without a
definition that asks for it.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .. import clock
from ..config import CFG
from ..storage import paths as storage_paths
from . import last_used
from . import runs as runlog
from . import workflow_data as wfdata

KIND = "workflow"

#: A run's status. The first four are live — a live run is one the
#: startup scan has to make a decision about. The last three are terminal
#: and are never touched again.
RUNNING = "running"
WAITING = "waiting"
CHECKPOINT = "checkpoint"
QUEUED = "queued"
DONE = "done"
FAILED = "failed"
CANCELLED = "cancelled"
#: A verify step could not finish its visual check. Terminal, like FAILED,
#: but it is a request for a person, not a defect in the run — it says so in
#: the task news instead of leaving the run parked at its cursor.
NEEDS_HUMAN = "needs-human"
#: Held by `ext workflow pause`: nothing new starts until it is resumed.
#: Live, so `on_busy` still counts it (a paused run still owns its branch)
#: and a restart re-adopts it untouched.
PAUSED = "paused"

#: `Run.pause` — what a pause request is waiting for. `after_step` lets
#: the step in flight finish and holds before the next one starts.
PAUSE_AFTER_STEP = "after_step"

LIVE_STATUSES: frozenset[str] = frozenset({RUNNING, WAITING, CHECKPOINT, QUEUED, PAUSED})
TERMINAL_STATUSES: frozenset[str] = frozenset({DONE, FAILED, CANCELLED, NEEDS_HUMAN})

#: Per-workflow and global depth caps for the run queue (WF-28). A queue
#: is persisted (`QUEUED` runs are ordinary run-state files, reloaded on
#: `adopt()` like any other live run), so an unbounded one is unbounded
#: disk and an unbounded bill the moment a schedule misfires. 10 per
#: workflow is a generous batch size; 50 global matches the philosophy of
#: `CFG.TRIGGER_CHAIN_MAX` — the number itself matters less than that
#: runaway queuing fails loud, by name, rather than by exhaustion.
_QUEUE_DEPTH_PER_WORKFLOW = 10
_QUEUE_DEPTH_GLOBAL = 50

#: `on_error` on a step (§3.5.2). `workflow` defers to the workflow's own
#: `settings.on_error.route`; `step` routes to a named step, which is how
#: *"retry the fix twice, then hand back to me"* reaches a checkpoint.
ON_ERROR_VALUES: tuple[str, ...] = ("workflow", "stop", "continue", "step")
DEFAULT_ON_ERROR = "workflow"

#: `settings.max_step_runs` bounds the checkpoint back-edge (§3.5.1). No
#: number is given anywhere in the design, so this is the runaway guard
#: rather than a product decision: high enough that no honest
#: draft→review→revise cycle hits it, low enough that a mis-wired graph
#: cannot spin for a day.
DEFAULT_MAX_STEP_RUNS = 100

#: A single `advance()` may not take more than this many transitions. A
#: separate ceiling from `max_step_runs` because a graph can loop between
#: two steps that each stay under their own limit.
_MAX_TRANSITIONS = 2000

#: `settings.parallel_max` when unset (D21): the machine was at 90% CPU
#: with one build running.
DEFAULT_PARALLEL_MAX = 3

#: A branch still doing something (§5.2's run state).
_LIVE_BRANCH = frozenset({"running", "waiting-lock"})


# ── the run-state file ───────────────────────────────────────────────────

def runs_dir() -> Path:
    return storage_paths.workflow_runs_dir()


def run_path(run_id: str) -> Path:
    """`~/.vori/workflows/runs/<run_id>.json`. A `run_id` is
    `<slug>@<ms>` (`vori/extensions/runs.py:new_run_id`), so it can never
    contain a separator — but this is the only place a run id becomes a
    path, so it is checked here rather than trusted."""
    if not run_id or "/" in run_id or "\\" in run_id or ".." in run_id:
        raise ValueError(f"run_id: {run_id!r} is not a run id")
    return storage_paths.workflow_run_json(run_id)


@dataclass
class Run:
    """One run's whole persisted state — everything needed to answer
    "where was I" without replaying a thing.

    `definition` is a **snapshot** taken when the run began, and every
    read of the graph goes through it rather than through the file on
    disk. That is what makes "a definition edited mid-run does not change
    that run" true by construction: the current file is never consulted
    again, and `def_hash` is what lets the page say *this ran an older
    version*.
    """

    run_id: str
    workflow: str                                  # the slug
    status: str = RUNNING
    by: str = "voice"                              # what started it
    actor: str = ""
    def_hash: str = ""
    started_at: float = 0.0
    updated_at: float = 0.0
    finished_at: float = 0.0
    #: The step about to run, or in flight. `""` means the run fell off
    #: the end of the graph.
    cursor: str = ""
    #: Every completed transition, oldest first: `{step, at, status}`.
    #: The audit trail behind the invariant — a reader can see that a
    #: resumed run did not repeat anything.
    history: list[dict[str, Any]] = field(default_factory=list)
    #: `workflow_data.Bag.as_dict()` — inputs, vars, outputs, steps,
    #: trigger, run.
    bag: dict[str, Any] = field(default_factory=dict)
    #: `step_id -> {index, total, done}` for a loop in flight.
    loops: dict[str, Any] = field(default_factory=dict)
    #: Trigger slugs this run armed. Every one is disarmed when the run
    #: reaches any terminal state, including after a crash (WF-24).
    armed: list[str] = field(default_factory=list)
    #: `step_id -> task label` for anything the run spawned.
    tasks: dict[str, str] = field(default_factory=dict)
    #: `step_id -> task label`, kept after the step collects (`tasks` is
    #: emptied then): the page's way to open the task a finished step ran.
    task_labels: dict[str, str] = field(default_factory=dict)
    #: Rules added while the run ran (`ext workflow note`). Every later
    #: agent/skill step's brief begins with them; a step already in flight
    #: keeps the brief it was spawned with.
    notes: list[str] = field(default_factory=list)
    #: `step_id -> times executed`, against `settings.max_step_runs`.
    step_runs: dict[str, int] = field(default_factory=dict)
    #: The question this run is suspended on, when its status is
    #: `checkpoint` — `workflow_checkpoint.make_record`'s shape.
    #: Carried as a field of the run rather than only written beside it,
    #: because `save_run` writes this file WHOLE: a key it does not know
    #: about is a key the next transition silently deletes, and the key
    #: in question is the question the user is being asked.
    checkpoint: dict[str, Any] = field(default_factory=dict)
    #: `step_id -> the wall-clock instant a `wait` step began`. A wait is
    #: re-examined on every beat, so "how long has this been waiting" has
    #: to survive both the re-examination and a restart — a monotonic
    #: anchor survives neither (`vori/clock.py`).
    waits: dict[str, float] = field(default_factory=dict)
    error: str = ""
    message: str = ""
    definition: dict[str, Any] = field(default_factory=dict)
    #: How many times a finished run was reopened from a step
    #: (`WorkflowRunner.reopen`). Folded into the labels of tasks spawned
    #: after, so a re-run step never collides with the task it ran before.
    reopened: int = 0
    #: `""`, or `PAUSE_AFTER_STEP` while a pause request waits for the step
    #: in flight to finish. Cleared when the run pauses or is resumed.
    pause: str = ""
    #: How many in-flight steps "pause now" stopped part-way. Folded into
    #: `label_id` with `reopened`, so the re-run gets a fresh task.
    interrupts: int = 0
    #: `step_id -> {task, branch}` for a step stopped part-way: its next
    #: brief names the kept branch, then the entry is dropped.
    interrupted: dict[str, Any] = field(default_factory=dict)
    #: Parallel branches in flight or finished, keyed by the fan-out step
    #: id (workflow redesign §5.2): `{join, policy, joined, branches:
    #: {<first step id>: {cursor, status, error, started_at, finished_at,
    #: running_step}}}`. While a fan is open `cursor` holds the fan-out
    #: step's id; each branch walks from its own cursor.
    fans: dict[str, Any] = field(default_factory=dict)
    #: `step_id -> lock name` for a step holding a `lock` right now.
    locks: dict[str, str] = field(default_factory=dict)

    # -- the derived facts a screen reads ---------------------------------

    @property
    def outputs(self) -> dict[str, Any]:
        """The declared outputs filled in so far."""
        out = self.bag.get("outputs")
        return dict(out) if isinstance(out, dict) else {}

    @property
    def live(self) -> bool:
        return self.status in LIVE_STATUSES

    @property
    def label_id(self) -> str:
        """The run id as spawned tasks' labels carry it: unchanged until the
        run is reopened, then suffixed so a re-run step gets a fresh task."""
        n = self.reopened + self.interrupts
        return f"{self.run_id}-r{n}" if n else self.run_id

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id, "workflow": self.workflow,
            "status": self.status, "by": self.by, "actor": self.actor,
            "def_hash": self.def_hash, "started_at": self.started_at,
            "updated_at": self.updated_at, "finished_at": self.finished_at,
            "cursor": self.cursor, "history": self.history, "bag": self.bag,
            "loops": self.loops, "armed": self.armed, "tasks": self.tasks,
            "task_labels": self.task_labels, "notes": self.notes,
            "step_runs": self.step_runs, "checkpoint": self.checkpoint,
            "waits": self.waits, "error": self.error,
            "message": self.message, "definition": self.definition,
            "reopened": self.reopened, "pause": self.pause,
            "interrupts": self.interrupts, "interrupted": self.interrupted,
            "fans": self.fans, "locks": self.locks,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Run":
        known = {f for f in cls.__dataclass_fields__}  # noqa: SLF001
        body = {k: v for k, v in d.items() if k in known}
        # `workflow_checkpoint.clear` writes `checkpoint: null` into the
        # same file (it owns that key and preserves the rest), so the
        # absent case arrives as a None rather than as a missing key.
        for k in ("checkpoint", "waits", "interrupted", "fans", "locks"):
            if body.get(k) is None:
                body.pop(k, None)
        return cls(**body)


def save_run(run: Run) -> None:
    """Atomic, and the *only* writer of a run-state file. Called after
    every step transition — a run state that lags the work by one step is
    a run that re-executes that step on resume."""
    from ..state.disk import write_json_atomic

    p = run_path(run.run_id)
    os.makedirs(p.parent, exist_ok=True)
    write_json_atomic(str(p), run.as_dict())


def load_run(run_id: str) -> Run | None:
    try:
        with open(run_path(run_id), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    return Run.from_dict(d) if isinstance(d, dict) else None


def all_runs() -> list[Run]:
    """Every run-state file on disk, oldest first. Unreadable files are
    skipped rather than taking the scan down — one corrupt run must not
    stop the other four from being adopted."""
    d = runs_dir()
    if not d.is_dir():
        return []
    out: list[Run] = []
    for p in sorted(d.glob("*.json")):
        run = load_run(p.stem)
        if run is not None:
            out.append(run)
    return sorted(out, key=lambda r: r.started_at)


def live_runs() -> list[Run]:
    return [r for r in all_runs() if r.live]


def queued_runs(workflow: str | None = None) -> list[Run]:
    """Queued runs for a workflow, in order (oldest first)."""
    runs = [r for r in all_runs() if r.status == QUEUED]
    if workflow:
        runs = [r for r in runs if r.workflow == workflow]
    return sorted(runs, key=lambda r: r.started_at)


def queue_depth(workflow: str | None = None) -> tuple[int, int]:
    """Return (per_workflow_count, global_count) of queued runs."""
    all_queued = queued_runs()
    global_count = len(all_queued)
    per_workflow = len([r for r in all_queued if r.workflow == workflow]) if workflow else 0
    return per_workflow, global_count


def delete_run(run_id: str) -> None:
    try:
        run_path(run_id).unlink()
    except (OSError, ValueError):
        pass


#: How many finished runs keep their state file. The design's own path
#: table calls this directory *"live and suspended runs"* — the history
#: is the log — so a terminal file is a convenience, not a record, and it
#: has to be bounded: `live_runs()` opens every file in here on every
#: beat, and a workflow running every ten minutes would otherwise have
#: the beat parsing four thousand dead runs a month.
_KEEP_TERMINAL_RUNS = 50


def prune_terminal_runs(keep: int = _KEEP_TERMINAL_RUNS) -> int:
    """Drop the oldest finished run-state files, keeping the newest
    `keep`. Called when a run ends, not on the beat — and it only opens
    anything once the directory is over the ceiling, so the common case
    is one `glob` and no reads."""
    d = runs_dir()
    if not d.is_dir():
        return 0
    files = list(d.glob("*.json"))
    if len(files) <= keep:
        return 0
    terminal = [r for r in all_runs() if not r.live]
    dropped = 0
    for run in sorted(terminal, key=lambda r: r.finished_at)[:-keep or None]:
        delete_run(run.run_id)
        dropped += 1
    return dropped


# ── the definition snapshot ──────────────────────────────────────────────

#: The envelope keys that do not change what a run *does*. Excluded from
#: the hash so re-wording a `use_when` does not make every in-flight run
#: claim it is behind.
_HASH_IGNORED = frozenset({"updated", "created", "schema_version",
                           "modified", "updated_at", "update_available",
                           "last_used_at"})


def definition_hash(env: dict[str, Any]) -> str:
    """`sha256:…` over the parts of a definition that decide behaviour —
    what a run records as `def_hash` (WF-23), and what "this ran an older
    version" is decided by."""
    body = {k: v for k, v in (env or {}).items() if k not in _HASH_IGNORED}
    blob = json.dumps(body, sort_keys=True, default=str, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(blob.encode()).hexdigest()


def ran_older_version(run: Run) -> bool:
    """Does this run's snapshot differ from what the workflow says today?
    The page's *"this ran an older version"* line, and the only reason
    the current file is ever opened for a run in flight."""
    from . import workflows as workflow_defs

    current = workflow_defs.get_workflow(run.workflow)
    if current is None:
        return bool(run.def_hash)
    return definition_hash(current) != run.def_hash


# ── the step-kind registry (the seam tasks 60-64 fill) ───────────────────

@dataclass
class StepContext:
    """What a step handler is handed. `step` is already
    reference-resolved (`{{steps.triage.json.summary}}` has become the
    value) — a handler never parses an expression itself."""

    run: Run
    step: dict[str, Any]
    raw_step: dict[str, Any]
    bag: wfdata.Bag
    pool: Any = None
    outbound: Any = None
    runner: Any = None
    loop_item: dict[str, Any] | None = None


@dataclass
class StepOutcome:
    """What one step did.
    - `ok` — it produced a result; the run moves on.
    - `spawned` — it started a task; the run stays `running` and the
      runner polls `task_label` on each beat.
    - `suspend` — it is waiting on the world or on the user; the run takes
      `suspend_as` (`waiting` or `checkpoint`) and is re-adopted
      untouched by the next startup scan.
    - `stop` — an explicit terminus (kind 10).
    - `error` — it failed; `on_error` decides what happens next.
    """

    status: str = "ok"                 # ok | spawned | suspend | stop | error
    text: Any = ""
    json_value: Any = None
    next: str | None = None            # an explicit override of `step.next`
    suspend_as: str = WAITING
    task_label: str = ""
    stop_status: str = DONE
    message: str = ""
    error: str = ""


_StepRunner = Callable[[StepContext], StepOutcome]

_step_runners: dict[str, _StepRunner] = {}
_registry_lock = threading.RLock()


def register_step_runner(kind: str, fn: _StepRunner) -> None:
    """Wire one step kind's execution in. Called from the owning task's
    own `register()` — this module never imports tasks 60-64, for the
    reason `triggers.py`'s seam docstring already gives: they are being
    built on parallel branches and a guessed module name is a merge
    conflict, while a setter cannot be guessed wrong.

    Re-registering the same kind replaces it, so a task landing its real
    handler over one of the adapters below needs no coordination."""
    with _registry_lock:
        _step_runners[str(kind)] = fn


def registered_step_kinds() -> tuple[str, ...]:
    with _registry_lock:
        return tuple(sorted(_step_runners))


def _unknown_kind(kind: str) -> str:
    """What a step whose kind has no runner fails with.
    It used to name the task that owed the work — *"the 'checkpoint' step
    kind is not built yet — task 60 `workflowcheckpoint` owns it"* — and
    it went on saying that after task 60, because
    what was missing was the registration, not the kind. All ten kinds are
    registered together now (`_register_step_runners`), so the only way
    to reach this is a kind nothing has ever defined, and that is what it
    says. It names the ten rather than only the one, because a person
    reading this has almost always mistyped one of them.
    """
    from . import workflow_validate

    return (f"{kind!r} is not a step kind this workflow knows — the ten "
            f"are {', '.join(workflow_validate.STEP_KINDS)}")


# ── the other two seams ──────────────────────────────────────────────────

#: `fn(run, step, bag) -> Bag` — apply a step's `set`/`append` properties
#: after it succeeds. Task 64 `workflowstop` owns the property; the
#: default below is only the runner applying it through task 57's own
#: `Bag.with_output`/`with_appended`, which exist for exactly this. Filled
#: at boot (`boot.py:_wire_workflow_stop_seams`) with a function that also
#: persists `set`/`append` to `workflow_stop`'s vars file — the "one piece
#: of state a workflow keeps *between* runs" its module docstring names —
#: composed with, not instead of, this default so a declared output still
#: fills in exactly as it always did.
_step_effects: Callable[[Run, dict[str, Any], wfdata.Bag], wfdata.Bag] | None = None

#: `(arm, disarm)`, each `fn(slug, run_id) -> None`. Task 64 owns `arms`;
#: the default below uses the trigger engine's own liveness filter
#: (`trigger_state.paused_reason`, which `_live_triggers` already skips),
#: because that is the mechanism that already exists for "this trigger is
#: not to fire right now" and inventing a second one would mean two
#: answers to whether a trigger is armed. Filled at boot with
#: `workflow_stop.arm_triggers`/`disarm_run`, thinly adapted to this
#: per-slug shape — the crash-safe `armed_by` bookkeeping WF-24 needs,
#: which the pause-based default cannot survive a restart with.
_arm_trigger: Callable[[str, str], None] | None = None
_disarm_trigger: Callable[[str, str], None] | None = None

#: `fn(run, step, attempt, error) -> bool` — should this step be retried?
#: Task 66 `workflowfailure` owns retry, backoff and the three-consecutive
#: -failures audit flag. With no policy registered a step is attempted
#: once and its failure goes straight to `on_error`, which is the safe
#: half: never retry forever (WF-16) starts at never retry at all.
_retry_policy: Callable[..., bool] | None = None


def set_step_effects(fn) -> None:
    """Take `set`/`append` over from the default. Filled at boot
    (`boot.py:_wire_workflow_stop_seams`) — not called from
    `workflow_stop`'s own `register()` because the function it installs
    needs nothing session-specific, so boot wires it directly, the same
    way it wires the trigger engine's four seams."""
    global _step_effects
    _step_effects = fn


def set_trigger_arming(arm, disarm) -> None:
    """Fill `arm`/`disarm`. Disarming stays the runner's business either
    way — WF-24 is *every trigger a run armed is disarmed when that run
    reaches any terminal state, including after a crash*, and only the
    runner knows when a run reached one. Filled at boot, alongside
    `set_step_effects` above."""
    global _arm_trigger, _disarm_trigger
    _arm_trigger, _disarm_trigger = arm, disarm


def set_retry_policy(fn) -> None:
    """TODO(task 66 `workflowfailure`): call this from that module's own
    `register()`."""
    global _retry_policy
    _retry_policy = fn


def _default_effects(run: Run, step: dict[str, Any], bag: wfdata.Bag) -> wfdata.Bag:
    for name, value in (step.get("set") or {}).items():
        bag = bag.with_output(str(name), value)
    for name, value in (step.get("append") or {}).items():
        bag = bag.with_appended(str(name), value)
    return bag


def _default_arm(slug: str, run_id: str) -> None:
    from . import trigger_state

    trigger_state.update(slug, paused_reason=None)


def _default_disarm(slug: str, run_id: str) -> None:
    from . import trigger_state

    trigger_state.update(
        slug, paused_reason=f"disarmed — the run that armed it ({run_id}) has ended")


# ── the run-history log (design §2.5's event shape) ──────────────────────

def _log(run: Run, ev: str, **body: Any) -> None:
    """One row of `~/.vori/logs/workflows/<slug>/<run_id>.jsonl`, the
    shape design §2.5 gives verbatim. Written through
    `vori.storage.logs.append` — the same writer
    `vori/extensions/runs.py` uses, and the same `RETENTION` row
    (`logs.py:33`, pre-declared for this task).

    Deliberately not through `runs.finish_run`: that function's
    `OUTCOMES` are a *trigger* fire's five words and a workflow run ends
    `done|failed|cancelled` instead — `runs.WORKFLOW_TERMINALS`, a
    separate, equally-validated vocabulary (`runs.validate_workflow_terminal`,
    called from `_finish` below before this row is written). `ext.run`
    reads the event stream back untouched, which is what the run-history
    page renders; the summary row carries the terminal word under its own
    `terminal` field rather than `outcome`, so the two vocabularies never
    collide and a reader never has to guess which kind wrote a given row.
    """
    from ..storage import logs

    row = {"ts": time.time(), "run": run.run_id, "ev": ev}
    branch = getattr(run, "_branch_ctx", None)
    if branch and "branch" not in body:
        row["branch"] = branch
    row.update({k: v for k, v in body.items() if v is not None})
    try:
        logs.append(f"workflows/{run.workflow}/{run.run_id}.jsonl", row)
    except Exception:
        # A run must never fail because its own bookkeeping failed —
        # `triggers._record` holds the same line for the same reason.
        pass


# ── the runner ───────────────────────────────────────────────────────────

class WorkflowRunner:
    """One thread, one lock, one cursor per run.

    `now` and `sleeper` are injected exactly as `TriggerEngine`'s are, so
    the whole class is testable without waiting on anything real.
    """

    def __init__(
        self,
        *,
        pool: Any = None,
        outbound: Any = None,
        now: Callable[[], float] = clock.wall,
        sleeper: Any | None = None,
        tick_s: float | None = None,
    ) -> None:
        self._pool = pool
        self._outbound = outbound
        self._now = now
        self._sleeper = sleeper if sleeper is not None else threading.Event()
        self._tick_s = tick_s
        # One lock over the whole advance path. A run's steps are ordered
        # by definition, and two threads advancing the same run is the
        # double-post this module exists to prevent — so the lock is
        # coarse on purpose.
        self._lock = threading.RLock()
        self._life = threading.Lock()
        self._thread: threading.Thread | None = None
        self._adopted = False
        #: `(fan_id, branch)` while a step inside a parallel branch is
        #: being executed or settled — what makes a settle move that
        #: branch's cursor rather than the run's. Only ever set under
        #: `self._lock`.
        self._branch: tuple[str, str] | None = None

    # -- lifecycle --------------------------------------------------------

    def start_thread(self) -> None:
        with self._life:
            if self._thread is not None:
                return
            self._thread = threading.Thread(
                target=self._loop, daemon=True, name="workflows")
            self._thread.start()

    def stop(self, *, timeout: float = 5.0) -> None:
        """Wake the loop and join it. Idempotent."""
        self._sleeper.set()
        with self._life:
            thread = self._thread
            self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout)

    def alive(self) -> bool:
        t = self._thread
        return bool(t is not None and t.is_alive())

    def wake(self) -> None:
        """What the trigger tick calls. Cheap, non-blocking, and safe from
        any thread — it only ever sets an Event the loop clears."""
        self._sleeper.set()

    def tick_interval(self) -> float:
        return float(self._tick_s if self._tick_s is not None else CFG.TRIGGER_TICK_S)

    def _loop(self) -> None:
        try:
            self.adopt()
        except Exception as e:
            # A bad startup scan must not take the beat down: one broken
            # run would otherwise mean no run advances until a restart.
            _engine_note(f"adopt: {e!r}")
        while True:
            stopped = self._sleeper.wait(self.tick_interval())
            if stopped and self._thread is None:
                return
            # `wake()` and `stop()` both set the same Event; the thread
            # handle is what tells them apart. Clear it either way so the
            # next wake is heard.
            self._sleeper.clear()
            if self._thread is None:
                return
            try:
                self.tick()
            except Exception as e:  # a bad pass must not kill the beat
                _engine_note(repr(e))

    # -- the startup scan -------------------------------------------------

    def adopt(self) -> list[Run]:
        """Scan for live runs, once per process (§3.5.3).

        - `waiting`, `checkpoint`, and `queued` are **re-adopted untouched**
          — not re-saved, not re-stamped, not advanced. A checkpoint waits
          forever (decision 11) and a restart is not an answer. A queued
          run waits for its turn in the concurrency queue.
        - `running` is re-examined. If the step at the cursor spawned a
          task whose record is still there, the runner re-attaches: alive
          means keep polling it, and already-finished means read its
          result back on this very pass — a task that completed while
          vori was down did its work, and running the step again is
          exactly the double-post this module exists to prevent. If the
          task is gone, or there was no task at all — a run that died
          inside a synchronous step, where whether the side effects
          happened is unknowable — the step fails and `on_error` decides.

        Returns every run it looked at, so a caller can report.
        """
        with self._lock:
            if self._adopted:
                return []
            self._adopted = True
            seen: list[Run] = []
            try:
                from . import workflow_locks

                for name in workflow_locks.drop_stale({r.run_id for r in live_runs()}):
                    _engine_note(f"dropped the lock {name!r}: its run is no longer live")
            except Exception as e:
                _engine_note(f"locks: {e!r}")
            for run in live_runs():
                seen.append(run)
                if run.status in (WAITING, CHECKPOINT, QUEUED, PAUSED):
                    continue                      # untouched, deliberately
                try:
                    self._readopt_running(run)
                    self.advance(run)
                except Exception as e:
                    _engine_note(f"{run.run_id}: {e!r}")
            return seen

    def _readopt_running(self, run: Run) -> None:
        fan = run.fans.get(run.cursor)
        if fan and not fan.get("joined"):
            self._readopt_fan(run, run.cursor, fan)
            return
        label = run.tasks.get(run.cursor) or ""
        if label:
            status, _text = self._task_state(label)
            if status is not None:
                # Re-attached. Whether that task is alive, finished or
                # died is `_collect_task`'s single decision, taken on the
                # pass that follows — one place, one answer.
                _log(run, "run_resumed", step=run.cursor, task=label,
                     task_status=status)
                return
            detail = (f"the task this step spawned ({label}) is gone — its "
                      f"record did not survive the restart")
        else:
            step = _find_step(run.definition, run.cursor) or {}
            if step.get("lock") and not run.locks.get(run.cursor):
                # Queued for its lock, never started: nothing to doubt.
                return
            detail = ("Ginu stopped while this step was running, so whether "
                      "it finished is unknowable — it is not re-run")
        _log(run, "run_resumed", step=run.cursor, error=detail)
        self._fail_step(run, run.cursor, detail)

    # -- starting a run ---------------------------------------------------

    def begin(self, slug: str, *, inputs: dict[str, Any] | None = None,
              by: str = "voice", actor: str = "",
              trigger_payload: dict[str, Any] | None = None) -> Run:
        """Start `slug` and drive it as far as it will go. Returns a Run
        with status `queued` if queueing is enabled and the concurrency
        limit is reached. Raises `ValueError` when the workflow does not
        exist, is disabled, or cannot be started."""
        from . import workflows as workflow_defs

        env = workflow_defs.get_workflow(slug)
        if env is None:
            raise ValueError(f"no workflow called {slug!r}")
        if not env.get("enabled", False):
            raise ValueError(
                f"{env.get('name') or slug} is switched off — turn it on "
                f"before running it")
        # Preflight: the same full pass the on-switch runs, before a run id
        # exists. Anything it names refuses the start and nothing is
        # written — no state file, no log — so a start that could never
        # place its first step leaves no run behind (D2).
        problems = preflight_problems(env)
        if problems:
            raise ValueError(
                f"{env.get('name') or slug} can't start: " + "; ".join(problems))

        with self._lock:
            error, queued_run = self._busy_verdict(
                env, slug, inputs=inputs, by=by, actor=actor,
                trigger_payload=trigger_payload)
            if error is not None:
                raise ValueError(error)
            if queued_run is not None:
                return queued_run

            now = self._now()
            run_id = f"{slug}@{int(time.time() * 1000)}"
            run = Run(
                run_id=run_id, workflow=slug, status=RUNNING, by=by,
                actor=actor, def_hash=definition_hash(env),
                started_at=now, updated_at=now,
                cursor=str(env.get("start") or ""),
                definition=env,
            )
            bag = wfdata.Bag(
                inputs=_with_input_defaults(env, inputs or {}),
                vars=_stored_vars(slug),
                trigger=trigger_payload or {},
                run={"id": run_id, "workflow": slug, "started_at": now,
                     "actor": actor, "def_hash": run.def_hash},
            )
            run.bag = bag.as_dict()
            save_run(run)
            _log(run, "run_started", by=by, def_hash=run.def_hash,
                 inputs=dict(bag.inputs))
            self.advance(run)
            return run

    def _busy_verdict(self, env: dict[str, Any], slug: str,
                      *, inputs: dict[str, Any] | None = None,
                      by: str = "voice", actor: str = "",
                      trigger_payload: dict[str, Any] | None = None) -> tuple[str | None, Run | None]:
        """`settings.concurrency` (WF-28) — a scheduled workflow that
        stacks on itself is the failure every product ships without
        noticing. Only the runner can see live runs, so only the runner
        can answer this.

        Returns (error_msg, queued_run) — both None on success, error_msg on
        failure, or (None, queued_run) when queueing succeeded."""
        settings = env.get("settings") or {}
        concurrency = settings.get("concurrency") or {}
        limit = concurrency.get("max")
        limit = int(limit) if isinstance(limit, int) and limit > 0 else 1
        # Live runs = those that are running or waiting; not queued
        live = [r for r in live_runs() if r.workflow == slug]
        if len(live) < limit:
            return None, None
        on_busy = str(concurrency.get("on_busy") or "skip")
        if on_busy == "cancel_running":
            for r in live:
                self.cancel(r.run_id, reason="a newer run of the same workflow started")
            return None, None
        if on_busy == "queue":
            per_wf, global_q = queue_depth(slug)
            if per_wf >= _QUEUE_DEPTH_PER_WORKFLOW:
                return (f"{env.get('name') or slug} has {per_wf} runs queued; "
                        f"queue limit is {_QUEUE_DEPTH_PER_WORKFLOW}"), None
            if global_q >= _QUEUE_DEPTH_GLOBAL:
                return (f"global queue is at limit ({_QUEUE_DEPTH_GLOBAL} runs); "
                        f"try again later"), None
            # Queue the run
            now = self._now()
            run_id = f"{slug}@{int(time.time() * 1000)}"
            run = Run(
                run_id=run_id, workflow=slug, status=QUEUED, by=by,
                actor=actor, def_hash=definition_hash(env),
                started_at=now, updated_at=now,
                cursor=str(env.get("start") or ""),
                definition=env,
            )
            bag = wfdata.Bag(
                inputs=_with_input_defaults(env, inputs or {}),
                vars=_stored_vars(slug),
                trigger=trigger_payload or {},
                run={"id": run_id, "workflow": slug, "started_at": now,
                     "actor": actor, "def_hash": run.def_hash},
            )
            run.bag = bag.as_dict()
            save_run(run)
            _log(run, "run_queued", by=by, def_hash=run.def_hash,
                 inputs=dict(bag.inputs))
            return None, run
        return (f"{env.get('name') or slug} is already running, and it is "
                f"set to skip rather than stack on itself"), None

    def _dequeue_all(self, moved: list[Run]) -> None:
        """Process queued runs, starting them if there is space in the
        concurrency limit. Called after every beat pass."""
        from . import workflows as workflow_defs

        for queued in queued_runs():
            env = workflow_defs.get_workflow(queued.workflow)
            if env is None:
                continue
            settings = env.get("settings") or {}
            concurrency = settings.get("concurrency") or {}
            limit = concurrency.get("max")
            limit = int(limit) if isinstance(limit, int) and limit > 0 else 1
            # Count running and waiting runs (not queued)
            # A paused run still owns its branch (D10), so it holds its slot.
            live = [r for r in live_runs() if r.workflow == queued.workflow
                    and r.status in (RUNNING, WAITING, PAUSED)]
            if len(live) >= limit:
                break                             # can't start this one, or any later
            # Dequeue and start this run
            queued.status = RUNNING
            queued.cursor = str(env.get("start") or "")
            queued.updated_at = self._now()
            save_run(queued)
            _log(queued, "run_dequeued")
            self.advance(queued)
            moved.append(queued)
            # Continue to the next queued run

    # -- the beat ---------------------------------------------------------

    def tick(self) -> list[Run]:
        """One pass over every live run. Safe to call directly — the loop
        is nothing but this plus a wait.
        A `checkpoint` run is never touched by the beat: it is waiting on
        *the user*, and it waits forever (decision 11 — "no timer, the waiting
        on you strip is the pressure valve"). A `waiting` run is
        re-examined every pass, because that is what a `wait` step
        needs — a duration or an `until` condition can only come true by
        being looked at again. Re-running a `wait` is safe by
        construction: waiting is the whole of what it does.

        Queued runs are advanced when there is space in the concurrency
        limit — typically after a running run finishes, but also on every
        beat in case a `wait` step timed out.
        """
        with self._lock:
            moved: list[Run] = []
            for run in live_runs():
                if run.status in (CHECKPOINT, PAUSED):
                    continue                      # waiting on the user
                if run.status == QUEUED:
                    continue                      # handled after live runs
                before = (run.cursor, run.status)
                run.status = RUNNING
                try:
                    self.advance(run)
                except Exception as e:
                    _engine_note(f"{run.run_id}: {e!r}")
                if (run.cursor, run.status) != before:
                    moved.append(run)
            # Dequeue runs if there's space in the concurrency limit
            self._dequeue_all(moved)
            return moved

    # -- the walk ---------------------------------------------------------

    def advance(self, run: Run) -> Run:
        """Drive `run` forward from **its cursor** until it suspends,
        ends, or is waiting on a task it already spawned.

        There is no other entry into execution, and it never takes a step
        id from anywhere but `run.cursor`. That is the whole of the
        "completed steps are never re-executed" guarantee: a resumed run
        cannot walk the graph from the top because nothing here knows how
        to.
        """
        with self._lock:
            transitions = 0
            while run.status == RUNNING:
                transitions += 1
                if transitions > _MAX_TRANSITIONS:
                    self._finish(run, FAILED, (
                        f"this run took more than {_MAX_TRANSITIONS} steps "
                        f"without reaching an end — the graph loops"))
                    return run
                if not run.cursor:
                    self._finish(run, DONE, "")
                    return run

                fan = run.fans.get(run.cursor)
                if fan and not fan.get("joined"):
                    if not self._advance_fan(run, run.cursor):
                        return run                # branches still working
                    continue

                step = _find_step(run.definition, run.cursor)
                if step is None:
                    self._fail_step(run, run.cursor, (
                        f"this workflow has no step called {run.cursor!r}"))
                    continue

                label = run.tasks.get(run.cursor)
                if label:
                    if not self._collect_task(run, step, label):
                        return run                # still working; next beat
                    continue

                # A pause request holds the run here, before the next step
                # starts — never inside one. A `wait` already under way is
                # let finish first (its start is in `run.waits`), as a
                # checkpoint is: the pause lands when that step resolves.
                if run.pause and run.cursor not in run.waits:
                    self._hold(run)
                    return run

                if not self._take_lock(run, step):
                    return run                    # queued for its lock

                if not self._execute(run, step):
                    return run                    # spawned, suspended, or ended
            return run

    # -- one step ---------------------------------------------------------

    def _execute(self, run: Run, step: dict[str, Any]) -> bool:
        """Run one step. Returns True when the run may keep walking, False
        when it is now waiting on something (a task, the user, the clock) or
        has ended."""
        step_id = str(step.get("id") or "")
        kind = str(step.get("kind") or "")

        count = int(run.step_runs.get(step_id) or 0) + 1
        ceiling = _max_step_runs(run.definition)
        if count > ceiling:
            self._fail_step(run, step_id, (
                f"this step has run {ceiling} times — the loop back to it "
                f"is not closing"))
            return True
        run.step_runs[step_id] = count

        with _registry_lock:
            handler = _step_runners.get(kind)
        if handler is None:
            self._fail_step(run, step_id, _unknown_kind(kind))
            return True

        # A step is about to actually run — the workflow's own moment of
        # use (B4/decision 9). Not on `begin()`: a run that immediately
        # fails its first step (a bad definition, an unbuilt kind) never
        # ran anything, and touching there would credit a use that never
        # happened. `self._now()` rather than the wall clock directly, so
        # a test's injected clock is what a run's own timestamps agree with.
        last_used.touch(KIND, run.workflow, now=self._now())

        bag = _bag_of(run)
        resolved = _resolve_step(step, bag)
        _log(run, "step_started", step=step_id, kind=kind, attempt=count)
        started = time.time()
        try:
            outcome = handler(StepContext(
                run=run, step=resolved, raw_step=step, bag=bag,
                pool=self._pool, outbound=self._outbound, runner=self))
        except Exception as e:
            self._fail_step(run, step_id, str(e) or repr(e))
            return True

        ms = int((time.time() - started) * 1000)
        return self._settle(run, step, resolved, outcome, ms)

    def _settle(self, run: Run, step: dict[str, Any], resolved: dict[str, Any],
                outcome: StepOutcome, ms: int) -> bool:
        step_id = str(step.get("id") or "")

        if outcome.status == "error":
            self._fail_step(run, step_id, outcome.error or outcome.message
                            or "the step failed without saying why")
            return True

        if outcome.status == "spawned":
            # The transition is persisted BEFORE anything can be read back
            # from the task, so a crash between the spawn and the result
            # resumes as "a task was in flight", never as "run it again".
            run.tasks[step_id] = outcome.task_label
            run.task_labels[step_id] = outcome.task_label
            self._branch_state(run, running_step="")
            run.updated_at = self._now()
            save_run(run)
            _log(run, "step_spawned", step=step_id, task=outcome.task_label)
            return False

        if outcome.status == "suspend" and self._branch is not None:
            # A `wait` inside a branch holds that branch only; the run
            # stays running so the beat re-examines it, and its siblings
            # carry on. Not charged, for the reason given below.
            if run.step_runs.get(step_id):
                run.step_runs[step_id] -= 1
            self._branch_state(run, running_step="")
            run.updated_at = self._now()
            save_run(run)
            return False

        if outcome.status == "suspend":
            run.status = (outcome.suspend_as
                          if outcome.suspend_as in (WAITING, CHECKPOINT) else WAITING)
            if outcome.next:
                run.cursor = outcome.next
            run.message = outcome.message
            # Suspending is not doing work, so it does not spend the
            # step's `max_step_runs` budget. Without this a `wait` step
            # re-examined every tick would exhaust its own ceiling in
            # half an hour, and a wait that spans a week is the entire
            # reason the kind exists (§3.5.2 kind 9).
            if run.step_runs.get(step_id):
                run.step_runs[step_id] -= 1
            stored = load_run(run.run_id)
            if stored is not None and (stored.status, stored.cursor,
                                       stored.message) == (run.status, run.cursor,
                                                           run.message):
                return False        # still waiting on the same thing; no write
            run.updated_at = self._now()
            save_run(run)
            _log(run, "run_suspended", step=step_id, status=run.status)
            return False

        # ok, or an explicit stop — both record a result first.
        self._record_result(run, resolved, step_id, outcome, ms)

        if outcome.status == "stop":
            if self._branch is not None:      # refused at switch-on; defensive
                self._branch_fail(run, outcome.message or "a stop inside a parallel branch")
                return True
            self._finish(run, outcome.stop_status or DONE, outcome.message)
            return False

        if self._branch is None and _is_fan_out(step):
            # Transition 1: the fan-out's own result and every branch at
            # its first step, in this one save. The trunk cursor stays on
            # the fan-out step while the branches run.
            if not self._open_fan(run, step):
                return True
            run.updated_at = self._now()
            save_run(run)
            return True

        if self._branch is not None and step.get("fail") is True:
            # Transition 2, the failing kind: this branch is done, failed,
            # with the step's own words as the reason.
            self._branch_fail(run, _short(outcome.text, 300) or f"step {step_id} marks this branch failed")
            return True

        self._move(run, self._next_of(run, step, outcome))
        run.updated_at = self._now()
        save_run(run)
        return True

    def _record_result(self, run: Run, resolved: dict[str, Any], step_id: str,
                       outcome: StepOutcome, ms: int) -> None:
        bag = _bag_of(run).with_step(step_id, text=outcome.text,
                                     json_value=outcome.json_value)
        effects = _step_effects or _default_effects
        try:
            bag = effects(run, resolved, bag)
        except Exception as e:
            _engine_note(f"{run.run_id}: set/append: {e!r}")
        run.bag = bag.as_dict()
        self._release_lock(run, step_id)
        run.history.append({"step": step_id, "at": self._now(), "status": "ok"})
        _log(run, "step_ok", step=step_id, ms=ms,
             result={"text": _short(outcome.text), "json": outcome.json_value})
        if str(resolved.get("kind") or "") in _NEWS_KINDS:
            # The one verdict rule (D5), so the news line and the run
            # screens say the same thing about this step.
            from .workflow_runview import verdict_of

            self._step_news(run, step_id, "ok", verdict_of(
                resolved, {"text": outcome.text, "json": outcome.json_value}))

    def _next_of(self, run: Run, step: dict[str, Any],
                 outcome: StepOutcome) -> str:
        if outcome.next is not None:
            return str(outcome.next)
        nxt = step.get("next")
        if isinstance(nxt, list):
            # A fan-out never gets here: `_settle` opens its branches in the
            # same save as its result instead of moving the cursor.
            nxt = nxt[0] if len(nxt) == 1 else ""
        return str(nxt or "")

    # -- parallel branches (workflow redesign §5.2) -----------------------

    # -- locks (D19) ------------------------------------------------------

    def _take_lock(self, run: Run, step: dict[str, Any]) -> bool:
        """A step naming a `lock` starts only while it holds it. False
        means it is queued behind whoever has it; the beat asks again."""
        raw = step.get("lock")
        if not raw:
            return True
        from . import workflow_locks

        # A lock may name a reference (`merge:{{inputs.shared}}`), so two
        # runs merging into the same branch queue on the same name.
        name = str(wfdata.resolve_all(raw, _bag_of(run)) or "").strip()
        if not name:
            return True

        step_id = str(step.get("id") or "")
        taken, holder, newly = workflow_locks.acquire(
            name, run.run_id, step_id, now=self._now())
        if taken:
            if run.locks.get(step_id) != name:
                run.locks[step_id] = name
                # Saved before the step runs: after a restart, "holds its
                # lock, no task" means it died inside the step (failed,
                # never re-run); "does not hold it" means it never started.
                run.updated_at = self._now()
                save_run(run)
                _log(run, "lock_taken", step=step_id, lock=name)
            return True
        if newly:
            _log(run, "lock_waiting", step=step_id, lock=name,
                 holder_run=(holder or {}).get("run_id"),
                 holder_step=(holder or {}).get("step"))
        return False

    def _release_lock(self, run: Run, step_id: str) -> None:
        name = run.locks.pop(step_id, None)
        if not name:
            return
        from . import workflow_locks

        try:
            workflow_locks.release(name, run.run_id, step_id)
        except Exception as e:
            _engine_note(f"{run.run_id}: release {name}: {e!r}")
            return
        _log(run, "lock_released", step=step_id, lock=name)

    def _release_run_locks(self, run: Run, *, held: bool = True) -> None:
        from . import workflow_locks

        try:
            freed = workflow_locks.release_run(run.run_id, held=held)
        except Exception as e:
            _engine_note(f"{run.run_id}: release locks: {e!r}")
            return
        for name in freed:
            _log(run, "lock_released", lock=name)
        if held:
            run.locks.clear()

    @contextlib.contextmanager
    def _in_branch(self, run: Run, fan_id: str, branch: str):
        """Execute or settle one step as part of `branch` of `fan_id`."""
        saved = self._branch
        self._branch = (fan_id, branch)
        run._branch_ctx = branch                      # read by `_log`
        try:
            yield
        finally:
            self._branch = saved
            run._branch_ctx = saved[1] if saved else None

    def _branch_rec(self, run: Run) -> dict[str, Any] | None:
        if self._branch is None:
            return None
        fan_id, branch = self._branch
        return ((run.fans.get(fan_id) or {}).get("branches") or {}).get(branch)

    def _branch_state(self, run: Run, **fields: Any) -> None:
        rec = self._branch_rec(run)
        if rec is not None:
            rec.update(fields)

    def _move(self, run: Run, target: str) -> None:
        """Point the walk at `target`: the run's own cursor on the trunk,
        the branch's inside a parallel branch — where arriving at the join
        (or falling off the end) is that branch finishing."""
        if self._branch is None:
            run.cursor = target
            return
        fan_id, branch = self._branch
        fan = run.fans[fan_id]
        rec = fan["branches"][branch]
        rec["running_step"] = ""
        if not target or target == fan.get("join"):
            rec.update(cursor="", status="done", error="", finished_at=self._now())
            _log(run, "branch_finished", branch=branch, status="done")
        else:
            rec["cursor"] = target

    def _branch_fail(self, run: Run, detail: str, *, status: str = "failed") -> None:
        """This branch is over and did not pass. Its cursor stays on the
        step it stopped at, so a reopen can carry it on from there. With
        `on_branch_error: cancel_others`, the same save stops every other
        live branch and cancels its task."""
        fan_id, branch = self._branch or ("", "")
        fan = run.fans.get(fan_id) or {}
        rec = (fan.get("branches") or {}).get(branch)
        if rec is None:
            return
        rec.update(status=status, error=detail, running_step="",
                   finished_at=self._now())
        _log(run, "branch_finished", branch=branch, status=status, error=detail)
        if fan.get("policy") == "cancel_others":
            for other, orec in fan["branches"].items():
                if other == branch or orec.get("status") not in _LIVE_BRANCH:
                    continue
                label = run.tasks.pop(str(orec.get("cursor") or ""), None)
                if label:
                    self._cancel_task(run, label)
                self._release_lock(run, str(orec.get("cursor") or ""))
                orec.update(status="cancelled", running_step="",
                            error=f"stopped because branch {branch} failed",
                            finished_at=self._now())
                _log(run, "branch_finished", branch=other, status="cancelled",
                     error=orec["error"])
        run.updated_at = self._now()
        save_run(run)

    def _open_fan(self, run: Run, step: dict[str, Any]) -> bool:
        from . import workflow_fanout

        step_id = str(step.get("id") or "")
        shape = workflow_fanout.shape(run.definition.get("steps") or [], step_id)
        if not shape.join or shape.problems:
            # The start preflight refuses these; a definition can only get
            # here if it was edited under a live run's snapshot, which it
            # cannot be. Said plainly rather than half-run.
            self._fail_step(run, step_id, "; ".join(shape.problems)
                            or f"the branches of {step_id} never meet")
            return False
        firsts = workflow_fanout.next_targets(step)
        run.fans[step_id] = {
            "join": shape.join,
            "policy": workflow_fanout.policy_of(step),
            "joined": False,
            "branches": {b: {"cursor": b, "status": "running", "error": "",
                             "started_at": 0.0, "finished_at": 0.0,
                             "running_step": ""} for b in firsts},
        }
        _log(run, "fan_started", step=step_id, branches=firsts, join=shape.join)
        return True

    def _parallel_max(self, run: Run) -> int:
        """`settings.parallel_max` (D21): how many branch steps may be in
        flight at once in one run, default 3, never above the worker cap."""
        value = (run.definition.get("settings") or {}).get("parallel_max")
        n = value if isinstance(value, int) and not isinstance(value, bool) \
            and value > 0 else DEFAULT_PARALLEL_MAX
        cap = int(getattr(CFG, "WORKER_CAP", n) or n)
        return max(1, min(n, cap))

    def _in_flight(self, run: Run, fan: dict[str, Any]) -> int:
        return sum(1 for rec in fan["branches"].values()
                   if rec.get("status") in _LIVE_BRANCH
                   and (run.tasks.get(str(rec.get("cursor") or ""))
                        or rec.get("running_step")))

    def _advance_fan(self, run: Run, fan_id: str) -> bool:
        """Walk every live branch as far as it will go, then decide the
        join. True when the trunk may walk on (the join released, the
        cursor is on the join step); False when the run is waiting on a
        branch, paused, or ended.

        The join is not a step that waits. It is a condition checked here
        over saved branch states, so it cannot release early: until no
        branch is live there is nothing to release."""
        fan = run.fans[fan_id]
        limit = self._parallel_max(run)
        passes = 0
        moved = True
        while moved and run.status == RUNNING:
            passes += 1
            if passes > _MAX_TRANSITIONS:
                self._finish(run, FAILED, (
                    f"the branches of {fan_id} took more than {_MAX_TRANSITIONS} "
                    f"steps without reaching the join — a branch loops"))
                return False
            moved = False
            # Started branches first (oldest first), then the ones waiting
            # for a slot, in the order the fan-out lists them (D21).
            order = sorted(fan["branches"],
                           key=lambda b: (not fan["branches"][b].get("started_at"),
                                          fan["branches"][b].get("started_at") or 0.0))
            for branch in order:
                rec = fan["branches"][branch]
                if rec.get("status") not in _LIVE_BRANCH or run.status != RUNNING:
                    continue
                before = (rec.get("cursor"), rec.get("status"),
                          bool(run.tasks.get(str(rec.get("cursor") or ""))))
                with self._in_branch(run, fan_id, branch):
                    self._branch_step(run, rec, limit, fan)
                after = (rec.get("cursor"), rec.get("status"),
                         bool(run.tasks.get(str(rec.get("cursor") or ""))))
                moved = moved or before != after
        if run.status != RUNNING:
            return False
        return self._join(run, fan_id, fan)

    def _branch_step(self, run: Run, rec: dict[str, Any], limit: int,
                     fan: dict[str, Any]) -> None:
        cursor = str(rec.get("cursor") or "")
        step = _find_step(run.definition, cursor)
        if step is None:
            self._fail_step(run, cursor, f"this workflow has no step called {cursor!r}")
            return
        label = run.tasks.get(cursor)
        if label:
            self._collect_task(run, step, label)
            return
        if run.pause and cursor not in run.waits:
            return                                 # holding: start nothing new
        if self._in_flight(run, fan) >= limit:
            return                                 # no slot free yet
        if not self._take_lock(run, step):
            if rec.get("status") != "waiting-lock":
                rec["status"] = "waiting-lock"
                save_run(run)
            return
        rec["status"] = "running"
        if not rec.get("started_at"):
            rec["started_at"] = self._now()
        # Saved before the step runs, so a restart can tell "died inside
        # this step" from "had not started it yet" (a branch waiting for a
        # slot has no task either).
        rec["running_step"] = cursor
        save_run(run)
        self._execute(run, step)

    def _join(self, run: Run, fan_id: str, fan: dict[str, Any]) -> bool:
        """Transition 4."""
        branches = fan["branches"]
        if any(r.get("status") in _LIVE_BRANCH for r in branches.values()):
            if run.pause and not self._in_flight(run, fan):
                self._hold(run)
            return False
        passed = [b for b, r in branches.items() if r.get("status") == "done"]
        failed = [b for b, r in branches.items() if r.get("status") != "done"]
        if not failed:
            fan["joined"] = True
            run.cursor = str(fan["join"])
            run.updated_at = self._now()
            save_run(run)
            _log(run, "fan_joined", step=fan_id, passed=passed, failed=[])
            return True
        _log(run, "fan_joined", step=fan_id, passed=passed, failed=failed)
        first = next((b for b in failed if branches[b].get("status") in ("failed", "needs-human")),
                     failed[0])
        reason = str(branches[first].get("error") or branches[first].get("status"))
        message = (f"{len(passed)} of {len(branches)} branches passed; "
                   f"{first}: {reason}")
        human = all(branches[b].get("status") in ("needs-human", "cancelled")
                    for b in failed) and any(
            branches[b].get("status") == "needs-human" for b in failed)
        run.error = message
        self._finish(run, NEEDS_HUMAN if human else FAILED, message)
        return False

    def _readopt_fan(self, run: Run, fan_id: str, fan: dict[str, Any]) -> None:
        """`adopt` for a run whose branches were in flight: each live
        branch is treated exactly as a running trunk is."""
        for branch, rec in fan["branches"].items():
            if rec.get("status") != "running":
                continue
            cursor = str(rec.get("cursor") or "")
            label = run.tasks.get(cursor) or ""
            with self._in_branch(run, fan_id, branch):
                if label:
                    status, _text = self._task_state(label)
                    if status is not None:
                        _log(run, "run_resumed", step=cursor, task=label,
                             task_status=status)
                        continue
                    detail = (f"the task this step spawned ({label}) is gone — "
                              f"its record did not survive the restart")
                elif rec.get("running_step") == cursor:
                    detail = ("Ginu stopped while this step was running, so "
                              "whether it finished is unknowable — it is not re-run")
                else:
                    continue                     # had not started; it will
                _log(run, "run_resumed", step=cursor, error=detail)
                self._fail_step(run, cursor, detail)

    # -- a spawned task, read back ----------------------------------------

    def _collect_task(self, run: Run, step: dict[str, Any], label: str) -> bool:
        """Poll the task a `worker`-mode step spawned. Returns True once
        the step is settled (either way), False while it is still
        working."""
        from .. import tasks as task_states

        step_id = str(step.get("id") or "")
        status, text = self._task_state(label)
        if status is None:
            run.tasks.pop(step_id, None)
            self._fail_step(run, step_id,
                            f"the task this step spawned ({label}) is gone")
            return True
        if status in task_states.LIVE_STATES:
            return False

        run.tasks.pop(step_id, None)
        if status != task_states.FINISHED:
            self._fail_step(run, step_id,
                            f"the task this step spawned {status} — {_short(text)}")
            return True

        from . import workflow_step_agent

        if workflow_step_agent.is_verify_step(step):
            reason = workflow_step_agent.needs_human_reason(text or "")
            if reason is not None:
                self._needs_human(run, step_id, reason)
                return True

        out_text, out_json = workflow_step_agent.derive_output(step, text or "")
        if (workflow_step_agent.is_verify_step(step) and step.get("output")
                and out_json is None):
            # A verify that was asked for a structured verdict and gave none
            # has not passed OR failed anything: routing it down a branch's
            # "else" would halt the run as a failure with an empty reason.
            self._needs_human(run, step_id,
                              "the verify step finished without a verdict line")
            return True
        return self._settle(
            run, step, _resolve_step(step, _bag_of(run)),
            StepOutcome(status="ok", text=out_text, json_value=out_json), 0)

    def _needs_human(self, run: Run, step_id: str, reason: str) -> None:
        """A verify step said it cannot complete its visual check. The run
        ends `needs-human` (cursor left on the step) and the reason goes
        into the task news — never parked at the cursor with nobody told."""
        self._release_lock(run, step_id)
        run.history.append({"step": step_id, "at": self._now(),
                            "status": "needs-human", "error": reason})
        _log(run, "step_needs_human", step=step_id, reason=_short(reason))
        if self._branch is not None:
            self._branch_fail(run, f"step {step_id} needs a human — {reason}",
                              status="needs-human")
            self._step_news(run, step_id, "needs a human", reason)
            return
        self._finish(run, NEEDS_HUMAN, f"step {step_id} needs a human — {reason}",
                     notify=False)
        self._step_news(run, step_id, "needs a human", reason)

    def _task_state(self, label: str) -> tuple[str | None, str]:
        """`(status, handover text)`. `query` reconciles the record
        against process reality first, which is what makes "its spawned
        task died" answerable at all after a restart — a record left
        `running` on disk by a session that is over is a claim, not a
        fact (`workers.py:_is_dead`)."""
        pool = self._pool
        if pool is None:
            return None, ""
        try:
            view = pool.query(label)
        except Exception:
            return None, ""
        if not view:
            return None, ""
        text = ""
        store = getattr(pool, "store", None)
        if store is not None:
            try:
                rec = store.load(label)
                text = getattr(rec, "result", "") or getattr(rec, "summary", "")
            except Exception:
                text = ""
        return str(view.get("status") or ""), text or str(view.get("summary") or "")

    # -- failure ----------------------------------------------------------

    def _fail_step(self, run: Run, step_id: str, detail: str) -> None:
        """One step failed. `retry` is task 66's; with no policy
        registered the failure goes straight to `on_error`, which is the
        safe half of WF-16 — never retry forever starts at never retry."""
        step = _find_step(run.definition, step_id) or {}
        attempt = int(run.step_runs.get(step_id) or 1)
        self._release_lock(run, step_id)
        run.history.append({"step": step_id, "at": self._now(),
                            "status": "error", "error": detail})

        if _retry_policy is not None:
            try:
                if _retry_policy(run, step, attempt, detail):
                    run.tasks.pop(step_id, None)
                    self._branch_state(run, running_step="")
                    run.updated_at = self._now()
                    save_run(run)
                    _log(run, "step_error", step=step_id, attempt=attempt,
                         error=detail, action="retry")
                    return                        # cursor unchanged: try again
            except Exception as e:
                _engine_note(f"{run.run_id}: retry policy: {e!r}")

        route = _on_error_of(step)
        if route == "workflow":
            route = _workflow_route(run.definition)

        _log(run, "step_error", step=step_id, attempt=attempt, error=detail,
             action=route)
        # A step that fails and then STOPS the run is told by the run's own
        # "stopped" line; one that fails and lets the run go on is not.
        if (str(step.get("kind") or "") in _NEWS_KINDS
                and route in ("continue", "step")):
            self._step_news(run, step_id, "failed", detail)

        if route == "continue":
            run.error = detail
            run.tasks.pop(step_id, None)
            self._move(run, self._next_of(run, step, StepOutcome()))
            run.updated_at = self._now()
            save_run(run)
            return

        if route == "step":
            target = _on_error_step(step)
            if target:
                run.error = detail
                run.tasks.pop(step_id, None)
                self._move(run, target)
                run.updated_at = self._now()
                save_run(run)
                return
            detail = (f"{detail} — and its on_error names no step to hand "
                      f"back to")

        # `stop`, and `notify-and-stop`, and anything task 66 has not
        # taught this module yet: a run that fails says so once and stops.
        run.tasks.pop(step_id, None)
        if self._branch is not None:
            # Transition 3: the branch fails, not the run. The join
            # decides what that means for the run once no branch is live.
            self._branch_fail(run, detail)
            return
        run.error = detail
        self._finish(run, FAILED, detail, notify=(route != "stop"))

    # -- the end ----------------------------------------------------------

    def _finish(self, run: Run, status: str, message: str, *,
                notify: bool = True) -> None:
        # Refused by name, not silently stored, the same guarantee
        # `finish_run` gives its own OUTCOMES — `status` here is always one
        # of DONE/FAILED/CANCELLED from this module's own callers, but the
        # summary row's `terminal` field is only as trustworthy as this
        # check.
        terminal = runlog.validate_workflow_terminal(status)
        run.status = status
        run.pause = ""
        run.message = message
        run.finished_at = self._now()
        run.updated_at = run.finished_at
        # WF-24: every trigger this run armed goes silent when the run
        # reaches ANY terminal state. Before the save, so a crash inside
        # the disarm still leaves a run-state file claiming the triggers
        # are armed and the next startup scan can finish the job.
        self._disarm_all(run)
        self._drop_checkpoint(run)
        self._release_run_locks(run)
        save_run(run)
        _log(run, "run_finished", status=status, terminal=terminal,
             message=message or None, outputs=run.outputs or None)
        # The log row above is the record; the state file is only a
        # convenience from here on, so the pile of them is bounded.
        try:
            prune_terminal_runs()
        except Exception as e:
            _engine_note(f"prune: {e!r}")
        # Check if there are queued runs that can now start
        self._dequeue_all([])
        if status == FAILED and notify:
            self._say(run, f"{_label(run)} stopped — {message}")

    def _drop_checkpoint(self, run: Run) -> None:
        """A run that has ended is not waiting on an answer, so its
        question leaves the slot with it. Cancelling a run suspended on a
        checkpoint is the case that matters: without this, the choice
        stays on the scratchpad and answering it reaches a run that is
        already over. Same symmetry as `_disarm_all` — whatever the run
        was holding, it stops holding it at any terminal state."""
        if not run.checkpoint:
            return
        try:
            from . import ask_slot

            ask_slot.cancel_checkpoint(run.run_id)
        except Exception as e:
            _engine_note(f"{run.run_id}: drop checkpoint: {e!r}")
        run.checkpoint = {}

    def _disarm_all(self, run: Run) -> None:
        disarm = _disarm_trigger or _default_disarm
        for slug in list(run.armed):
            try:
                disarm(slug, run.run_id)
                _log(run, "trigger_disarmed", trigger=slug)
            except Exception as e:
                _engine_note(f"{run.run_id}: disarm {slug}: {e!r}")
        run.armed = []

    def resume(self, run_id: str, *, next_step: str | None = None,
               text: Any = "", json_value: Any = None) -> Run | None:
        """Un-suspend a `waiting` or `checkpoint` run and carry on.

        The seam tasks 60 `workflowcheckpoint` and 62 `workflowio` both
        need — answering a checkpoint and satisfying a `wait` are the
        same motion from here: record the suspended step's result, point
        the cursor where the answer says, and walk. Written so neither
        task has to invent its own version of "and then keep going",
        which is where two implementations of the cursor would come from.

        `next_step` is the checkpoint's `outputs[choice]` — the one place
        the graph may point at an *earlier* step (§3.5.2's single
        exception, bounded by `max_step_runs`).
        """
        with self._lock:
            run = load_run(run_id)
            if run is None or run.status not in (WAITING, CHECKPOINT):
                return run
            step_id = run.cursor
            step = _find_step(run.definition, step_id)
            if step is not None:
                self._record_result(
                    run, _resolve_step(step, _bag_of(run)), step_id,
                    StepOutcome(text=text, json_value=json_value), 0)
            run.status = RUNNING
            run.message = ""
            run.cursor = (str(next_step) if next_step is not None
                          else self._next_of(run, step or {}, StepOutcome()))
            run.updated_at = self._now()
            save_run(run)
            _log(run, "run_resumed", step=step_id, next=run.cursor)
            return self.advance(run)

    def reopen(self, run_id: str, *, from_step: str | None = None) -> Run | None:
        """Carry on a run that already ended — a halt after a failed or
        unverifiable step — from that step, with everything it had already
        produced still in its bag. The point: a phase that was re-verified by
        hand should not mean starting the whole chain again.

        `from_step` defaults to the step the run was sitting on when a verify
        asked for a person (`needs-human`), otherwise the last agent/skill
        step it ran (the step whose result sent it to the halt). A cancelled
        run is refused: someone chose that end. A live run is not reopened;
        `resume` and `answer` own those."""
        with self._lock:
            run = load_run(run_id)
            if run is None:
                return None
            if run.live:
                raise ValueError(f"{run_id} is still running — nothing to reopen")
            if run.status == CANCELLED:
                raise ValueError(f"{run_id} was cancelled — start a new run instead")
            step_id = (from_step or "").strip()
            fan = run.fans.get(run.cursor)
            if fan and not fan.get("joined"):
                reopened = self._reopen_fan(run, run.cursor, fan, step_id)
                if reopened is not None:
                    return reopened
            from . import workflow_fanout

            in_branches = workflow_fanout.branch_steps(run.definition.get("steps") or [])
            if not step_id:
                if run.status == NEEDS_HUMAN and run.cursor:
                    step_id = run.cursor
                else:
                    for h in reversed(run.history):
                        st = _find_step(run.definition, str(h.get("step") or ""))
                        # a branch step is reopened through its fan, never
                        # as a trunk cursor (it would walk to the join alone)
                        if st and st.get("kind") in ("agent", "skill") \
                                and str(st.get("id")) not in in_branches:
                            step_id = str(st["id"])
                            break
            if not step_id or _find_step(run.definition, step_id) is None:
                raise ValueError(f"{run_id} has no step {step_id or '(none found)'!r} to reopen from")
            run.status = RUNNING
            run.cursor = step_id
            run.error = run.message = ""
            run.finished_at = 0.0
            run.reopened += 1
            run.tasks.pop(step_id, None)
            run.updated_at = self._now()
            save_run(run)
            _log(run, "run_reopened", step=step_id, reopened=run.reopened)
            return self.advance(run)

    def _reopen_fan(self, run: Run, fan_id: str, fan: dict[str, Any],
                    from_step: str) -> Run | None:
        """Reopen a run that ended at a join (D18): only the branches that
        did not finish run again, each from the step it stopped on (or,
        when `from_step` names a step inside one branch, that branch from
        there). Branches that finished are left alone, so their steps never
        run twice. `None` when `from_step` is not inside this fan — the
        caller reopens the trunk from it instead."""
        branches = fan["branches"]
        target_branch = ""
        if from_step and from_step != fan_id:
            from . import workflow_fanout

            shape = workflow_fanout.shape(run.definition.get("steps") or [], fan_id)
            target_branch = next((b for b, members in shape.branches.items()
                                  if from_step in members), "")
            if not target_branch:
                return None
        elif from_step == fan_id:
            return None
        again: list[str] = []
        for branch, rec in branches.items():
            if branch == target_branch:
                rec["cursor"] = from_step
            elif rec.get("status") == "done" or not rec.get("cursor"):
                continue
            run.tasks.pop(str(rec.get("cursor") or ""), None)
            rec.update(status="running", error="", finished_at=0.0, running_step="")
            again.append(branch)
        if not again:
            raise ValueError(f"{run.run_id}: every branch of {fan_id} finished — "
                             f"name a step to reopen from")
        run.status = RUNNING
        run.error = run.message = ""
        run.finished_at = 0.0
        run.reopened += 1
        run.updated_at = self._now()
        save_run(run)
        _log(run, "run_reopened", step=fan_id, branches=again, reopened=run.reopened)
        return self.advance(run)

    def cancel(self, run_id: str, *, reason: str = "cancelled") -> Run | None:
        """Disarm every trigger the run armed and cancel its live tasks.
        Idempotent: cancelling an already-terminal run is a no-op that
        still answers with the run, because "cancel that" said twice must
        not read as an error."""
        with self._lock:
            run = load_run(run_id)
            if run is None:
                return None
            if not run.live:
                return run
            for step_id, label in list(run.tasks.items()):
                self._cancel_task(run, label)
                run.tasks.pop(step_id, None)
            self._finish(run, CANCELLED, reason, notify=False)
            return run

    # -- pause ------------------------------------------------------------

    def pause(self, run_id: str, *, now: bool = False) -> Run | None:
        """Hold a live run. Without `now`: the step in flight finishes and
        the run stops before starting the next one (D9). With `now`: see
        `_pause_now`. Pausing a paused run is a no-op that answers the run.
        """
        with self._lock:
            run = load_run(run_id)
            if run is None:
                return None
            if not run.live:
                raise ValueError(f"{run_id} has already ended — nothing to pause")
            if run.status == PAUSED:
                return run
            if now:
                return self._pause_now(run)
            if run.pause != PAUSE_AFTER_STEP:
                run.pause = PAUSE_AFTER_STEP
                run.updated_at = self._now()
                save_run(run)
                _log(run, "pause_requested", step=run.cursor)
            # Nothing in flight and not suspended: there is no step to wait
            # for, so the hold lands now, at the cursor.
            if run.status == RUNNING and not run.tasks:
                self.advance(run)
            return run

    def _hold(self, run: Run) -> None:
        # A paused run starts nothing, so it gives up its places in line
        # (it would otherwise block every run queued behind it).
        self._release_run_locks(run, held=False)
        run.status = PAUSED
        run.pause = ""
        run.updated_at = self._now()
        save_run(run)
        _log(run, "run_paused", step=run.cursor)

    def _pause_now(self, run: Run) -> Run:
        """Stop the work in flight (D8). A lane cannot be frozen
        mid-thought, so each in-flight step's task is cancelled — which
        commits what it had onto its branch and keeps the worktree — and
        the step is recorded `interrupted`, not completed. The cursor does
        not move, so on resume the step runs again, under a fresh task
        label, briefed with the branch the stopped attempt left. An
        interrupted attempt is not charged against `max_step_runs`.
        A run on a checkpoint has nothing in flight and its question is
        still in front of the user, so there the pause lands when it is
        answered, exactly as "after this step" would."""
        _log(run, "pause_requested", step=run.cursor, now=True)
        if run.status == CHECKPOINT:
            run.pause = PAUSE_AFTER_STEP
            run.updated_at = self._now()
            save_run(run)
            return run
        stopped = False
        for step_id, label in list(run.tasks.items()):
            self._cancel_task(run, label)
            branch = self._task_branch(label)
            run.tasks.pop(step_id, None)
            self._release_lock(run, step_id)
            run.interrupted[step_id] = {"task": label, "branch": branch}
            if run.step_runs.get(step_id):
                run.step_runs[step_id] -= 1
            run.history.append({"step": step_id, "at": self._now(),
                                "status": "interrupted", "task": label,
                                "branch": branch})
            for fan in run.fans.values():
                if fan.get("joined"):
                    continue
                for rec in fan["branches"].values():
                    if rec.get("cursor") == step_id and rec.get("status") in _LIVE_BRANCH:
                        rec["status"] = "interrupted"
            _log(run, "step_interrupted", step=step_id, task=label,
                 branch_name=branch or None)       # the git branch, not a parallel one
            stopped = True
        if stopped:
            run.interrupts += 1
        self._hold(run)
        return run

    def _task_branch(self, label: str) -> str:
        """The branch a task's work is on, read after it was cancelled (the
        cancel harvests uncommitted work onto it first)."""
        store = getattr(self._pool, "store", None)
        if store is None:
            return ""
        try:
            rec = store.load(label)
        except Exception:
            return ""
        return str(getattr(rec, "branch", "") or "")

    def unpause(self, run_id: str) -> Run | None:
        """`ext workflow resume` on a paused run, or on one still pausing
        (which withdraws the request). The run walks on from its cursor; a
        step that was interrupted runs again from there."""
        with self._lock:
            run = load_run(run_id)
            if run is None:
                return None
            if run.status != PAUSED and not run.pause:
                return run
            was_paused = run.status == PAUSED
            run.pause = ""
            if was_paused:
                run.status = RUNNING
                for fan in run.fans.values():
                    for rec in (fan.get("branches") or {}).values():
                        if rec.get("status") == "interrupted":
                            rec["status"] = "running"
            run.updated_at = self._now()
            save_run(run)
            _log(run, "run_resumed", step=run.cursor,
                 unpaused=True if was_paused else None,
                 withdrawn=None if was_paused else True)
            return self.advance(run) if was_paused else run

    def add_note(self, run_id: str, text: str) -> Run | None:
        """Append one standing note to a live run. It reaches every agent
        or skill step that starts AFTER this call; a step already in flight
        keeps the brief it was spawned with (said back to the caller, so a
        rule is never assumed to have landed on work already running)."""
        text = " ".join(str(text or "").split())
        if not text:
            raise ValueError("a note needs some words")
        with self._lock:
            run = load_run(run_id)
            if run is None:
                return None
            if not run.live:
                raise ValueError(f"run {run_id} has already ended")
            if text not in run.notes:
                run.notes.append(text)
                run.updated_at = self._now()
                save_run(run)
                _log(run, "run_note", note=text)
            return run

    def _cancel_task(self, run: Run, label: str) -> None:
        pool = self._pool
        if pool is None:
            return
        try:
            worker = pool.get(label)
            if worker is not None:
                worker.cancel()
                return
            cancel_queued = getattr(pool, "cancel_queued", None)
            if cancel_queued is not None:
                cancel_queued(label)
        except Exception as e:
            _engine_note(f"{run.run_id}: cancel {label}: {e!r}")

    # -- arming (the record; task 64 owns the property) -------------------

    def arm(self, run: Run, slugs: list[str]) -> None:
        """Record and arm the triggers a step's `arms` names. Exposed for
        task 64 `workflowstop`, which owns the property itself — what
        belongs here is only the *record*, because the run-state file is
        what makes the disarm survive a crash."""
        arm = _arm_trigger or _default_arm
        for slug in slugs:
            slug = str(slug)
            if not slug or slug in run.armed:
                continue
            try:
                arm(slug, run.run_id)
            except Exception as e:
                _engine_note(f"{run.run_id}: arm {slug}: {e!r}")
                continue
            run.armed.append(slug)
            _log(run, "trigger_armed", trigger=slug)
        run.updated_at = self._now()
        save_run(run)

    # -- the one way it speaks --------------------------------------------

    def _step_news(self, run: Run, step_id: str, outcome: str, detail: str) -> None:
        """One concise line per build/verify step, into the ordinary task
        news path (`outbound.TASK`, delivered to the conversation, never
        expiring unheard) — so a step finishing reaches the user without anyone
        relaying it."""
        if self._outbound is None:
            return
        line = f"{_label(run)}: step {step_id} {outcome}"
        detail = " ".join(str(detail or "").split())
        if detail:
            line += f" — {detail[:140]}"
        try:
            from ..outbound import TASK

            self._outbound.push(line, source=TASK,
                                tag=f"workflow:{run.workflow}",
                                via_model=True, ttl=0.0,
                                ref=f"workflow-step:{run.run_id}:{step_id}")
        except Exception as e:
            _engine_note(f"{run.run_id}: step news {step_id}: {e!r}")

    def _say(self, run: Run, text: str) -> None:
        """The runner's only outbound path. A `REPORT`, tagged with the
        workflow slug, so it is subject to the gap test, the
        one-at-a-time rule, expiry and mute gating exactly as a finished
        task's line is — the runner has no voice of its own (§3.5.3)."""
        if self._outbound is None:
            _engine_note(f"{run.run_id}: no outbound queue — said nothing: {text}")
            return
        try:
            from ..outbound import REPORT

            # A run that stopped is a fact the user is owed, not a line to read
            # out if a gap happens along: `via_model` hands it to the
            # conversation to fold in, and `ttl=0.0` keeps it until it has
            # been delivered. A bare verbatim REPORT expired unheard — the
            # first real run failed on its first step and nobody was told.
            # The queue drops an identical line, so one failure is one
            # telling.
            self._outbound.push(text, source=REPORT,
                                tag=f"workflow:{run.workflow}",
                                via_model=True, ttl=0.0,
                                ref=f"workflow-failed:{run.run_id}")
        except Exception as e:
            _engine_note(f"{run.run_id}: could not say {text!r}: {e!r}")


# ── the step kinds that have landed ──────────────────────────────────────
#
# Adapters, not implementations: each one calls the module that owns the
# kind. Tasks 58 and 59 are merged on main and predate this registry, so
# they cannot call `register_step_runner` themselves yet; when either
# gains its own `register()` call the adapter is replaced with no other
# change here, because re-registering a kind replaces it.

def _run_agent(ctx: StepContext) -> StepOutcome:
    """Kind 1 `agent` — task 58 `workflowagent`."""
    from . import workflow_step_agent

    step_id = str(ctx.raw_step.get("id") or "")
    result = workflow_step_agent.run_agent_step(
        ctx.step, workflow_slug=ctx.run.workflow, run_id=ctx.run.label_id,
        pool=ctx.pool, notes=list(ctx.run.notes),
        earlier=_earlier_attempt(ctx.run, step_id))
    ctx.run.interrupted.pop(step_id, None)
    if result.mode == "worker":
        return StepOutcome(status="spawned", task_label=result.label)
    return StepOutcome(text=result.text, json_value=result.json)


def _earlier_attempt(run: Run, step_id: str) -> str:
    """The branch an interrupted attempt at this step left, or `""` —
    with a marker when it left none, so the brief can say so."""
    from . import workflow_step_agent

    entry = run.interrupted.get(step_id)
    if not isinstance(entry, dict):
        return ""
    return str(entry.get("branch") or "") or workflow_step_agent.NO_EARLIER_BRANCH


def _run_skill(ctx: StepContext) -> StepOutcome:
    """Kind 2 `skill` — task 58 `workflowagent`. Never inlined (SK-15)."""
    from . import workflow_step_agent

    step_id = str(ctx.raw_step.get("id") or "")
    result = workflow_step_agent.run_skill_step(
        ctx.step, workflow_slug=ctx.run.workflow, run_id=ctx.run.label_id,
        pool=ctx.pool, notes=list(ctx.run.notes),
        earlier=_earlier_attempt(ctx.run, step_id))
    ctx.run.interrupted.pop(step_id, None)
    return StepOutcome(status="spawned", task_label=result.label)


def _run_branch(ctx: StepContext) -> StepOutcome:
    """Kind 4 `branch` — task 59 `workflowcontrol`. The step arrives
    already resolved, so the comparator sees values, not references."""
    from . import workflow_steps_control

    return StepOutcome(next=workflow_steps_control.resolve_branch(ctx.step))


def _run_loop(ctx: StepContext) -> StepOutcome:
    """Kind 5 `loop` — task 59 `workflowcontrol` owns the iteration
    mechanics (`mode`, `max`, `parallel_max`, `on_item_error`); this
    drives its body.

    The loop's own `over` is resolved, but its `body` is not — a body
    step reads `{{loop.item}}`, which only means something once there is
    an item, so each body step is resolved per item against a bag that
    has one.

    A body step that would spawn a worker or suspend is refused by name:
    `run_loop` drives its body synchronously and suspending one item of a
    sweep needs per-item resumable state no design settles yet. It
    becomes an ordinary item failure and `on_item_error` decides.

    **A body step's result never reaches the run's own bag.** Each item
    walks its own chained copy, which is task 57's stated rule — *"a step
    handed a bag cannot alter what a sibling running in parallel sees"* —
    and without it a `parallel` loop would have every item writing the
    same key with no defined winner. What the run sees is the loop step's
    one aggregate result.
    """
    from . import workflow_steps_control

    items = ctx.step.get("over")
    if not isinstance(items, list):
        items = [] if items is None else [items]
    body = ctx.raw_step.get("body") or []
    loop_id = str(ctx.raw_step.get("id") or "")
    position = {"index": 0, "total": len(items), "done": 0}
    ctx.run.loops[loop_id] = position
    counted = threading.Lock()

    def run_item(item: Any, index: int) -> Any:
        loop_scope = {"item": item, "index": index}
        bag = ctx.bag                      # this item's own chain, never the run's
        last: Any = None
        for sub in body:
            sub_id = str(sub.get("id") or "")
            with _registry_lock:
                handler = _step_runners.get(str(sub.get("kind") or ""))
            if handler is None:
                raise ValueError(_unknown_kind(str(sub.get("kind") or "")))
            outcome = handler(StepContext(
                run=ctx.run, step=_resolve_step(sub, bag, loop=loop_scope),
                raw_step=sub, bag=bag, pool=ctx.pool,
                outbound=ctx.outbound, runner=ctx.runner,
                loop_item=loop_scope))
            if outcome.status == "error":
                raise ValueError(outcome.error or outcome.message or "the step failed")
            if outcome.status != "ok":
                raise ValueError(
                    f"step {sub_id!r} wants to {outcome.status} inside a loop "
                    f"body, which a loop cannot do yet")
            bag = bag.with_step(sub_id, text=outcome.text,
                                json_value=outcome.json_value)
            last = outcome.json_value if outcome.json_value is not None else outcome.text
        with counted:
            position["index"] = max(position["index"], index)
            position["done"] += 1
        return last

    result = workflow_steps_control.run_loop(ctx.step, items, run_item)
    if result.failed:
        return StepOutcome(
            status="error",
            error="; ".join(o.error or "an item failed" for o in result.errors)
                  or "an item of this loop failed")
    return StepOutcome(
        text=f"{len(result.outcomes)} of {len(items)} items",
        json_value=[o.result for o in result.outcomes])


def _run_checkpoint(ctx: StepContext) -> StepOutcome:
    """Kind 3 `checkpoint` — `workflow_checkpoint` builds the record,
    `ask_slot` owns delivery and the precedence rule, and the run
    suspends until `ext workflow answer` resumes it
    (`workflow_verbs.answer`).

    The record goes onto the Run as well as through `ask_slot`, because
    the two write the same file from opposite ends:
    `workflow_checkpoint.suspend` read-modify-writes the `checkpoint` key
    and `save_run` writes the file whole a moment later. Without the
    field, the question the person is looking at is deleted by the
    transition that suspended the run for it.
    """
    from . import ask_slot, workflow_checkpoint

    step_id = str(ctx.raw_step.get("id") or "")
    record = workflow_checkpoint.make_record(
        run_id=ctx.run.run_id, workflow=ctx.run.workflow, step=ctx.step,
        step_id=step_id)
    ctx.run.checkpoint = record
    state = ask_slot.ask_checkpoint(record)
    # Position 0 is "this is the question in front of the user"; anything else
    # is an older checkpoint still unanswered, and this one is queued
    # behind it. Either way the run is suspended — what differs is only
    # what the run list says it is waiting on.
    if not state.get("delivered") and state.get("position") == 0:
        _log(ctx.run, "checkpoint_undelivered", step=step_id,
             why=str(state.get("why") or ""))
    return StepOutcome(status="suspend", suspend_as=CHECKPOINT,
                       message=str(ctx.step.get("ask") or "waiting on you"))


def _run_call(ctx: StepContext) -> StepOutcome:
    """Kind 6 `call` — `workflow_call` runs the command, having probed and
    repaired the named integration first (§9.6).

    **A non-zero exit is a step failure here**, though `run_call_step`
    hands it back as an ordinary result. That split is deliberate on both
    sides: the command's own failure is data to the module that ran it,
    and it has to be an error at this layer or `retry` and `on_error`
    could never fire on the commonest failure a `call` step has — "retry
    the fix twice, then hand back to me" (WF-16) is about a command that
    exits non-zero, and nothing else about a `call` step can fail.
    """
    from . import workflow_call

    result = workflow_call.run_call_step(ctx.step)
    rc = result.get("exit_code")
    text = str(result.get("text") or "")
    if rc != 0:
        why = "it did not run" if rc is None else f"it exited {rc}"
        return StepOutcome(
            status="error",
            error=f"the command failed — {why}"
                  + (f": {_short(text, 200)}" if text else ""))
    if str(ctx.step.get("capture") or workflow_call.DEFAULT_CAPTURE) == "none":
        # `capture: none` is the author saying the output is not wanted in
        # the bag — honoured here rather than captured and ignored.
        return StepOutcome(text="")
    return StepOutcome(text=text, json_value=result.get("json"))


def _run_notify(ctx: StepContext) -> StepOutcome:
    """Kind 8 `notify` — `workflow_step_io` pushes the message onto the
    session's own outbound queue as a REPORT.

    The `surface`+`data` half is deliberately not wired: that push lands
    on the scratchpad, the scratchpad holds exactly one occupant, and the
    arbitration for that slot is `ask_slot`'s precedence rule. A notify
    step reaching around it would evict the checkpoint question of
    another run mid-answer. Recorded when it is asked for, rather than
    failing the step — the message half is the part §3.5.2 promises.
    """
    from . import workflow_step_io

    step_id = str(ctx.raw_step.get("id") or "")
    message = str(ctx.step.get("message") or "")
    if ctx.step.get("surface"):
        _engine_note(f"{ctx.run.run_id}: {step_id}: a notify step's surface "
                     f"is not pushed — the scratchpad is ask_slot's slot")
    if ctx.outbound is None:
        # No queue this session (a headless run, a test). The message is
        # still the step's result, so a later step reads what it said;
        # what is lost is only the saying, and that is recorded.
        _engine_note(f"{ctx.run.run_id}: {step_id}: nothing to say it "
                     f"through — this session has no outbound queue")
        return StepOutcome(text=message)
    result = workflow_step_io.run_notify_step(
        ctx.step, outbound_queue=ctx.outbound, workflow_slug=ctx.run.workflow,
        step_id=step_id)
    # A notify that leads straight into a `stop` is the run telling the user it
    # halted. A plain REPORT can expire unheard (gap test, away, muted), so
    # that one also goes into the task news, which never expires.
    nxt = _find_step(ctx.run.definition, str(ctx.raw_step.get("next") or ""))
    if (nxt is not None and nxt.get("kind") == "stop" and message.strip()
            and ctx.runner is not None):
        ctx.runner._step_news(ctx.run, step_id, "halts the run", message)
    if result.warning:
        _engine_note(f"{ctx.run.run_id}: {step_id}: {result.warning}")
    return StepOutcome(text=message)


def _run_wait(ctx: StepContext) -> StepOutcome:
    """Kind 9 `wait` — `workflow_step_io.is_satisfied` is the predicate,
    this is the thing that ticks it.

    A `wait` suspends as `waiting` rather than blocking, so the beat
    re-examines it every pass (`tick`) and a wait that spans a week costs
    nothing while it lasts. The one piece of state it needs is when it
    began — `run.waits[step_id]`, persisted with the run, because a
    duration is measured from a moment that has to survive a restart.
    """
    from . import trigger_state, workflow_step_io

    step_id = str(ctx.raw_step.get("id") or "")
    # The runner's own clock, not the wall directly: a run's timestamps
    # and the deadline it is measured against have to come from one
    # place, which is also what makes a week-long wait testable.
    now = ctx.runner._now() if ctx.runner is not None else clock.wall()
    started = ctx.run.waits.get(step_id)
    if started is None:
        started = now
        ctx.run.waits[step_id] = started

    fired = False
    if ctx.step.get("for") == "trigger":
        slug = workflow_step_io.wait_trigger_slug(ctx.step)
        last = trigger_state.get(slug).get("last_fired_at")
        fired = bool(isinstance(last, (int, float)) and float(last) > started)

    if workflow_step_io.is_satisfied(ctx.step, now_wall=now,
                                     started_at_wall=started,
                                     trigger_fired=fired):
        ctx.run.waits.pop(step_id, None)
        return StepOutcome(text=f"waited {int(max(0.0, now - started))}s")
    return StepOutcome(status="suspend", suspend_as=WAITING,
                       message=_wait_message(ctx.step))


def _wait_message(step: dict[str, Any]) -> str:
    """What the run list says this run is waiting on. One line, naming
    the thing rather than the step — "waiting" on its own is the state
    the 'waiting on you' strip exists to make legible."""
    for_ = str(step.get("for") or "")
    if for_ == "trigger":
        return f"waiting for the {step.get('trigger')} trigger"
    if for_ == "until":
        return f"waiting until {step.get('at')}"
    return f"waiting {step.get('seconds')}s"


def _run_stop(ctx: StepContext) -> StepOutcome:
    """Kind 10 `stop` — an explicit terminus. `workflow_stop.STOP_STATUSES`
    is `done|failed`; anything else was refused at save time, and a value
    that got past it reads as `failed` rather than as `done`, which is the
    safe direction for a word nobody understood.

    `arms` is armed here, through the runner's own `arm()` — the seam
    table (module docstring) pairs `arms` with this kind, and `arm()` is
    what records the slug onto `run.armed`, which is what `_finish` reads
    to disarm it again at any terminal state (WF-24). Nothing else in this
    module ever reads a step's `arms` field."""
    from . import workflow_stop

    arms = [str(s) for s in (ctx.step.get("arms") or []) if s]
    if arms and ctx.runner is not None:
        ctx.runner.arm(ctx.run, arms)

    result = workflow_stop.resolve_stop(ctx.step)
    return StepOutcome(status="stop", message=result.message,
                       stop_status=DONE if result.status == "done" else FAILED)


#: The chain of workflow slugs currently on this thread's subflow stack,
#: root first. Per-thread because the runner's beat and a `begin()` on the
#: caller's thread can both be inside a subflow at once.
_subflow_stack = threading.local()


def _run_subflow(ctx: StepContext) -> StepOutcome:
    """Kind 7 `subflow` — the child's graph, walked inline.

    `workflow_step_subflow`'s own docstring is right that a subflow is not
    a second run: it is the same run one level deeper, same `run_id`, same
    state file. What it also says is that resuming into a nested step
    needs the step *path* and not a step id — and that field was never
    built, `Run.cursor` is one flat id, and `_find_step` only ever looks
    at top-level steps.

    So a child step that would **spawn or suspend** is refused by name,
    exactly as one inside a `loop` body is and for the same reason: the
    cursor cannot address it, so resuming would either re-execute it or
    lose it, and both are the failure this module exists to prevent. A
    child whose steps all settle inline runs in full. Everything else —
    cycles, depth, unbound required inputs — was refused at save time by
    `workflow_validate`; the chain guard below is only the second bound,
    for a definition edited on disk since.
    """
    from . import workflow_step_subflow, workflows as workflow_defs

    target = str(ctx.step.get("workflow") or "")
    child = workflow_defs.get_workflow(target)
    if child is None:
        return StepOutcome(status="error",
                           error=f"this step calls the workflow {target!r}, "
                                 f"which doesn't exist")
    if not child.get("enabled", False):
        return StepOutcome(
            status="error",
            error=f"{child.get('name') or target} is switched off — a subflow "
                  f"step never turns a workflow on")

    chain = tuple(getattr(_subflow_stack, "chain", ()) or (ctx.run.workflow,))
    if target in chain:
        return StepOutcome(
            status="error",
            error=f"this step calls {target!r}, which comes back round to "
                  f"itself: {' → '.join(chain + (target,))}")
    if len(chain) + 1 > workflow_step_subflow.MAX_SUBFLOW_DEPTH:
        return StepOutcome(
            status="error",
            error=f"this step nests workflows {len(chain) + 1} deep and the "
                  f"limit is {workflow_step_subflow.MAX_SUBFLOW_DEPTH}")

    bag = wfdata.Bag(
        inputs=_with_input_defaults(child, dict(ctx.step.get("inputs") or {})),
        vars=_stored_vars(target),
        trigger=dict(ctx.bag.trigger or {}),
        run=dict(ctx.bag.run or {}),
    )
    _subflow_stack.chain = chain + (target,)
    try:
        return _walk_child(ctx, child, target, bag)
    finally:
        _subflow_stack.chain = chain


def _walk_child(ctx: StepContext, child: dict[str, Any], target: str,
                bag: wfdata.Bag) -> StepOutcome:
    cursor = str(child.get("start") or "")
    effects = _step_effects or _default_effects
    ran = 0
    while cursor:
        if ran > _MAX_TRANSITIONS:
            return StepOutcome(status="error",
                               error=f"{target} took more than "
                                     f"{_MAX_TRANSITIONS} steps without "
                                     f"reaching an end — its graph loops")
        ran += 1
        step = _find_step(child, cursor)
        if step is None:
            return StepOutcome(status="error",
                               error=f"{target} has no step called {cursor!r}")
        kind = str(step.get("kind") or "")
        with _registry_lock:
            handler = _step_runners.get(kind)
        if handler is None:
            return StepOutcome(status="error", error=_unknown_kind(kind))
        resolved = _resolve_step(step, bag)
        outcome = handler(StepContext(
            run=ctx.run, step=resolved, raw_step=step, bag=bag,
            pool=ctx.pool, outbound=ctx.outbound, runner=ctx.runner))
        if outcome.status == "error":
            return StepOutcome(
                status="error",
                error=f"{target}/{cursor}: {outcome.error or outcome.message}")
        if outcome.status in ("spawned", "suspend"):
            return StepOutcome(
                status="error",
                error=(f"step {cursor!r} inside {target} wants to "
                       f"{'wait' if outcome.status == 'suspend' else 'spawn a task'}"
                       f", which a subflow cannot do yet — a nested step has "
                       f"no address a run can resume at"))
        bag = bag.with_step(cursor, text=outcome.text,
                            json_value=outcome.json_value)
        try:
            bag = effects(ctx.run, resolved, bag)
        except Exception as e:
            _engine_note(f"{ctx.run.run_id}: {target}/{cursor}: set/append: {e!r}")
        if outcome.status == "stop":
            if str(outcome.stop_status or DONE) == FAILED:
                return StepOutcome(
                    status="error",
                    error=f"{target} stopped: {outcome.message or 'no reason given'}")
            break
        cursor = (str(outcome.next) if outcome.next is not None
                  else str(step.get("next") or ""))
    outputs = bag.as_dict().get("outputs") or {}
    return StepOutcome(text=f"{target}: {ran} step{'' if ran == 1 else 's'}",
                       json_value=outputs)


#: Every step kind, and the adapter that runs it. One pass, one place —
#: `vori/extensions/boot.py:_register_step_kinds` is the only production
#: caller, and `scripts/test_extensions_boot.py` fails if a kind in
#: `workflow_validate.STEP_KINDS` is missing from it.
_STEP_KIND_RUNNERS: tuple[tuple[str, _StepRunner], ...] = (
    ("agent", _run_agent),
    ("skill", _run_skill),
    ("checkpoint", _run_checkpoint),
    ("branch", _run_branch),
    ("loop", _run_loop),
    ("call", _run_call),
    ("subflow", _run_subflow),
    ("notify", _run_notify),
    ("wait", _run_wait),
    ("stop", _run_stop),
)


def _register_step_runners() -> None:
    """Wire all ten kinds' execution in. `setdefault`, so a module that
    registers its own handler before boot keeps it — the adapters are the
    floor, not the ceiling."""
    for kind, fn in _STEP_KIND_RUNNERS:
        with _registry_lock:
            _step_runners.setdefault(kind, fn)


# ── helpers ──────────────────────────────────────────────────────────────

def _find_step(definition: dict[str, Any], step_id: str) -> dict[str, Any] | None:
    """A top-level step by id. Loop bodies are deliberately not searched:
    the loop *contains* its body (§3.5.2 kind 5), so a body step is
    reachable only through its loop and never as a cursor."""
    for step in definition.get("steps") or []:
        if isinstance(step, dict) and str(step.get("id") or "") == step_id:
            return step
    return None


def preflight_problems(env: dict[str, Any]) -> list[str]:
    """Every reason `env` may not start right now — the on-switch's own
    pass (`workflow_validate.validate`, problems and warnings both, which
    includes the repo placement check on worker steps), run fresh. A
    workflow can sit switched on while an agent it names is deleted or a
    project loses its repo, so having passed at switch-on proves nothing
    about now. `[]` when it may start.

    The kinds this runner can execute beyond the ten are handed in, so a
    kind registered through `register_step_runner` is not refused as
    unknown; in production that set is empty."""
    from . import workflow_validate

    with _registry_lock:
        extra = tuple(k for k in _step_runners
                      if k not in workflow_validate.STEP_KINDS)
    try:
        report = workflow_validate.validate(env, extra_kinds=extra)
    except Exception as e:  # a broken checker must not wedge every start
        _engine_note(f"preflight {env.get('slug')}: {e!r}")
        return []
    return report.all_messages()


def _is_fan_out(step: dict[str, Any]) -> bool:
    nxt = step.get("next")
    return isinstance(nxt, list) and len(nxt) > 1


def _bag_of(run: Run) -> wfdata.Bag:
    b = run.bag or {}
    return wfdata.Bag(inputs=b.get("inputs") or {}, vars=b.get("vars") or {},
                      outputs=b.get("outputs") or {}, steps=b.get("steps") or {},
                      trigger=b.get("trigger") or {}, run=b.get("run") or {})


#: Never resolved as part of the step's own fields: `body` belongs to the
#: loop's items, and the routing fields name step ids, not values.
_UNRESOLVED_FIELDS = frozenset({"body", "next", "id", "kind", "else",
                                "on_error", "on_error_step"})


def _resolve_step(step: dict[str, Any], bag: wfdata.Bag, *,
                  loop: dict[str, Any] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in step.items():
        if key in _UNRESOLVED_FIELDS:
            out[key] = value
        else:
            out[key] = wfdata.resolve_all(value, bag, loop=loop)
    return out


def _with_input_defaults(env: dict[str, Any],
                         given: dict[str, Any]) -> dict[str, Any]:
    out = dict(given)
    for spec in env.get("inputs") or []:
        if not isinstance(spec, dict):
            continue
        name = str(spec.get("name") or "")
        if name and name not in out and "default" in spec:
            out[name] = spec["default"]
    return out


def _stored_vars(slug: str) -> dict[str, Any]:
    """A workflow's live var values — machine-local, never the vault
    (`storage/paths.py:workflow_vars_json`, task 55's boundary)."""
    try:
        with open(storage_paths.workflow_vars_json(slug), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _max_step_runs(definition: dict[str, Any]) -> int:
    value = ((definition.get("settings") or {}).get("max_step_runs"))
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return DEFAULT_MAX_STEP_RUNS


def _on_error_of(step: dict[str, Any]) -> str:
    """A step's `on_error`, tolerant of both shapes seen in the design's
    prose — `on_error: "step"` alongside `on_error_step`, and
    `on_error: {route: "step", step: …}`. TODO(task 66
    `workflowfailure`): that task owns the canonical shape; this reads
    whichever it settles on without needing to change."""
    raw = step.get("on_error")
    if isinstance(raw, dict):
        raw = raw.get("route")
    value = str(raw or DEFAULT_ON_ERROR)
    return value if value in ON_ERROR_VALUES else DEFAULT_ON_ERROR


def _on_error_step(step: dict[str, Any]) -> str:
    raw = step.get("on_error")
    if isinstance(raw, dict) and raw.get("step"):
        return str(raw["step"])
    return str(step.get("on_error_step") or "")


def _workflow_route(definition: dict[str, Any]) -> str:
    """`settings.on_error.route`, default notify-and-stop. Anything task
    66 adds that this module has not been taught reads as stop-and-say,
    which is the safe direction: never die silently (WF-16)."""
    route = ((definition.get("settings") or {}).get("on_error") or {}).get("route")
    return "continue" if str(route or "") == "continue" else "notify-and-stop"


#: The step kinds whose finishing is news: the ones that do the building
#: and the checking.
_NEWS_KINDS = ("agent", "skill")


def _label(run: Run) -> str:
    return str(run.definition.get("name") or run.workflow)


def _short(value: Any, limit: int = 400) -> str:
    text = value if isinstance(value, str) else wfdata.as_text(value)
    return text if len(text) <= limit else text[:limit] + "…"


def _engine_note(detail: str) -> None:
    """A runner-level problem, recorded and never spoken. There is no run
    to hang it on, so it goes to the engine log rather than the outbound
    queue — the runner has no voice of its own and a bookkeeping failure
    is not news."""
    from ..storage import logs

    try:
        logs.append("workflows/_engine.jsonl",
                    {"ts": time.time(), "ev": "engine_error", "detail": detail})
    except Exception:
        pass


# ── the activity slice (design §2.9's `ext_activity.runs`) ───────────────

def _live_cursors(run: Run) -> list[dict[str, str]]:
    fan = run.fans.get(run.cursor)
    if fan and not fan.get("joined"):
        return [{"step": str(r.get("cursor") or ""), "branch": b}
                for b, r in (fan.get("branches") or {}).items()
                if r.get("status") in _LIVE_BRANCH and r.get("cursor")]
    return [{"step": run.cursor, "branch": ""}] if run.cursor else []


def activity_rows() -> list[dict[str, Any]]:
    """Live and suspended runs only, never history — `ExtActivitySlice.runs`
    says so in its own comment (`vori/state/schema.py:301`)."""
    rows: list[dict[str, Any]] = []
    for run in live_runs():
        steps = run.definition.get("steps") or []
        rows.append({
            "run_id": run.run_id,
            "workflow": run.workflow,
            "name": _label(run),
            "status": run.status,
            "by": run.by,
            "step": (_live_cursors(run) or [{"step": run.cursor}])[0]["step"],
            "step_index": len(run.history),
            "step_count": len(steps),
            "started_at": run.started_at,
            "updated_at": run.updated_at,
            "message": run.message,
            "error": run.error,
            # `after_step` while a pause waits for the step in flight.
            "pause": run.pause,
            "armed": list(run.armed),
            # What the canvas paints: each finished step's outcome (the
            # last one per step — a loop body repeats) and the task each
            # agent step spawned, so a live run reads on the graph.
            "history": [{"step": h.get("step"), "status": h.get("status")}
                        for h in run.history],
            "task_labels": dict(run.task_labels),
            # Every cursor in flight — one on the trunk, one per live
            # parallel branch. `step` above stays the first, so an older
            # web bundle keeps working.
            "steps": _live_cursors(run),
            # Each open fan's branch statuses only (the screen's lanes).
            "fans": {fid: {"join": f.get("join"), "joined": bool(f.get("joined")),
                           "branches": {b: r.get("status")
                                        for b, r in (f.get("branches") or {}).items()}}
                     for fid, f in run.fans.items()},
            # The page's "this ran an older version" line (WF-23).
            "older_version": ran_older_version(run),
        })
    return rows


def activity_view() -> dict[str, Any]:
    return {"ext_activity": {"runs": activity_rows()}}


# ── the process's one runner ─────────────────────────────────────────────
#
# One runner, reached here rather than by anyone constructing a second.
# `runner()` answers None when the flag is off or nothing started one, and
# a caller is expected to no-op on that — the same contract
# `triggers.engine()` holds.

_runner: WorkflowRunner | None = None
_runner_lock = threading.Lock()

AREA = "workflow_runs"


def runner() -> WorkflowRunner | None:
    return _runner


def start(**kwargs: Any) -> WorkflowRunner | None:
    """Build the process's runner, register its slice writer, subscribe to
    the trigger tick, and start the thread.

    **Returns None when `CFG.WORKFLOWS` is off, having constructed
    nothing** — no thread, no slice writer, no step-kind registration, no
    tick subscription. That is the whole of the flag: one check, one
    early return, and no second way in.

    TODO(the session, task `bootwire`): that task owns calling this from
    session boot alongside the trigger engine's own `start()`. It is not
    called from anywhere in `vori/session.py` here on purpose — two tasks
    editing the same boot path is a head-on collision, and this seam is
    what lets `bootwire` wire it without touching this module.
    """
    global _runner
    if not CFG.WORKFLOWS:
        return None
    with _runner_lock:
        if _runner is not None:
            return _runner
        _register_step_runners()
        from . import register_area

        register_area(AREA, activity_view)
        _runner = WorkflowRunner(**kwargs)
        from .. import triggers as trigger_engine

        trigger_engine.subscribe_tick(_wake_runner)
        _runner.start_thread()
        return _runner


def stop() -> None:
    """Join the thread, drop the tick subscription, and forget it.
    Idempotent, and safe when nothing was ever started. Teardown is
    symmetric with `start()` on purpose: a subscription left behind would
    keep waking a runner nobody owns."""
    global _runner
    with _runner_lock:
        running, _runner = _runner, None
    from .. import triggers as trigger_engine

    trigger_engine.unsubscribe_tick(_wake_runner)
    if running is not None:
        running.stop()


def _wake_runner() -> None:
    r = _runner
    if r is not None:
        r.wake()
