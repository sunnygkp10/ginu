"""The hook dispatcher — the thing that *waits* (Extensions design §3.4.5
and §5.2, implementation task 42 `hookcatalog`).

A trigger asks "has something happened?" and answers later. A hook is the
same mechanism turned inward and made synchronous: "before X happens in
vori, run Y", and vori holds X open until Y answers **allow**, **block**,
or **allow-with-change**. Hooks are a fifth trigger *source*, not a
seventh area (HK-4) — the definition half lives in
`vori/extensions/hooks.py` and the bytes live in
`extensions/triggers/<slug>.yaml` with `trigger_source.kind: hook`.

## The catalogue is data, and it is served by a query

`EVENTS` below is the single copy of the six lifecycle events. Nothing
else may write the list down: `vori/extensions/hooks.py` validates against
it, and `ext.hook_events` serves it to the frontend so the UI's event
picker is the same table the validator uses. The six were chosen because
each is a place vori can *afford* to wait; the audio path is deliberately
absent (design §3.4.5, decision 4b) — `Mouth.say` starts speaking before
the model has finished composing, and a synchronous hook there taxes
time-to-first-sound.

## The hang design, which is the whole reason this module is separate

Getting this wrong deadlocks vori, so every rule here is mechanical:

1. **Every hook has a deadline and there is no opt-out.** `timeout_s`
   defaults to `CFG.HOOK_TIMEOUT_S` and is bounded by the event's own
   maximum — 900s on the four workflow-capable events, 10s on
   `vault.pre_write`/`permission.pre_ask`, 2s on `session.pre_turn`.
2. **The waiter enforces the deadline, never the hook.** The body runs on
   a bounded `ThreadPoolExecutor` and `dispatch` takes
   `future.result(timeout=…)`. A hook that ignores its own clock — most
   of them will, because most of them are a subprocess or an agent — is
   still cut off on time. A hook is never asked to police itself.
3. **On timeout the verdict is `allow`**, unless the definition says
   `on_hang: block`. Fail open is the same posture the lease check
   already takes: vori unreachable → allow. The timeout is recorded as
   its own fact (`timed_out`), because allowed is not the same as fine.
4. **Three consecutive timeouts auto-pause the hook**
   (`CFG.HOOK_STRIKES_MAX`). Without this a permanently hung `tool.pre`
   hook taxes every gated tool call for the rest of the session, and it
   would look like vori getting slow rather than like one hook being
   broken. A verdict that arrives in time resets the streak to zero.
5. **`allow` means "no objection", never "approved".** A verdict may only
   narrow. Where the caller was going to ask a human, a hook's `allow`
   does not skip the human (HK-6) — that is the *caller's* rule to keep,
   and `tool.pre`'s half of it is task 43's; this module never widens
   anything on its own.

A hung hook's thread is not killed — nothing in CPython can — so the
strike counter is what actually bounds the damage: after three, the hook
stops being dispatched at all and the pool drains.

## Re-entrancy: depth rides the run, not the process

`hook → workflow → worker → tool.pre → workflow` is a real cycle. The
original guard marked every hook-*spawned process* with
`VORI_HOOK_DEPTH`, which is insufficient: a hook-started workflow is a
thread in this session, not a process, so nothing carried the marker and
the workers it spawned got a clean environment. So depth is tracked two
ways and read as the max of both:

- **in-process, a count of live hook bodies.** Not a `ContextVar` and not
  a `threading.local` — both were tried and both have the same hole the
  environment variable has: a plain `threading.Thread` started by a hook
  body inherits neither, which is *precisely* the
  workflow-as-a-thread case §5.2 says the original guard missed. A
  process-wide count has no hole, because the cycle it bounds is
  process-wide. The cost is that two genuinely concurrent hooks will see
  each other and the second is skipped; since the cap is ≥ 1, "hooks
  never nest" and "only one hook at a time" are the same rule, and the
  skip fails open;
- **`VORI_HOOK_DEPTH` in the environment**, which catches everything that
  leaves the process. `spawn_env(depth)` is the seam a runner passes to
  `pool.spawn(env_extra=…)`, the same seam already carrying the shared
  virtualenv and the lease port.

A live body stops counting once its own deadline has passed, even if the
thread is still wedged. Otherwise one hook that never returns would
silently disable every hook for the rest of the session — a failure
nobody would ever see. Past its deadline the caller has already been
answered and the strike counter has taken over as that hook's guard.

At depth ≥ 1 `dispatch` refuses outright and answers `allow` with
`reentrant: True`. **This lands with the first hook and not after it** —
retrofitting it is how this broke the first time (design §5.2).

## The second, cheaper guard: a workflow's own spawns are not hookable

Independent of depth, and worth having even though nothing can trip it
yet (workflow actions are still refused at save, task 61): `task.pre_spawn`
never dispatches at all for a spawn whose `source` starts with
`"workflow:"` (`vori/workers.py`'s existing convention for a trigger- or
workflow-filed task). A workflow already has its own checkpoints and its
own failure policy; a lifecycle hook on its internal spawns is a second
gate nobody asked for, and this closes the cycle at its narrowest point —
cheaper than the depth check because it never even looks at the hook list
(design §5.2, task 45 `hookreentry`).

## What this module does not own

The *body* of a hook — running its script, agent or workflow and turning
that into a verdict — arrives through `set_hook_runner`, the same setter
seam `vori/triggers.py` uses for its condition and action runners, and
for the same reason: those lanes are built separately and a setter cannot
be guessed wrong. With no runner wired a hook answers `allow` and records
`suppressed`, which is honest — an unwired lane is not a broken hook.
Wiring `tool.pre` into the permission gate is task 43; the save-time
re-entrancy refusals are task 45. The `change` verdict's four gates are
built here — see the block above `CHANGEABLE`.
"""
from __future__ import annotations

