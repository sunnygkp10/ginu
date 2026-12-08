"""T3.7 — the model tier switch (design §2.9's last paragraph, NFR-2).

If the turbo STT pass misses **2.0 s** (`roles.ASR_PASS_CEILING_S`) at
warm-up on a CPU target, this machine drops to the `small` tier —
`small.en`, ≈ 250 MB — instead of the turbo model every other target ships.
The choice is persisted in `~/.vori/local.json` (machine-local, never the
vault: a tier is a fact about this machine's silicon, and the vault syncs
across machines).

**This module decides and persists. It does not build a backend, fetch a
weight, or reload `Ears`.** `roles.Implementation.build()`'s own docstring
already says who reads the persisted choice: the STT backend itself,
`~/.vori/local.json`, at its own build time — not as a parameter here. That
backend does not exist in this build yet (Phase 4, non-Mac); this module is
the seam it will call into, proved today with the fixture backend standing
in for it (FR-10's own test recipe: `VORI_BACKENDS=stt=fixture
VORI_FIXTURE_STT_DELAY=2.5`).

`remeasure_async()` is Settings › Engine › *Re-measure* (design §9) — the
one place this module DOES touch a live backend, and even there it only
re-runs the warm-up pass on whatever STT backend this process already
selected. It never selects a different one: switching which model file
loads is still the future CT2 backend's job, reading `read()` at its own
`build()` time, same as every other boot.

## The one rule this file exists to hold

**A fresh measurement is taken for exactly four reasons, and no others:**
first boot on this machine (nothing persisted yet), the accelerated
component newly present (`TRIGGER_ACCELERATOR_APPEARED` — the CPU-target
assumption behind a `small` verdict stops holding the moment a GPU shows
up), the STT engine itself changed (`TRIGGER_BACKEND_CHANGED` — a verdict
measured on torch says nothing about onnxruntime, which is exactly what
happened to the Surface when Windows ARM64 moved engines), and an explicit
ask (Settings › Engine › *Re-measure*, `TRIGGER_USER_REQUESTED`).
`should_measure()` is the one door every caller passes through to find out
which applies, if any — a laptop on battery having a slow evening must not
be able to flip its own tier, which is exactly what a fifth reason (a
timer, a boot-time heuristic, "if it looks slow") would let happen. Every
one of the four is a discrete fact about the machine, never a reading of
how fast it feels today. `run()` is built so a caller literally cannot
take a fresh measurement any other way: it is the only function here that
calls the `measure` callback it is handed, and it calls it at most once, and
only after `should_measure()` said yes.

## A ladder, when the backend has one

ct2 has two tiers and the original rule: over the ceiling is `small`, under
it is `turbo`. A backend may instead publish a `ladder` — its tiers largest
first, each with its pass cost relative to the first (`stt_whisper_onnx.py`:
`small`, `base`, `tiny`). Then `decide()` divides the measured pass by the
measured tier's cost to get this machine's speed and picks the largest tier
predicted to fit under the ceiling, or the smallest if none does. One
measurement, one decision — the walk down the ladder is arithmetic, never
a second timed pass — and a re-measure on a lower tier can climb back up
by the same arithmetic.

## The Mac exemption is unconditional

"The Mac never tiers: `mlx_whisper` has one candidate and its pass is
0.37 s" — true today, but `decide()` does not lean on that fact holding
forever. `target.startswith("darwin-")` refuses to look at `pass_s` at all
before returning `TURBO`, so a fixture forced to report 2.5 s on a
Mac-shaped `target` still comes back exempt. Structural exemption (only one
STT candidate on Apple silicon) and this explicit one are two different
locks on the same door; this module owns the second because it is the one a
test can turn independently of which backend happens to be installed.
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any, Callable

from . import roles

__all__ = [
    "TURBO", "SMALL", "BASE", "TINY",
    "REASON_MAC_EXEMPT", "REASON_NO_MEASUREMENT", "REASON_MEASURED",
    "TRIGGER_FIRST_BOOT", "TRIGGER_ACCELERATOR_APPEARED",
    "TRIGGER_BACKEND_CHANGED", "TRIGGER_USER_REQUESTED",
    "TierState", "read", "decide", "should_measure", "run",
    "run_from_report", "remeasure_async", "status",
]

TURBO = "turbo"
SMALL = "small"
#: The two tiers below `small`, for a backend whose `ladder` reaches them
#: (`stt_whisper_onnx.py` — `base.en`, `tiny.en`). ct2 has no such rows.
BASE = "base"
TINY = "tiny"

#: Why `decide()` landed on the tier it returned.
REASON_MAC_EXEMPT = "mac-exempt"
REASON_NO_MEASUREMENT = "no-measurement"
REASON_MEASURED = "measured"

#: Why `should_measure()` said yes. Closed vocabulary on purpose — see the
#: module docstring's one rule.
TRIGGER_FIRST_BOOT = "first_boot"
TRIGGER_ACCELERATOR_APPEARED = "accelerator_appeared"
TRIGGER_BACKEND_CHANGED = "backend_changed"
TRIGGER_USER_REQUESTED = "user_requested"

#: `local.json`'s slot for this module — a sibling of `app_update`,
#: `integrations`, and every other machine-local record (§storage `local
#: values that are neither vault nor view state`).
LOCAL_KEY = "model_tier"


@dataclass(frozen=True)
class TierState:
    """One decision, and everything a report line or a Settings row needs
    to explain it. `measured_s` is the pass that produced `tier` — `None`
    when there was nothing to measure (`REASON_NO_MEASUREMENT`) or when the
    Mac exemption never looked (`REASON_MAC_EXEMPT`)."""

    tier: str                       # TURBO | SMALL
    reason: str                     # REASON_*
    target: str                     # "os-arch", e.g. "linux-x64"
    accelerated: bool               # what this decision was made against
    measured_s: float | None
    measured_at: float              # time.time() of the write; 0.0 unwritten
    trigger: str                    # TRIGGER_* that caused this measurement
    backend: str = ""               # the STT backend measured; "" = not recorded
    measured_tier: str = ""         # the tier that ran the pass; "" = not recorded

    def as_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------
# `local.json` — read-modify-write, same shape as `integration_probe.py`'s
# ---------------------------------------------------------------------------

def _local_path():
    from ..storage import paths as storage_paths
    return storage_paths.local_json()


def _local() -> dict:
    import json
    try:
        with open(_local_path(), encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _persist(state: TierState) -> None:
    from ..state.disk import write_json_atomic
    path = str(_local_path())
    d = _local()
    d[LOCAL_KEY] = state.as_dict()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write_json_atomic(path, d)


def read() -> TierState | None:
    """The persisted decision, or `None` when this machine has never had
    one — the exact case `should_measure()` reads as `TRIGGER_FIRST_BOOT`.
    Read fresh off disk on every call, like every other `local.json` slot
    in this codebase: a second process (or a test simulating "next boot" by
    writing the file directly) must see what is actually there."""
    rec = _local().get(LOCAL_KEY)
    if not isinstance(rec, dict) or "tier" not in rec:
        return None
    return TierState(
        tier=str(rec.get("tier") or TURBO),
        reason=str(rec.get("reason") or REASON_MEASURED),
        target=str(rec.get("target") or ""),
        accelerated=bool(rec.get("accelerated")),
        measured_s=rec.get("measured_s"),
        measured_at=float(rec.get("measured_at") or 0.0),
        trigger=str(rec.get("trigger") or TRIGGER_FIRST_BOOT),
        backend=str(rec.get("backend") or ""),
        measured_tier=str(rec.get("measured_tier") or ""),
    )


# ---------------------------------------------------------------------------
# The decision — pure, no I/O
# ---------------------------------------------------------------------------

def decide(target: str, accelerated: bool, pass_s: float | None, *,
           trigger: str, backend: str = "", measured_tier: str = "",
           ladder: "tuple[tuple[str, float], ...] | None" = None) -> TierState:
    """§2.9's rule, for one measurement. No I/O — `run()` is what persists
    the result; this is the function a test calls to check the arithmetic
    without a filesystem in the way.

    The Mac check comes first and looks at nothing else: `target` starting
    `"darwin-"` returns `TURBO`/`REASON_MAC_EXEMPT` before `pass_s` is even
    read, which is what makes "whatever the pass reports" true rather than
    aspirational.

    With a `ladder` that contains `measured_tier`, the tier is the ladder's
    pick (`_from_ladder`); without one, ct2's two-tier rule.
    """
    now = time.time()
    common = dict(target=target, accelerated=accelerated, measured_at=now,
                  trigger=trigger, backend=backend, measured_tier=measured_tier)
    if target.startswith("darwin-"):
        return TierState(tier=TURBO, reason=REASON_MAC_EXEMPT,
                         measured_s=pass_s, **common)
    if pass_s is None:
        return TierState(tier=TURBO, reason=REASON_NO_MEASUREMENT,
                         measured_s=None, **common)
    picked = _from_ladder(ladder, measured_tier, pass_s)
    if picked is None:
        picked = SMALL if pass_s > roles.ASR_PASS_CEILING_S else TURBO
    return TierState(tier=picked, reason=REASON_MEASURED, measured_s=pass_s,
                     **common)


def _from_ladder(ladder, measured_tier: str, pass_s: float) -> str | None:
    """The largest tier whose predicted pass fits under the ceiling, the
    smallest when none does, or `None` when there is no usable ladder (no
    ladder, the measured tier not on it, a cost that is not positive)."""
    if not ladder:
        return None
    costs = dict(ladder)
    base = costs.get(measured_tier)
    if not base or base <= 0:
        return None
    speed = pass_s / base
    for t, cost in ladder:
        if speed * cost <= roles.ASR_PASS_CEILING_S:
            return t
    return ladder[-1][0]


# ---------------------------------------------------------------------------
# The gate — the one rule, enforced
# ---------------------------------------------------------------------------

def should_measure(target: str, accelerated: bool, *,
                   requested: bool = False, backend: str = "") -> str | None:
    """Which trigger applies right now, or `None` when none does.

    `requested=True` is Settings › Engine › *Re-measure* and always wins.
    Otherwise: nothing persisted yet (`TRIGGER_FIRST_BOOT`), or the
    persisted decision was made without acceleration and this probe now has
    it (`TRIGGER_ACCELERATOR_APPEARED` — the direction that matters is
    none-to-some, because that is the direction that invalidates a `small`
    verdict; acceleration disappearing does not un-invalidate one and is
    not this module's business to chase), or `backend` names an STT engine
    other than the one the persisted pass ran on (`TRIGGER_BACKEND_CHANGED`
    — a record from before engines were recorded counts as a different
    one, once). A caller that passes no `backend` never sees that trigger.
    An ordinary boot on an unchanged machine returns `None`, and `run()`
    will not so much as call `measure`.
    """
    if requested:
        return TRIGGER_USER_REQUESTED
    state = read()
    if state is None:
        return TRIGGER_FIRST_BOOT
    if accelerated and not state.accelerated:
        return TRIGGER_ACCELERATOR_APPEARED
    if backend and state.backend != backend:
        return TRIGGER_BACKEND_CHANGED
    return None


def run(target: str, accelerated: bool,
        measure: Callable[[], "float | None"], *,
        requested: bool = False,
        on_switch: "Callable[[TierState], None] | None" = None,
        backend: str = "", measured_tier: str = "",
        ladder: "tuple[tuple[str, float], ...] | None" = None) -> TierState:
    """The one door. Reads the persisted state back unchanged when
    `should_measure()` finds no trigger — `measure` is not called at
    all — and otherwise calls `measure` exactly once, decides, persists,
    and returns the new state.

    `on_switch(new_state)` fires only when the *value* of the tier actually
    changed from what was persisted before this call (never on a
    re-measurement that reconfirms the same tier) — the hook the real
    caller hangs "switch the loaded model" off, and a caller that never
    changed anything must not re-run it.

    `backend`, `measured_tier` and `ladder` describe the STT backend that
    `measure` times; see `should_measure()` and `decide()`.
    """
    trigger = should_measure(target, accelerated, requested=requested,
                             backend=backend)
    if trigger is None:
        existing = read()
        if existing is not None:
            return existing
        # should_measure() only returns None when read() found something;
        # this branch is unreachable in practice and exists so a caller
        # that raced a delete of local.json still gets an answer rather
        # than None where a TierState is promised.
        trigger = TRIGGER_FIRST_BOOT

    before = read()
    pass_s = measure()
    state = decide(target, accelerated, pass_s, trigger=trigger,
                   backend=backend, measured_tier=measured_tier, ladder=ladder)
    _persist(state)
    if on_switch is not None and (before is None or before.tier != state.tier):
        on_switch(state)
    return state


def run_from_report(report: Any, *, requested: bool = False,
                    on_switch: "Callable[[TierState], None] | None" = None,
                    ) -> TierState:
    """`run()`, fed from the `report.Report` this same boot already built.

    The STT row's `measured_s` IS the pass this decides on, so a trigger
    firing here costs nothing beyond what `report.build()` already paid —
    no second warm-up. `report` is read structurally (`.target`,
    `.accelerated`, `.roles`) rather than imported: the dependency in this
    codebase runs `report.py → select.py`/`budget.py`, nothing reads
    `report.py` back, and this function is not the exception that starts.
    The STT row's `backend`, `tier` and `ladder` are read the same
    way, and a row without them (an older report shape) is ct2's rule.
    """
    stt = report.roles.get(roles.STT)
    present = stt is not None and not stt.absent
    if present and roles.is_accelerated(stt):
        return _unchanged(report.target, report.accelerated)
    pass_s = stt.measured_s if present else None
    return run(report.target, report.accelerated, lambda: pass_s,
               requested=requested, on_switch=on_switch,
               **(_describe(stt) if present else {}))


def _unchanged(target: str, accelerated: bool) -> TierState:
    """What an accelerated STT backend's measurement leaves behind: nothing.

    The tier record is a fact about this machine's CPU (build tasks D5). A
    pass timed on a GPU says nothing about which CPU model fits, and
    persisting its `turbo` would make the CPU candidate look for turbo
    weights the day the GPU is demoted (F2). So the persisted state comes
    back unchanged, or the no-measurement default when there is none, and
    nothing is written."""
    existing = read()
    if existing is not None:
        return existing
    return decide(target, accelerated, None, trigger=TRIGGER_FIRST_BOOT)


def _describe(row: Any) -> dict:
    """`run()`'s three backend keywords, read off anything that carries
    them — a `report.RoleReport` or a live backend object."""
    ladder = getattr(row, "ladder", None)
    name = getattr(row, "backend", None)
    if not isinstance(name, str):
        name = getattr(row, "id", "")
    return {
        "backend": str(name or ""),
        "measured_tier": str(getattr(row, "tier", "") or ""),
        "ladder": tuple(ladder) if ladder else None,
    }


# ---------------------------------------------------------------------------
# Settings › Engine › Re-measure — the one live path
# ---------------------------------------------------------------------------

_lock = threading.RLock()
_running = False
_checked_at = 0.0


def status() -> dict:
    """`{"running": …, "checked_at": …, "serving": …}` — a Settings row's own
    state while a re-measure is in flight, the same shape
    `cli_discovery.refresh_state` uses for the sibling *Refresh status*
    control. `serving` is `"gpu"` while an accelerated STT backend serves
    (the tier does not apply right now) and `"cpu"` otherwise; it reads the
    selection already made and never makes one."""
    with _lock:
        return {"running": _running, "checked_at": _checked_at,
                "serving": _serving()}


def _serving() -> str:
    try:
        from . import select as select_mod
        sel = select_mod.selections().get(roles.STT)
    except Exception:
        return "cpu"
    if sel is None or sel.absent:
        return "cpu"
    return "gpu" if roles.is_accelerated(sel.backend) else "cpu"


def _live_backend():
    """The STT backend this process already selected, or `None`."""
    from . import select as select_mod
    sel = select_mod.choose(roles.STT)
    return None if sel.absent else sel.backend


def _measure_live() -> "float | None":
    """One fresh warm-up pass against whichever STT backend this process
    already selected — `select.choose(roles.STT)` off its normal cache, so
    this never selects or builds a new one. `None` when STT has no backend
    at all: an absent role, or a role nothing has selected yet because this
    session never loaded `Ears` (`no_ears`) — the caller decides what that
    means for the button; this just refuses to conjure a number."""
    from . import budget as budget_mod
    from . import select as select_mod
    sel = select_mod.choose(roles.STT)
    if sel.absent:
        return None
    wr = budget_mod.warm({roles.STT: sel})
    m = wr.measurements.get(roles.STT)
    return m.measured_s if m is not None else None


def switch_live(state: TierState) -> None:
    """`on_switch` for the live session: move the loaded STT backend to the
    new tier if it can (`retier()`), so the session that measured a miss
    is the one that gets faster. A backend without `retier()` (ct2, which
    switches at its next build) or one that refuses (the tier's files not
    on disk) keeps the model it has — never a session without ears."""
    try:
        live = _live_backend()
        retier = getattr(live, "retier", None)
        if retier is not None and retier(state.tier):
            from .. import ui
            ui.event(ui.KIND_NOTICE,
                     f"   speech recognition switched to the {state.tier} "
                     f"model ({state.measured_s:.2f}s pass on "
                     f"{state.measured_tier or 'the previous model'})", ui.QUIET)
    except Exception:
        pass


def remeasure_async() -> tuple[bool, str]:
    """Settings › Engine › *Re-measure*. Hands the real pass off to a
    daemon thread and returns immediately — an act handler runs on the
    connection's reader thread and must not block it on a warm-up pass —
    and refuses a second one while the first is still running rather than
    queueing or racing two writes to `local.json`.
    """
    global _running
    with _lock:
        if _running:
            return False, "already re-measuring"
        _running = True

    def go() -> None:
        global _running, _checked_at
        try:
            from . import select as select_mod
            hw = select_mod.probe()
            live = _live_backend()
            if live is not None and roles.is_accelerated(live):
                state = _unchanged(hw.target, hw.gpu != roles.GPU_NONE)
            else:
                state = run(hw.target, hw.gpu != roles.GPU_NONE, _measure_live,
                            requested=True, on_switch=switch_live,
                            **(_describe(live) if live is not None else {}))
            from ..state import machinepen
            machinepen.note_model_tier(state.as_dict())
        finally:
            with _lock:
                _running = False
                _checked_at = time.time()

    threading.Thread(target=go, name="model-tier-remeasure",
                     daemon=True).start()
    return True, "re-measuring the STT warm-up pass…"
