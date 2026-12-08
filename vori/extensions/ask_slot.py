"""The one scratchpad slot, and who gets it (Extensions design §2.11,
implementation task 60 `workflowcheckpoint`).

Two independent mechanisms in this design stop and wait for a spoken
answer: a **workflow checkpoint** (WF-6) and an **install plan's dedup
ask** (§2.8/AG-7, task 32). They share one surface — the scratchpad holds
exactly one occupant and a component push clears the others
(`vori/screen.py:308-310`) — and the `choice` component is display-only,
answered by voice or by typing. So two questions can want one slot, and
without a rule the evicted one is unanswerable, because nothing remembers
what was asked.

**The queue is delivery; the slice field is the record.** Nothing here
treats a rendered component as state. `ext_activity.awaiting` holds the
checkpoint and `ext_activity.pending_install` holds the install plan, and
both outlive any render: a browser that was never attached, a push that
failed, a restart — the question is still there afterwards.

**Precedence: a checkpoint outranks an install plan** (§2.11, §9.1
decision 5). A checkpoint has a suspended run behind it holding state and
possibly armed triggers; an install plan has written nothing and is
holding nothing. When both exist the checkpoint renders, the install plan
waits in its field, vori says which one it is holding, and when the
checkpoint resolves the install plan renders again — intact, from its own
record, never re-derived.
**Two checkpoints.** §2.11 argues they cannot collide because
`concurrency.max` defaults to 1 — which is true per workflow and says
nothing about two different workflows. So they are ordered rather than
assumed away: **oldest question first**, and the ones behind stay
suspended in their own run state files, which is already their record
(`workflow_checkpoint.open_checkpoints()`). A new checkpoint never
displaces one the user is already looking at; `awaiting.queued` says how many
are behind it, which is what the run list's "waiting on you" strip counts.
Nothing new was invented to show that state — the strip (task 68) and the
run rows read what is published here.

## Seams

| seam | filled by | default here |
|---|---|---|
| `set_renderer` | `boot.wire(show_component=…)`, the session's own component push | not delivered; the record stands and re-delivers later |
| `set_announcer` | `boot.wire(announce=…)`, the outbound queue (this module has no voice of its own) | dropped |
| `register()` | `boot.wire`'s `AREAS` line | nothing published |
| `adopt()` | `boot.start_workflows`, once the runner exists | nothing re-adopted |

Module-level setters rather than imports, for `vori/triggers.py`'s stated
reason: the modules that will fill them are being built on other branches,
and a setter cannot be guessed wrong. A missing renderer is not an error —
a question with nowhere to draw is still a question, and `deliver()` is
called again the moment there is somewhere to put it.

**Both delivery seams went unfilled while that was harmless, and stopped
being harmless the moment the `checkpoint` runner was registered** (the
prediction three paragraphs down was exactly right).
They are filled at boot now, and `scripts/test_extensions_boot.py` fails
if either is empty after `wire()` — a question that reaches neither a
screen nor the queue is a run suspended forever on something nobody was
ever asked.

## Spoken as well as drawn

`deliver()` speaks the question once, through the announcer, as well as
pushing it at the surface. Not decoration: the scratchpad is browser-only
(`screen.show_component` refuses outright when the session is audio-only),
and WF-29's claim that a checkpoint works *"on a phone, in audio only"*
is true only if something says it. `components.speak_form` is that
rendering — the same object, spoken — and the outbound queue is what
applies the gap test, mute gating and expiry to it, exactly as they apply
to everything else vori says. Once per question, tracked beside
`_delivered`: a re-render must never re-ask.

`hold_install()` is the door task 32's spoken install path knocks on; the
browser's own `InstallFlow` modal walks its collisions in-page and never
touches this slot, which is correct — it is not competing for the
scratchpad.
"""
from __future__ import annotations

import threading
from typing import Any, Callable

from .. import clock
from ..state.registry import HandlerError
from . import register_area
from . import workflow_checkpoint as checkpoint_mod

CHECKPOINT = "checkpoint"
INSTALL = "install"

_lock = threading.RLock()