import json
import os
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from typing import Any, Callable

from .config import CFG

__all__ = [
    "Event", "EVENTS", "EVENT_NAMES", "event", "catalogue",
    "Verdict", "ALLOW", "BLOCK", "CHANGE",
    "CHANGEABLE", "apply_change", "diff_of", "input_for",
    "DEPTH_ENV", "current_depth", "spawn_env",
    "dispatch", "set_hook_runner", "set_hook_lister", "set_say",
    "hooks_wired", "shutdown",
]


# ── the catalogue ────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Event:
    """One lifecycle event. `max_timeout_s` is the ceiling a definition's
    `timeout_s` is checked against at save time — a hook that legitimately
    needs longer than its event allows is not a hook, it is a watch
    trigger (HK-5)."""
    name: str
    fires_at: str
    workflow_capable: bool
    max_timeout_s: int


#: The six, and only the six. Anything that wants this list asks for it —
#: `vori/extensions/hooks.py` for validation, `ext.hook_events` for the UI.
EVENTS: tuple[Event, ...] = (
    Event("tool.pre",
          "the permission gate, before the response goes back to the CLI",
          True, 900),
    Event("task.pre_spawn",
          "the worker pool, before the CLI process starts",
          True, 900),
    Event("task.pre_finish",
          "a task's terminal transition, before the finish report",
          True, 900),
    Event("vault.pre_write",
          "the vault writer, before staging",
          False, 10),
    Event("permission.pre_ask",
          "the permission gate, just before an ask parks for a human",
          False, 10),
    Event("session.pre_turn",
          "before a user turn reaches the bridge",
          False, 2),
)

EVENT_NAMES: tuple[str, ...] = tuple(e.name for e in EVENTS)

_BY_NAME: dict[str, Event] = {e.name: e for e in EVENTS}


def event(name: str) -> Event | None:
    return _BY_NAME.get(name)


def catalogue() -> list[dict[str, Any]]:
    """The catalogue as rows — what `ext.hook_events` returns and what the
    event picker renders. One copy, read twice, never written twice."""
    return [{"event": e.name, "fires_at": e.fires_at,
             "workflow_capable": e.workflow_capable,
             "max_timeout_s": e.max_timeout_s} for e in EVENTS]


