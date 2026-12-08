"""The Extensions boot assembler — the thing every area's `register()`
docstring points at and nobody had written.

`vori/extensions/agents.py:register` says it plainly: *"Whoever assembles a
session's extension areas calls this once, the same way `vori/session.py`
already calls `ext_verbs.register(reg)`."* Six area modules said that, and
the only callers of any of them were tests. So on a real boot the shared
index held zero kinds (`ext list` answered with nothing, `ext show` found
nothing), the `extensions` slice was the empty body every screen rendered,
and `vori/triggers.py`'s beat never started. The verb door was open onto an
unfurnished room. This module furnishes it.

## Why an explicit list, and not import-time self-registration

Because this codebase has already paid for import magic. `crumbs.tsx` and
`infopanel/content.ts` both had to be rewritten to read `AREAS` lazily
after a genuine import cycle threw *"Cannot access 'AREAS' before
initialization"* in both `vite dev` and the production Rollup bundle
(`vori-web/src/app/crumbs.tsx:22-39`). A `register()` that fired on import
would put the same class of ordering fragility in Python, in the one place
where failure is silent rather than loud: an area that fails to register is
an empty screen, not a stack trace.

`AREAS` below is therefore an ordered tuple you can read, reorder, and set
a breakpoint in. Its one failure mode is **drift** — a seventh area lands
and nobody adds the line — and that is what
`scripts/test_extensions_boot.py` exists for: it walks `vori/` on disk,
finds every `register()` that calls `register_kind` or `register_area`, and
fails if one of them is not in this tuple. Adding an area is one line here
plus that test staying green.

`AREAS` is not the whole of what this module assembles, though it is the
whole of what the drift walk can see. An area's *insides* are wired inside
its own hook — the ten workflow step kinds in `_register_step_kinds`, for
instance, which register semantics into `workflow_validate` and runners
into `workflow_runner` and would fail the drift walk's second check if
they were listed as areas, because they are not areas. Each such set gets
its own named guard in the boot test; there is no walk that can find them
for you.

## Idempotency

`wire()` may be called twice in one process, and is: an e2e test boots a
session, tears it down and boots another. `index.register_kind` replaces
(its own docstring: a view, not a state pen) and `register_area` now does
the same for the same owner. Nothing here claims a state pen — the two
Extensions pens are claimed inside the façade's `_pens()`, once, and
`extensions.refresh()` is what reaches them.

## What is seeded after `wire()` has already published

`wire()` publishes once, at the end, and that is the whole of the slices
for the rest of the session unless something re-publishes. Two things are
seeded *after* it in `Session._work_start` — `vori/updates/check.py`'s
`vori-update` and the dreamer's `memory-pass` / `memory-catch-up` — and
they write their definitions straight to disk and `git commit` them
directly, because a system trigger is seeded from `register()`, which can
run long before a session has a `VaultWriter` to join. `follow_vault`
hangs off the writer, so it never sees them.

That is what made `scripts/test_extensions_boot_e2e.py`'s B5 red: the
published `index_chars`/`rows_chars` were short by exactly the standing-
watches section those two triggers make, while `index.counts()` — which
reads the vault, not the slice — had them. `republish_after_direct_write`
is the fix, called from `triggers.ensure_system_trigger`, and it is worth
being clear that this is **not** a compose-ordering bug: `_index_counts_view`
is composed in the same pass as every area and measures the same disk they
do, which is the trade its own docstring defends.

## Update-check: wired, seeded once, and deletable (task 3.1)

`_seed_update_check` calls `update_check.register()` on every `wire()`,
which wires `run_check` as `trigger:update-check`'s callback — process
memory, gone at exit, and SR-2's schedule is dead without it, the same as
every other seam in this file. It is still not an `AREAS` line: like
`_wire_trigger_seams` below, it registers no kind and no area, so the
drift test's criterion (`register_kind`/`register_area`) does not see it
either way, and it gets its own named guard instead.
What changed is the write it makes into the user's vault.
`update_check.register()` seeds the trigger's on-disk definition **once,
ever**, gated on a durable `settings.yaml` marker rather than on the
file's own presence — because unlike vori's six undeletable system
agents, this trigger ships `system: false`: visible, disableable, and
**deletable**, with `source.kind: "vori"` the only thing marking it as
vori's own rather than the user's. Checking file-presence instead of the marker
would silently put it back the moment the user deleted it, which is exactly
the one thing task 3.1 forbids — a deletion is an answer.

## The trigger engine's four seams

`_wire_trigger_seams` fills them. Until it did, the beat started, user
triggers evaluated, and every fire recorded `suppressed: action runner not
wired yet` — Triggers rendered, listed and accepted definitions, and
nothing in it could do anything at all. The adapters themselves are thin.
The three decisions underneath them are not, so they are written down here
rather than inferred from the code.
**1. Chain depth — where the causing record comes from, and what a fire
with no record is worth.** `trigger_action.depth_after(rec)` derives the
next hop from a `TaskRecord`, and `run_task_action` stamps that number onto
the task it files, so the count rides the queue rather than living in the
engine. What was missing was the record. It travels in the fire's
`payload["rec"]`, put there by `trigger_sources.check_task_finished` — the
one place in the process that sees both a finished record and the
definitions that matched it. Everything else (a schedule, startup, a file
change, a catch-up) has **no causing record and is depth 0**: it is the
head of a chain, not a continuation, and treating it as anything else would
make a nightly schedule count itself towards a ceiling it can never reach.
The loop that ceiling exists to stop closes like this — trigger fires, files
a task at depth 1; that task finishes, `task_finished` fires, files at
depth 2; at depth 3 `run_task_action` refuses with `code: chain_depth` and
this module turns that into a `suppressed` fire carrying the reason. A
record whose `chain_depth` cannot be read at all counts as
`CFG.TRIGGER_CHAIN_MAX` — **failing closed**, because the failure mode of
guessing 0 is an unbounded loop spawning real work on the user's machine while
nobody is watching, and the failure mode of guessing the ceiling is one
refused fire with a reason on the record.

**2. The worker pool — one session, one pool, reached late.** A fired task
must go onto the board the session already has, through the same
`queue_task`/`run_queued` door `taskctl spawn` and a ▶ press use. That pool
is `Session._pool`, and it does not exist yet when `wire()` runs:
`_work_start` (which calls us) is line 966 of the session's boot and
`_start_workers` is line 1217. Passing `pool=self._pool` would therefore
freeze `None` forever — the exact shape of the state/46 bug the session
still carries a comment about, where `ReviewManager` held a pre-boot `None`
and every review path was quietly dead. So `wire(pool=…)` takes **either a
pool or a zero-argument callable returning one**, the session passes
`lambda: self._pool`, and the adapter resolves it at fire time. Boot gains
a dependency on a pool-shaped thing, not on the session. With no pool,
`run_action` answers `code: unavailable` and the fire is `suppressed` with
that reason — a session with workers off files nothing and says why.

**3. The script condition's runner, and what unavailable means.** A
`script` condition gets `trigger_condition`'s own default `Runner` — a real
`subprocess.run` — and there is nothing to decide beyond that, because a
subprocess needs nothing from the session and cannot be unavailable. TR-14's
boundary is on the *action* (`call` is bounded to `ext` verbs and never a
shell command); a condition is the one place a user's own script is meant
to run, and it is capped by `timeout_s` rather than by refusing it.
`integration` reads task 26's cached verdict and is a dict lookup. The
`agent` kind is the one that genuinely has no runner in production and
**deliberately gets none**: `run_condition` can only *spawn* an agent check
(TR-7's word), the answer arrives after the fire is long over, and nothing
reads it back. Wiring `spawn_agent=` would spend a real model turn every
tick to throw the answer away — the exact cost TR-8's warning exists to
flag. So the adapter refuses before spawning, raising
`triggers.ConditionUnavailable`, which the engine reads as `suppressed`
with the reason on the record: no back-off, no red mark. That is the same
three-outcome discipline `AgentSpawnUnavailable` set one layer down — a
thing that cannot be resolved is never an exception reaching the beat, and
never a silent "it passed".

**This is now a backstop, not the only guard.** `extensions/triggers.py`
refuses saving a `condition.kind: agent` at all (task 3.2, TR-7's own
narrowing) — the fix belongs in the action, not the condition, and an
author who tries it is told that at save time. What stays true here is for
whatever a save-time check cannot reach: a definition written before that
refusal landed, or hand-edited straight onto disk. `_record_trigger_run`
below no longer leaves that "reason on the record" for a run-history read
to maybe find — a suppressed fire gets the same debug-log line
`engine_error` gets, so "nothing said" is no longer true of it either.

A `workflow` action never reaches any of this: `extensions/triggers.py`
refuses one at save time, so there is no dispatch branch for it and WF-15
(an agent inside a task never starts a workflow) holds by construction.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import wraps
from typing import Any, Callable

from ..config import CFG
from . import refresh as facade_refresh
from . import register_area


@dataclass
class Boot:
    """What one assembly produced. Held by the session so the areas that
    have a store (only Skills, so far) are the same instance next time
    somebody needs one, and so teardown has something to stop."""
    vault: Any = None
    writer: Any = None
    #: A `WorkerPool`, or a callable returning one — see decision 2 in the
    #: module docstring for why a callable is the shape that works.
    pool: Any = None
    #: `fn(component) -> (ok, why)` — the session's own component push.
    #: `ask_slot`'s renderer seam; None is a session with nothing to draw
    #: on, which is legitimate and not an error.
    show_component: Any = None
    #: `fn(sentence) -> None` — one line onto the outbound queue.
    #: `ask_slot`'s announcer seam.
    announce: Any = None
    skills: Any = None
    registered: tuple[str, ...] = ()
    #: `(module, error)` for any area that refused to register. Boot goes
    #: on without it — one broken area is one empty screen, and taking the
    #: vault down with it would cost every other area too. Same trade
    #: `index._rows_for` already makes for the prompt.
    failed: tuple[tuple[str, str], ...] = ()
    engine: Any = None
    #: The workflow runner, when `CFG.WORKFLOWS` is on and the session
    #: called `start_workflows` — None otherwise, the same way `engine` is
    #: None under `CFG.TRIGGERS` off.
    runner: Any = None
    #: `{slice: version}` for whichever of the two slices the first publish
    #: actually wrote — empty when the state store is off.
    published: dict[str, int] = field(default_factory=dict)


# ── the areas, in order ──────────────────────────────────────────────────
#
# Order is `index._KIND_ORDER` — agent, workflow, surface, integration,
# trigger, skill, vocab — so `ext list`'s sections come out in the order
# the grammar already prints them, with each area's activity contribution
# next to the definitions it belongs to. Only one pair has an actual
# ordering preference (the probe reads the area it observes); the rest is
# for the reader and for `ext list`.

def _register_agents(b: Boot) -> None:
    from . import agents
    agents.register()


def _register_workflows(b: Boot) -> None:
    from . import workflows
    workflows.register()
    _register_step_kinds()


def _bare(validate_fn: Callable[[Any], list[str]]) -> Any:
    """Adapt a step-kind module's `validate_x(step) -> [bare problems]` to
    the registry's `(step, where) -> (problems, warnings)`.

    The six validators below all say the same thing in their docstrings —
    *"bare messages, no `where` prefix — a caller dispatching by kind
    supplies its own location"*. This is that caller, and this is where
    the location gets supplied. `wraps` carries the wrapped function's
    module and qualname across so the registry can tell a second `wire()`
    re-registering the same check from a genuinely different one
    (`workflow_validate._identity_of`).
    """
    @wraps(validate_fn)
    def adapt(step: dict[str, Any], where: str) -> tuple[list[str], list[str]]:
        return [f"{where}: {p}" for p in validate_fn(step)], []
    return adapt


def _whole_definition(check_fn: Callable[[Any], list[str]]) -> Any:
    """The same adaptation for a check that reads the whole definition
    rather than one step — it registers as an expression checker, which is
    the pass's one seam for a rule that cannot be answered by looking at a
    single step."""
    @wraps(check_fn)
    def adapt(env: dict[str, Any]) -> tuple[list[str], list[str]]:
        return list(check_fn(env)), []
    return adapt


def _register_step_kinds() -> None:
    """The ten step kinds (§3.5.2, WF-11), assembled.

    **Deliberately not ten more `AREAS` lines.** None of these modules
    registers a kind or an area — they register step-kind *semantics* into
    `workflow_validate`'s one registry, and step *runners* into
    `workflow_runner`'s. The drift test's second check ("every line in
    `AREAS` is still a real area") would fail every one of them. They are
    the Workflows area's insides, so they are wired inside its hook.

    Tasks 55-66 landed in parallel and each built its own kind correctly;
    what was missing was only this. Four modules had a `register()` nobody
    called; six exposed a validator with no `register()` at all. The first
    four are called, the six are wrapped and registered here, and the
    guard against this recurring is in
    `scripts/test_extensions_boot.py`: after `wire()`, all ten kinds must
    have semantics, each registered exactly once.
    **Validation is half of a step kind, and it was the only half
    assembled here.** Ten kinds could be written, saved and enabled;
    six of them — `checkpoint`, `call`, `subflow`, `notify`, `wait`,
    `stop` — had no *runner*, so a workflow containing one validated
    cleanly and then failed at run time claiming the kind "is not built
    yet", which was false: every one of them shipped. The
    boot test passed throughout, because it asked about semantics and not
    about execution. It now asks about both, and
    `workflow_runner._register_step_runners` registers all ten in one
    pass rather than four.

    `workflow_failure.register()` is here for the same reason and was
    missed by the same repair: it hands the runner its retry policy, and
    without it `retry: {attempts: 2}` is accepted at save time and
    ignored at run time.

    Idempotent, because `wire()` is: every registry underneath keys on
    what a validator *is* rather than on the object handed over, so a
    second pass re-states the same wiring instead of stacking a second
    copy of every check.
    """
    from . import (workflow_call, workflow_checkpoint, workflow_data,
                   workflow_failure, workflow_runner, workflow_step_agent, workflow_step_io,
                   workflow_step_subflow, workflow_steps_control,
                   workflow_stop, workflow_validate)

    # The four that carry their own register(). Between them: `call`,
    # `agent`, `skill`, `subflow`, `stop` — and the reference scanners
    # that let `ext show` say what points at an agent.
    workflow_call.register()
    workflow_step_agent.register()
    workflow_step_subflow.register()
    workflow_stop.register()

    # The six with a validator and no register() to call it from.
    workflow_validate.register_step_kind(
        "notify", _bare(workflow_step_io.validate_notify_step))
    workflow_validate.register_step_kind(
        "wait", _bare(workflow_step_io.validate_wait_step))
    workflow_validate.register_step_kind(
        "branch", _bare(workflow_steps_control.validate_branch_step))
    workflow_validate.register_step_kind(
        "loop", _bare(workflow_steps_control.validate_loop_step))
    workflow_validate.register_step_kind(
        "checkpoint", _bare(workflow_checkpoint.validate_step))
    # WF §3.5.2 kind 9: a `wait` cannot be the step `start` names. Whole
    # definition, not one step, so it goes in through the expression seam.
    workflow_validate.register_expression_checker(
        _whole_definition(workflow_step_io.check_wait_position))
    # `{{…}}` references: every one must resolve against what the
    # definition declares (workflow_data.check_workflow). Through this seam
    # it runs at switch-on and at every start (the runner's preflight calls
    # the same validate), so a reference broken after the switch-on is
    # refused before a run exists.
    workflow_validate.register_expression_checker(
        _whole_definition(workflow_data.check_workflow))

    # Execution, not validation: all ten kinds' runners, in one pass.
    # `workflow_runner.start()` calls this too, but it is behind
    # `CFG.WORKFLOWS` and a definition can be written and enabled with the
    # runner switched off.
    workflow_runner._register_step_runners()

    # …and the failure policy the runner asks before it gives up on a
    # step. Conservative while it was missing — no policy means one
    # attempt, so "never retry forever" started at "never retry at all" —
    # which is why nothing ever surfaced it.
    workflow_failure.register()


def _register_surfaces(b: Boot) -> None:
    from . import surfaces
    surfaces.register()


def _register_integrations(b: Boot) -> None:
    from . import integrations
    integrations.register()


def _register_integration_probe(b: Boot) -> None:
    # Installs the observer on `integrations`' writes, so it wants to run
    # after the area it observes — a single slot, so re-wiring replaces.
    from . import integration_probe
    integration_probe.register()


def _register_triggers(b: Boot) -> None:
    from . import triggers
    triggers.register()


def _register_trigger_activity(b: Boot) -> None:
    # The engine module's own area (`ext_activity.triggers`: the countdown,
    # the streak, the pause mark). It lives outside this package and it is
    # still an area — the drift test walks `vori/`, not `vori/extensions/`,
    # for exactly this row.
    from .. import triggers as engine
    engine.register()


def _register_skills(b: Boot) -> None:
    # The one area with a store rather than module functions: its `rows`
    # and `view` are bound methods, so the instance has to outlive this
    # call. It is kept on the Boot handle for that reason.
    from .skills import Skills
    b.skills = Skills(vault=b.vault, writer=b.writer)
    b.skills.register()


def _register_vocab(b: Boot) -> None:
    from . import vocab
    vocab.register()


def _register_ask_slot(b: Boot) -> None:
    # Not a kind — an `ext_activity` area, like the engine's own above:
    # the one question in front of the user (a workflow checkpoint, a pack's
    # install ask) and whatever is queued behind it. Last because it
    # describes what the other areas are *doing*, not what they hold.
    from . import ask_slot
    ask_slot.register()


#: Every Extensions area, and how to register it. **One line per area.**
#: `scripts/test_extensions_boot.py` fails if a module on disk registers a
#: kind or an area and is not named here.
AREAS: tuple[tuple[str, Callable[[Boot], None]], ...] = (
    ("vori.extensions.agents", _register_agents),
    ("vori.extensions.workflows", _register_workflows),
    ("vori.extensions.surfaces", _register_surfaces),
    ("vori.extensions.integrations", _register_integrations),
    ("vori.extensions.integration_probe", _register_integration_probe),
    ("vori.extensions.triggers", _register_triggers),
    ("vori.triggers", _register_trigger_activity),
    ("vori.extensions.skills", _register_skills),
    ("vori.extensions.vocab", _register_vocab),
    ("vori.extensions.ask_slot", _register_ask_slot),
)

AREA_MODULES: tuple[str, ...] = tuple(m for m, _fn in AREAS)


# ── the trigger engine's four seams ──────────────────────────────────────
#
# The reasoning is in the module docstring, under "The trigger engine's
# four seams". What follows is only the plumbing.

#: A `WorkerPool`, or a zero-argument callable returning one (or None).
#: A callable is what the session passes, because its pool does not exist
#: yet when `wire()` runs — decision 2.
_pool_source: Any = None

#: `{slug: run_id}` for the run currently open on each trigger. `runs.py`
#: hands back a `run_id` from `start_run` and wants it again for every row
#: after; the engine's recorder seam is a flat `(event, slug, payload)`
#: with nowhere to carry one. Safe as module state because every fire is
#: serialised under the engine's own fire lock.
_open_runs: dict[str, str] = {}

#: The last `ConditionCheck` per slug, handed from the condition adapter to
#: the recorder adapter. Without it the run record's `condition_detail` is
#: the string `"True"` — the engine passes the bool it got, and the reason
#: ("it exited 0: 3 commits behind", "the last probe was auth_expired") is
#: the whole of what a person opens a run to read.
_last_check: dict[str, Any] = {}


def _pool() -> Any:
    """The session's one worker pool, resolved now rather than at boot."""
    src = _pool_source
    if src is None:
        return None
    if callable(src):
        try:
            return src()
        except Exception:
            return None
    return src


def _chain_depth(payload: dict[str, Any]) -> int:
    """Decision 1. No causing record is the head of a chain, depth 0; a
    record we cannot read a depth off is treated as already at the ceiling,
    because the cost of guessing wrong downwards is an unbounded loop."""
    from . import trigger_action

    rec = (payload or {}).get("rec")
    if rec is None:
        return 0
    try:
        return trigger_action.depth_after(rec)
    except Exception:
        return int(CFG.TRIGGER_CHAIN_MAX)


def _run_trigger_action(trig: dict[str, Any], *, reason: str,
                        payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """`set_action_runner`. Translates `run_action`'s `on_ext`-shaped answer
    into the engine's `{outcome, ref, detail}`.

    Three ways out, and the split is the honesty contract:
      * it worked — `filed`, `spawned` (a `task` action) or `started` (a
        `call` action), with what it produced in `ref`.
      * it was refused for a reason that is not the user's fault — the
        chain ceiling, or no pool this session — `suppressed`, reason in
        `ref` **and** `detail`. `ref`, because the engine forwards `ref`
        from an action result and drops `detail`, and a suppression with no
        reason on the record is the silence this whole seam existed inside.
      * it genuinely failed — an `ext` verb that errored, a definition that
        got past save-time validation — raised, so the engine's own TR-12
        path runs: back-off, the red mark, one spoken line, auto-pause.

    `reason` is accepted and not used: it is what *made* the trigger fire,
    which the engine already writes as the run record's `by`, and no action
    behaves differently for having been started by a schedule rather than a
    file change. `payload` is the one that matters — it carries the record
    the depth is counted off.
    """
    from . import trigger_action

    slug = str(trig.get("slug") or "")
    action = trig.get("action") or {}
    result = trigger_action.run_action(
        action, trigger_slug=slug, depth=_chain_depth(payload or {}),
        pool=_pool()) or {}

    if result.get("ok"):
        if action.get("kind") == "task":
            label = str(result.get("label") or "")
            refused = str(result.get("act_now_refused") or "")
            return {"outcome": "spawned" if result.get("spawned") else "filed",
                    "ref": f"task:{label}" if label else "",
                    "detail": refused}
        if action.get("kind") == "attention":
            return {"outcome": "filed",
                    "ref": f"attention:{result.get('attention_id', '')}",
                    "detail": ""}
        return {"outcome": "started",
                "ref": str(action.get("verb") or ""), "detail": ""}

    why = str(result.get("error") or "the action did not run")
    if str(result.get("code") or "") in ("chain_depth", "unavailable"):
        return {"outcome": "suppressed", "ref": why, "detail": why}
    raise RuntimeError(why)


def _run_trigger_condition(trig: dict[str, Any]) -> bool:
    """`set_condition_runner`. Decision 3: `script` and `integration` run
    for real and resolve here; `agent` is refused before it spawns."""
    from .. import triggers as engine
    from . import trigger_condition

    slug = str(trig.get("slug") or "")
    condition = trig.get("condition") or {}
    if condition.get("kind") == "agent":
        raise engine.ConditionUnavailable(
            "an agent condition spawns a model turn that only answers "
            "after this fire is over, and nothing reads that answer back "
            "yet — so it is held rather than paid for and guessed at")
    check = trigger_condition.run_condition(condition)
    _last_check[slug] = check
    return check.passed


def _record_trigger_run(event: str, slug: str, payload: dict[str, Any]) -> None:
    """`set_run_recorder`. One `runs.py` run per fire, keyed by slug for as
    long as the fire lasts.

    `engine_error` has no run to belong to — it is the beat complaining
    about itself, not a trigger doing something — so it goes to the debug
    log rather than inventing a run file for a trigger that may not exist.
    """
    from .. import ui
    from . import runs

    if event == "engine_error" or not slug:
        detail = str((payload or {}).get("detail") or event)
        ui.event(ui.KIND_NOTICE, f"   triggers: {slug or 'engine'}: {detail}", ui.DEBUG)
        return

    if event == "run_started":
        try:
            _open_runs[slug] = runs.start_run(
                "trigger", slug, by=str((payload or {}).get("by") or ""))
        except Exception:
            _open_runs.pop(slug, None)
        return

    run_id = _open_runs.get(slug)
    if run_id is None:
        return                      # a row for a run we never saw open

    if event in ("step_ok", "step_error"):
        check = _last_check.pop(slug, None)
        detail = (getattr(check, "detail", "") if check is not None
                  else str((payload or {}).get("condition_detail") or ""))
        runs.record_step("trigger", slug, run_id, ok=(event == "step_ok"),
                         condition_detail=detail or None,
                         condition_ms=getattr(check, "ms", None))
        return

    if event == "run_finished":
        _open_runs.pop(slug, None)
        _last_check.pop(slug, None)
        outcome = str((payload or {}).get("outcome") or "")
        if outcome not in runs.OUTCOMES:
            # Never lose the row to a word `runs.py` refuses: an outcome
            # this module does not recognise is a failure to describe what
            # happened, which is an error by any reading.
            outcome = "error"
        ref = str((payload or {}).get("ref")
                  or (payload or {}).get("detail") or "")
        if outcome == "suppressed":
            # 3.2's other half: a suppressed fire already carries its
            # reason in the run record (`ref`, above), but nothing ever
            # surfaced it — the same invisibility the save-time refusal
            # exists to stop happening at all. This backstop stays (an old
            # or hand-edited file can still carry a judgement condition, a
            # chain can still hit its depth ceiling, a session can still
            # have no pool), so it earns the same debug line `engine_error`
            # already gets rather than staying a fact only a run-history
            # read would ever find.
            ui.event(ui.KIND_NOTICE, f"   triggers: {slug}: suppressed — "
                                     f"{ref or 'no reason given'}", ui.DEBUG)
        runs.finish_run("trigger", slug, run_id, outcome=outcome,
                        ref=ref or None,
                        backoff_s=(payload or {}).get("backoff_s"))


# ── the ask slot's two delivery seams ────────────────────────────────────
# `ask_slot.register()` is an AREAS line, so the area has always been
# wired and the slice has always published. What was never filled is how
# a question actually REACHES the user: `set_renderer` and `set_announcer`
# were test-only. That was inert for exactly as long as no `checkpoint`
# runner existed — `ask_slot`'s own docstring predicted it — and the moment
# `_register_step_kinds` above registers one, a checkpoint step starts
# suspending real runs on questions that go nowhere. So these are filled
# in the same call that registers the runner, and the boot test asserts
# both together.

def _wire_ask_slot_seams(b: Boot) -> None:
    """Fill the two seams, with whatever the caller gave `wire()`.

    Both are optional and both fail soft, because the failure modes are
    not symmetrical with the trigger seams': a session with no screen
    (audio-only, a test, a headless boot) is a legitimate session, and the
    record stands and re-delivers either way. What must never happen is
    the *silent* version — a question recorded, never drawn, never said,
    and nobody able to tell. `ask_slot.awaiting()['delivered']` is what
    makes that visible, and the announcer is what makes it audible.
    """
    from . import ask_slot

    if b.show_component is not None:
        ask_slot.set_renderer(b.show_component)
    if b.announce is not None:
        ask_slot.set_announcer(b.announce)


# ── the stop step's other two seams ──────────────────────────────────────
# `workflow_runner.py`'s own seam table (module docstring, "The seams, and
# who fills them") names `set_step_effects` and `set_trigger_arming` as
# task 64 `workflowstop`'s to fill, same row as the `stop` kind itself.
# Nothing ever called either: a stop step's `set`/`append` only ever
# reached the runner's own `_default_effects` (a run's in-memory declared
# outputs), never `workflow_stop`'s persisted vars file, and nothing armed
# or disarmed a trigger from a stop step at all — `_run_stop` never even
# read `arms`, fixed alongside this. Found by `scripts/test_seams_wired.py`,
# and built both ways.
#
# Unlike the trigger engine's four and the ask slot's two, neither needs
# anything session-specific — only `workflow_stop`'s own functions — so
# they are wired unconditionally, the same way `_register_step_kinds`
# wires `workflow_failure.register()` unconditionally.

def _stop_step_effects(run: Any, step: dict[str, Any], bag: Any) -> Any:
    """`set_step_effects`. Composed, not replaced: `_default_effects` still
    fills a run's own declared outputs exactly as it always has, and this
    additionally persists the same `set`/`append` to `workflow_stop`'s vars
    file and folds the result back into the bag's `vars` — the "one piece
    of state a workflow keeps *between* runs" that module's docstring
    names as the whole reason `append` exists. `step` arrives already
    reference-resolved (`_resolve_step`), so `apply_step_vars`'s resolver
    is left at its default identity."""
    from . import workflow_runner, workflow_stop

    bag = workflow_runner._default_effects(run, step, bag)
    changes = workflow_stop.apply_step_vars(run.workflow, step)
    return workflow_stop.apply_vars_to_bag(bag, changes)


def _arm_one_trigger(slug: str, run_id: str) -> None:
    from . import workflow_stop
    workflow_stop.arm_triggers(run_id, [slug])


def _disarm_one_trigger(slug: str, run_id: str) -> None:
    """`WorkflowRunner._disarm_all` calls this once per slug `run.armed`
    holds. `disarm_run` clears every slug a run owns in one pass, so the
    first call each terminal state does the real work and the rest land on
    an already-clean record — the same idempotency `disarm_run`'s own test
    already asserts for a run disarmed a second time."""
    from . import workflow_stop
    workflow_stop.disarm_run(run_id)


def _wire_workflow_stop_seams(b: Boot) -> None:
    """Fill `set_step_effects` and `set_trigger_arming`. Not called from
    `workflow_stop.register()` itself — that module is reached from four
    different places (`_register_step_kinds`, a bare import, its own
    tests) and only one of them, boot, is the assembly point that gets to
    decide the runner's defaults are superseded."""
    from . import workflow_runner

    workflow_runner.set_step_effects(_stop_step_effects)
    workflow_runner.set_trigger_arming(_arm_one_trigger, _disarm_one_trigger)


def _wire_trigger_seams(b: Boot) -> None:
    """The four `set_*` calls, in one place, called from `wire()`.

    Deliberately not an `AREAS` line — it registers no kind and no area, so
    the drift walk's second check would fail it, exactly like
    `_register_step_kinds`. Its guard is named in
    `scripts/test_extensions_boot.py` instead.
    """
    global _pool_source
    from .. import triggers as engine
    from . import trigger_sources

    _pool_source = b.pool
    engine.set_action_runner(_run_trigger_action)
    engine.set_condition_runner(_run_trigger_condition)
    engine.set_source_poller(trigger_sources.file_change_since)
    engine.set_run_recorder(_record_trigger_run)


# ── the hook dispatcher's two seams ──────────────────────────────────────
# `vori/hooks.py`'s own docstring names `set_hook_runner` as belonging to
# "the lane that owns hook actions" — built separately, on purpose, so a
# setter cannot be guessed wrong. Nothing ever called it in production
# (finding 1): five test files and their fixtures
# were the only callers, `hooks_wired()` read False in every shipped
# session, and every hook a user authored answered `allow` and recorded
# `suppressed: hook runner not wired` (`hooks.py:752`) without anyone ever
# seeing it — the Hooks screen looked alive because `set_hook_lister` WAS
# wired (`vori/extensions/hooks.py:register`), so the list populated while
# nothing behind it could run.

def _run_hook(row: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """`hooks.set_hook_runner`. A hook's `action` is stored and shaped
    exactly like a trigger's (`ext_hooks.create_hook` folds straight into
    `triggers.create_trigger`), so its body runs through the same
    `trigger_action.run_action` `_run_trigger_action` above already calls.
    The difference is what the caller wants back: a trigger wants
    `{outcome, ref, detail}`; a hook wants a verdict.

    A `call` action whose verb already speaks the verdict vocabulary — a
    result carrying its own `verdict` key — is passed through untouched,
    so a purpose-built checking verb can answer `block` or `change` on its
    own terms. Anything else is translated, and translated honestly:
    `ok: True` with no opinion of its own is `allow`; `ok: False` RAISES
    rather than being handed back as a verdict-less dict. `dispatch()`'s
    own except-and-record path (`hooks.py:785-791`) then writes the real
    failure into the run record. Returning `{"ok": False, "error": ...}`
    straight through would be the second silent-swallow the audit flagged
    at `hooks.py:752` — `_verdict_from` reads a dict with no `verdict` key
    as `allow` and the failure vanishes with it.

    A hook authored with no action at all (watch-only, nothing to run) is
    not a failure — it answers `allow` outright, same as an unwired
    dispatcher always meant "nothing to object to".
    """
    from .. import hooks as hook_dispatcher
    from . import trigger_action

    action = row.get("action") or {}
    if not isinstance(action, dict) or not action:
        return {"verdict": hook_dispatcher.ALLOW}

    slug = str(row.get("slug") or "")
    result = trigger_action.run_action(
        action, trigger_slug=slug, depth=_chain_depth(payload), pool=_pool()) or {}

    if "verdict" in result:
        return result
    if result.get("ok"):
        return {"verdict": hook_dispatcher.ALLOW}
    raise RuntimeError(str(result.get("error") or "the hook's action did not run"))


def _wire_hook_seams(b: Boot) -> None:
    """Fill `set_hook_runner` with `_run_hook` above, and `set_say` with
    the same announce callable the ask slot's questions already use — a
    hook that times out, auto-pauses, or lands a `change` has one spoken
    line each (`hooks.py:_speak`), and none of them reached the user either."""
    from .. import hooks as hook_dispatcher

    hook_dispatcher.set_hook_runner(_run_hook)
    if b.announce is not None:
        hook_dispatcher.set_say(b.announce)


def _seed_update_check(b: Boot) -> None:
    """`update_check.register()`, every `wire()` — see the module
    docstring's "Update-check" section. Not an `AREAS` line for the same
    reason `_wire_trigger_seams` above isn't: no kind, no area, own named
    guard in `scripts/test_extensions_boot.py` instead."""
    from . import update_check
    update_check.register()


# ── the assembler ────────────────────────────────────────────────────────

def wire(*, vault: Any = None, writer: Any = None, pool: Any = None,
         show_component: Any = None, announce: Any = None,
         publish: bool = True) -> Boot:
    """Register every area, wire the trigger engine's four seams and the
    ask slot's two, then publish the two slices once.

    Called from `Session._work_start`, immediately beside
    `ext_verbs.register(reg, writer=...)`. Safe to call twice.

    `pool` is the session's worker pool, or — the shape the session
    actually uses — a zero-argument callable returning it, because
    `self._pool` is still None when this runs. It reaches exactly one
    thing: a fired `task` action. See decision 2 in the module docstring.
    `show_component` and `announce` are how a workflow checkpoint's
    question reaches the user: the session's own component push, and one line
    onto the outbound queue. Both are plain callables rather than the
    screen and the queue themselves, because that is the whole of what
    `ask_slot` reads and a narrower seam cannot be mis-wired. Passed
    here, and not set by `ask_slot` itself, for the reason every seam in
    this file is: boot is the one place that knows what a session has.

    `publish=False` is for a caller with no state store or no interest in
    one — registration still happens, and `extensions.refresh()` is a no-op
    when the store is off anyway.
    """
    b = Boot(vault=vault, writer=writer, pool=pool,
             show_component=show_component, announce=announce)
    done: list[str] = []
    failed: list[tuple[str, str]] = []
    for module, register in AREAS:
        try:
            register(b)
            done.append(module)
        except Exception as e:                        # one area, named
            failed.append((module, f"{e.__class__.__name__}: {e}"))
    try:
        # Not an area, so not in the loop above — but it fails the same
        # way, into `b.failed` rather than out of boot. A session whose
        # trigger seams did not wire is a session whose triggers record
        # `suppressed`, which is survivable; one that refuses to boot is
        # not.
        _wire_trigger_seams(b)
    except Exception as e:
        failed.append(("vori.extensions.boot:trigger seams",
                       f"{e.__class__.__name__}: {e}"))
    try:
        # Same trade again: a hook that cannot run its action still
        # answers `allow` and records why (`hooks.py`'s own fail-open
        # design), which is survivable; a boot that refuses is not.
        _wire_hook_seams(b)
    except Exception as e:
        failed.append(("vori.extensions.boot:hook seams",
                       f"{e.__class__.__name__}: {e}"))
    try:
        # Same trade again, and the same named-failure discipline: a
        # checkpoint with nowhere to land is survivable (the record
        # stands), a boot that refuses is not.
        _wire_ask_slot_seams(b)
    except Exception as e:
        failed.append(("vori.extensions.boot:ask slot seams",
                       f"{e.__class__.__name__}: {e}"))
    try:
        # Same trade again: a session that failed to seed or re-wire
        # update-check still boots, and SR-2 simply stays inert for this
        # process rather than taking the vault down with it.
        _seed_update_check(b)
    except Exception as e:
        failed.append(("vori.extensions.boot:update-check seed",
                       f"{e.__class__.__name__}: {e}"))
    try:
        # Same trade again: a stop step whose `set`/`append`/`arms` did
        # not wire still runs and still ends the workflow, it just leaves
        # a var unwritten or a trigger armed — survivable, unlike a boot
        # that refuses.
        _wire_workflow_stop_seams(b)
    except Exception as e:
        failed.append(("vori.extensions.boot:workflow stop seams",
                       f"{e.__class__.__name__}: {e}"))
    try:
        # Same trade as the trigger seams above: a fact, not a row list —
        # not in AREAS, so a failure here goes into `b.failed` by name
        # rather than taking every other area's `counts` down with it.
        _register_index_counts(b)
    except Exception as e:
        failed.append(("vori.extensions.boot:index counts",
                       f"{e.__class__.__name__}: {e}"))
    b.registered = tuple(done)
    b.failed = tuple(failed)
    if publish:
        b.published = publish_slices()
        global _published_once
        _published_once = True
    return b


def _index_counts_view() -> dict[str, dict[str, Any]]:
    """The assembled index's own cost, folded into `extensions.counts`
    beside every area's row count (B5 — decision 2's `index_chars` /
    `rows_chars` / `capped` are tested and published by `index.counts()`,
    but nothing merged them into the slice, so a capped index was capped
    silently). Registered as an "area" purely for `counts` — it owns no
    item rows and is not in `AREAS`/`AREA_MODULES`, because the drift test
    walks `vori/` for a `register()` that wires up rows to show, and this
    wires up a fact instead.

    Composed inside the SAME `compose()` pass every real area goes
    through, and so written in the SAME single slice update — a second,
    separate write after `facade_refresh()` would double the patches a
    vault commit sends over the wire for one logical change.

    **That is safe, and it is worth saying why, because it reads like it
    should not be.** `index.counts()` does not read the composed slice or
    any other area's `view()` — it goes to `index._rows_for`, which calls
    each area's own `rows()`, which reads the vault. Every view in a pass
    therefore sees one disk, and this one cannot be a pass behind them.
    What it *is* behind is a write into `extensions/` that nothing
    re-published: see `republish_after_direct_write` below."""
    from . import index
    c = index.counts()
    return {"extensions": {"counts": {
        "index_chars": c["index_chars"],
        "rows_chars": c["rows_chars"],
        "capped": c["capped"],
    }}}


def _register_index_counts(b: Boot) -> None:
    register_area("index_counts", _index_counts_view)


def publish_slices() -> dict[str, int]:
    """Compose and write both Extensions slices. Never raises: an area
    whose `view()` is broken must not take the vault boot with it, the same
    trade `index._rows_for` already makes for the prompt."""
    try:
        return facade_refresh()
    except Exception:
        return {}


#: True once `wire()` has published. Before that, a seed into
#: `extensions/` needs no re-publish of its own — boot's single publish is
#: still ahead of it and will carry the write.
_published_once = False


def republish_after_direct_write() -> None:
    """One extra slice write, for a change to `extensions/` that the
    `VaultWriter` never saw.

    `follow_vault` below is how the slices normally keep up: the writer
    commits, the post-commit hook recomposes, one write per logical
    change. The bootstrap-exception writes do not go through it —
    `triggers.ensure_system_trigger` writes the file itself and its
    callers `git add`/`git commit` it directly, because a system trigger
    is seeded from `register()`, which can run long before a session has
    a writer to join. So the hook never fires and the slices keep the
    body they had at boot.

    That is what made B5 red for so long, and it was not a stale
    `index.counts()`: `vori/memory/dreamer/triggers.py:register()` seeds
    `memory-pass` and `memory-catch-up` from `Session._work_start` —
    *after* `wire()` has already published — and `vori/updates/check.py`
    seeds `vori-update` in the same stretch. Two routable trigger rows
    appeared in the vault and in `index.counts()`, and nothing put them
    on the wire, so the published cost was short by exactly that section.

    Still one write per logical change: seeding a definition IS a logical
    change, and until now it was the one that got none. Before boot's own
    publish this is a no-op, so a seed during `wire()` (`update_check`'s)
    is still carried by that single publish and does not pay twice. Once
    ever per vault either way — every one of these seeds is gated on a
    durable marker, so a second boot writes no file and calls nothing.
    """
    if not _published_once:
        return
    publish_slices()


def follow_vault(writer: Any) -> None:
    """Re-publish whenever a commit touches `extensions/`. Without this the
    slices are a snapshot of boot: create a trigger and the Triggers screen
    keeps showing what was there when the session started.

    This is every write **that goes through the writer**, which is every
    write a person makes and not quite every write vori makes — the
    bootstrap-exception seeds skip it, and republish themselves through
    `republish_after_direct_write` above."""
    if writer is None:
        return
    post = getattr(writer, "_post_commit", None)
    if post is None:
        return
    # One per writer, however many times this is called: a second copy
    # would recompose every area twice on every commit for no new answer.
    if any(getattr(fn, "_extensions_follow", False) for fn in post):
        return

    def _on_commit(paths=None, _commit=None) -> None:
        if paths is not None and not any(
                str(p).startswith("extensions/") for p in paths):
            return
        publish_slices()

    _on_commit._extensions_follow = True
    post.append(_on_commit)


# ── the trigger engine: a separate decision, on its own switch ───────────

def start_triggers(**kwargs: Any) -> Any:
    """Start the process's trigger beat, or don't.

    Deliberately not part of `wire()`. Registering an area makes rows
    visible; starting this makes vori do things on a clock without being
    asked, which is a different promise. `CFG.TRIGGERS` is the switch —
    off, this returns None and a session is byte-for-byte what it was, no
    thread, no tick, no run record.

    The startup grace (`CFG.TRIGGER_STARTUP_GRACE_S`) is enforced inside
    the engine: a `startup` trigger holds until `resume_line_spoken()` or
    until that ceiling, so its report never lands on top of the greeting.
    The session calls `resume_line_spoken()` from `_work_resume_line`; the
    first tick is `CFG.TRIGGER_TICK_S` away regardless, which is the real
    buffer.
    """
    if not CFG.TRIGGERS:
        return None
    from .. import triggers as engine
    return engine.start(**kwargs)


def stop_triggers() -> None:
    """Join the beat and forget it. Idempotent, and safe when nothing was
    started — which is every session with `CFG.TRIGGERS` off."""
    from .. import triggers as engine
    engine.stop()


# ── the workflow runner: a third decision, on its own switch ─────────────

def start_workflows(**kwargs: Any) -> Any:
    """Start the process's workflow runner, or don't — the seam
    `workflow_runner.start`'s own `TODO(the session, task bootwire)` names
    and nothing ever called.

    Kept beside `start_triggers` for the same reason `start_triggers` is
    kept out of `wire()`: registering an area makes rows visible, starting
    this makes vori *execute* a graph. `CFG.WORKFLOWS` is the switch, and
    it is read inside `workflow_runner.start` rather than here, so there
    is still exactly one check and no second way in.

    Until that flag is turned on this constructs nothing and returns None
    — which is why wiring the seam is safe on its own. What it fixes is
    that flipping the flag currently does nothing at all: without a
    caller, `ext workflow run` answers "the workflow runner is not running
    this session" in every session ever built, and a workflow's run
    history is empty forever however many times it is asked to run.

    Re-adopting unanswered checkpoints belongs here rather than in
    `wire()` for the same reason: a question is only worth re-drawing in a
    session that can act on the answer, and answering one goes through the
    runner. With the flag off the slot stays empty and the run state files
    keep the questions, untouched, for the session that turns it on.
    """
    from . import ask_slot, workflow_runner

    runner = workflow_runner.start(**kwargs)
    if runner is not None:
        try:
            ask_slot.adopt()
        except Exception as e:
            from .. import ui
            ui.event(ui.KIND_NOTICE,
                     f"   workflows: re-adopting checkpoints: {e}", ui.QUIET)
    return runner


def stop_workflows() -> None:
    """Join the runner and forget it. Idempotent, and safe when nothing
    was started — symmetric with `stop_triggers` above."""
    from . import workflow_runner
    workflow_runner.stop()
