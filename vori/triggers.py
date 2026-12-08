"""The trigger engine — the thread that decides *when* (Extensions design
§3.4.3–§3.4.4, implementation task 34 `triggerengine`).

One class, one thread, one `threading.Event().wait(interval)` loop —
exactly the janitor's shape and for the janitor's stated reason: **not
cron, because cron complicates packaging and uninstall**
(`vori/janitor.py:11-14`). Tick defaults to 20 seconds, which is why the
honest thing for any UI to say about a schedule is "to the minute".

This is a second background beat and the exception is deliberate. The
dreamer's runner says plainly that its pass is this process's one
background beat and that anything periodic should register as a chore.
Triggers cannot: the dreamer runs on idle at minutes-to-hours granularity
and a five-minute schedule is a stated requirement. So: one extra thread,
and the audit scan still rides the dreamer.

**What this module owns.** The clock, the loop, `next_due_at`, catch-up at
startup, the startup-fires-once ordering, error back-off, the say-once
push, auto-pause, and clean shutdown. It owns the *fire path* — the single
funnel every source, condition and action goes through — and nothing else.

**What it deliberately does not own**, and how those arrive:

| seam | filled by | default here |
|---|---|---|
| `set_condition_runner` | task 37 `triggercondition` | no condition passes; a condition with no runner suppresses, never "assume it passed" |
| `set_action_runner` | task 36 `triggeraction` | records `suppressed: action runner not wired` |
| `set_source_poller` | task 35 `triggersources` (`file_change`) | never changed |
| `on_source_event_async` | task 35 `triggersources` (`task_finished`) | already live — it is an entry point, not a stub |
| `set_run_recorder` | task 38 `triggerrun` | dropped |

All four are now filled at boot, by `vori/extensions/boot.py`'s
`_wire_trigger_seams` — one adapter each, and the three decisions each
adapter had to make (where chain depth comes from, which pool a fired task
uses, which runner a script condition gets) are written out there. The
defaults above are still the truth for anything that drives this class by
hand: a test, a CLI pass, a process that never called `wire()`.

The chain-depth counter and `CFG.TRIGGER_CHAIN_MAX` are task 36's, inside
the action runner where the task actually gets filed — not here. This
module hands `reason` down and reads an outcome back, and a
`suppressed: chain depth` refusal arrives as an ordinary outcome.

The `set_*` seams are module-level registration functions rather than
imports of the modules that will provide them, for one reason: tasks
35–38 are being built on parallel branches right now, and a `from
.extensions import trigger_action` here would either guess a module name
wrong or make this file the thing that has to change when they land. A
setter cannot be guessed wrong, and each of those tasks calls its own
from its own `register()`.
**Why a stub action records `suppressed` rather than raising.** An
unwired action that raised would look to the rest of this module exactly
like a broken user script: interval doubling, a red mark, a spoken
apology, and auto-pause after twenty ticks — vori telling the user their trigger
is broken when the truth is that a build lane has not merged yet. A
suppressed outcome is honest, visible in the run record, and costs the
user nothing.

## One-shot (`at`) triggers

An `at` source fires once, when the wall clock passes its time, and then
never again. **The engine spends it, not the action** — before the action
runs, `spent` (`trigger_state.py`) is written with outcome `firing`, so a
crash mid-fire leaves it spent rather than due: at most once, never twice.
The outcome is filled in afterwards. An action that *raises* is the one
exception — the claim is lifted and TR-12's ordinary back-off retries it,
because a raise means the thing did not happen. Every attempt, first or
retry, is bounded by the same rule: it may be at most `grace_s` (default
fifteen minutes) late, or any amount late with `catch_up: true`. Past that
it is spent as `missed`, the reason is put on the run record and said once.
`spent.for` names the `at` string it was spent for, so editing the time
re-arms it and nothing else does.

## Clocks

`next_due_at` and `last_fired_at` are written to `~/.vori/triggers.json`
and survive a restart, so they are **timestamps** and use `clock.wall()`
(`vori/clock.py`'s rule: if the number still means the same thing after a
restart it is a timestamp). The tick's own waiting is a duration and is
`threading.Event.wait`'s business. Tests inject both — a fake `now` and a
fake sleeper — so several simulated hours pass in milliseconds.

## Back-off, and the one thing said out loud

A check that errors doubles its interval, capped at one hour, and a
success resets it. That much is TR-12 verbatim. The judgement call this
module had to make is what "says so once … so a second error under
back-off coalesces" means when the interval doubles a dozen times on the
way to the cap. Announcing each doubling would be twelve lines about one
broken trigger, which is the exact spamming TR-12 forbids. So a back-off
*window* is the whole failing streak, not one doubling: vori says it once
when the streak opens, stays quiet however long it runs, and speaks a
second and last time only if the streak reaches auto-pause — because
"I've stopped trying" is a genuinely new fact, not a repeat. Recovery is
silent and clears the mark.

The "said it" marker is process-local rather than a seventh field in
`triggers.json`. That is deliberate: after a restart, a trigger that is
still failing is worth one line again, and a persisted flag would make
vori swallow it forever.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Callable

from . import clock
from .config import CFG
from .extensions import last_used
from .extensions import trigger_state

#: The five sources, mirroring `extensions/triggers.py:SOURCE_KINDS`.
#: `schedule`, `at` and `file_change` are driven by this thread's clock;
#: `startup` fires once per process and `task_finished` arrives from
#: outside via `on_source_event`.
CLOCKED_SOURCES = ("schedule", "at", "file_change")


class ConditionUnavailable(Exception):
    """The condition runner could not evaluate this condition at all —
    not "the answer was no", and not "the check broke".
    The distinction is the same one the unwired-action stub makes at the
    bottom of this docstring, and for the same reason. A raise out of the
    condition runner is the *error* path: interval doubling, a red mark, a
    spoken apology, auto-pause after twenty. That is right for a user's
    script that exits non-zero for a bad reason, and wrong for a condition
    kind vori has chosen not to run at all — telling them their trigger is
    broken when the truth is that vori declined. So this one exception is
    read as `suppressed` with its message as the reason: no back-off, no
    mark, nothing said, and the "why" on the run record where the audit
    can find it.

    `vori/extensions/trigger_condition.py`'s `AgentSpawnUnavailable` is
    the same shape one layer down, and the boot adapter is the thing that
    keeps them consistent.
    """


# ── the fire result ──────────────────────────────────────────────────────

@dataclass
class Fire:
    """What one pass over one trigger did. Returned from `tick()` so a
    caller (and the test) can see the decision without reading the log."""
    slug: str
    outcome: str            # filed | spawned | started | suppressed | skipped | error
    detail: str = ""
    backoff_s: float = 0.0
    ref: str = ""


# ── the seams tasks 35–38 fill ───────────────────────────────────────────

#: `fn(trigger: dict) -> bool` — run the trigger's `condition` and say
#: whether the action should happen. Raising means the check *errored*,
#: which is the back-off path; returning False means the check ran and the
#: answer was no, which is not an error and resets the streak.
_condition_runner: Callable[[dict[str, Any]], bool] | None = None

#: `fn(trigger: dict, *, reason: str) -> dict` — carry out the trigger's
#: `action`. Returns at least `{"outcome": ..., "ref": ...}`.
_action_runner: Callable[..., dict[str, Any]] | None = None

#: `fn(trigger: dict, state: dict) -> tuple[bool, dict]` — has the
#: `file_change` target moved, and what runtime state should be recorded
#: (`last_seen_commit`). Called at the trigger's own `poll_s`, never
#: faster.
_source_poller: Callable[..., tuple[bool, dict[str, Any]]] | None = None

#: `fn(event: str, slug: str, payload: dict) -> None` — one row of the
#: shared run record (`run_started`, `step_ok`, `step_error`,
#: `run_finished`).
_run_recorder: Callable[..., None] | None = None


# ── system triggers: a callback, not a verb (task 51 `updatecheck`) ──────
#
# The four seams above are for a *user's* trigger — its condition and
# action are data the vault holds, so `_action_runner` has to be a generic
# dispatcher (`ext <verb>`, a task, a workflow). A system-owned periodic
# job — update-check is the first — has nothing to dispatch: it is one
# Python function an internal subsystem already has a handle on, and
# forcing it through the verb grammar so `_action_runner` can call it back
# would mean inventing a fake verb nobody types. So a system trigger's
# `action` on disk is still a real, validating `call` (so `ext show
# trigger:<slug>` and the UI read something sensible) but the engine never
# actually dispatches it: a slug registered here is answered directly,
# before `condition`/`action` are even looked at.
#
# `owner` exists so two subsystems cannot silently steal each other's slug
# — the same spirit as `runtime.claim`'s double-claim refusal, sized down
# because there is no pen here, just a dict.
_system_callbacks: dict[str, tuple[Callable[[], Any], str]] = {}
_system_lock = threading.Lock()


def register_system_trigger(slug: str, *, schedule: float,
                            callback: Callable[[], Any], owner: str,
                            locked: bool = True, seed: bool = True,
                            verb: str | None = None) -> str | None:
    """Wire a system-owned periodic job into the one clock every trigger
    shares, rather than it inventing its own thread — the module docstring
    already explains why a second background beat is not free.

    Returns the vault-relative path of the definition actually written —
    `None` when `seed` was false or the file already existed — so a
    caller whose item can be deleted (a `locked=False` one) can commit it
    right away rather than leaving it untracked in git.

    When `seed` is true, ensures `extensions/triggers/<slug>.yaml` exists
    (`enabled: true`, a `schedule` source at `schedule` seconds with
    `catch_up: true`, `system: locked`) so the item is real: visible to
    `ext list`/`ext show` and counted. Never overwrites a file that
    already exists, so a second call after a restart is a no-op on disk
    and `schedule` only takes effect the first time this slug is ever
    registered.

    `locked` (default `True`) is `delete_trigger`'s system lock — "the
    vault holds every built-in, nothing is special-cased in code", the
    same rule task 10 set for the six system agents, and its item is
    undeletable. `locked=False` is for a caller that wants the opposite:
    a trigger the user is meant to see, disable and **delete** — a fact
    only `system: false` carries — while still telling it apart from a
    user-authored one via its `source.kind: "vori"` provenance
    (`update_check`'s task 3.1 use).

    `seed=False` skips the on-disk write entirely, for a caller with its
    own durable seed-once marker that must survive the trigger being
    deleted: `ensure_system_trigger`'s own idempotency test is "no file
    yet", which is exactly wrong once the item can legitimately be gone
    for good — a caller in that position decides `seed` for itself rather
    than let a missing file read as "never seeded".

    `callback()` is called with no arguments when the trigger fires, and
    its return value — a dict with at least `outcome`, or `None` — becomes
    the `Fire` the same way `_action_runner`'s does. Raising is the error
    path: TR-12's doubling back-off, one-hour cap and the once-per-streak
    red mark apply exactly as they do to any other trigger, because that
    is `_error`'s job and this does not duplicate it.

    `verb` is what the seeded definition's `action.call` says, and it is
    **never dispatched** — a slug registered here is answered by its
    callback before `condition`/`action` are looked at. It exists so
    `ext show trigger:<slug>` and the Triggers list read something true
    about what the job does. It defaults to the extension update-check's
    verb, which was the only caller when this hook was written; a second
    system trigger that let it default would advertise somebody else's
    work as its own.

    Idempotent for the same `owner`; a different `owner` naming a slug
    already claimed here raises, naming both.
    """
    with _system_lock:
        existing = _system_callbacks.get(slug)
        if existing is not None and existing[1] != owner:
            raise RuntimeError(
                f"trigger:{slug} is already a system trigger owned by "
                f"{existing[1]!r}, not {owner!r}")
        _system_callbacks[slug] = (callback, owner)
    if not seed:
        return None
    return _ensure_system_trigger_def(slug, schedule=schedule, locked=locked,
                                      verb=verb)


def unregister_system_trigger(slug: str) -> None:
    """Drop a registration. Mostly for tests wanting a clean slate between
    runs; a real process registers once and never calls this."""
    with _system_lock:
        _system_callbacks.pop(slug, None)


def _ensure_system_trigger_def(slug: str, *, schedule: float,
                               locked: bool = True,
                               verb: str | None = None) -> str | None:
    from .extensions import triggers as trigger_defs

    return trigger_defs.ensure_system_trigger({
        "slug": slug,
        "name": slug.replace("-", " "),
        "trigger_source": {"kind": "schedule", "interval_s": int(schedule),
                           "catch_up": True},
        "action": {"kind": "call",
                   "verb": verb or "ext extensions check-updates"},
    }, locked=locked)


def set_condition_runner(fn: Callable[[dict[str, Any]], bool] | None) -> None:
    """Wired at boot by `extensions/boot.py:_wire_trigger_seams`, onto
    `extensions/trigger_condition.run_condition`. Raising
    `ConditionUnavailable` is the "vori declined to run this kind" answer;
    any other raise is the error path."""
    global _condition_runner
    _condition_runner = fn


def set_action_runner(fn: Callable[..., dict[str, Any]] | None) -> None:
    """Wired at boot by `extensions/boot.py:_wire_trigger_seams`, onto
    `extensions/trigger_action.run_action`. The chain-depth counter and
    `CFG.TRIGGER_CHAIN_MAX` are that module's, not this one's — the engine
    passes `reason` and `payload` through and reads back whatever outcome
    it is given."""
    global _action_runner
    _action_runner = fn


def set_source_poller(fn: Callable[..., tuple[bool, dict[str, Any]]] | None) -> None:
    """Wired at boot by `extensions/boot.py:_wire_trigger_seams`, onto
    `extensions/trigger_sources.file_change_since`, for the `file_change`
    half. The `task_finished` half does not need a seam — `trigger_sources`
    calls `on_source_event_async` directly, because it is the half that
    knows which definitions a given record actually matched."""
    global _source_poller
    _source_poller = fn


def set_run_recorder(fn: Callable[..., None] | None) -> None:
    """Wired at boot by `extensions/boot.py:_wire_trigger_seams`, onto
    `extensions/runs.py`."""
    global _run_recorder
    _run_recorder = fn


# ── the tick, shared (task 65 `workflowrunner`) ──────────────────────────
#
# The workflow runner has no clock of its own — the design's line is that
# it *subscribes to Triggers' tick*, and the whole reason this module
# exists as a second background beat rather than a third is that a beat is
# not free. A listener is called at the end of every pass, on the engine's
# own thread, and is expected to return immediately: a listener that did
# real work would delay the next tick for every trigger. The runner's
# listener only sets an Event that its own thread is waiting on.

_tick_listeners: list[Callable[[], None]] = []


def subscribe_tick(fn: Callable[[], None]) -> None:
    """Call `fn()` after every tick. Idempotent for the same callable, so
    a re-registration after a restart cannot double the beat."""
    if fn not in _tick_listeners:
        _tick_listeners.append(fn)


def unsubscribe_tick(fn: Callable[[], None]) -> None:
    if fn in _tick_listeners:
        _tick_listeners.remove(fn)


def _notify_tick() -> None:
    for fn in list(_tick_listeners):
        try:
            fn()
        except Exception as e:
            # A listener's problem is never a trigger's problem.
            _record("engine_error", "", detail=f"tick listener: {e!r}")


def _record(event: str, slug: str, **payload: Any) -> None:
    if _run_recorder is None:
        return
    try:
        _run_recorder(event, slug, payload)
    except Exception:
        # A trigger must not fail because its own bookkeeping failed.
        pass


# ── the engine ───────────────────────────────────────────────────────────

class TriggerEngine:
    """Periodic, quiet, and the only clock any extension gets.

    `now` and `sleeper` are injected so the whole of this class is
    testable without waiting: `sleeper` is anything with `.wait(timeout)
    -> bool` and `.set()`, which is exactly `threading.Event`'s shape.
    """

    def __init__(
        self,
        *,
        now: Callable[[], float] = clock.wall,
        sleeper: Any | None = None,
        outbound: Any | None = None,
        list_triggers: Callable[[], list[dict[str, Any]]] | None = None,
        tick_s: float | None = None,
    ) -> None:
        self._now = now
        self._sleeper = sleeper if sleeper is not None else threading.Event()
        self._outbound = outbound
        self._list = list_triggers or _default_list_triggers
        self._tick_s = tick_s
        # Two locks, and the split is load-bearing. `_lock` serialises the
        # fire path, and a fire is only as fast as whatever action it runs
        # — filing a task, calling a verb, waiting on a probe. `stop()`
        # must not queue behind that: a shutdown that blocks until a slow
        # trigger finishes is a shutdown that looks hung. So lifecycle
        # takes its own, uncontended lock.
        self._lock = threading.RLock()
        self._life = threading.Lock()
        self._thread: threading.Thread | None = None
        # Set here as well as in `start()`, so an engine driven by hand —
        # a test, a one-shot CLI pass — measures the resume-line grace
        # window from when it was built rather than from the epoch, which
        # would let every startup trigger fire on the first tick.
        self._started_at = self._now()
        self._startup_done = False
        # `startup` triggers wait for the resume line so a greeting is
        # never competing with a trigger's report (§3.4.3).
        self._resume_seen = False
        self._startup_fired: set[str] = set()
        # Which failing triggers have already had their one line said,
        # this process, and which have had the second and last one. See
        # the module docstring on why neither is persisted.
        self._announced: set[str] = set()
        self._paused_announced: set[str] = set()

    # -- lifecycle --------------------------------------------------------

    def start(self) -> None:
        with self._life:
            if self._thread is not None:
                return
            self._started_at = self._now()
            self._thread = threading.Thread(
                target=self._loop, daemon=True, name="triggers")
            self._thread.start()

    def stop(self, *, timeout: float = 5.0) -> None:
        """Clean shutdown: wake the loop and join it. Idempotent."""
        self._sleeper.set()
        with self._life:
            thread = self._thread
            self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout)

    def alive(self) -> bool:
        t = self._thread
        return bool(t is not None and t.is_alive())

    def resume_line_spoken(self) -> None:
        """The session calls this once the resume line has been said.
        Until then no `startup` trigger fires."""
        self._resume_seen = True

    def _loop(self) -> None:
        try:
            self.startup_pass()
        except Exception as e:
            # A bad startup pass must not take the beat down with it —
            # one broken catch-up would otherwise mean no trigger fires
            # again until the next restart.
            _record("engine_error", "", detail=f"startup pass: {e!r}")
        while not self._sleeper.wait(self.tick_interval()):
            try:
                self.tick()
            except Exception as e:  # a bad tick must not kill the beat
                _record("engine_error", "", detail=repr(e))

    def tick_interval(self) -> float:
        return float(self._tick_s if self._tick_s is not None else CFG.TRIGGER_TICK_S)

    # -- the passes -------------------------------------------------------

    def startup_pass(self) -> list[Fire]:
        """Once per process, before the first wait. Seeds `next_due_at`
        for anything that has never run, decides each schedule's missed
        window by its own `catch_up`, and fires the catch-up ones."""
        with self._lock:
            if self._startup_done:
                return []
            self._startup_done = True
            now = self._now()
            fires: list[Fire] = []
            self._settle_interrupted_at()
            for trig in self._live_triggers():
                # Guarded per trigger for the reason `tick()` is: one
                # unreadable definition must cost its own catch-up and not
                # everybody else's.
                try:
                    src = trig.get("trigger_source") or {}
                    if src.get("kind") == "at":
                        # Due while vori was off: fire now if inside the
                        # grace (or `catch_up`), else spend it as missed.
                        fire = self._tick_at(trig, now, reason="catch_up")
                        if fire is not None:
                            fires.append(fire)
                        continue
                    if src.get("kind") != "schedule":
                        continue
                    slug = str(trig.get("slug"))
                    st = trigger_state.get(slug)
                    due = st.get("next_due_at")
                    interval = self._interval_for(trig, st)
                    if not isinstance(due, (int, float)):
                        # Never run. A brand-new schedule waits out one
                        # full interval rather than firing the moment it
                        # is saved.
                        trigger_state.update(slug, next_due_at=now + interval,
                                             current_interval_s=interval)
                        continue
                    if due > now:
                        continue
                    # The window was missed while vori was off.
                    if bool(src.get("catch_up")):
                        fires.append(self._fire(trig, reason="catch_up", now=now))
                    else:
                        trigger_state.update(slug, next_due_at=now + interval)
                except Exception as e:
                    _record("engine_error", str(trig.get("slug") or ""),
                            detail=f"startup pass: {e!r}")
            return fires

    def tick(self) -> list[Fire]:
        """One pass over every live trigger. Safe to call directly — the
        loop is nothing but this plus a wait."""
        with self._lock:
            now = self._now()
            fires: list[Fire] = []
            for trig in self._live_triggers():
                # Per trigger, not per pass. `_fire` already turns a broken
                # condition or action into an ordinary error outcome, but
                # everything *around* it — reading a malformed
                # `interval_s`, a `trigger_source` that is not a mapping —
                # would otherwise abort the whole pass, and the triggers
                # after the bad one in the list would silently never run.
                # One bad definition costs its own trigger and nothing
                # else; the beat's own guard in `_loop` is the backstop,
                # not the first line of defence.
                try:
                    src = trig.get("trigger_source") or {}
                    kind = src.get("kind")
                    if kind == "schedule":
                        fire = self._tick_schedule(trig, now)
                    elif kind == "at":
                        fire = self._tick_at(trig, now, reason="at")
                    elif kind == "file_change":
                        fire = self._tick_file_change(trig, now)
                    elif kind == "startup":
                        fire = self._tick_startup(trig, now)
                    else:
                        fire = None  # task_finished arrives via on_source_event
                except Exception as e:
                    slug = str(trig.get("slug") or "")
                    _record("engine_error", slug, detail=repr(e))
                    fire = Fire(slug, "error", f"broken definition: {e}")
                if fire is not None:
                    fires.append(fire)
        # Outside the fire lock: a listener must not be able to deadlock
        # against anything the pass just did (task 65 `workflowrunner`).
        _notify_tick()
        return fires

    def on_source_event(self, kind: str, payload: dict[str, Any] | None = None,
                        *, slugs: "list[str] | set[str] | None" = None) -> list[Fire]:
        """Task 35's entry point for a source that is *not* on the clock —
        `task_finished`, driven from `Session._on_worker_event`. Every
        trigger whose `trigger_source.kind` matches goes through the same
        fire path as a schedule, which is the point: condition, action,
        back-off and run record are written once, here.

        `slugs` narrows that set, and exists because this class matches on
        `kind` alone while a `task_finished` definition also filters on
        `states`, `label`, `role` and `project`. Those live in
        `extensions/trigger_sources.py` — the module that sees the finished
        `TaskRecord` — so it does the matching and hands the matched set
        down rather than this class growing a second copy of the rules.
        `None` means "every trigger of this kind", which is what a test
        driving the engine by hand wants.

        **This blocks for as long as the matching triggers take** — it
        holds the fire lock and runs their conditions and actions inline.
        That is right for a test and wrong for `_on_worker_event`, which
        is the session's own worker-news funnel and must not wait on
        somebody's slow probe. Call `on_source_event_async` from there."""
        with self._lock:
            now = self._now()
            fires = []
            for trig in self._matching(kind, slugs):
                fires.append(self._fire(trig, reason=kind, now=now,
                                        payload=payload or {}))
            return fires

    def on_source_event_async(self, kind: str,
                              payload: dict[str, Any] | None = None,
                              *, slugs: "list[str] | set[str] | None" = None) -> None:
        """`on_source_event` on a one-shot thread, for callers on a hot
        path. Returns immediately and always; a trigger firing is never
        allowed to slow down the thing that noticed it should fire.

        A thread per event rather than a queue because these are rare —
        a worker finishing, not a frame of audio — and a queue would need
        a drain thread, which is the second background beat this design
        went to some length to avoid having a third of."""
        if not self._matching(kind, slugs):
            return  # the common case: nothing is watching, so cost nothing
        threading.Thread(
            target=lambda: self._quiet_source_event(kind, payload, slugs),
            daemon=True, name=f"trigger-{kind}").start()

    def _matching(self, kind: str,
                  slugs: "list[str] | set[str] | None") -> list[dict[str, Any]]:
        want = None if slugs is None else {str(s) for s in slugs}
        return [t for t in self._live_triggers()
                if (t.get("trigger_source") or {}).get("kind") == kind
                and (want is None or str(t.get("slug")) in want)]

    def _quiet_source_event(self, kind: str, payload: dict[str, Any] | None,
                            slugs: "list[str] | set[str] | None" = None) -> None:
        try:
            self.on_source_event(kind, payload, slugs=slugs)
        except Exception as e:
            _record("engine_error", "", detail=f"{kind}: {e!r}")

    # -- per-source tick decisions ---------------------------------------

    def _tick_schedule(self, trig: dict[str, Any], now: float) -> Fire | None:
        slug = str(trig.get("slug"))
        st = trigger_state.get(slug)
        due = st.get("next_due_at")
        interval = self._interval_for(trig, st)
        if not isinstance(due, (int, float)):
            trigger_state.update(slug, next_due_at=now + interval,
                                 current_interval_s=interval)
            return None
        if due > now:
            return None
        return self._fire(trig, reason="schedule", now=now)

    def _tick_at(self, trig: dict[str, Any], now: float, *,
                 reason: str) -> Fire | None:
        """One decision about a one-shot: not yet, fire, or missed. See the
        module docstring's "One-shot" section for the whole contract."""
        from .extensions.triggers import at_grace_s, parse_at

        slug = str(trig.get("slug"))
        src = trig.get("trigger_source") or {}
        at = str(src.get("at") or "")
        st = trigger_state.get(slug)
        if _spent_record(trig, st) is not None:
            return None
        due = parse_at(at)
        if due is None:
            # Validated at save, so only a hand-edit gets here. Spent for
            # this exact string, so fixing the time re-arms it, and never
            # an error streak ticking every twenty seconds about it.
            return self._miss(trig, now, f"{at!r} is not a readable time with "
                                         f"a UTC offset, so it was never fired")
        if now < due:
            return None
        # The grace before the back-off wait, so a one-shot that has run
        # out of time reads `missed` when it does, not at its next retry.
        late = now - due
        if src.get("catch_up") is not True and late > at_grace_s(src):
            why = (f"due at {at} but Ginu only got to it {_fmt_late(late)} "
                   f"late — past the {_fmt_late(at_grace_s(src))} grace, so "
                   f"it was not fired")
            if st.get("consecutive_errors"):
                why += (f" (gave up after {int(st['consecutive_errors'])} "
                        f"failed attempts)")
            return self._miss(trig, now, why)
        retry_at = st.get("next_due_at")
        if (int(st.get("consecutive_errors") or 0) > 0
                and isinstance(retry_at, (int, float)) and retry_at > now):
            return None             # backing off after a failed attempt
        # The claim, before the action: a crash between here and the
        # outcome below leaves it spent, never due again.
        trigger_state.update(slug, spent={"for": at, "at": now,
                                          "outcome": "firing", "detail": ""})
        fire = self._fire(trig, reason=reason, now=now)
        if fire.outcome == "error":
            # It raised, so it did not happen — lift the claim and let the
            # back-off `_error` just scheduled try again, inside the grace.
            trigger_state.update(slug, spent=None)
        else:
            trigger_state.update(slug, spent={
                "for": at, "at": now, "outcome": fire.outcome,
                "detail": fire.detail or fire.ref})
        return fire

    def _miss(self, trig: dict[str, Any], now: float, why: str) -> Fire:
        """Spend a one-shot without firing it, with the reason on the run
        record (as `suppressed`, `runs.py`'s word for "deliberately did not
        act") and said once — a one-off that silently never happened is the
        one failure the user cannot notice by themselves."""
        slug = str(trig.get("slug"))
        at = str((trig.get("trigger_source") or {}).get("at") or "")
        trigger_state.update(slug, spent={"for": at, "at": now,
                                          "outcome": "missed", "detail": why})
        _record("run_started", slug, by="at")
        _record("run_finished", slug, outcome="suppressed", ref=f"missed: {why}")
        self._say(trig, f"{_label(trig)} was missed — {why}.")
        return Fire(slug, "missed", why)

    def _settle_interrupted_at(self) -> None:
        """A claim still reading `firing` at startup means the last process
        died mid-fire. It stays spent — whether the action happened is
        unknowable, and firing twice is the one thing this source promises
        never to do — but the record should say so rather than "firing"
        forever."""
        for trig in self._list():
            try:
                rec = _spent_record(trig, trigger_state.get(str(trig.get("slug"))))
                if rec is not None and rec.get("outcome") == "firing":
                    trigger_state.update(str(trig.get("slug")), spent={
                        **rec, "outcome": "interrupted",
                        "detail": "Ginu stopped while this was firing; not "
                                  "re-run, so it cannot fire twice"})
            except Exception as e:
                _record("engine_error", str(trig.get("slug") or ""),
                        detail=f"startup pass: {e!r}")

    def _tick_file_change(self, trig: dict[str, Any], now: float) -> Fire | None:
        slug = str(trig.get("slug"))
        st = trigger_state.get(slug)
        due = st.get("next_due_at")
        poll = self._interval_for(trig, st)
        if not isinstance(due, (int, float)):
            # Polled straight away rather than one poll_s out, which is
            # where this differs from a schedule and deliberately so. A
            # schedule's contract is "every N", so a brand-new one waits
            # out its first N. A file_change's contract is "when it
            # changes", and a commit that landed while vori was off is
            # still a change — `last_seen_commit` is what tells them
            # apart, and only a poll reads it. A never-seen target reads
            # as unchanged on this first pass and records its baseline.
            trigger_state.update(slug, current_interval_s=poll)
        elif due > now:
            return None
        if _source_poller is None:
            # TODO(task 35 `triggersources`): until the poller is
            # registered there is nothing that can say whether the target
            # moved. Reschedule quietly rather than reporting a failure
            # the user did not cause.
            trigger_state.update(slug, next_due_at=now + poll)
            return None
        try:
            changed, new_state = _source_poller(trig, st)
        except Exception as e:
            return self._error(trig, now, f"poll failed: {e}")
        if not changed:
            trigger_state.update(slug, next_due_at=now + poll, **new_state)
            self._recovered(slug)
            return None
        if new_state:
            trigger_state.update(slug, **new_state)
        return self._fire(trig, reason="file_change", now=now)

    def _tick_startup(self, trig: dict[str, Any], now: float) -> Fire | None:
        slug = str(trig.get("slug"))
        if slug in self._startup_fired:
            return None
        if not self._resume_ready(now):
            return None
        self._startup_fired.add(slug)
        return self._fire(trig, reason="startup", now=now)

    def _resume_ready(self, now: float) -> bool:
        """`startup` waits for the resume line. The grace window is the
        headless case: a run with no voice (a test, a CLI, a session that
        never speaks a greeting) would otherwise hold every startup
        trigger forever waiting for a line nobody is going to say."""
        if self._resume_seen:
            return True
        return (now - self._started_at) >= CFG.TRIGGER_STARTUP_GRACE_S

    # -- the fire path ----------------------------------------------------

    def _fire(self, trig: dict[str, Any], *, reason: str, now: float,
              payload: dict[str, Any] | None = None) -> Fire:
        """Condition, then action, then bookkeeping — the single funnel."""
        slug = str(trig.get("slug"))
        _record("run_started", slug, by=reason)

        with _system_lock:
            system = _system_callbacks.get(slug)
        if system is not None:
            callback, _owner = system
            try:
                result = callback() or {}
            except Exception as e:
                _record("run_finished", slug, outcome="error", detail=repr(e))
                return self._error(trig, now, f"action failed: {e}")
            outcome = str(result.get("outcome") or "started")
            ref = str(result.get("ref") or "")
            _record("run_finished", slug, outcome=outcome, ref=ref)
            self._recovered(slug)
            trigger_state.update(slug, last_fired_at=now)
            last_used.touch("trigger", slug, now=now)
            return self._settle(trig, now, Fire(slug, outcome,
                                                str(result.get("detail") or ""), ref=ref))

        condition = trig.get("condition")
        if condition:
            if _condition_runner is None:
                # TODO(task 37 `triggercondition`): registering the runner
                # is all this needs. Refusing to fire is the safe half of
                # the trade — an unevaluated condition must never be read
                # as "it passed".
                _record("step_error", slug, condition_detail="no runner")
                return self._settle(trig, now, Fire(
                    slug, "suppressed",
                    "condition runner not wired yet (task 37)"))
            try:
                passed = bool(_condition_runner(trig))
            except ConditionUnavailable as e:
                # vori declined to evaluate this kind at all. Not a broken
                # trigger and not an answer — see the exception's own
                # docstring. Suppressed, with the reason on the record and
                # in the `ref` the run history renders, because the engine
                # forwards `ref` and drops `detail` for action results and
                # the reason must survive either way.
                _record("run_finished", slug, outcome="suppressed", ref=str(e))
                self._recovered(slug)
                return self._settle(trig, now,
                                    Fire(slug, "suppressed", str(e), ref=str(e)))
            except Exception as e:
                _record("step_error", slug, condition_detail=repr(e))
                return self._error(trig, now, f"condition failed: {e}")
            _record("step_ok", slug, condition_detail=str(passed))
            if not passed:
                # The check ran and said no. Not an error: the streak
                # resets, the schedule moves on.
                self._recovered(slug)
                return self._settle(trig, now, Fire(slug, "skipped",
                                                    "condition did not pass"))

        if _action_runner is None:
            _record("run_finished", slug, outcome="suppressed",
                    detail="action runner not wired")
            self._recovered(slug)
            return self._settle(trig, now, Fire(
                slug, "suppressed", "action runner not wired yet (task 36)"))

        try:
            result = _action_runner(trig, reason=reason, payload=payload or {}) or {}
        except Exception as e:
            _record("run_finished", slug, outcome="error", detail=repr(e))
            return self._error(trig, now, f"action failed: {e}")

        outcome = str(result.get("outcome") or "started")
        ref = str(result.get("ref") or "")
        _record("run_finished", slug, outcome=outcome, ref=ref)
        self._recovered(slug)
        trigger_state.update(slug, last_fired_at=now)
        last_used.touch("trigger", slug, now=now)
        return self._settle(trig, now, Fire(slug, outcome,
                                            str(result.get("detail") or ""), ref=ref))

    def _settle(self, trig: dict[str, Any], now: float, fire: Fire) -> Fire:
        """A successful pass, whatever its outcome: put the next due time
        one healthy interval out."""
        interval = self._healthy_interval(trig)
        if interval:
            trigger_state.update(str(trig.get("slug")), next_due_at=now + interval)
        return fire

    # -- failure ----------------------------------------------------------

    def _error(self, trig: dict[str, Any], now: float, detail: str) -> Fire:
        """TR-12, all of it: double the interval to a one-hour cap, mark
        the card, say it once, auto-pause when the streak says broken."""
        slug = str(trig.get("slug"))
        st = trigger_state.get(slug)
        streak = int(st.get("consecutive_errors") or 0) + 1
        base = self._healthy_interval(trig) or CFG.TRIGGER_TICK_S
        current = float(st.get("current_interval_s") or base)
        backoff = min(max(current, base) * 2, float(CFG.TRIGGER_BACKOFF_MAX_S))

        fields: dict[str, Any] = {
            "consecutive_errors": streak,
            "current_interval_s": backoff,
            "next_due_at": now + backoff,
        }
        paused = streak >= CFG.TRIGGER_ERROR_PAUSE
        if paused:
            fields["paused_reason"] = (
                f"paused after {streak} failed checks in a row — "
                f"{detail}")
        trigger_state.update(slug, **fields)

        # Not `streak == 1`: the streak survives a restart and the "said
        # it" marker does not, on purpose. A trigger that was already
        # failing when vori came back is worth one line on the way past,
        # and keying off the streak would swallow it forever.
        if not paused and slug not in self._announced:
            self._announced.add(slug)
            self._say(trig, f"{_label(trig)} stopped working — {detail}. "
                            f"I'll keep trying, less often.")
        elif paused and slug not in self._paused_announced:
            self._paused_announced.add(slug)
            self._say(trig, f"{_label(trig)} has failed {streak} times "
                            f"in a row, so I've paused it.")
        return Fire(slug, "error", detail, backoff_s=backoff)

    def _recovered(self, slug: str) -> None:
        """A check that worked clears the mark and the back-off."""
        st = trigger_state.get(slug)
        if not st.get("consecutive_errors") and not st.get("paused_reason"):
            return
        trigger_state.update(slug, consecutive_errors=0, paused_reason=None,
                             current_interval_s=None)
        self._announced.discard(slug)
        self._paused_announced.discard(slug)

    def _say(self, trig: dict[str, Any], text: str) -> None:
        """One outbound line, tagged with the trigger slug so the queue's
        own coalescing does the rest. Whether a line is owed at all is the
        caller's decision — this only carries it."""
        slug = str(trig.get("slug"))
        if self._outbound is None:
            return
        try:
            # REPORT, not BANKED: a trigger that stopped working is a fact
            # re-read from disk, and the queue's own ordering puts facts
            # before ideas.
            from .outbound import REPORT

            self._outbound.push(text, source=REPORT, tag=f"trigger:{slug}")
        except Exception:
            pass

    # -- pausing, by hand -------------------------------------------------

    def pause(self, slug: str, reason: str = "paused by hand") -> None:
        trigger_state.update(slug, paused_reason=reason)

    def unpause(self, slug: str) -> None:
        """Auto-pause is not self-clearing — a trigger that has failed
        twenty times running does not get to decide it is better now. This
        is the way back, and it starts the trigger clean: no streak, no
        widened interval, due one ordinary interval from now.

        Deliberately not under the fire lock: a paused trigger is filtered
        out of every pass, so there is no tick to race with, and taking it
        would make this verb hang behind whatever slow action happened to
        be running — the same trap `stop()` had.

        TODO(task 39 `triggerverbs`): `ext trigger enable` calls this."""
        trigger_state.update(slug, paused_reason=None,
                             consecutive_errors=0,
                             current_interval_s=None,
                             next_due_at=None)
        self._announced.discard(slug)
        self._paused_announced.discard(slug)

    # -- shared helpers ---------------------------------------------------

    def _live_triggers(self) -> list[dict[str, Any]]:
        out = []
        for trig in self._list():
            if not trig.get("enabled", True):
                continue
            st = trigger_state.get(str(trig.get("slug")))
            if st.get("paused_reason"):
                continue
            if _spent_record(trig, st) is not None:
                continue            # a one-shot that has had its one go
            out.append(trig)
        return out

    def _healthy_interval(self, trig: dict[str, Any]) -> float:
        src = trig.get("trigger_source") or {}
        if src.get("kind") == "schedule":
            return float(src.get("interval_s") or 0)
        if src.get("kind") == "file_change":
            return float(src.get("poll_s") or 300)
        return 0.0

    def _interval_for(self, trig: dict[str, Any], st: dict[str, Any]) -> float:
        """The interval in force right now: the definition's, unless a
        back-off has widened it."""
        base = self._healthy_interval(trig)
        current = st.get("current_interval_s")
        if isinstance(current, (int, float)) and current > base:
            return float(current)
        return base


# ── the process's one engine ─────────────────────────────────────────────
#
# There is exactly one beat, so there is exactly one engine, and every lane
# that needs to reach it reaches it here rather than inventing a second
# handle. `engine()` returns None when no engine is running — a CLI, a
# test, a session with CFG.TRIGGERS off — and a caller is expected to
# no-op on that rather than start one behind the session's back.

_engine: TriggerEngine | None = None
_engine_lock = threading.Lock()


def engine() -> TriggerEngine | None:
    """The running engine, or None.

    TODO(task 35 `triggersources`): `Session._on_worker_event` reads this
    and calls `on_source_event_async("task_finished", …)` — the async one,
    because that method is the session's worker-news funnel — on the
    `finished`, `failed` and `cancelled` branches. A session with no
    triggers defined must behave exactly as it does today, which the None
    check and the async entry point's own nothing-is-watching return both
    give for free."""
    return _engine


def start(**kwargs: Any) -> TriggerEngine | None:
    """Build the process's engine and start its thread. Returns None when
    `CFG.TRIGGERS` is off, so the caller's teardown is symmetric either
    way.

    The session calls this through `vori/extensions/boot.py:start_triggers`
    at the end of `_work_start`, once the resume line has been composed,
    and `resume_line_spoken()` immediately after — the two are separate on
    purpose, because a startup trigger's report must not land on top of the
    greeting, and the first tick is `TRIGGER_TICK_S` away regardless."""
    global _engine
    if not CFG.TRIGGERS:
        return None
    with _engine_lock:
        if _engine is None:
            _engine = TriggerEngine(**kwargs)
            _engine.start()
        return _engine


def stop() -> None:
    """Join the thread and forget it. Idempotent, and safe to call when
    nothing was ever started."""
    global _engine
    with _engine_lock:
        running, _engine = _engine, None
    if running is not None:
        running.stop()


def _label(trig: dict[str, Any]) -> str:
    return str(trig.get("name") or trig.get("slug") or "a trigger")


def _spent_record(trig: dict[str, Any], st: dict[str, Any]) -> dict[str, Any] | None:
    """The `spent` record of an `at` trigger, if it was spent for the time
    the definition names *now* — `None` for any other source, for one not
    yet spent, and for one whose time has since been edited (re-armed)."""
    src = trig.get("trigger_source") or {}
    if not isinstance(src, dict) or src.get("kind") != "at":
        return None
    rec = st.get("spent")
    if isinstance(rec, dict) and rec.get("for") == str(src.get("at") or ""):
        return rec
    return None


def _fmt_late(seconds: float) -> str:
    n = int(seconds)
    if n < 120:
        return f"{n} s"
    if n < 7200:
        return f"{n // 60} min"
    if n < 172800:
        return f"{n // 3600} h"
    return f"{n // 86400} days"


def _default_list_triggers() -> list[dict[str, Any]]:
    from .extensions import triggers as trigger_defs

    return trigger_defs.list_triggers()


# ── the activity contribution (tasks 40 `triggerui` + 41 `runhistory`) ───
#
# `ext_activity.triggers` (design §2.9, `vori/state/schema.py:298-300`):
# the countdown, the error streak and the pause mark, one row per trigger
# — the facts a live dashboard or the attention panel's failing-trigger
# row (decision 17 §5.3) needs and the vault definition deliberately never
# carries (`trigger_state.py`'s own docstring).
#
# Tasks 40 and 41 each built this half independently, and the merge kept
# what each got right rather than either whole:
#
#   * **`paused` means both kinds of paused.** 40 read it off `enabled`
#     (the user pausing a trigger by hand); 41 read it off `paused_reason`
#     (the engine auto-pausing after `TRIGGER_ERROR_PAUSE` failures).
#     Those are different events and the UI needs the same chip for both,
#     so this checks both — and either beats an error streak, matching
#     `TriggersList.tsx`'s own `statusOf`, which resolves `enabled` first.
#   * **`last_outcome` comes from the run log**, 41's reading. 40 left it
#     `""` rather than fabricate; the run log (task 38's `runs.list_runs`)
#     is the one place that actually remembers a last result, since the
#     engine tracks only the *streak*.
#   * **The healthy word is `watching`**, 40's. It is the product's word:
#     the filter row, the detail modal and `format.ts` all say watching.
#     41 said "waiting"; its test was updated to match rather than the
#     other way round, because the screen is what a person reads.
#
# Read-only, and safe off the fire thread: `trigger_state.get` and
# `runs.list_runs` both just read a file.

def _activity_status(row: dict[str, Any], state: dict[str, Any]) -> str:
    """A hand-pause and an auto-pause both read `paused`, and either beats
    an error streak — a trigger that auto-paused AFTER failing is paused,
    not failing, and saying otherwise offers a pause button for something
    already stopped. A spent one-shot beats all of them: `done` once it
    had its go, `missed` when it never did — it will not run again either
    way, so neither "paused" nor "watching" would be true."""
    spent = _spent_record(row, state)
    if spent is not None:
        return "missed" if spent.get("outcome") == "missed" else "done"
    if not row.get("enabled", True):
        return "paused"
    if state.get("paused_reason"):
        return "paused"
    if int(state.get("consecutive_errors") or 0) > 0:
        return "error"
    return "watching"


def _activity_row(kind: str, trig: dict[str, Any]) -> dict[str, Any]:
    from .extensions import runs as trigger_runs

    slug = str(trig.get("slug"))
    st = trigger_state.get(slug)
    last = trigger_runs.list_runs(kind, slug, limit=1)
    spent = _spent_record(trig, st) or {}
    next_due = float(st.get("next_due_at") or 0)
    src = trig.get("trigger_source") or {}
    if isinstance(src, dict) and src.get("kind") == "at":
        # A one-shot's countdown is its own time until a back-off moves it,
        # and nothing at all once it is spent.
        from .extensions.triggers import parse_at

        if spent:
            next_due = 0.0
        elif not st.get("consecutive_errors"):
            next_due = float(parse_at(src.get("at")) or 0)
    return {
        "slug": slug,
        "status": _activity_status(trig, st),
        "next_due_at": next_due,
        "last_fired_at": float(st.get("last_fired_at") or 0),
        "last_outcome": str(last[0].get("outcome") or "") if last else "",
        "last_error": str(st.get("paused_reason") or ""),
        "consecutive_errors": int(st.get("consecutive_errors") or 0),
        "current_interval_s": float(st.get("current_interval_s") or 0),
        # One-shot only; empty for every other source.
        "spent_outcome": str(spent.get("outcome") or ""),
        "spent_at": float(spent.get("at") or 0),
        "spent_detail": str(spent.get("detail") or ""),
    }


def activity_rows() -> list[dict[str, Any]]:
    """The rows themselves. `KIND` is `extensions.triggers`'s own constant,
    reused rather than redeclared so the run log's key can never drift
    from the definition area's."""
    from .extensions.triggers import KIND

    return [_activity_row(KIND, t) for t in _default_list_triggers()]


def activity_view() -> dict[str, Any]:
    """This module's `ext_activity.triggers` contribution (design §2.9,
    task 4's facade) — never `extensions.triggers`, which is the
    definition module's own row (`vori/extensions/triggers.py:view`)."""
    return {"ext_activity": {"triggers": activity_rows()}}


# `view` is `activity_view`'s older name, kept because task 40's tests and
# call sites use it. One implementation, two names — not two views.
view = activity_view


def register() -> None:
    """Wire `activity_view` into the facade
    (`vori/extensions/__init__.py`'s `register_area`, task 4). Not called
    at import: the caller is `vori/extensions/boot.py`'s `AREAS`, which
    `Session._work_start` runs once. This is the one area that lives
    outside the `extensions` package, which is why that module's drift
    test walks all of `vori/` rather than just the package."""
    from .extensions import register_area

    register_area("trigger_activity", activity_view)
