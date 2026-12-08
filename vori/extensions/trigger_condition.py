"""Executing a trigger's condition, and the cost warning (Extensions design
§3.4.1, implementation task 37 `triggercondition`), built on task 33's
definition (`vori/extensions/triggers.py`) and task 26's probe verdicts
(`vori/extensions/integration_probe.py`).

Three condition kinds, three different costs:

| kind | how it runs | cost |
|---|---|---|
| `script` | a shell command, run synchronously here | a subprocess |
| `integration` | reads task 26's already-computed verdict | a dict lookup |
| `agent` | spawns a fresh model turn, mandate forced to `read_only` | a real model turn, every time |

`script` and `integration` resolve to a pass/fail before this call returns.
`agent` does not — a model turn is not instant, so this only *spawns* the
check (TR-7's exact word) and hands back which task is now running; nothing
ever reads that task's own outcome, which is exactly why TR-7 was narrowed
(task 3.2): `agent` is refused the moment anyone tries to *save* a trigger
carrying it (`vori/extensions/triggers.py`'s `_validate_condition`) — a
judgement belongs in the action, which is already running when the trigger
fires and can decide there whether to do anything. `_run_agent` below still
exists for a condition that reaches here some other way — a file saved
before the refusal landed, or a caller handing `run_condition` a raw dict
directly — and the wired engine (`boot.py`'s `_run_trigger_condition`)
still refuses to spawn one for real, as its own docstring explains.

## The cost warning (TR-8/TR-9)

Mechanical, never a judgement call — the formula is copied verbatim from
the design and the decisions doc, not re-derived:

    warn_cost = condition.kind == "agent" and effective_interval_s < CFG.TRIGGER_AGENT_WARN_S

`effective_interval_s` is handed in by the caller rather than recomputed
here: it is the interval *after* task 34's backoff doubling, which is
engine state this module has no business reaching into.

It carries exactly two options, both persisted in `~/.vori/triggers.json`
via `trigger_state.py` — never the vault, because a dismissal is a fact
about this trigger's running history, not part of what it is:

- **dismiss once** — the warning is acknowledged for now and shown again
  the next time the condition is checked (`dismiss_cost_warning(forever=False)`).
- **never again for this trigger** — silenced permanently
  (`dismiss_cost_warning(forever=True)`). The audit (task 39) still lists
  it — a dismissed warning is the whole reason that audit exists (PR-20).

Between those two, `cost_warning()` shows the warning **exactly once**: a
freshly-eligible trigger surfaces it on its first check, then stays quiet
on every following check (still eligible, already shown) until "dismiss
once" resets it or "never again" mutes it for good.

The offer riding along with it — fixed copy, *"I can write a script that
does this check for free"* — routes into the ordinary agent-conversation
create flow (`vori/extensions/agent_verbs.py`'s propose/accept gate, task
12). `script_offer()` only composes the fields that flow would need;
accepting the offer is somebody else's job (voice, the scratchpad), so this
module never calls `agent_verbs.create` itself and never writes a script.
"""
from __future__ import annotations

import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from ..config import CFG
from ..state.registry import HandlerError
from .. import winproc
from . import agents
from . import integration_probe
from . import triggers

# ── outcomes ─────────────────────────────────────────────────────────────

PASSED = "passed"
FAILED = "failed"
#: `agent` only — a check was spawned and has not resolved yet.
SPAWNED = "spawned"

OUTCOMES: tuple[str, ...] = (PASSED, FAILED, SPAWNED)

#: A script condition with no `timeout_s` of its own gets this. Generous —
#: a condition is meant to be cheap, but a hung process must still end.
DEFAULT_SCRIPT_TIMEOUT_S = 30


@dataclass(frozen=True)
class ConditionCheck:
    """One condition's result — what task 38's run record carries as
    `{condition_detail, condition_ms, stdout_head}`. `label` is only
    meaningful for `SPAWNED`: the queue label of the check now running."""
    outcome: str
    detail: str
    ms: float
    label: str = ""

    @property
    def passed(self) -> bool:
        return self.outcome == PASSED


# ── the one way out to the machine, for `script` ────────────────────────

