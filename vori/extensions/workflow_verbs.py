"""`ext workflow …` (Extensions design §3.5.5, WF-19; implementation task 67
`workflowverbs`).

A verb for every node, action, connection, input and trigger relationship —
nobody is going to build a workflow by hand-editing YAML. `WorkflowVerbs`
wraps `workflows.py`'s CRUD for the graph-editing half: `steps`/`inputs`/
`outputs`/`vars`/`trigger` are all just fields on the one definition, so
every editing verb here is `get → mutate the field → workflows.
update_workflow`, the same shape `SurfaceVerbs`/`TriggerVerbs` already give
their own areas. The runtime half (`run`/`answer`/`resume`/`cancel`) is a
thin door onto `workflow_runner.py` (task 65) and `ask_slot.py` (task 60);
`pause` holds a live run and `resume` carries a paused one on.

**The required-input interview (WF-17).** `run()` checks whatever the
caller already has — the `inputs` dict a voice turn or a screen call hands
over, standing in for "what the conversation already has" — against the
workflow's declared `inputs`, and refuses with `invalid` naming the FIRST
genuinely missing required field (no default, not already given) and its
`ask` line. Never more than one at a time, and never a field already
present in `inputs`: the caller is expected to put that one answer in
`inputs` and call `run` again, not to be read a form or asked something it
already told vori.

**`run`/`answer`/`resume` are the enforcement point for WF-15** ("never an
agent inside a task"). Task 66 `workflowfailure` owns the `VORI_WORKER=1`
marker and the refusal it drives — that guard is not built here, and this
module does not import task 66's module (it may not exist on this branch).
It plugs in at the top of each of the three methods below, wired at merge
time.

**`answer` is the bridge `ask_slot.py` deliberately leaves unbuilt.**
`ask_slot.answer_checkpoint` records the answer and works out where it
routes to (`next`), or that it is refused (`refusal`, the back-edge bound),
and stops there — see its own docstring. Nothing before this task actually
told the runner to move. `answer()` here is what turns an answer into "the
run continues": a `refusal` cancels the run naming why; otherwise the
runner is told to resume at the routed step.

**`step_move` moves what points AT a step, not what it points to.**
Detaches `step_id` from wherever it is currently reached from (or from
being the workflow's entry point) and reconnects it after `after` — or
makes it the entry point when `after` is empty. `step_id`'s own `next` is
untouched; `connect`/`disconnect` are the verbs for that half. This keeps
each verb doing one thing, the same way `connect`/`disconnect` only ever
touch one edge.
"""
from __future__ import annotations

from typing import Any

from ..state.registry import HandlerError
from . import ask_slot
from . import workflow_failure
from . import workflow_runner
from . import workflows

__all__ = ["WorkflowVerbs"]


def _row(slug: str) -> dict[str, Any]:
    row = workflows.get_workflow(slug)
    if row is None:
        raise HandlerError("not_found", f"no workflow:{slug}")
    return row


def _step_index(steps: list, step_id: str) -> int:
    for i, s in enumerate(steps):
        if isinstance(s, dict) and s.get("id") == step_id:
            return i
    return -1


def _connect_next(steps: list, from_id: str, to_id: str) -> list:
    """Add `to_id` onto `from_id`'s `next` — appending to a list, or
    widening a single reference into one, never dropping what was already
    there. The one place `next` is written from a person's ask rather than
    read back, so every edge-making verb (`connect`, `step_add`'s `after`,
    `step_move`'s `after`) goes through it."""
    out = []
    for s in steps:
        if isinstance(s, dict) and s.get("id") == from_id:
            s = dict(s)
            nxt = s.get("next")
            if nxt in (None, ""):
                s["next"] = to_id
            elif isinstance(nxt, list):
                if to_id not in nxt:
                    s["next"] = [*nxt, to_id]
            elif nxt != to_id:
                s["next"] = [nxt, to_id]
        out.append(s)
    return out


def _disconnect_next(steps: list, from_id: str, to_id: str) -> list:
    out = []
    for s in steps:
        if isinstance(s, dict) and s.get("id") == from_id:
            s = dict(s)
            nxt = s.get("next")
            if isinstance(nxt, list):
                s["next"] = [n for n in nxt if n != to_id]
            elif nxt == to_id:
                s["next"] = None
        out.append(s)
    return out


def _drop_step_ref(steps: list, step_id: str) -> list:
    """Every OTHER step's `next` stops naming `step_id` — a removed step
    leaves no dangling reference behind for someone to find at 3am."""
    out = []
    for s in steps:
        if isinstance(s, dict):
            s = dict(s)
            nxt = s.get("next")
            if isinstance(nxt, list):
                s["next"] = [n for n in nxt if n != step_id]
            elif nxt == step_id:
                s["next"] = None
        out.append(s)
    return out


