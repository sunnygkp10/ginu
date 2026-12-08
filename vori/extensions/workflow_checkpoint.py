"""Step kind 3 — `checkpoint` (Extensions design §3.5.2, implementation
task 60 `workflowcheckpoint`).
A checkpoint is the one part of a workflow that is genuinely real-time:
the run stops, the user is asked, and which step runs next is decided by their
answer. `{ask, options, outputs: option→step, timeout_s, surface}`.

**Nothing here draws anything.** A checkpoint is rendered through the
`choice` component that already exists (`vori/components.py`), which
already has a screen renderer, a plain-text renderer and a spoken one —
which is exactly why a checkpoint works on a phone, in audio only, and on
screen with no new work (WF-29). `component()` below builds that object
and stops; delivery is `ask_slot.py`'s, because delivery is where the
precedence rule lives.

**Reusing the `choice` component means inheriting its limits, and one of
them binds here: `components.speak_form` speaks the first FOUR options and
drops the rest.** An option nobody says does not exist to a phone in a
pocket, so a checkpoint with more than four is refused at save time rather
than silently becoming unanswerable at 3am. That is a real constraint on
the step kind, not a rendering detail.
**`timeout_s` is refused.** The design's field list carries it; the decisions
overrule the design: *"Checkpoint wait: FOREVER. No
timer. The 'waiting on you' strip is the pressure valve."* A field nothing
will ever honour is worse than no field, so a non-null `timeout_s` is
named and refused at save time instead of being accepted and ignored.

**The back-edge.** The graph is strictly top-to-bottom with one exception:
a checkpoint output may name an *earlier* step, because "draft → show me →
revise → show me again" is the commonest real shape. It is bounded twice —
by a human, who has to answer every lap, and by `settings.max_step_runs`.
`back_edge_refusal()` is that second bound; the runner (task 65) holds the
per-step counter and calls it.

## What this module persists, and what it deliberately does not

A checkpoint waits forever, so it has to survive a restart, and the place
that state belongs is the run's own state file
(`~/.vori/workflows/runs/<run_id>.json`, `storage/paths.py`). **Task 65
`workflowrunner` owns that file.** This module touches exactly two of its
keys — `status` and `checkpoint` — with a read-modify-write that preserves
everything else, so when the runner lands there is nothing to merge.
An **answered** checkpoint keeps `status: "checkpoint"` until the runner
advances the run, with the answer recorded inside the `checkpoint` block.
The alternative — flipping `status` to `running` the moment the user answers —
would leave a run that crashed in the gap looking like a `running` step
whose worker died, which the design's restart rule fails and `on_error`
then routes. Recording the answer where the question was is the shape that
cannot lose it either way: re-adopted after a crash, the run already
carries its own answer and is never asked twice.
"""
from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any

from .. import clock
from ..state.registry import HandlerError
from ..storage import paths as storage_paths

KIND = "checkpoint"

#: `components.speak_form` says `opts[:4]` and drops the rest — see the
#: module docstring. Change one and the other has to change with it.
MAX_OPTIONS = 4

#: `settings.max_step_runs` when the definition leaves it out.
#: `workflows.py` stores no default for it on purpose, so the fallback
#: lives with the only rule that reads it. Generous by intent: every lap of
#: a checkpoint back-edge costs a human answer, so the bound is not there
#: to control cost — it is there so a workflow that has quietly become a
#: merry-go-round says so instead of going round forever.
DEFAULT_MAX_STEP_RUNS = 20

#: `<slug>@<started_at_ms>` (`runs.new_run_id`). Checked before it is ever
#: joined onto a path.
RUN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*@\d+$")

STATUS_CHECKPOINT = "checkpoint"

_lock = threading.RLock()


# ── the step's shape ─────────────────────────────────────────────────────

def _is_text(v: Any) -> bool:
    return isinstance(v, str) and bool(v.strip())