def max_timeout_s(name: str) -> int:
    e = _BY_NAME.get(name)
    return e.max_timeout_s if e else CFG.HOOK_TIMEOUT_S


# ── the three answers ────────────────────────────────────────────────────

ALLOW = "allow"
BLOCK = "block"
CHANGE = "change"

VERDICTS: tuple[str, ...] = (ALLOW, BLOCK, CHANGE)

#: How much a verdict narrows. `dispatch` keeps the narrowest one it saw
#: and a `block` short-circuits the rest — there is nothing a later hook
#: could say that would un-block an earlier one.
_NARROWNESS: dict[str, int] = {ALLOW: 0, CHANGE: 1, BLOCK: 2}


@dataclass
class Verdict:
    """What a caller gets back. `verdict` is the only field a caller must
    honour; the rest is why, for the run record and for what vori says."""
    verdict: str = ALLOW
    reason: str = ""
    #: What the hook asked to change — a shallow patch over the payload's
    #: changeable field, exactly as the hook wrote it.
    change: dict[str, Any] | None = None
    #: The patch already merged over the original, which is what the caller
    #: hands to `respond_permission(..., updated_input=…)`. Never set unless
    #: `verdict == CHANGE` and all four gates passed.
    updated_input: dict[str, Any] | None = None
    #: Before/after per changed field, for the run record and for what vori
    #: says out loud. Rendered and capped — never the raw values.
    change_diff: list[dict[str, str]] | None = None
    #: The hook that produced this verdict — empty when nothing ran.
    hook: str = ""
    #: The deadline fired and this verdict is the fallback, not an answer.
    timed_out: bool = False
    #: The dispatch was refused by the depth guard before any hook ran.
    reentrant: bool = False
    #: The dispatch was refused because it is a `task.pre_spawn` for a
    #: workflow-sourced spawn — a workflow's own checkpoints already cover
    #: it, so no hook ever ran (design §5.2).
    workflow_spawn: bool = False
    #: How long the caller was actually held, in milliseconds.
    waited_ms: float = 0.0
    #: Hooks that auto-paused on this dispatch (three strikes).
    paused: list[str] = field(default_factory=list)

    @property
    def allowed(self) -> bool:
        return self.verdict != BLOCK

    def as_dict(self) -> dict[str, Any]:
        return {"verdict": self.verdict, "reason": self.reason,
                "change": self.change, "updated_input": self.updated_input,
                "change_diff": self.change_diff, "hook": self.hook,
                "timed_out": self.timed_out, "reentrant": self.reentrant,
                "workflow_spawn": self.workflow_spawn,
                "waited_ms": round(self.waited_ms, 1), "paused": list(self.paused)}


# ── the `change` verdict, gated four ways (task 44) ───────────────────────
#
# `vori/cli_bridge.py:respond_permission` used to say flatly that vori never
# rewrites a command behind the model's back. It now does, on `tool.pre`
# only, and only through these four gates — all of them, none optional:
#   1. **opt-in per hook.** `may_change: true` on the definition. A `change`
#      from a hook that never asked for the power degrades to `allow`.
#   2. **said aloud every time it fires.** Not once per session, not a
#      badge on a screen the user may not be looking at. `dispatch` speaks the
#      before and the after through `set_say`.
#   3. **diffed into the run record.** `runs.finish_run(..., change=…)`
#      carries the rendered before/after per field, so a rewrite is
#      readable months later in the run history (task 38, task 41).
#   4. **stripped by `install.clamp()` from anything that arrived in a
#      pack.** `may_change` is forced false on every trigger that comes in
#      through an import — see `vori/extensions/install.py:_clamp_trigger`.
#      Without this, installing somebody's pack would let it quietly
#      rewrite commands on the user's machine, which is the one thing this must
#      never become.
# "Behind the model's back" is the part that is actually reversed. Nothing
# here is behind *the user's* back: gates 2 and 3 are the price of gate 1.