@dataclass
class Runner:
    def command(self, run: str, timeout_s: int) -> "Completed":
        try:
            p = subprocess.run(run, shell=True, capture_output=True,
                               text=True, timeout=timeout_s,
                               creationflags=winproc.creationflags())
        except subprocess.TimeoutExpired:
            return Completed(timed_out=True)
        except OSError as e:
            return Completed(spawn_error=str(e))
        return Completed(rc=p.returncode, out=p.stdout or "", err=p.stderr or "")


@dataclass(frozen=True)
class Completed:
    rc: int = 0
    out: str = ""
    err: str = ""
    timed_out: bool = False
    spawn_error: str = ""


_runner = Runner()


def _R(runner: Runner | None) -> Runner:
    return runner or _runner


# ── running one condition ───────────────────────────────────────────────

class AgentSpawnUnavailable(Exception):
    """No hook to actually spawn an agent check has been wired in.

    TODO(task 34, `triggerengine`): once the scheduler exists to drive a
    trigger's tick, wire a real `spawn_agent=` here — the existing task
    queue (`vori/workers.py`'s `Manager.spawn`), called with the named
    agent's own role word so the harness-enforced `read_only` mandate check
    in `workers.py:247` applies exactly as it does for a filed task. Until
    then, `_run_agent` catches this and resolves the condition to `FAILED`
    with the same message — the three-outcome discipline `integration_probe.py`
    established: a thing this module cannot yet resolve is a failed check,
    never an uncaught exception reaching whoever is walking a trigger.
    """


def _run_script(condition: Mapping[str, Any], runner: Runner | None) -> ConditionCheck:
    run = str(condition.get("run") or "")
    timeout_s = int(condition.get("timeout_s") or DEFAULT_SCRIPT_TIMEOUT_S)
    started = time.monotonic()
    done = _R(runner).command(run, timeout_s)
    ms = (time.monotonic() - started) * 1000

    if done.timed_out:
        return ConditionCheck(FAILED, f"it did not answer within {timeout_s}s", ms)
    if done.spawn_error:
        return ConditionCheck(FAILED, f"could not run it: {done.spawn_error}", ms)
    if done.rc != 0:
        detail = (done.err or done.out or "").strip()
        return ConditionCheck(
            FAILED, f"it exited {done.rc}" + (f": {detail}" if detail else ""), ms)
    return ConditionCheck(PASSED, (done.out or "it exited 0").strip(), ms)


def _run_integration(condition: Mapping[str, Any]) -> ConditionCheck:
    """Reads task 26's already-computed verdict rather than probing again —
    a trigger checking every few minutes must not turn into a poll, which
    is exactly the thing `PROBE_REASONS` exists to rule out. This is also
    why an `integration` condition never costs anything and never warns:
    the check is a dict lookup, not a spawn."""
    slug = str(condition.get("integration") or "")
    started = time.monotonic()
    status = integration_probe.status_of(slug)
    ms = (time.monotonic() - started) * 1000
    if status["status"] == integration_probe.OK:
        return ConditionCheck(PASSED, "the last probe was ok", ms)
    reason = status["reason"] or f"the last probe was {status['status']}"
    return ConditionCheck(FAILED, reason, ms)


def _run_agent(condition: Mapping[str, Any], *,
               spawn_agent: Callable[[Mapping[str, Any], str], tuple[bool, str]] | None,
               ) -> ConditionCheck:
    """Spawns `condition.agent` as a read-only-tier check (TR-7). The
    mandate is enforced HERE, not left to the spawn hook: an agent
    authored with `mandate: code` or `tests` must never run as a
    trigger's condition, whatever it is trusted to do when filed as a
    `task` action."""
    slug = str(condition.get("agent") or "")
    started = time.monotonic()
    row = agents.get_agent(slug)
    if row is None:
        ms = (time.monotonic() - started) * 1000
        return ConditionCheck(FAILED, f"no agent:{slug}", ms)
    mandate = row.get("mandate", agents.DEFAULT_MANDATE)
    if mandate != "read_only":
        ms = (time.monotonic() - started) * 1000
        return ConditionCheck(
            FAILED,
            f"agent:{slug} has mandate {mandate!r} — a trigger condition "
            f"only ever spawns a read_only agent", ms)

    spawn = spawn_agent or _unavailable_spawn
    try:
        ok, label_or_reason = spawn(row, f"trigger condition check: {row.get('use_when', '')}")
    except AgentSpawnUnavailable as e:
        # Same three-outcome discipline as `integration_probe.py`: a
        # condition this module cannot yet resolve is FAILED, never an
        # uncaught exception blowing up whoever is walking a trigger's
        # checks — the message still says exactly why.
        ms = (time.monotonic() - started) * 1000
        return ConditionCheck(FAILED, str(e), ms)
    ms = (time.monotonic() - started) * 1000
    if not ok:
        return ConditionCheck(FAILED, label_or_reason, ms)
    return ConditionCheck(SPAWNED, "check spawned", ms, label=label_or_reason)


