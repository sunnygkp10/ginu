"""The shared run-record format (Extensions design, implementation task 38
`triggerrun`). Built generically now so task 65 (Workflows) reuses it
without touching this module again — everything here is keyed by `kind`
(`"trigger"`, later `"workflow"`), never hard-coded to one area.

One file per run: `~/.vori/logs/<kind>s/<slug>/<run_id>.jsonl`, written
through `vori/storage/logs.py`'s `append` (`:45`) and `tail` (`:54`) —
this module never opens a log file directly, so the path-safety and
retention rules those already enforce apply here too. `run_id =
<slug>@<started_at_ms>`, the same `<label>@<timestamp>` shape
`vori/tasks.py:102-105` uses for a task's own archive id — millisecond
resolution because a trigger's condition and a schedule tick can both
land in the same wall-clock second.

Three events, always in this order, always exactly these three names:
  - `run_started` — carries `by` (what started it: a schedule tick, a
    file-change poll, "run now").
  - `step_ok` / `step_error` — one per unit of work. A trigger fire is a
    degenerate one-step run: exactly one of these, for the condition,
    carrying `condition_detail`, `condition_ms`, `stdout_head`. A
    workflow run will emit one per step instead.
  - `run_finished` — carries `outcome` (`filed | spawned | started |
    suppressed | error`), `ref` (what it produced), `backoff_s` (set only
    when error handling backed off).

Every event's result body is capped at `MAX_BODY_BYTES` — `_cap_body`
truncates the longest string field(s) until the serialized body fits and
marks `truncated: true`, rather than letting one verbose `stdout_head`
blow out a run's file.

`ext.runs {kind, slug, limit, before}` and `ext.run {kind, slug, run_id}`
are the only way anything reads this back — the Triggers detail modal and
`RunHistory.tsx` (task 41) both go through these, never the filesystem.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from ..state.registry import HandlerError
from ..storage import logs
from ..storage import paths as storage_paths
from ..storage.schema import utcnow
from .envelope import SLUG_RE

MAX_BODY_BYTES = 4096

#: `answered` is the hook lane's addition (task 42): a hook run neither
#: files, spawns nor starts anything — it answers a question the caller was
#: holding open. The other four are unchanged.
OUTCOMES: tuple[str, ...] = ("filed", "spawned", "started", "answered",
                             "suppressed", "error")

#: A workflow run's own terminal vocabulary (`workflow_runner.py`'s
#: `DONE`/`FAILED`/`CANCELLED`) — a different axis from OUTCOMES above, not
#: a fourth kind of trigger-fire word. OUTCOMES says what a single-step
#: fire *did* (filed a task, spawned one, answered a question, ...);
#: `WORKFLOW_TERMINALS` says how a multi-step run *ended*. A workflow run
#: never files, spawns, starts, or gets suppressed by anything, and a
#: trigger fire is never "cancelled" mid-flight, so forcing one vocabulary
#: into the other's field would make a summary row lie about which kind
#: wrote it. They get separate fields instead — `_summarize`'s `outcome`
#: (OUTCOMES, or unset) and `terminal` (WORKFLOW_TERMINALS, or unset).
WORKFLOW_TERMINALS: tuple[str, ...] = ("done", "failed", "cancelled", "needs-human")

EVENT_RUN_STARTED = "run_started"
EVENT_STEP_OK = "step_ok"
EVENT_STEP_ERROR = "step_error"
EVENT_RUN_FINISHED = "run_finished"

#: The workflow lane's two extra rows (design §2.5's run-record shape, task
#: 60 `workflowcheckpoint`). They sit between `step_started` and `step_ok`
#: for one step and say the thing no other row can: how long a run stood
#: waiting for a human. `_summarize` ignores them by construction — it
#: looks for the four names above — so the run list is unaffected and the
#: detail page gets the full stream.
EVENT_CHECKPOINT_ASKED = "checkpoint_asked"
EVENT_CHECKPOINT_ANSWERED = "checkpoint_answered"

#: Generous enough that even a long workflow run's step events stay well
#: under it — `tail` reads from the end so a pathological run (a stuck
#: loop) still can't force a full-file slurp.
_READ_CAP = 2000


def _valid_kind(kind: str) -> bool:
    return bool(kind) and kind.replace("_", "").isalnum() and kind.isascii() and kind == kind.lower()


def _dir(kind: str, slug: str) -> Path:
    return storage_paths.logs() / f"{kind}s" / slug


def _rel(kind: str, slug: str, run_id: str) -> str:
    if not _valid_kind(kind):
        raise HandlerError("invalid", f"kind: {kind!r} is not a valid run kind")
    if not SLUG_RE.match(slug):
        raise HandlerError("invalid", f"slug: {slug!r} is not a slug")
    if not run_id or "/" in run_id or ".." in run_id:
        raise HandlerError("invalid", f"run_id: {run_id!r} is not valid")
    return f"{kind}s/{slug}/{run_id}.jsonl"


def new_run_id(slug: str) -> str:
    return f"{slug}@{int(time.time() * 1000)}"


def _run_id_ms(run_id: str) -> int:
    try:
        return int(run_id.rsplit("@", 1)[1])
    except (IndexError, ValueError):
        return 0


def _cap_body(body: dict[str, Any]) -> dict[str, Any]:
    """Drop `None` fields, then truncate `body` to `MAX_BODY_BYTES` when
    serialized, marking `truncated: true` — the longest string field
    shrinks first since a run result's bulk is almost always a captured
    `stdout_head`, never a short field like `outcome`."""
    out = {k: v for k, v in body.items() if v is not None}
    if len(json.dumps(out, separators=(",", ":")).encode()) <= MAX_BODY_BYTES:
        return out
    out["truncated"] = True
    str_keys = sorted((k for k, v in out.items() if isinstance(v, str)),
                       key=lambda k: -len(out[k]))
    for k in str_keys:
        while out[k] and len(json.dumps(out, separators=(",", ":")).encode()) > MAX_BODY_BYTES:
            out[k] = out[k][:max(0, len(out[k]) - 512)]
        if len(json.dumps(out, separators=(",", ":")).encode()) <= MAX_BODY_BYTES:
            break
    return out


def _append(kind: str, slug: str, run_id: str, event: dict[str, Any]) -> None:
    logs.append(_rel(kind, slug, run_id), event)


# ── writing ──────────────────────────────────────────────────────────────

def start_run(kind: str, slug: str, *, by: str) -> str:
    """Begins a run and returns its `run_id`. Always the first event
    written for a run — nothing else may create the file first."""
    run_id = new_run_id(slug)
    _append(kind, slug, run_id, {"event": EVENT_RUN_STARTED, "ts": utcnow(), "by": by})
    return run_id


def record_step(kind: str, slug: str, run_id: str, *, ok: bool,
                 condition_detail: str | None = None,
                 condition_ms: float | None = None,
                 stdout_head: str | None = None) -> None:
    """One `step_ok`/`step_error` event. A trigger fire records exactly
    one — its condition's result — between `start_run` and `finish_run`."""
    body = _cap_body({"condition_detail": condition_detail,
                       "condition_ms": condition_ms,
                       "stdout_head": stdout_head})
    event = {"event": EVENT_STEP_OK if ok else EVENT_STEP_ERROR, "ts": utcnow(), **body}
    _append(kind, slug, run_id, event)


