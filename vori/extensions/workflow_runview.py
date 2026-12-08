"""What the workflow run screens, the list and voice say about a run —
one read model, pure functions from a run's event list (plus its state
file when there is one) to rows (workflow redesign plan §5.1).

Nothing here writes anything, starts anything or reads the vault. The
runner (`workflow_runner.py`) is the only writer of the events and the
state file this reads; `runs.py` keeps the trigger/hook vocabulary
(`ext.runs`/`ext.run`) and this module never touches it.

**Times are epoch seconds**, as numbers, everywhere in what this returns.
The web converts through `stampMs` only.

## The one-line verdict (D5)

`verdict_of` is the single rule for what a step "said": its structured
answer's `why` or `summary`, else the first line of its text, else its
error. The step news line, the run list and the timeline all call it, so
voice and screen never disagree about what a step concluded. A few JSON
keys that carry a fact a person scans for (`branch`, `sha`, `pass`, `ok`,
`done`) come out separately as tags (`tags_of`).
"""
from __future__ import annotations

from typing import Any

#: The JSON keys shown as small tags beside a verdict, in this order.
TAG_KEYS: tuple[str, ...] = ("branch", "sha", "pass", "ok", "done")

#: A tag value longer than this is cut, so one long branch name cannot
#: push a timeline row off the screen.
_TAG_MAX = 80
_VERDICT_MAX = 240