#: Suspended checkpoints, oldest question first. Rebuilt from the run state
#: files by `adopt()` at startup — this list is a cache of them, never the
#: record itself.
_checkpoints: list[dict[str, Any]] = []

#: The at-most-one install plan awaiting answers, or None.
_install: dict[str, Any] | None = None

#: What is actually on the surface right now — `(kind, key)` or None. Only
#: ever an optimisation: it stops one question being re-pushed on every
#: refresh, and losing it costs a duplicate render, never an answer.
_delivered: tuple[str, str] | None = None

#: Which questions have been said out loud. Unlike `_delivered` this is
#: never cleared while the question stands: a re-render is free, a
#: re-reading of the same question over the user's afternoon is not.
_spoken: set[tuple[str, str]] = set()

_renderer: Callable[[dict[str, Any]], Any] | None = None
_announcer: Callable[[str], None] | None = None


# ── seams ────────────────────────────────────────────────────────────────

def set_renderer(fn: Callable[[dict[str, Any]], Any] | None) -> None:
    """`fn(component_obj) -> (ok, why)` — put one component on the
    scratchpad. `Session._screen_component` is the real one (the browser
    push plus the transcript stub, so a session with no browser attached
    still has the question somewhere a person can read it); a bare
    `(ok, why)` tuple is all this module reads, and anything
    else it is handed counts as delivered so a stub can never silently
    swallow a question."""
    global _renderer
    _renderer = fn


def set_announcer(fn: Callable[[str], None] | None) -> None:
    """`fn(sentence) -> None` — say one line, through the outbound queue,
    subject to its gap test and mute gating like anything else vori says.

    Two lines use it: the question that takes the slot (spoken, because a
    scratchpad is browser-only and a phone would otherwise get nothing),
    and the one sentence §2.11 requires — which question is being held
    while another has the slot."""
    global _announcer
    _announcer = fn


def _say(sentence: str) -> None:
    if _announcer is None or not sentence:
        return
    try:
        _announcer(sentence)
    except Exception:
        pass        # a question must not fail because saying so failed


def _refresh() -> None:
    from . import refresh

    try:
        refresh("ext_activity")
    except Exception:
        pass        # a slice that will not write must never lose a question


# ── the precedence rule, in one function ────────────────────────────────

def front() -> tuple[str, dict[str, Any]] | None:
    """Which question owns the slot right now — `(kind, record)` or None.

    This is the whole of §2.11: every checkpoint outranks the install
    plan, and among checkpoints the oldest question wins. It is one
    function so that precedence is a thing the code states once, rather
    than an ordering that emerges from four call sites.
    """
    with _lock:
        if _checkpoints:
            return CHECKPOINT, dict(_checkpoints[0])
        if _install is not None:
            return INSTALL, dict(_install)
        return None


def _key(kind: str, record: dict[str, Any]) -> str:
    return str(record.get("run") if kind == CHECKPOINT else record.get("ref") or "")


def _component(kind: str, record: dict[str, Any]) -> dict[str, Any]:
    if kind == CHECKPOINT:
        return checkpoint_mod.component(record)
    return install_component(record)


def install_component(ask: dict[str, Any]) -> dict[str, Any]:
    """An `install.Plan.ask()` dict as the same `choice` object the
    checkpoint uses. `key`←label and `label`←detail, mirroring
    `vori-web/src/extensions/packs/InstallFlow.tsx`: the short word is the
    handle, the sentence is what gets said, so voice hears "overwrite your
    triage agent with the incoming one" rather than "replace"."""
    options = []
    for o in ask.get("options") or []:
        if not isinstance(o, dict):
            continue
        options.append({"key": str(o.get("label") or o.get("id") or ""),
                        "id": str(o.get("id") or ""),
                        "label": str(o.get("detail") or o.get("label") or "")})
    bulk = ask.get("bulk")
    if isinstance(bulk, dict):
        options.append({"key": str(bulk.get("label") or "the rest"),
                        "id": str(bulk.get("id") or "*"),
                        "label": str(bulk.get("detail") or bulk.get("label") or "")})
    name = str(ask.get("name") or ask.get("ref") or "it")
    kind = str(ask.get("kind") or "item")
    return {"type": "choice", "title": "install",
            "question": f"{name} ({kind}) already exists — what do you want "
                        f"to do?",
            "options": options}