#: The one payload field a `change` may rewrite, per event. An event that
#: is not in this map cannot be changed at all and a `change` from a hook
#: bound to it degrades to `allow` — the rewrite lane is `tool.pre`'s
#: alone, because `respond_permission(..., updated_input=…)` is the only
#: seam in vori that already carries a rewritten payload. Adding an event
#: here means finding, and then defending, its equivalent seam.
CHANGEABLE: dict[str, str] = {"tool.pre": "input"}

#: Per-side ceiling on a rendered diff value, and on the whole diff. The
#: run record caps bodies at 4096 bytes by truncating top-level strings,
#: which cannot reach inside a nested list — so the diff is capped here,
#: before it is handed over, rather than trusted to survive down there.
_DIFF_VALUE_CAP = 300
_DIFF_FIELD_CAP = 8


def _render(value: Any) -> str:
    """One field's value as a short string. `repr` for a string so an added
    trailing space or a newline is visible — a rewrite that only changes
    whitespace is exactly the kind that would otherwise read as no change
    at all."""
    if isinstance(value, str):
        text = repr(value)
    elif value is None:
        text = "(removed)"
    else:
        try:
            text = json.dumps(value, separators=(",", ":"), default=str)
        except (TypeError, ValueError):
            text = str(value)
    if len(text) > _DIFF_VALUE_CAP:
        text = text[:_DIFF_VALUE_CAP] + "…"
    return text


def apply_change(before: dict[str, Any] | None,
                 patch: dict[str, Any] | None) -> dict[str, Any]:
    """The patch, shallow-merged over the original. A key whose value is
    `None` is *removed* rather than set to null — without that a hook could
    never strip a flag it thinks is unsafe, which is the narrowing
    direction this whole lane exists to allow."""
    out = dict(before or {})
    for key, value in (patch or {}).items():
        if value is None:
            out.pop(str(key), None)
        else:
            out[str(key)] = value
    return out


def diff_of(before: dict[str, Any] | None,
            after: dict[str, Any] | None) -> list[dict[str, str]]:
    """Changed fields only, rendered and capped, in field order. Empty
    means the patch asked for nothing the payload did not already say —
    which is not a change, and is treated as `allow`."""
    a, b = dict(before or {}), dict(after or {})
    out: list[dict[str, str]] = []
    for key in sorted(set(a) | set(b)):
        if a.get(key) == b.get(key) and (key in a) == (key in b):
            continue
        out.append({"field": key,
                    "before": _render(a.get(key)) if key in a else "(absent)",
                    "after": _render(b.get(key)) if key in b else "(removed)"})
        if len(out) >= _DIFF_FIELD_CAP:
            break
    return out


def input_for(verdict: "Verdict", tool_input: dict[str, Any]) -> dict[str, Any]:
    """What to pass as `respond_permission(..., updated_input=…)` after a
    `tool.pre` dispatch — the rewrite when there is one, the original
    otherwise.

    It exists so the wrong thing is harder to write than the right thing.
    The gate's allow path echoes `tool_input` back verbatim because an
    empty `updatedInput` would *replace* the input and silently blank the
    command (`vori/permissions.py:PendingAsk`); a caller that keeps doing
    exactly that after wiring hooks in would drop every rewrite on the
    floor with nothing to show for it. One call, and neither mistake is
    available.
    """
    if verdict.verdict == CHANGE and verdict.updated_input is not None:
        return dict(verdict.updated_input)
    return dict(tool_input or {})


def _change_sentence(name: str, diff: list[dict[str, str]]) -> str:
    """Gate 2's actual words. One changed field short enough to read gets
    the before and the after; anything longer names the fields, because a
    spoken sentence carrying two 300-character command lines is not
    something anyone can follow."""
    if len(diff) == 1:
        one = diff[0]
        if len(one["before"]) + len(one["after"]) <= 120:
            return (f"{name} rewrote {one['field']}: "
                    f"{one['before']} became {one['after']}.")
    fields = ", ".join(d["field"] for d in diff)
    return f"{name} rewrote this call — {fields}. It's in the run record."