def _unavailable_spawn(row: Mapping[str, Any], prompt: str) -> tuple[bool, str]:
    raise AgentSpawnUnavailable(
        "no agent-condition spawn hook is wired in yet — pass spawn_agent= "
        "or wait for task 34's engine to supply one")


def run_condition(condition: Mapping[str, Any], *, runner: Runner | None = None,
                  spawn_agent: Callable[[Mapping[str, Any], str], tuple[bool, str]] | None = None,
                  ) -> ConditionCheck:
    """Execute one condition and report what happened. `condition.kind`
    must be one of `triggers.CONDITION_KINDS` — the definition module
    (task 33) already refuses anything else at save time, so a caller
    handing this a malformed condition has a bug worth raising, not
    hiding."""
    kind = condition.get("kind")
    if kind == "script":
        return _run_script(condition, runner)
    if kind == "integration":
        return _run_integration(condition)
    if kind == "agent":
        return _run_agent(condition, spawn_agent=spawn_agent)
    raise HandlerError(
        "invalid",
        f"condition.kind: {kind!r} must be one of "
        f"{', '.join(triggers.CONDITION_KINDS)}")


# ── the cost warning (TR-8/TR-9) ────────────────────────────────────────

def should_warn_cost(condition_kind: str, effective_interval_s: int) -> bool:
    """The mechanical rule, verbatim. Never a judgement call — no reading
    of what the agent condition actually does, no notion of "this one is
    fine". Only `condition.kind` and the interval."""
    return condition_kind == "agent" and effective_interval_s < CFG.TRIGGER_AGENT_WARN_S


def script_offer(trigger_slug: str, trigger_name: str) -> dict[str, Any]:
    """The fixed offer riding along with the warning. Returns the fields a
    caller hands to `agent_verbs.create(fields, accepted=False, ...)` to
    open that conversation — this module never calls it itself, and never
    generates a script."""
    return {
        "text": "I can write a script that does this check for free",
        "create_fields": {
            "name": f"{trigger_name} check script",
            "description": (
                f"Write a script that performs the same check trigger "
                f"{trigger_slug!r} currently runs as an agent, so the "
                f"trigger can use it as a `script` condition instead."),
        },
    }


def cost_warning(trigger_slug: str, condition: Mapping[str, Any],
                 effective_interval_s: int, *, trigger_name: str = "") -> dict[str, Any] | None:
    """`None` when the warning does not apply right now — the mechanical
    rule says no, or it is muted, or it was already shown and not yet
    dismissed. Otherwise the warning payload, and this call marks it shown
    (`cost_warning_shown`) so a second check a moment later does not
    re-surface it — "dismiss once" is what resets that, per TR-9.
    """
    from . import trigger_state

    kind = condition.get("kind") if isinstance(condition, Mapping) else None
    if not should_warn_cost(str(kind), effective_interval_s):
        return None

    state = trigger_state.get(trigger_slug)
    if state.get("cost_warning_muted"):
        return None
    if state.get("cost_warning_shown"):
        return None

    trigger_state.update(trigger_slug, cost_warning_shown=True)
    return {
        "message": (
            f"this trigger checks with an agent every "
            f"{effective_interval_s}s — that's a model turn on every "
            f"check"),
        "options": ["dismiss_once", "never_again"],
        "offer": script_offer(trigger_slug, trigger_name or trigger_slug),
    }


def dismiss_cost_warning(trigger_slug: str, *, forever: bool = False) -> None:
    """`forever=False` — "dismiss once": acknowledges the current warning
    and lets it show again next time it's due. `forever=True` — "never
    again for this trigger": silenced for good. Both are recorded in
    `~/.vori/triggers.json`, never the vault (see module docstring)."""
    from . import trigger_state

    if forever:
        trigger_state.update(trigger_slug, cost_warning_muted=True)
    else:
        trigger_state.update(trigger_slug, cost_warning_shown=False)