def deliver() -> tuple[bool, str]:
    """Put whatever is in front onto the scratchpad. Idempotent: a question
    already delivered is not pushed again. Safe to call whenever the
    surface may have changed — a browser attaching, a question resolving.

    Returns `(delivered, why)`; a false is never a failure of the question,
    only of the surface, and the record is untouched by it.
    """
    global _delivered
    with _lock:
        head = front()
        if head is None:
            _delivered = None
            return False, "nothing is waiting"
        kind, record = head
        key = (kind, _key(kind, record))
        if _delivered == key:
            return True, "already showing"
        obj = _component(kind, record)
        renderer = _renderer
    _speak_question(key, obj)
    if renderer is None:
        # Deliberately outside the lock from here: a push goes to a screen
        # and a screen can be slow, and nothing about the question needs
        # this module frozen while it happens.
        with _lock:
            _delivered = None
        return False, "no screen is wired to this session — the question is held"
    try:
        result = renderer(obj)
    except Exception as e:
        with _lock:
            _delivered = None
        return False, f"the scratchpad refused it: {e}"
    ok, why = (result if isinstance(result, tuple) and len(result) == 2
               else (True, ""))
    with _lock:
        _delivered = key if ok else None
    return bool(ok), str(why or "")


def _speak_question(key: tuple[str, str], obj: dict[str, Any]) -> None:
    """Say the question that just took the slot, once. See the module
    docstring: the scratchpad is browser-only, so on a phone this is the
    whole of the delivery, and a checkpoint nobody says is a run
    suspended on something the user was never asked."""
    from .. import components

    with _lock:
        if key in _spoken:
            return
        _spoken.add(key)
    _say(str(components.speak_form(obj) or ""))


def _forget_spoken(kind: str, key: str) -> None:
    with _lock:
        _spoken.discard((kind, key))


def _held_sentence(kind: str, record: dict[str, Any]) -> str:
    """The one line §2.11 asks for: which question is being held, and
    behind what. Said only when something is actually displaced — vori
    narrating a slot that nobody was waiting for is noise."""
    holder = front()
    if holder is None or holder[0] == kind:
        return ""
    who = str(holder[1].get("workflow") or "a workflow")
    if kind == INSTALL:
        name = str(record.get("name") or record.get("ref") or "the install")
        return (f"holding your install question about {name} — the {who} "
                f"checkpoint is in front of it; I'll come back to it")
    return ""


# ── checkpoints ──────────────────────────────────────────────────────────

def ask_checkpoint(record: dict[str, Any]) -> dict[str, Any]:
    """A run has reached a checkpoint. Persists it first (the run state
    file is the record), then queues it, then delivers whatever is in
    front — which is this one unless an older checkpoint is still
    unanswered.

    Returns the slot's state: `{position, delivered, why}`.
    """
    run_id = str(record.get("run") or "")
    if not run_id:
        raise HandlerError("invalid", "a checkpoint record names its run")
    checkpoint_mod.suspend(record)
    _log_asked(record)
    with _lock:
        existing = [c for c in _checkpoints if c.get("run") == run_id]
        if not existing:
            _checkpoints.append(dict(record))
            _checkpoints.sort(key=lambda r: float(r.get("asked_at") or 0.0))
        position = [c.get("run") for c in _checkpoints].index(run_id)
        displaced = _install is not None and position == 0
        install_rec = dict(_install) if _install else {}
    delivered, why = deliver()
    if displaced:
        _say(_held_sentence(INSTALL, install_rec))
    _refresh()
    return {"position": position, "delivered": delivered, "why": why}