def options_of(step: Any) -> list[dict[str, str]]:
    """A checkpoint's options, normalised to `{id, label, detail}` — the
    same three fields `install.PlanRow.options()` uses, so the one `choice`
    surface renders both without knowing which it has."""
    out: list[dict[str, str]] = []
    if not isinstance(step, dict):
        return out
    for opt in step.get("options") or []:
        if not isinstance(opt, dict):
            continue
        out.append({"id": str(opt.get("id") or ""),
                    "label": str(opt.get("label") or opt.get("id") or ""),
                    "detail": str(opt.get("detail") or "")})
    return out


def validate_step(step: Any, *, step_ids: list[str] | None = None) -> list[str]:
    """This step kind's own save-time rules, as a list of English problems
    (empty = fine). Task 56 `workflowvalidate` is the pass that calls this
    — it owns the generic step envelope (`id`, `next`, `retry`, `on_error`,
    `set`/`append`, `arms`) and this owns `checkpoint`'s five fields.

    `step_ids`, when given, is every step id declared by the workflow, in
    graph order: with it, an `outputs` target that names nothing real is
    caught here rather than at 3am.
    """
    problems: list[str] = []
    if not isinstance(step, dict):
        return ["a checkpoint step must be a map of "
                "{ask, options, outputs, surface}"]

    if not _is_text(step.get("ask")):
        problems.append("checkpoint.ask: required — a checkpoint with no "
                        "question is a stop, not a checkpoint")

    raw_options = step.get("options")
    if not isinstance(raw_options, list) or not raw_options:
        problems.append("checkpoint.options: required — at least one option, "
                        f"at most {MAX_OPTIONS}")
        raw_options = []
    elif len(raw_options) > MAX_OPTIONS:
        problems.append(
            f"checkpoint.options: {len(raw_options)} options, but only the "
            f"first {MAX_OPTIONS} are ever SPOKEN — an option the user cannot hear "
            f"does not exist on a phone, so a checkpoint takes at most "
            f"{MAX_OPTIONS}")

    ids: list[str] = []
    for i, opt in enumerate(raw_options):
        where = f"checkpoint.options[{i}]"
        if not isinstance(opt, dict):
            problems.append(f"{where}: must be a map of {{id, label, detail}}")
            continue
        opt_id = opt.get("id")
        if not _is_text(opt_id):
            problems.append(f"{where}.id: required — it is what an answer "
                            f"and an output both name")
        elif opt_id in ids:
            problems.append(f"checkpoint.options: duplicate id {opt_id!r}")
        else:
            ids.append(str(opt_id))
        if not _is_text(opt.get("label")):
            problems.append(f"{where}.label: required — it is what gets said")
        if "detail" in opt and not isinstance(opt["detail"], str):
            problems.append(f"{where}.detail: must be text")

    outputs = step.get("outputs")
    if outputs is not None:
        if not isinstance(outputs, dict):
            problems.append("checkpoint.outputs: must be a map of option id → "
                            "step id")
        else:
            for opt_id, target in outputs.items():
                if opt_id not in ids:
                    problems.append(
                        f"checkpoint.outputs: {opt_id!r} is not one of this "
                        f"checkpoint's options "
                        f"({', '.join(ids) if ids else 'none declared'})")
                if not _is_text(target):
                    problems.append(f"checkpoint.outputs[{opt_id}]: must name a step")
                elif step_ids is not None and target not in step_ids:
                    problems.append(
                        f"checkpoint.outputs[{opt_id}]: no step {target!r} in "
                        f"this workflow")

    if step.get("timeout_s") is not None:
        problems.append(
            "checkpoint.timeout_s: a checkpoint waits forever — there is no "
            "timer to set (decision); the run list's 'waiting on "
            "you' strip is what applies the pressure")

    surface = step.get("surface")
    if surface is not None and not _is_text(surface):
        problems.append("checkpoint.surface: must name a surface, or be absent")

    return problems


# ── the record: what is asked, and what survives ────────────────────────