# ── the depth guard (design §5.2) ────────────────────────────────────────

DEPTH_ENV = "VORI_HOOK_DEPTH"

#: The in-process half: the monotonic deadline of every hook body that is
#: still live and still inside its own window. Length is the depth.
_live: list[float] = []
_live_lock = threading.Lock()


def _env_depth() -> int:
    try:
        return int(os.environ.get(DEPTH_ENV, "0") or "0")
    except ValueError:
        return 0


def _live_depth() -> int:
    now = time.monotonic()
    with _live_lock:
        _live[:] = [d for d in _live if d > now]
        return len(_live)


def current_depth() -> int:
    """How deep inside a hook we already are — the sum of the two halves.
    Either one alone has a hole the other closes: the environment misses
    everything that stays in this process, and the live count misses
    everything that leaves it."""
    return _env_depth() + _live_depth()


def spawn_env(depth: int | None = None) -> dict[str, str]:
    """What a runner adds to `pool.spawn(env_extra=…)` so that every
    process started underneath a hook carries the depth with it. Task 45
    wires this into the workflow runner; it is defined here because the
    reader of the variable also lives here."""
    d = current_depth() + 1 if depth is None else int(depth)
    return {DEPTH_ENV: str(max(1, d))}


# ── the seams ────────────────────────────────────────────────────────────

#: `(hook_row, payload) -> dict` — runs the hook's body and returns
#: `{"verdict": …, "reason": …, "change": …}`. Wired by the lane that owns
#: hook actions; unwired means every hook answers `allow`.
_runner: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]] | None = None

#: `() -> list[dict]` — every hook definition. Defaults to the Triggers
#: area's own list filtered to `trigger_source.kind == "hook"`; injectable
#: so a test never needs a vault.
_lister: Callable[[], list[dict[str, Any]]] | None = None

#: `(text, tag) -> None` — the one line vori says when a hook times out or
#: pauses itself. Unwired in a headless run; never required.
_say: Callable[..., None] | None = None

_pool: ThreadPoolExecutor | None = None
_pool_lock = threading.Lock()


def set_hook_runner(fn: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]] | None) -> None:
    global _runner
    _runner = fn


def set_hook_lister(fn: Callable[[], list[dict[str, Any]]] | None) -> None:
    global _lister
    _lister = fn


def set_say(fn: Callable[..., None] | None) -> None:
    global _say
    _say = fn


def hooks_wired() -> bool:
    """§3.4.5 rule 8's honest slice: the dispatcher is wired only when
    something can actually run a hook body. False here means the rows read
    `paused · dispatcher off` with a reason — it is deliberately *not* a
    `NotWired` case, because the backend is wired and the engine is not."""
    return _runner is not None


def _default_lister() -> list[dict[str, Any]]:
    try:
        from .extensions import hooks as ext_hooks
    except ImportError:
        return []
    return ext_hooks.list_hooks()


def _pool_for() -> ThreadPoolExecutor:
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = ThreadPoolExecutor(max_workers=max(1, int(CFG.HOOK_POOL_MAX)),
                                       thread_name_prefix="hook")
        return _pool


def shutdown(*, wait: bool = False) -> None:
    """Drop the pool. `wait=False` on purpose: a hung hook must never be
    able to hold a shutdown open — that is the same deadlock the deadline
    exists to prevent, one layer up."""
    global _pool
    with _pool_lock:
        p, _pool = _pool, None
    with _live_lock:
        _live.clear()
    if p is not None:
        p.shutdown(wait=wait, cancel_futures=True)


# ── runtime state: strikes and auto-pause ────────────────────────────────

def _state():
    from .extensions import trigger_state
    return trigger_state


def _strikes(slug: str) -> int:
    try:
        return int(_state().get(slug).get("hook_strikes", 0) or 0)
    except Exception:
        return 0