def _missing_required_input(env: dict[str, Any],
                            given: dict[str, Any]) -> dict[str, Any] | None:
    """WF-17: the first declared input that is required, has no default,
    and is not already in `given` — never more than one, so a caller asks a
    single question rather than reading a form aloud. A field already in
    `given` (whatever the conversation already has) is never asked about
    again, no matter how many others are still missing."""
    for spec in env.get("inputs") or []:
        if not isinstance(spec, dict) or not spec.get("required"):
            continue
        if "default" in spec:
            continue
        name = str(spec.get("name") or "")
        if not name or given.get(name) is not None:
            continue
        return spec
    return None


class WorkflowVerbs:
    """The `ext workflow …` surface. Wraps the caller's `VaultWriter` —
    never owns one, the same convention `SurfaceVerbs`/`TriggerVerbs` take.
    `run`/`answer`/`resume`/`cancel` need no writer at all — they drive
    `workflow_runner`/`ask_slot`, never the vault."""

    def __init__(self, *, writer):
        self.writer = writer

    # ── the definition itself ────────────────────────────────────────────

    def create(self, fields: dict[str, Any], *, actor: str = "user") -> dict[str, Any]:
        return workflows.create_workflow(fields, writer=self.writer, actor=actor)

    def edit(self, slug: str, patch: dict[str, Any], *,
             actor: str = "user") -> dict[str, Any]:
        return workflows.update_workflow(slug, patch, writer=self.writer, actor=actor)

    def delete(self, slug: str, *, actor: str = "user") -> None:
        workflows.delete_workflow(slug, writer=self.writer, actor=actor)

    def enable(self, slug: str, *, actor: str = "user") -> dict[str, Any]:
        return workflows.update_workflow(slug, {"enabled": True},
                                         writer=self.writer, actor=actor)

    def disable(self, slug: str, *, actor: str = "user") -> dict[str, Any]:
        return workflows.update_workflow(slug, {"enabled": False},
                                         writer=self.writer, actor=actor)

    # ── steps ────────────────────────────────────────────────────────────

    def step_add(self, slug: str, step: dict[str, Any], *,
                after: str | None = None, actor: str = "user") -> dict[str, Any]:
        if not isinstance(step, dict) or not str(step.get("id") or "").strip():
            raise HandlerError("invalid", "step.id: required")
        row = _row(slug)
        steps = list(row.get("steps") or [])
        step_id = str(step["id"])
        if _step_index(steps, step_id) != -1:
            raise HandlerError(
                "conflict", f"a step called {step_id!r} already exists")
        steps.append(dict(step))
        patch: dict[str, Any] = {}
        if after:
            if _step_index(steps, after) == -1:
                raise HandlerError("not_found", f"no step {after!r} to add after")
            steps = _connect_next(steps, after, step_id)
        elif not row.get("start"):
            patch["start"] = step_id
        patch["steps"] = steps
        return self.edit(slug, patch, actor=actor)

    def step_edit(self, slug: str, step_id: str, patch: dict[str, Any], *,
                 actor: str = "user") -> dict[str, Any]:
        if not isinstance(patch, dict):
            raise HandlerError("invalid", "patch: must be a JSON object")
        row = _row(slug)
        steps = list(row.get("steps") or [])
        i = _step_index(steps, step_id)
        if i == -1:
            raise HandlerError("not_found", f"no step {step_id!r} in workflow:{slug}")
        if "id" in patch and str(patch["id"]) != step_id:
            raise HandlerError(
                "invalid", "step.id: cannot be changed — add a new step and "
                           "delete this one")
        merged = dict(steps[i])
        merged.update({k: v for k, v in patch.items() if k != "id"})
        steps[i] = merged
        return self.edit(slug, {"steps": steps}, actor=actor)

    def step_delete(self, slug: str, step_id: str, *,
                    actor: str = "user") -> dict[str, Any]:
        row = _row(slug)
        steps = list(row.get("steps") or [])
        i = _step_index(steps, step_id)
        if i == -1:
            raise HandlerError("not_found", f"no step {step_id!r} in workflow:{slug}")
        steps.pop(i)
        steps = _drop_step_ref(steps, step_id)
        patch: dict[str, Any] = {"steps": steps}
        if row.get("start") == step_id:
            patch["start"] = None
        return self.edit(slug, patch, actor=actor)

    def step_move(self, slug: str, step_id: str, *, after: str | None = None,
                 actor: str = "user") -> dict[str, Any]:
        row = _row(slug)
        steps = list(row.get("steps") or [])
        if _step_index(steps, step_id) == -1:
            raise HandlerError("not_found", f"no step {step_id!r} in workflow:{slug}")
        steps = _drop_step_ref(steps, step_id)
        patch: dict[str, Any] = {}
        if after:
            if _step_index(steps, after) == -1:
                raise HandlerError("not_found", f"no step {after!r} to move after")
            steps = _connect_next(steps, after, step_id)
            if row.get("start") == step_id:
                patch["start"] = None
        else:
            patch["start"] = step_id
        patch["steps"] = steps
        return self.edit(slug, patch, actor=actor)

    def connect(self, slug: str, from_id: str, to_id: str, *,
               actor: str = "user") -> dict[str, Any]:
        row = _row(slug)
        steps = list(row.get("steps") or [])
        if _step_index(steps, from_id) == -1:
            raise HandlerError("not_found", f"no step {from_id!r} in workflow:{slug}")
        if _step_index(steps, to_id) == -1:
            raise HandlerError("not_found", f"no step {to_id!r} in workflow:{slug}")
        return self.edit(slug, {"steps": _connect_next(steps, from_id, to_id)},
                         actor=actor)

    def disconnect(self, slug: str, from_id: str, to_id: str, *,
                   actor: str = "user") -> dict[str, Any]:
        row = _row(slug)
        steps = list(row.get("steps") or [])
        if _step_index(steps, from_id) == -1:
            raise HandlerError("not_found", f"no step {from_id!r} in workflow:{slug}")
        return self.edit(slug, {"steps": _disconnect_next(steps, from_id, to_id)},
                         actor=actor)

    # ── inputs / outputs / vars ──────────────────────────────────────────

    def _named_set(self, slug: str, field: str, spec: dict[str, Any], *,
                   actor: str) -> dict[str, Any]:
        if not isinstance(spec, dict) or not str(spec.get("name") or "").strip():
            raise HandlerError("invalid", "name: required")
        row = _row(slug)
        items = [dict(x) for x in (row.get(field) or []) if isinstance(x, dict)]
        name = spec["name"]
        i = next((idx for idx, x in enumerate(items) if x.get("name") == name), -1)
        if i == -1:
            items.append(dict(spec))
        else:
            items[i] = {**items[i], **spec}
        return self.edit(slug, {field: items}, actor=actor)

    def _named_remove(self, slug: str, field: str, name: str, *,
                      actor: str) -> dict[str, Any]:
        row = _row(slug)
        items = [dict(x) for x in (row.get(field) or []) if isinstance(x, dict)]
        kept = [x for x in items if x.get("name") != name]
        if len(kept) == len(items):
            raise HandlerError("not_found", f"no {field[:-1]} called {name!r}")
        return self.edit(slug, {field: kept}, actor=actor)

    def input(self, slug: str, spec: dict[str, Any], *,
              actor: str = "user") -> dict[str, Any]:
        return self._named_set(slug, "inputs", spec, actor=actor)

    def input_remove(self, slug: str, name: str, *,
                     actor: str = "user") -> dict[str, Any]:
        return self._named_remove(slug, "inputs", name, actor=actor)

    def output(self, slug: str, spec: dict[str, Any], *,
               actor: str = "user") -> dict[str, Any]:
        return self._named_set(slug, "outputs", spec, actor=actor)

    def output_remove(self, slug: str, name: str, *,
                      actor: str = "user") -> dict[str, Any]:
        return self._named_remove(slug, "outputs", name, actor=actor)

    def var(self, slug: str, spec: dict[str, Any], *,
            actor: str = "user") -> dict[str, Any]:
        return self._named_set(slug, "vars", spec, actor=actor)

    def var_remove(self, slug: str, name: str, *,
                   actor: str = "user") -> dict[str, Any]:
        return self._named_remove(slug, "vars", name, actor=actor)

    # ── trigger: the workflow's own entry-point declaration ──────────────

    def trigger_set(self, slug: str, trigger: dict[str, Any], *,
                    actor: str = "user") -> dict[str, Any]:
        if not isinstance(trigger, dict) or not trigger.get("kind"):
            raise HandlerError("invalid", "trigger.kind: required")
        return self.edit(slug, {"trigger": trigger}, actor=actor)

    def trigger_clear(self, slug: str, *, actor: str = "user") -> dict[str, Any]:
        return self.edit(slug, {"trigger": None}, actor=actor)

    # ── running ──────────────────────────────────────────────────────────

    def run(self, slug: str, inputs: dict[str, Any] | None = None, *,
           by: str = "voice", actor: str = "user",
           caller: str = "") -> dict[str, Any]:
        workflow_failure.refuse_if_worker("run", caller=caller)
        env = _row(slug)
        if not env.get("enabled"):
            raise HandlerError(
                "invalid", f"{env.get('name') or slug} is switched off — "
                          f"turn it on before running it")
        given = inputs if isinstance(inputs, dict) else {}
        missing = _missing_required_input(env, given)
        if missing is not None:
            name = str(missing.get("name") or "")
            ask = str(missing.get("ask") or "")
            raise HandlerError(
                "invalid", f"{name}: {ask}" if ask else
                          f"{name}: required — no default and no way to ask")
        eng = workflow_runner.runner()
        if eng is None:
            raise HandlerError(
                "unavailable", "the workflow runner is not running this session")
        try:
            run = eng.begin(slug, inputs=given, by=by, actor=actor)
        except ValueError as e:
            raise HandlerError("conflict", str(e))
        return run.as_dict()

    def answer(self, answer: str, *, run_id: str = "",
               caller: str = "") -> dict[str, Any]:
        workflow_failure.refuse_if_worker("answer", caller=caller)
        result = ask_slot.answer_checkpoint(answer, run_id=run_id)
        eng = workflow_runner.runner()
        if eng is None:
            raise HandlerError(
                "unavailable", "the workflow runner is not running this session")
        target = str(result.get("run") or "")
        refusal = str(result.get("refusal") or "")
        if refusal:
            eng.cancel(target, reason=refusal)
        else:
            eng.resume(target, next_step=result.get("next"))
        return result

    def resume(self, run_id: str, *, next_step: str | None = None,
               caller: str = "") -> dict[str, Any]:
        workflow_failure.refuse_if_worker("resume", caller=caller)
        eng = workflow_runner.runner()
        if eng is None:
            raise HandlerError(
                "unavailable", "the workflow runner is not running this session")
        run = workflow_runner.load_run(run_id)
        if run is None:
            raise HandlerError("not_found", f"no run {run_id!r}")
        if run.status == workflow_runner.CHECKPOINT:
            raise HandlerError(
                "invalid", "this run is waiting on a checkpoint answer — use "
                          "ext workflow answer, not resume")
        if run.status == workflow_runner.PAUSED or run.pause:
            # held by `pause` (or still pausing): carry on from the cursor
            result = eng.unpause(run_id)
            return result.as_dict() if result is not None else {}
        if not run.live:
            # an ended run (a halt, a failure, a needs-human): carry on from
            # `next_step`, or from the step that sent it there
            try:
                result = eng.reopen(run_id, from_step=next_step)
            except ValueError as e:
                raise HandlerError("invalid", str(e))
            return result.as_dict() if result is not None else {}
        result = eng.resume(run_id, next_step=next_step)
        return result.as_dict() if result is not None else {}

    def pause(self, run_id: str, *, now: bool = False,
              caller: str = "") -> dict[str, Any]:
        """Hold a live run: after the step in flight (the default), or —
        with `now` — stopping that step's task part-way, its branch kept.
        `resume` carries on from where it held."""
        workflow_failure.refuse_if_worker("pause", caller=caller)
        eng = workflow_runner.runner()
        if eng is None:
            raise HandlerError(
                "unavailable", "the workflow runner is not running this session")
        try:
            run = eng.pause(run_id, now=now)
        except ValueError as e:
            raise HandlerError("invalid", str(e))
        if run is None:
            raise HandlerError("not_found", f"no run {run_id!r}")
        return run.as_dict()

    def note(self, run_id: str, text: str, *, caller: str = "") -> dict[str, Any]:
        """Add a standing note to a live run: a rule every agent/skill step
        that starts later is briefed with. Work already in flight is not
        re-briefed — the reply says how many steps that is."""
        workflow_failure.refuse_if_worker("note", caller=caller)
        eng = workflow_runner.runner()
        if eng is None:
            raise HandlerError(
                "unavailable", "the workflow runner is not running this session")
        try:
            run = eng.add_note(run_id, text)
        except ValueError as e:
            raise HandlerError("invalid", str(e))
        if run is None:
            raise HandlerError("not_found", f"no run {run_id!r}")
        d = run.as_dict()
        d["in_flight_not_told"] = sorted(run.tasks)
        return d

    def cancel(self, run_id: str, *, reason: str = "cancelled") -> dict[str, Any]:
        eng = workflow_runner.runner()
        if eng is None:
            raise HandlerError(
                "unavailable", "the workflow runner is not running this session")
        result = eng.cancel(run_id, reason=reason)
        if result is None:
            raise HandlerError("not_found", f"no run {run_id!r}")
        return result.as_dict()