def make_record(*, run_id: str, workflow: str, step: dict[str, Any],
                step_id: str = "", asked_at: float | None = None) -> dict[str, Any]:
    """One suspended checkpoint, in the shape `ext_activity.awaiting`
    publishes and the run state file stores. Self-contained on purpose: the
    question survives a restart even if the workflow definition was edited
    in the meantime — a definition edited mid-run never changes that run
    (§3.5.3), least of all the question the user was already asked."""
    if not RUN_ID_RE.match(run_id or ""):
        raise HandlerError("invalid",
                           f"run: {run_id!r} is not a run id (<slug>@<ms>)")
    problems = validate_step(step)
    if problems:
        raise HandlerError("invalid", "; ".join(problems))
    outputs = {str(k): str(v) for k, v in (step.get("outputs") or {}).items()}
    return {
        "run": run_id,
        "workflow": str(workflow or run_id.rsplit("@", 1)[0]),
        "step": str(step_id or step.get("id") or ""),
        "ask": str(step.get("ask") or ""),
        "options": options_of(step),
        "outputs": outputs,
        "surface": str(step.get("surface") or ""),
        "asked_at": float(asked_at if asked_at is not None else clock.wall()),
        "answer": None,
        "answered_at": None,
    }


def component(record: dict[str, Any]) -> dict[str, Any]:
    """The `choice` component object for one checkpoint record — the whole
    of this module's rendering. `key` is the option's own id because a
    checkpoint's ids are words the user can say ("post", "revise"), unlike an
    install's fixed three; `id` carries the same value for the browser's
    click path (`vori-web/src/scratchpad/renderers.tsx`'s `Choice`), and
    `label` is what the spoken renderer reads out.
    """
    options = [{"key": o["id"], "id": o["id"], "label": o["label"],
                "detail": o["detail"]}
               for o in record.get("options") or []]
    obj: dict[str, Any] = {
        "type": "choice",
        "title": str(record.get("workflow") or "workflow"),
        "question": str(record.get("ask") or ""),
        "options": options,
    }
    surface = str(record.get("surface") or "")
    if surface:
        # Named, never resolved here: filling a surface is
        # `surfaces_fill`/`surfaces_host`'s job and it happens on the push
        # path, which is where a mobile-fit refusal can still be honoured.
        obj["surface"] = surface
    return obj


def resolve(record: dict[str, Any], answer: str) -> str:
    """An answer → the option id it means. Exact id or exact label, then a
    case-insensitive match on either, and nothing looser: guessing which
    option a half-heard word meant is how a workflow posts the wrong
    thing. An unrecognised answer raises rather than picking one."""
    options = record.get("options") or []
    said = str(answer or "").strip()
    if not said:
        raise HandlerError("invalid", "which one? " + _spoken_options(options))
    for o in options:
        if said == o.get("id") or said == o.get("label"):
            return str(o["id"])
    low = said.lower()
    for o in options:
        if low in (str(o.get("id", "")).lower(), str(o.get("label", "")).lower()):
            return str(o["id"])
    raise HandlerError(
        "invalid",
        f"{said!r} is not one of the options — " + _spoken_options(options))


def _spoken_options(options: list[dict[str, Any]]) -> str:
    labels = [str(o.get("label") or o.get("id") or "") for o in options]
    return ", or ".join(labels) if labels else "there are no options"


def next_step(record: dict[str, Any], option_id: str) -> str | None:
    """Which step that answer routes to, or `None` — an option with no
    output falls through to the checkpoint step's own `next`, which is the
    runner's business, not this module's."""
    target = (record.get("outputs") or {}).get(option_id)
    return str(target) if target else None


# ── the back-edge bound ──────────────────────────────────────────────────

def max_step_runs(workflow_row: Any) -> int:
    """`settings.max_step_runs`, or `DEFAULT_MAX_STEP_RUNS`."""
    settings = (workflow_row or {}).get("settings") if isinstance(workflow_row, dict) else None
    value = (settings or {}).get("max_step_runs") if isinstance(settings, dict) else None
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return DEFAULT_MAX_STEP_RUNS