def _record_strike(slug: str) -> tuple[int, bool]:
    """A timeout. Returns `(strikes, paused)` — the streak after this one,
    and whether it just crossed `CFG.HOOK_STRIKES_MAX` and paused itself."""
    n = _strikes(slug) + 1
    limit = max(1, int(CFG.HOOK_STRIKES_MAX))
    fields: dict[str, Any] = {"hook_strikes": n}
    paused = n >= limit
    if paused:
        fields["paused_reason"] = (
            f"timed out {n} times in a row — a hook that never answers "
            f"taxes every event it is bound to, so it is paused")
    try:
        _state().update(slug, **fields)
    except Exception:
        pass
    return n, paused


def _clear_strikes(slug: str) -> None:
    if _strikes(slug):
        try:
            _state().update(slug, hook_strikes=0)
        except Exception:
            pass


def _paused(slug: str) -> bool:
    try:
        return bool(_state().get(slug).get("paused_reason"))
    except Exception:
        return False


# ── the run record ───────────────────────────────────────────────────────

def _record(slug: str, *, outcome: str, verdict: str, waited_ms: float,
            reentrant: bool, detail: str,
            change: list[dict[str, str]] | None = None) -> None:
    """One degenerate one-step run per hook fire, in the shared format
    (task 38). Never allowed to take a dispatch down: a hook that answered
    correctly but could not be logged is still a correct answer.

    `change` is gate 3 — the rendered before/after of a rewrite. It is
    written even for a rewrite that was then superseded, because "what it
    wanted to do" is the forensically useful half; `detail` says which of
    the two happened.
    """
    try:
        from .extensions import runs

        run_id = runs.start_run("trigger", slug, by="hook")
        runs.record_step("trigger", slug, run_id, ok=outcome != "error",
                         condition_detail=detail, condition_ms=waited_ms)
        runs.finish_run("trigger", slug, run_id, outcome=outcome,
                        verdict=verdict, waited_ms=waited_ms, reentrant=reentrant,
                        change=change or None)
    except Exception:
        pass


def _speak(text: str, tag: str) -> None:
    if _say is None:
        return
    try:
        _say(text, tag=tag)
    except TypeError:
        try:
            _say(text)
        except Exception:
            pass
    except Exception:
        pass


# ── the waiter ───────────────────────────────────────────────────────────

def _timeout_for(row: dict[str, Any], ev: Event | None) -> float:
    src = row.get("trigger_source") or {}
    raw = src.get("timeout_s", CFG.HOOK_TIMEOUT_S)
    try:
        t = float(raw)
    except (TypeError, ValueError):
        t = float(CFG.HOOK_TIMEOUT_S)
    ceiling = float(ev.max_timeout_s) if ev else float(CFG.HOOK_TIMEOUT_S)
    return max(0.01, min(t, ceiling))


def _matching(ev_name: str) -> list[dict[str, Any]]:
    lister = _lister or _default_lister
    try:
        rows = lister() or []
    except Exception:
        return []
    out = []
    for row in rows:
        if not row.get("enabled", True):
            continue
        src = row.get("trigger_source") or {}
        if src.get("kind") != "hook" or src.get("event") != ev_name:
            continue
        if _paused(str(row.get("slug") or "")):
            continue
        out.append(row)
    return out


def _submit(row: dict[str, Any], payload: dict[str, Any], budget: float) -> Future:
    """Run the body on the pool, counted as live for as long as its own
    deadline lasts. The count goes up *before* submit and comes down when
    the body actually finishes or its window closes, whichever is first —
    so anything the body reaches, on any thread, sees depth ≥ 1."""
    runner = _runner
    deadline = time.monotonic() + budget

    def body() -> dict[str, Any]:
        assert runner is not None
        return runner(row, payload) or {}

    with _live_lock:
        _live.append(deadline)

    def done(_f: Future) -> None:
        with _live_lock:
            try:
                _live.remove(deadline)
            except ValueError:
                pass  # already pruned by _live_depth when the window closed

    try:
        future = _pool_for().submit(body)
    except BaseException:
        with _live_lock:
            try:
                _live.remove(deadline)
            except ValueError:
                pass
        raise
    future.add_done_callback(done)
    return future