def record_checkpoint(kind: str, slug: str, run_id: str, *, step: str,
                      ask: str | None = None,
                      options: list[str] | None = None,
                      choice: str | None = None,
                      waited_s: float | None = None) -> None:
    """One `checkpoint_asked` / `checkpoint_answered` row. Which of the two
    is decided by `choice`: an answer names one, a question does not.

    `options` is the option *labels*, not the whole option maps — the run
    record is read back by a person asking "what was I offered?", and the
    detail lines are on the definition."""
    answered = choice is not None
    body = _cap_body({"step": step, "ask": ask,
                      "options": options if not answered else None,
                      "choice": choice, "waited_s": waited_s})
    event = {"event": EVENT_CHECKPOINT_ANSWERED if answered
             else EVENT_CHECKPOINT_ASKED, "ts": utcnow(), **body}
    _append(kind, slug, run_id, event)


def finish_run(kind: str, slug: str, run_id: str, *, outcome: str,
               ref: str | None = None, backoff_s: float | None = None,
               verdict: str | None = None, waited_ms: float | None = None,
               reentrant: bool | None = None,
               change: list[dict[str, str]] | None = None) -> None:
    """`verdict`, `waited_ms`, `reentrant` and `change` are the four fields
    a hook adds to the terminal row (design §2.6) — how it answered, how
    long the caller was held, whether the depth guard refused it before any
    hook body ran, and, for the `change` verdict, what it rewrote. Every
    other kind of run leaves them unset and `_cap_body` drops them.

    `change` is a list of `{field, before, after}` rows, rendered and
    capped by the caller (`vori/hooks.py`) before it gets here — it is the
    third of the four gates on `change` (task 44), and it is the only
    lasting record that a rewrite happened at all. `_cap_body` truncates
    top-level strings and cannot reach inside a list, which is exactly why
    the capping is the caller's job and not this module's."""
    if outcome not in OUTCOMES:
        raise HandlerError(
            "invalid", f"outcome: {outcome!r} must be one of {', '.join(OUTCOMES)}")
    body = _cap_body({"outcome": outcome, "ref": ref, "backoff_s": backoff_s,
                      "verdict": verdict, "waited_ms": waited_ms,
                      "reentrant": reentrant, "change": change or None})
    event = {"event": EVENT_RUN_FINISHED, "ts": utcnow(), **body}
    _append(kind, slug, run_id, event)


def validate_workflow_terminal(terminal: str) -> str:
    """Raise unless `terminal` is one of WORKFLOW_TERMINALS. Not folded
    into `finish_run` above because a workflow run never calls it — it
    writes a richer `run_finished` row of its own (`workflow_runner.py`'s
    `_log`, driven straight off `logs.append`) — but an unrecognised word
    must still be refused by name here rather than silently stored, the
    same guarantee `finish_run` already gives OUTCOMES."""
    if terminal not in WORKFLOW_TERMINALS:
        raise HandlerError(
            "invalid",
            f"terminal: {terminal!r} must be one of {', '.join(WORKFLOW_TERMINALS)}")
    return terminal