def back_edge_refusal(target: str, step_runs: Any, limit: int) -> str:
    """Why this answer may not go back to `target` — or `''` when it may.

    `step_runs` is the runner's own per-step counter (`{step_id: times
    already run}`); this module owns the rule, task 65 owns the count. The
    sentence names the step and the bound, because "it stopped" without
    either is the failure mode `max_step_runs` exists to prevent being
    silent.
    """
    if not target:
        return ""
    ran = 0
    if isinstance(step_runs, dict):
        raw = step_runs.get(target)
        if isinstance(raw, int) and not isinstance(raw, bool):
            ran = raw
    if ran < max(1, int(limit)):
        return ""
    return (f"{target} has already run {ran} times and max_step_runs is "
            f"{limit} — going back again would loop, so the run stops here")


# ── persistence: two keys of task 65's run state file ───────────────────

def _path(run_id: str) -> Path:
    if not RUN_ID_RE.match(run_id or ""):
        raise HandlerError("invalid",
                           f"run: {run_id!r} is not a run id (<slug>@<ms>)")
    return storage_paths.workflow_run_json(run_id)


def _read(run_id: str) -> dict[str, Any]:
    try:
        with open(_path(run_id), encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(run_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    """Read-modify-write, preserving every key this module does not own."""
    from ..state.disk import write_json_atomic

    with _lock:
        d = _read(run_id)
        d.update(patch)
        d.setdefault("run", run_id)
        path = _path(run_id)
        os.makedirs(path.parent, exist_ok=True)
        write_json_atomic(str(path), d)
        return d


def suspend(record: dict[str, Any]) -> dict[str, Any]:
    """Persist one run as suspended on this checkpoint. Called before the
    question is delivered, never after: a question the user can see but that no
    file remembers is exactly the loss §2.11 exists to prevent."""
    return _write(str(record.get("run") or ""),
                  {"status": STATUS_CHECKPOINT, "checkpoint": dict(record)})


def record_answer(run_id: str, option_id: str, *,
                  answered_at: float | None = None) -> dict[str, Any]:
    """Write the answer where the question is, leaving `status` alone —
    see the module docstring on why this is not a flip to `running`."""
    stored = load(run_id)
    if stored is None:
        raise HandlerError("not_found", f"run {run_id!r} is not on a checkpoint")
    rec = dict(stored)
    rec["answer"] = option_id
    rec["answered_at"] = float(answered_at if answered_at is not None else clock.wall())
    _write(run_id, {"status": STATUS_CHECKPOINT, "checkpoint": rec})
    return rec


def clear(run_id: str) -> None:
    """Drop the checkpoint block — the run was cancelled, or the runner has
    advanced past it. `status` is left for whoever owns the run's next
    state to write; this only stops claiming the run is on a checkpoint."""
    stored = _read(run_id)
    if not stored:
        return
    patch: dict[str, Any] = {"checkpoint": None}
    if stored.get("status") == STATUS_CHECKPOINT:
        patch["status"] = ""
    _write(run_id, patch)


def run_state(run_id: str) -> dict[str, Any]:
    """The whole run state file, or `{}` — read-only, for the two callers
    that need a key this module does not own (`step_runs`, for the
    back-edge bound). Writing any of it stays task 65's."""
    return _read(run_id)


def load(run_id: str) -> dict[str, Any] | None:
    """One run's checkpoint record, answered or not, or `None`."""
    rec = _read(run_id).get("checkpoint")
    return dict(rec) if isinstance(rec, dict) and rec.get("run") else None


def open_checkpoints() -> list[dict[str, Any]]:
    """Every run suspended on an UNANSWERED checkpoint, oldest question
    first — what a restart re-adopts (§3.5.3: `waiting` and `checkpoint`
    runs are re-adopted untouched). An answered-but-not-yet-advanced
    checkpoint is deliberately not here: it is not a question any more, and
    re-asking it is the double-ask the record shape exists to prevent."""
    d = storage_paths.workflow_runs_dir()
    if not d.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(d.glob("*.json")):
        try:
            with open(p, encoding="utf-8") as f:
                body = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(body, dict) or body.get("status") != STATUS_CHECKPOINT:
            continue
        rec = body.get("checkpoint")
        if isinstance(rec, dict) and rec.get("run") and rec.get("answer") is None:
            out.append(dict(rec))
    out.sort(key=lambda r: float(r.get("asked_at") or 0.0))
    return out