def _verdict_from(result: Any, row: dict[str, Any], slug: str,
                  ev: Event, payload: dict[str, Any]) -> Verdict:
    """A runner's raw dict, narrowed to something a caller may act on.

    This is where gate 1 lives, and where a `change` that cannot actually
    be carried out is turned back into an `allow` rather than handed on as
    a promise the caller cannot keep. A `change` survives only if all of
    this is true: the hook declared `may_change`, it supplied a non-empty
    patch, its event has a changeable field, the payload actually carries
    that field, and merging the patch changes something. Every failure
    degrades to `allow` and says why — a refused rewrite is never a block,
    because the hook's *objection* was never the point.
    """
    if not isinstance(result, dict):
        return Verdict(verdict=ALLOW, hook=slug)
    v = str(result.get("verdict") or ALLOW).strip().lower()
    if v not in VERDICTS:
        v = ALLOW
    reason = str(result.get("reason") or "")
    change = result.get("change") if isinstance(result.get("change"), dict) else None
    if v != CHANGE:
        return Verdict(verdict=v, reason=reason, hook=slug)

    def refuse(why: str) -> Verdict:
        return Verdict(verdict=ALLOW, hook=slug,
                       reason=f"{reason} — change refused: {why}" if reason
                              else f"change refused: {why}")

    # Gate 1. `is True` and not truthiness: `may_change: "no"` read as a
    # yes is exactly the accident this gate exists to make impossible.
    if row.get("may_change") is not True:
        return refuse("this hook is not may_change")
    if not change:
        return refuse("no change was given")
    field = CHANGEABLE.get(ev.name)
    if field is None:
        return refuse(f"{ev.name} has nothing a hook may rewrite")
    before = payload.get(field)
    if not isinstance(before, dict):
        return refuse(f"this {ev.name} payload carries no {field} to rewrite")

    after = apply_change(before, change)
    diff = diff_of(before, after)
    if not diff:
        return refuse("it asked for what the call already said")
    return Verdict(verdict=CHANGE, reason=reason, change=dict(change),
                   updated_input=after, change_diff=diff, hook=slug)