def _first_line(text: Any) -> str:
    for line in str(text or "").splitlines():
        line = line.strip()
        if line:
            return line
    return ""


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def verdict_of(step: dict[str, Any] | None, result: dict[str, Any] | None) -> str:
    """One line saying what a step concluded.

    `result` is the shape a `step_ok` event carries, `{text, json}`, with
    an optional `error` for a step that failed. `step` is the step's
    definition (or `{}`); it is accepted so a kind-specific rule has
    somewhere to live, and today only a `branch` step uses it — it never
    has text, so its verdict names where it sent the run when the caller
    supplies that as `result["next"]`.
    """
    result = result if isinstance(result, dict) else {}
    data = result.get("json")
    if isinstance(data, dict):
        for key in ("why", "summary"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return _clip(value, _VERDICT_MAX)
    first = _first_line(result.get("text"))
    if first:
        return _clip(first, _VERDICT_MAX)
    error = _first_line(result.get("error"))
    if error:
        return _clip(error, _VERDICT_MAX)
    if (step or {}).get("kind") == "branch" and result.get("next"):
        return f"went to {result['next']}"
    return ""


def tags_of(result: dict[str, Any] | None) -> list[dict[str, str]]:
    """`[{key, value}]` for each of `TAG_KEYS` the step's JSON answer
    carries with a plain value (text, number or yes/no). Nested values are
    not tags; they belong in the step's own detail."""
    result = result if isinstance(result, dict) else {}
    data = result.get("json")
    if not isinstance(data, dict):
        return []
    out: list[dict[str, str]] = []
    for key in TAG_KEYS:
        value = data.get(key)
        if isinstance(value, bool):
            text = "yes" if value else "no"
        elif isinstance(value, (str, int, float)):
            text = str(value).strip()
        else:
            continue
        if text:
            out.append({"key": key, "value": _clip(text, _TAG_MAX)})
    return out


# ── the timeline (E4) ────────────────────────────────────────────────────

#: Events that close one attempt of a step, and the state each leaves it in.
_CLOSERS: dict[str, str] = {
    "step_ok": "ok",
    "step_error": "failed",
    "step_needs_human": "needs-human",
    "step_interrupted": "interrupted",
}

#: Events folded into the step row they belong to rather than shown as a
#: row of their own.
_ATTACHED = frozenset({"step_spawned", "run_suspended"})

#: A run that ended this quickly, before finishing any step, never got
#: going (D2) — the list folds runs like it into one quiet line.
GOT_GOING_S = 60.0

#: A run with neither a state file nor an end row in its log: Ginu stopped
#: under it and nothing was written after. Shown as "Ended, no record".
NO_RECORD = "no-record"

_TERMINALS = ("done", "failed", "cancelled", "needs-human")


def _name(ev: dict[str, Any]) -> str:
    return str(ev.get("ev") or ev.get("event") or "")


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _steps_of(definition: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for step in (definition or {}).get("steps") or []:
        if isinstance(step, dict) and step.get("id"):
            out[str(step["id"])] = step
    return out


def _event_text(name: str, ev: dict[str, Any]) -> str:
    if name == "run_started":
        return f"Started by {ev.get('by') or 'someone'}"
    if name == "run_queued":
        return "Queued behind a run already going"
    if name == "run_dequeued":
        return "Left the queue and started"
    if name == "run_resumed":
        if ev.get("error"):
            return str(ev["error"])
        if ev.get("task_status"):
            return f"Picked up again after a restart at {ev.get('step')}"
        return f"Resumed at {ev.get('next') or ev.get('step') or 'its step'}"
    if name == "run_reopened":
        return f"Reopened at {ev.get('step')}"
    if name == "run_note":
        return f"Note added: {ev.get('note') or ''}".rstrip()
    if name == "pause_requested":
        return ("Pause requested — stopping work in flight" if ev.get("now")
                else "Pause requested — holding after this step")
    if name == "run_paused":
        return "Paused"
    if name == "run_finished":
        word = str(ev.get("terminal") or ev.get("status") or "ended")
        message = str(ev.get("message") or "")
        return f"{word.capitalize()}: {message}" if message else word.capitalize()
    if name == "fan_started":
        branches = [str(b) for b in ev.get("branches") or []]
        return f"Split into {len(branches)} branches: {', '.join(branches)}"
    if name == "branch_finished":
        word = str(ev.get("status") or "finished")
        text = f"Branch {ev.get('branch')}: {word}"
        return f"{text} — {ev['error']}" if ev.get("error") else text
    if name == "fan_joined":
        passed = list(ev.get("passed") or [])
        failed = list(ev.get("failed") or [])
        total = len(passed) + len(failed)
        if not failed:
            return f"All {total} branches passed — joined"
        return f"{len(passed)} of {total} branches passed — not joined"
    if name == "lock_waiting":
        who = ev.get("holder_run") or "another run"
        return f"Waiting for the {ev.get('lock')} lock, held by {who}"
    if name == "lock_taken":
        return f"Took the {ev.get('lock')} lock"
    if name == "lock_released":
        return f"Let go of the {ev.get('lock')} lock"
    if name == "step_interrupted":
        return f"Stopped part-way; its work is kept on {ev.get('branch_name') or ev.get('task') or 'its branch'}"
    if name == "trigger_armed":
        return f"Armed the {ev.get('trigger')} trigger"
    if name == "trigger_disarmed":
        return f"Disarmed the {ev.get('trigger')} trigger"
    if name == "checkpoint_undelivered":
        return f"The question could not be shown: {ev.get('why') or 'no reason given'}"
    return name.replace("_", " ")


def _step_row(step_id: str, defn: dict[str, Any], ev: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "step", "step": step_id,
        "title": str(defn.get("title") or ""),
        "kind": str(ev.get("kind") or defn.get("kind") or ""),
        "agent": str(defn.get("agent") or defn.get("skill") or ""),
        "phase": str(defn.get("phase") or ""),
        "branch": str(ev.get("branch") or ""),
        "attempt": int(ev.get("attempt") or 1),
        "started_at": None, "ended_at": None, "duration_s": None,
        "state": "running", "verdict": "", "tags": [], "error": "",
        "next_action": "", "task": "",
    }


def timeline(events: list[dict[str, Any]], state: dict[str, Any] | None = None,
             *, definition: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Every step attempt and every run-level moment, in the order they
    happened.

    A step row opens at `step_started` and closes at the step's own
    closing event; its duration is the gap between the two, never the
    `ms` a worker step's `step_ok` carries (that is 0). A step that closes
    without having been seen to start — a task found gone after a restart
    — gets a row with no start. A step still open when the run ended takes
    the run's end as its own (cancelled, or ended). `definition` defaults
    to the state file's snapshot.
    """
    state = state or {}
    steps = _steps_of(definition if definition is not None else state.get("definition"))
    rows: list[dict[str, Any]] = []
    open_rows: dict[str, dict[str, Any]] = {}
    #: a branch step's row, waiting for the next start to say where it went
    pending_branch: dict[str, Any] | None = None

    for ev in events:
        name = _name(ev)
        ts = _num(ev.get("ts"))
        step_id = str(ev.get("step") or "")
        if name == "step_started" and step_id:
            if pending_branch is not None and not pending_branch["verdict"]:
                pending_branch["verdict"] = f"went to {step_id}"
            pending_branch = None
            row = _step_row(step_id, steps.get(step_id, {}), ev)
            row["started_at"] = ts
            rows.append(row)
            open_rows[step_id] = row
            continue
        if name in _ATTACHED and step_id:
            row = open_rows.get(step_id)
            if row is not None:
                if name == "step_spawned":
                    row["task"] = str(ev.get("task") or "")
                else:
                    row["state"] = "waiting"
            continue
        if name in _CLOSERS and step_id:
            row = open_rows.pop(step_id, None)
            if row is None:
                row = _step_row(step_id, steps.get(step_id, {}), ev)
                rows.append(row)
            row["ended_at"] = ts
            if row["started_at"] is not None and ts is not None:
                row["duration_s"] = round(max(0.0, ts - row["started_at"]), 3)
            row["state"] = _CLOSERS[name]
            if ev.get("branch"):
                row["branch"] = str(ev["branch"])
            result = ev.get("result") if isinstance(ev.get("result"), dict) else {}
            error = str(ev.get("error") or ev.get("reason") or "")
            row["error"] = error if name != "step_ok" else ""
            row["next_action"] = str(ev.get("action") or "")
            defn = steps.get(step_id, {})
            row["verdict"] = verdict_of(defn, {**result, "error": error})
            row["tags"] = tags_of(result)
            if name == "step_ok" and row["kind"] == "branch":
                pending_branch = row
            continue
        if name == "run_finished":
            pending_branch = None
            end = str(ev.get("terminal") or ev.get("status") or "")
            for row in open_rows.values():
                row["ended_at"] = ts
                if row["started_at"] is not None and ts is not None:
                    row["duration_s"] = round(max(0.0, ts - row["started_at"]), 3)
                row["state"] = "cancelled" if end == "cancelled" else "ended"
            open_rows.clear()
        row = {"type": "event", "event": name, "started_at": ts,
               "ended_at": ts, "text": _event_text(name, ev),
               "step": step_id, "branch": str(ev.get("branch") or "")}
        for key in _FAN_FIELDS:
            if key in ev:
                row[key] = ev[key]
        rows.append(row)
    if open_rows and status_of(events, state) == NO_RECORD:
        # Ginu stopped under it and nothing was written after: the step
        # is not running, it is a step whose end nobody recorded.
        for row in open_rows.values():
            row["state"] = "ended"
    return _group_fans(rows)


#: The fan events' own fields, carried onto their rows for `_group_fans`.
_FAN_FIELDS = ("branches", "join", "passed", "failed", "status", "error", "lock")


def _group_fans(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fold each parallel stretch into one `fan` row: a lane per branch
    holding that branch's own step and event rows, then the join's own
    row after it. A run-level row that belongs to no branch (a note, a
    pause) stays in the main list where it happened."""
    out: list[dict[str, Any]] = []
    blocks: dict[str, dict[str, Any]] = {}      # fan step id -> its block
    lane_of: dict[str, dict[str, Any]] = {}     # branch id -> its lane
    for row in rows:
        event = row.get("event") if row.get("type") == "event" else None
        if event == "fan_started":
            lanes = [{"branch": str(b), "state": "running", "error": "", "rows": []}
                     for b in row.get("branches") or []]
            block = {"type": "fan", "step": row.get("step") or "",
                     "join": str(row.get("join") or ""),
                     "started_at": row.get("started_at"), "ended_at": None,
                     "duration_s": None, "state": "running",
                     "passed": [], "failed": [], "lanes": lanes}
            blocks[block["step"]] = block
            for lane in lanes:
                lane_of[lane["branch"]] = lane
            out.append(block)
            continue
        if event == "run_reopened" and row.get("step") in blocks:
            block = blocks[row["step"]]
            block.update(state="running", ended_at=None, duration_s=None)
            for lane in block["lanes"]:
                if lane["branch"] in (row.get("branches") or []):
                    lane.update(state="running", error="")
                    lane_of[lane["branch"]] = lane
            out.append(row)
            continue
        branch = row.get("branch") or ""
        lane = lane_of.get(branch) if branch else None
        if lane is not None:
            if event == "branch_finished":
                lane["state"] = str(row.get("status") or "done")
                lane["error"] = str(row.get("error") or "")
            lane["rows"].append(row)
            continue
        if event == "fan_joined" and row.get("step") in blocks:
            block = blocks[row["step"]]
            block["passed"] = list(row.get("passed") or [])
            block["failed"] = list(row.get("failed") or [])
            block["state"] = "joined" if not block["failed"] else "failed"
            block["ended_at"] = row.get("started_at")
            if block["started_at"] is not None and block["ended_at"] is not None:
                block["duration_s"] = round(max(0.0, block["ended_at"] - block["started_at"]), 3)
            for lane in block["lanes"]:
                lane_of.pop(lane["branch"], None)
            out.append(row)
            continue
        if event == "run_finished":
            for block in blocks.values():
                if block["state"] == "running":
                    block["state"] = "ended"
                    block["ended_at"] = row.get("started_at")
        out.append(row)
    return out


def _flat_steps(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every step row, including those folded into a fan block's lanes."""
    out: list[dict[str, Any]] = []
    for r in rows:
        if r.get("type") == "step":
            out.append(r)
        elif r.get("type") == "fan":
            for lane in r.get("lanes") or []:
                out.extend(x for x in lane.get("rows") or [] if x.get("type") == "step")
    return out


def got_going(events: list[dict[str, Any]], status: str) -> bool:
    """False only for a run that ended before finishing any step, within
    `GOT_GOING_S` of starting (D2). A live run has not failed to get
    going; it is going."""
    if status not in _TERMINALS and status != NO_RECORD:
        return True
    if any(_name(e) == "step_ok" for e in events):
        return True
    times = [t for t in (_num(e.get("ts")) for e in events) if t is not None]
    if not times:
        return False
    return (max(times) - min(times)) > GOT_GOING_S


# ── status and the summary row (E5, E6) ──────────────────────────────────

def _last(events: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    for ev in reversed(events):
        if _name(ev) == name:
            return ev
    return None


def status_of(events: list[dict[str, Any]], state: dict[str, Any] | None) -> str:
    """The run's status: the state file's when there is one, else the
    log's end row, else `NO_RECORD`.

    The state file wins because it is the runner's own record and is
    written with every transition; the log's end row is what survives
    once the state file has been pruned. A log whose last end row is
    followed by a reopen, with no state file to say what happened after,
    has no record of its end either."""
    if state and state.get("status"):
        return str(state["status"])
    end_index = None
    for i in range(len(events) - 1, -1, -1):
        if _name(events[i]) == "run_finished":
            end_index = i
            break
    if end_index is None:
        return NO_RECORD
    if any(_name(e) == "run_reopened" for e in events[end_index + 1:]):
        return NO_RECORD
    end = events[end_index]
    return str(end.get("terminal") or end.get("status") or NO_RECORD)


def summary(run_id: str, events: list[dict[str, Any]],
            state: dict[str, Any] | None = None, *,
            definition: dict[str, Any] | None = None,
            rows: list[dict[str, Any]] | None = None,
            now: float | None = None) -> dict[str, Any]:
    """The one row a run gets in the history list. Every time is epoch
    seconds; `duration_s` runs to `now` while the run is live."""
    import time as _time

    state = state or {}
    defn = definition if definition is not None else state.get("definition") or {}
    rows = rows if rows is not None else timeline(events, state, definition=defn)
    status = status_of(events, state)
    started_ev = next((e for e in events if _name(e) == "run_started"), None)
    finished_ev = _last(events, "run_finished")
    started_at = _num(state.get("started_at")) or _num((started_ev or {}).get("ts"))
    if not started_at:
        started_at = next((t for t in (_num(e.get("ts")) for e in events) if t), None)
    live = status not in _TERMINALS and status != NO_RECORD
    finished_at: float | None = None
    if status in _TERMINALS:
        finished_at = _num(state.get("finished_at")) or _num((finished_ev or {}).get("ts"))
    elif status == NO_RECORD:
        finished_at = max((t for t in (_num(e.get("ts")) for e in events) if t), default=None)
    end = finished_at if finished_at is not None else (
        (now if now is not None else _time.time()) if live else None)
    duration = round(max(0.0, end - started_at), 3) if (end and started_at) else None

    step_rows = _flat_steps(rows)
    done_ids = {r["step"] for r in step_rows if r.get("state") == "ok"}
    titles = {sid: str(s.get("title") or "") for sid, s in _steps_of(defn).items()}
    current: list[dict[str, str]] = []
    if live:
        seen: set[str] = set()
        for r in step_rows:
            if r.get("state") in ("running", "waiting") and r["step"] not in seen:
                seen.add(r["step"])
                current.append({"step": r["step"], "title": titles.get(r["step"], "")})
        if not current and state.get("cursor"):
            cur = str(state["cursor"])
            current.append({"step": cur, "title": titles.get(cur, "")})

    reason = str(state.get("message") or state.get("error") or "") if state else ""
    if not reason and finished_ev is not None and status in _TERMINALS:
        reason = str(finished_ev.get("message") or "")
    if not reason and status == NO_RECORD:
        reason = "the run stopped without writing how it ended"
    reopened = state.get("reopened")
    if not isinstance(reopened, int):
        reopened = sum(1 for e in events if _name(e) == "run_reopened")
    return {
        "run_id": run_id,
        "status": status,
        "by": str(state.get("by") or (started_ev or {}).get("by") or ""),
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_s": duration,
        "steps_done": len(done_ids),
        "steps_total": len(_steps_of(defn)),
        "current": current,
        "reason": reason,
        "reopened": reopened,
        "got_going": got_going(events, status),
        # `after_step` while a pause waits for the step in flight to finish
        # ("Pausing after this step"); '' otherwise.
        "pause": str(state.get("pause") or "") if live else "",
    }


# ── reading a workflow's runs off disk (the two queries) ─────────────────

def _run_ids(slug: str) -> list[str]:
    from . import runs as runlog

    d = runlog._dir("workflow", slug)
    if not d.is_dir():
        return []
    return sorted((p.stem for p in d.glob("*.jsonl")), key=runlog._run_id_ms, reverse=True)


def _events(slug: str, run_id: str) -> list[dict[str, Any]]:
    from . import runs as runlog

    return runlog._read_events("workflow", slug, run_id)


def _state(slug: str, run_id: str):
    from . import workflow_runner

    try:
        run = workflow_runner.load_run(run_id)
    except ValueError:
        return None
    if run is None or run.workflow != slug:
        return None
    return run


def list_workflow_runs(slug: str, *, limit: int = 50, before: str = "",
                       now: float | None = None) -> list[dict[str, Any]]:
    """`ext.workflow_runs`: one summary row per run id, newest first.
    `before` is a run id; only runs that started before it are listed."""
    from . import runs as runlog
    from .envelope import SLUG_RE

    if not SLUG_RE.match(slug or ""):
        from ..state.registry import HandlerError
        raise HandlerError("invalid", f"slug: {slug!r} is not a slug")
    ids = _run_ids(slug)
    if before:
        cutoff = runlog._run_id_ms(before)
        ids = [r for r in ids if runlog._run_id_ms(r) < cutoff]
    out = []
    for run_id in ids[:max(0, int(limit))]:
        run = _state(slug, run_id)
        state = run.as_dict() if run is not None else None
        defn = state.get("definition") if state else _current_definition(slug)
        out.append(summary(run_id, _events(slug, run_id), state,
                           definition=defn or {}, now=now))
    return out


def _current_definition(slug: str) -> dict[str, Any]:
    from . import workflows

    try:
        return workflows.get_workflow(slug) or {}
    except Exception:
        return {}


def get_workflow_run(slug: str, run_id: str, *, now: float | None = None) -> dict[str, Any]:
    """`ext.workflow_run`: the summary, the timeline, and the definition
    the run ran — its snapshot from the state file, or (once that is
    pruned) today's definition with `older_version: true`, since nothing
    on disk can say whether it still matches."""
    from ..state.registry import HandlerError
    from . import runs as runlog
    from . import workflow_runner

    runlog._rel("workflow", slug, run_id)        # refuses a bad slug or id by name
    if run_id not in _run_ids(slug):
        raise HandlerError("not_found", f"no run {run_id!r} for workflow:{slug}")
    events = _events(slug, run_id)
    run = _state(slug, run_id)
    if run is not None:
        state = run.as_dict()
        definition = state.get("definition") or {}
        try:
            older = workflow_runner.ran_older_version(run)
        except Exception:
            older = False
    else:
        state = None
        definition = _current_definition(slug)
        older = True
    rows = timeline(events, state, definition=definition)
    return {
        "slug": slug,
        **summary(run_id, events, state, definition=definition, rows=rows, now=now),
        "timeline": rows,
        "definition": definition,
        "older_version": older,
    }


def register(reg) -> None:
    """Wire `ext.workflow_runs` and `ext.workflow_run` into the query
    registry. Called from `verbs.register`, beside `runs.register` —
    triggers and hooks keep `ext.runs`/`ext.run` unchanged."""
    from pydantic import BaseModel

    class WorkflowRunsParams(BaseModel):
        slug: str
        limit: int = 50
        before: str = ""

    class WorkflowRunParams(BaseModel):
        slug: str
        run_id: str

    @reg.query("ext.workflow_runs", params=WorkflowRunsParams)
    def ext_workflow_runs(p: WorkflowRunsParams):
        return {"runs": list_workflow_runs(p.slug, limit=p.limit, before=p.before)}

    @reg.query("ext.workflow_run", params=WorkflowRunParams)
    def ext_workflow_run(p: WorkflowRunParams):
        return get_workflow_run(p.slug, p.run_id)