def answer_checkpoint(answer: str, *, run_id: str = "") -> dict[str, Any]:
    """Answer the checkpoint in front of the user — or a named one, when
    something other than their voice is answering.
    The answer is recorded in the run state file **before** the slot moves
    on, so a crash in between costs a render and never an answer. Returns
    `{run, workflow, step, option, next, back_edge, refusal}`; `refusal` is
    non-empty when the answer routes back to a step that has already run
    `max_step_runs` times, which is the runner's cue to stop the run rather
    than go round again. The answer stands either way — the user answered.
    """
    global _delivered
    with _lock:
        if not _checkpoints:
            raise HandlerError("not_found", "nothing is waiting on you")
        if run_id:
            match = [c for c in _checkpoints if c.get("run") == run_id]
            if not match:
                raise HandlerError("not_found",
                                   f"run {run_id!r} is not on a checkpoint")
            record = dict(match[0])
        else:
            record = dict(_checkpoints[0])
    option = checkpoint_mod.resolve(record, answer)
    target = checkpoint_mod.next_step(record, option)
    stored = checkpoint_mod.record_answer(str(record["run"]), option)
    waited = max(0.0, float(stored.get("answered_at") or clock.wall())
                 - float(record.get("asked_at") or 0.0))
    refusal = _back_edge_refusal(record, target)
    _log_answered(record, option, waited)
    # Forgotten, not kept: a checkpoint's back edge ("revise, then show me
    # again") returns to the same step of the same run, so the next ask
    # carries the same key and has to be said again — it is a new question
    # about newer work.
    _forget_spoken(CHECKPOINT, str(record.get("run") or ""))
    with _lock:
        _checkpoints[:] = [c for c in _checkpoints
                           if c.get("run") != record.get("run")]
        if _delivered == (CHECKPOINT, str(record.get("run"))):
            _delivered = None
        resumed = dict(_install) if (_install and not _checkpoints) else None
    deliver()
    if resumed is not None:
        _say(f"back to your install question about "
             f"{resumed.get('name') or resumed.get('ref') or 'the pack'}")
    _refresh()
    return {"run": record.get("run"), "workflow": record.get("workflow"),
            "step": record.get("step"), "option": option, "next": target,
            "back_edge": _is_back_edge(record, target),
            "refusal": refusal, "waited_s": waited}


def cancel_checkpoint(run_id: str) -> bool:
    """The run was cancelled or advanced past its checkpoint some other
    way. Drops the record and re-delivers whatever is next."""
    global _delivered
    checkpoint_mod.clear(run_id)
    _forget_spoken(CHECKPOINT, run_id)
    with _lock:
        before = len(_checkpoints)
        _checkpoints[:] = [c for c in _checkpoints if c.get("run") != run_id]
        if _delivered == (CHECKPOINT, run_id):
            _delivered = None
        dropped = len(_checkpoints) != before
    if dropped:
        deliver()
        _refresh()
    return dropped


def _is_back_edge(record: dict[str, Any], target: str | None) -> bool:
    """Does this answer point at a step that has already run? Read from the
    run state file's own counter (task 65 writes it); with no counter yet
    the honest answer is "not known to be", not "yes"."""
    if not target:
        return False
    runs = checkpoint_mod.run_state(str(record.get("run") or "")).get("step_runs")
    return isinstance(runs, dict) and bool(runs.get(target))


def _back_edge_refusal(record: dict[str, Any], target: str | None) -> str:
    if not target:
        return ""
    from . import workflows

    state = checkpoint_mod.run_state(str(record.get("run") or ""))
    row = workflows.get_workflow(str(record.get("workflow") or ""))
    return checkpoint_mod.back_edge_refusal(
        target, state.get("step_runs"), checkpoint_mod.max_step_runs(row))


def _log_asked(record: dict[str, Any]) -> None:
    from . import runs as run_log

    try:
        run_log.record_checkpoint(
            "workflow", str(record.get("workflow") or ""),
            str(record.get("run") or ""), step=str(record.get("step") or ""),
            ask=str(record.get("ask") or ""),
            options=[str(o.get("label") or "") for o in record.get("options") or []])
    except Exception:
        pass        # bookkeeping never costs a question


def _log_answered(record: dict[str, Any], option: str, waited_s: float) -> None:
    from . import runs as run_log

    try:
        run_log.record_checkpoint(
            "workflow", str(record.get("workflow") or ""),
            str(record.get("run") or ""), step=str(record.get("step") or ""),
            choice=option, waited_s=round(waited_s, 3))
    except Exception:
        pass