# ── reading ──────────────────────────────────────────────────────────────

def _read_events(kind: str, slug: str, run_id: str) -> list[dict[str, Any]]:
    lines = logs.tail(_rel(kind, slug, run_id), n=_READ_CAP)
    out: list[dict[str, Any]] = []
    for ln in lines:
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out


def _event_name(e: dict[str, Any]) -> str:
    """The event-name string, whichever key holds it. `runs.py`'s own
    writers (`start_run`/`record_step`/`finish_run`) key it `event`;
    `workflow_runner.py`'s `_log` keys the same value `ev` — its richer
    stream carries more event names than the four this module defines
    (`step_started`, `run_resumed`, `checkpoint_asked`, ...), but it is
    the same underlying name, on the same physical log file this module
    reads back. Normalizing here, on read, means neither writer has to
    agree with the other's key, only their event-name *values* ever need
    to line up with EVENT_RUN_STARTED etc."""
    return str(e.get("event") or e.get("ev") or "")


def _summarize(run_id: str, events: list[dict[str, Any]]) -> dict[str, Any]:
    started = next((e for e in events if _event_name(e) == EVENT_RUN_STARTED), None)
    finished = next((e for e in events if _event_name(e) == EVENT_RUN_FINISHED), None)
    step = next((e for e in events
                 if _event_name(e) in (EVENT_STEP_OK, EVENT_STEP_ERROR)), None)
    return {
        "run_id": run_id,
        "started_at": (started or {}).get("ts"),
        "by": (started or {}).get("by"),
        "condition_ok": None if step is None else _event_name(step) == EVENT_STEP_OK,
        "outcome": (finished or {}).get("outcome"),
        # Unset for a trigger/hook run — `outcome` is its field. Set for a
        # workflow run to one of WORKFLOW_TERMINALS. Never both: the two
        # vocabularies are kept in separate fields on purpose (see
        # WORKFLOW_TERMINALS above), so a reader never has to guess which
        # one a given row means.
        "terminal": (finished or {}).get("terminal"),
        "ref": (finished or {}).get("ref"),
        "backoff_s": (finished or {}).get("backoff_s"),
        # `None` for everything that is not a hook run — the summary row is
        # one shape for both kinds and the page hides what is unset.
        "verdict": (finished or {}).get("verdict"),
        "waited_ms": (finished or {}).get("waited_ms"),
        "reentrant": (finished or {}).get("reentrant"),
        # Present on the summary row and not only in the event stream, so
        # "which of these runs rewrote something?" is answerable from the
        # run list without opening every one of them.
        "change": (finished or {}).get("change"),
        "finished": finished is not None,
    }


def list_runs(kind: str, slug: str, *, limit: int = 50,
              before: str | None = None) -> list[dict[str, Any]]:
    """Every run for `kind:slug`, newest first — one summary row per run
    file. `before`, a `run_id` cursor, excludes it and anything at or
    after it, for "load more" paging."""
    d = _dir(kind, slug)
    if not d.is_dir():
        return []
    run_ids = sorted((p.stem for p in d.glob("*.jsonl")), key=_run_id_ms, reverse=True)
    if before:
        cutoff = _run_id_ms(before)
        run_ids = [r for r in run_ids if _run_id_ms(r) < cutoff]
    return [_summarize(rid, _read_events(kind, slug, rid)) for rid in run_ids[:max(0, limit)]]


def get_run(kind: str, slug: str, run_id: str) -> dict[str, Any]:
    """The full event stream for one run, in order — what the run-history
    page (task 41) renders."""
    d = _dir(kind, slug)
    if not (d / f"{run_id}.jsonl").is_file():
        raise HandlerError("not_found", f"no run {run_id!r} for {kind}:{slug}")
    events = _read_events(kind, slug, run_id)
    return {"kind": kind, "slug": slug, "run_id": run_id, "events": events,
            **_summarize(run_id, events)}


# ── registration ─────────────────────────────────────────────────────────

def register(reg) -> None:
    """Wires `ext.runs` and `ext.run` into the query registry. Called from
    `vori/extensions/verbs.py:register()`, the same way `surface_verbs`'s
    `ext.surface_render` is."""
    from pydantic import BaseModel

    class RunsParams(BaseModel):
        kind: str
        slug: str
        limit: int = 50
        before: str = ""

    class RunParams(BaseModel):
        kind: str
        slug: str
        run_id: str

    @reg.query("ext.runs", params=RunsParams)
    def ext_runs(p: RunsParams):
        return {"runs": list_runs(p.kind, p.slug, limit=p.limit, before=p.before or None)}

    @reg.query("ext.run", params=RunParams)
    def ext_run(p: RunParams):
        return get_run(p.kind, p.slug, p.run_id)