def dispatch(ev_name: str, payload: dict[str, Any] | None = None,
             *, timeout_s: float | None = None) -> Verdict:
    """Run every enabled hook bound to `ev_name` and answer with the
    narrowest verdict any of them gave. Never raises: a caller asking
    "may I?" gets an answer, and a broken hook is the hook's problem, not
    the caller's.

    `timeout_s` overrides each hook's own deadline, for a caller that has
    a tighter budget than the definition does — it may only tighten.
    """
    payload = dict(payload or {})
    started = time.monotonic()

    ev = event(ev_name)
    if ev is None:
        return Verdict(verdict=ALLOW, reason=f"{ev_name!r} is not a hook event")

    depth = current_depth()
    if depth >= 1:
        # §5.2: refused at dispatch, not detected late. Answering `allow`
        # rather than raising keeps the fail-open posture — a cycle is
        # vori's bug, and the caller should not pay for it with a block.
        return Verdict(verdict=ALLOW, reason="refused — already inside a hook",
                       reentrant=True,
                       waited_ms=(time.monotonic() - started) * 1000.0)

    if ev_name == "task.pre_spawn" and str(payload.get("source") or "").startswith("workflow:"):
        # §5.2, task 45: cheaper and independent of the depth counter — a
        # workflow's own spawns already have their own checkpoints and
        # failure policy, so no hook for this event ever runs on them.
        return Verdict(verdict=ALLOW,
                       reason="refused — workflow-sourced spawns already have "
                              "their own checkpoints; a lifecycle hook here is "
                              "a second gate nobody asked for",
                       workflow_spawn=True,
                       waited_ms=(time.monotonic() - started) * 1000.0)

    rows = _matching(ev_name)
    if not rows:
        return Verdict(verdict=ALLOW, waited_ms=(time.monotonic() - started) * 1000.0)

    # `None`, not a default `allow` Verdict: an `allow` that a hook
    # actually produced carries the hook's name, its reason and whether it
    # was a timeout, and "no hook is narrower than allow" would throw all
    # of that away.
    best: Verdict | None = None
    paused_now: list[str] = []
    names: dict[str, str] = {}

    for row in rows:
        slug = str(row.get("slug") or "")
        names[slug] = str(row.get("name") or slug)
        budget = _timeout_for(row, ev)
        if timeout_s is not None:
            budget = min(budget, max(0.01, float(timeout_s)))
        one_started = time.monotonic()

        if _runner is None:
            _record(slug, outcome="suppressed", verdict=ALLOW, waited_ms=0.0,
                    reentrant=False, detail="suppressed: hook runner not wired")
            continue

        try:
            future = _submit(row, payload, budget)
        except RuntimeError:
            # The pool is shutting down. Fail open and say nothing — this
            # is vori closing, not a hook misbehaving.
            continue

        waited = 0.0
        try:
            result = future.result(timeout=budget)
        except FutureTimeout:
            waited = (time.monotonic() - one_started) * 1000.0
            future.cancel()  # only bites if it never started; the strike is the real bound
            on_hang = str(row.get("on_hang") or ALLOW).strip().lower()
            v = BLOCK if on_hang == BLOCK else ALLOW
            strikes, just_paused = _record_strike(slug)
            name = row.get("name") or slug
            _speak(f"{name} didn't answer in {budget:g} seconds, so I "
                   f"{'held it back' if v == BLOCK else 'let it through'}.",
                   f"hook:{slug}")
            if just_paused:
                paused_now.append(slug)
                _speak(f"{name} has timed out {strikes} times in a row. "
                       f"I've paused it.", f"hook:{slug}")
            one = Verdict(verdict=v, hook=slug, timed_out=True,
                          reason=f"timed out after {budget:g}s"
                                 + (" — this hook blocks on hang" if v == BLOCK else ""))
            _record(slug, outcome="error", verdict=v, waited_ms=waited,
                    reentrant=False, detail=one.reason)
        except Exception as e:  # a hook body that raised is not a verdict
            waited = (time.monotonic() - one_started) * 1000.0
            _clear_strikes(slug)
            one = Verdict(verdict=ALLOW, hook=slug,
                          reason=f"hook errored: {type(e).__name__}: {e}")
            _record(slug, outcome="error", verdict=ALLOW, waited_ms=waited,
                    reentrant=False, detail=one.reason)
        else:
            waited = (time.monotonic() - one_started) * 1000.0
            _clear_strikes(slug)
            one = _verdict_from(result, row, slug, ev, payload)
            if one.verdict == CHANGE and best is not None and best.verdict == CHANGE:
                # Two rewrites of the same call do not compose. Stacking
                # them would make the final payload depend on the order two
                # unrelated definitions happen to sort in, and neither
                # author would have seen the other's edit. First one wins,
                # the second is recorded in full and not applied.
                one.reason = ((one.reason + " — ") if one.reason else "") + \
                    f"not applied: {names.get(best.hook, best.hook)} already rewrote this call"
            _record(slug, outcome="answered", verdict=one.verdict, waited_ms=waited,
                    reentrant=False, detail=one.reason, change=one.change_diff)

        one.waited_ms = waited
        if best is None or _NARROWNESS[one.verdict] > _NARROWNESS[best.verdict]:
            best = one
        if one.verdict == BLOCK:
            break

    if best is None:
        best = Verdict(verdict=ALLOW)
    if best.verdict == CHANGE and best.change_diff:
        # Gate 2, and it is deliberately here rather than at the moment the
        # hook answered: a rewrite that a later `block` overruled never
        # happened, and saying "I rewrote your command" about a call that
        # was then refused would be a plain untruth. Said once per applied
        # rewrite, every time, with no memory between firings.
        _speak(_change_sentence(names.get(best.hook, best.hook), best.change_diff),
               f"hook:{best.hook}")
    best.paused = paused_now
    best.waited_ms = (time.monotonic() - started) * 1000.0
    return best