# ── the install plan ─────────────────────────────────────────────────────

def hold_install(ask: dict[str, Any]) -> dict[str, Any]:
    """Task 32's dedup ask arrives here rather than at the screen, so that
    an install started while a checkpoint is open waits instead of evicting
    it. `ask` is `install.Plan.ask()`'s dict, stored as given — re-rendering
    it later must show the same question, not a re-derived one.

    Returns `{delivered, held_by, why}`.
    """
    global _install
    if not isinstance(ask, dict) or not ask.get("ref"):
        raise HandlerError("invalid",
                           "an install ask names the item it is asking about")
    record = dict(ask)
    record.setdefault("asked_at", clock.wall())
    with _lock:
        _install = record
        blocked = bool(_checkpoints)
    delivered, why = deliver()
    if blocked:
        _say(_held_sentence(INSTALL, record))
    _refresh()
    holder = front()
    return {"delivered": delivered,
            "held_by": (f"checkpoint:{holder[1].get('run')}"
                        if blocked and holder else ""),
            "why": why}


def clear_install() -> bool:
    """The install question was answered, or the install was abandoned."""
    global _install, _delivered
    with _lock:
        had = _install is not None
        _spoken.discard((INSTALL, str((_install or {}).get("ref") or "")))
        _install = None
        if _delivered is not None and _delivered[0] == INSTALL:
            _delivered = None
    if had:
        deliver()
        _refresh()
    return had


# ── restart ──────────────────────────────────────────────────────────────

def adopt() -> int:
    """Re-adopt every unanswered checkpoint from the run state files —
    §3.5.3's "`waiting` and `checkpoint` are re-adopted untouched". Called
    at startup, before anything else can take the slot. Returns how many
    were found.
    The install plan is deliberately NOT restored: it has written nothing
    and holds nothing, its bytes came from a bundle the caller still has,
    and re-asking about a pack the user may have walked away from an hour ago is
    a question out of nowhere. A checkpoint is the opposite — a live run is
    standing still until it is answered.
    """
    found = checkpoint_mod.open_checkpoints()
    with _lock:
        _checkpoints[:] = [dict(r) for r in found]
        global _delivered
        _delivered = None
    deliver()
    _refresh()
    return len(found)


# ── the slice ────────────────────────────────────────────────────────────

def awaiting() -> dict[str, Any]:
    """`ext_activity.awaiting` — the one checkpoint in front of the user, or
    `{}`. `queued` is how many other runs are waiting behind it, and
    `delivered` says whether it actually reached a surface: a question
    nobody could draw is exactly the state the "waiting on you" strip
    exists to make visible."""
    with _lock:
        if not _checkpoints:
            return {}
        head = dict(_checkpoints[0])
        head["queued"] = len(_checkpoints) - 1
        head["delivered"] = _delivered == (CHECKPOINT, str(head.get("run")))
        return head


def pending_install() -> dict[str, Any]:
    """`ext_activity.pending_install` — the install plan's ask, whether or
    not it currently has the slot. `held_by` names the checkpoint in front
    of it, which is what makes "nothing asked is silently lost" checkable
    from the outside."""
    with _lock:
        if _install is None:
            return {}
        rec = dict(_install)
        rec["delivered"] = _delivered == (INSTALL, str(rec.get("ref") or ""))
        rec["held_by"] = (f"checkpoint:{_checkpoints[0].get('run')}"
                          if _checkpoints else "")
        return rec


def view() -> dict[str, Any]:
    return {"ext_activity": {"awaiting": awaiting(),
                             "pending_install": pending_install()}}


def register() -> None:
    """Wire the slot into the activity slice. Not called at import: a
    module reaching in here for `front()` must not thereby start
    publishing."""
    register_area("ask_slot", view)


def reset_for_tests() -> None:
    global _install, _delivered, _renderer, _announcer
    with _lock:
        _checkpoints.clear()
        _spoken.clear()
        _install = None
        _delivered = None
        _renderer = None
        _announcer = None
