"""Which backend fills each of the seven inference roles on this machine.

Design §2.8, FR-3, FR-33. T1.4. The table below is data: a role, a target
key, an ordered list of candidates. The selector probes the machine once,
imports the first candidate that says it can run here, builds it, and
reports what it passed over on the way.

It is the sibling of `vori/platform/select.py` and shares its vocabulary,
its target key, its override parser and three of its sentences
(`vori/capability.py`). The three rules are the same in both:

- **Nothing is selected at import time.** A backend module is imported only
  when it is chosen (§2.8 item 4), so a machine that never selects
  `mlx_whisper` never imports mlx, and `import vori.inference.select`
  costs nothing. That is what lets the packaging scripts, the report and
  the offline tests read the table without 2 GB of wheels behind it.
- **An override refuses rather than falling back.** `VORI_BACKENDS=stt=ct2`
  on a Mac is a start-up refusal with the reason, not a quiet return to
  `mlx_whisper`. Falling back would hand the operator a session that is not
  the one they asked for and print a report they would have to read closely
  to notice — ADR 0035's fail-closed rule, applied to a name they typed
  (FR-33).
- **A role with no implementation is absent, with a sentence.** Not an
  exception, not a stub that returns a plausible number: `Absent(role,
  reason)`, which every consumer above the seam already has a degrade path
  for. Absence is the supported state of a machine, not its failure (FR-2).

Two differences from the platform seam, both of them §2.8's:

1. `available()` here takes the `Hardware` that `probe()` found, because
   what a backend can do depends on the machine and not only on the target
   — `ct2` with CUDA and `ct2` without are the same candidate with
   different answers.
2. There is no `verify()` retry loop. A model either loads or it does not;
   the intermittent-self-check problem is audio's, and the loop that solves
   it lives with audio in the platform selector.

**What is not here.** The `audio` row of §2.8's table is the platform
seam's (`platform/select.py`, `CANDIDATES[services.AUDIO]`) and stays
there; it is not stubbed here and must not be added here. Weight fetching
is `weights.py`'s — a candidate whose weights are not on disk answers
`Availability.no(roles.WEIGHTS_NOT_FETCHED)` from its own `available()`,
which is absent *for now* and says which. Timing is `budget.py`'s (T1.6).
Rendering is `report.py`'s (T1.9).
"""
from __future__ import annotations

import importlib
import importlib.util
import inspect
import os
import subprocess
import threading
from dataclasses import dataclass

from .. import capability as cap
from ..capability import (ANY, OFF, SelectionRefused, Tried, check_namespace,
                          elsewhere, import_implementation, nothing_worked,
                          overrides_for, row_for, target_key)
from . import roles

__all__ = ["probe", "Candidate", "CANDIDATES", "OVERRIDE_ONLY", "Selection",
           "SelectionRefused", "Tried", "choose", "use", "choose_all",
           "demote", "demotion_notice", "demotions", "accelerated_tried",
           "accelerator_probe_pending", "probe_accelerators",
           "selections", "reset"]


# ---------------------------------------------------------------------------
# What a selection is
# ---------------------------------------------------------------------------

class Selection(cap.Selection):
    """What the seam chose for one role, and what it passed over.

    The record is `capability.Selection` — the same one the platform seam
    fills — because §2.10's report prints roles and services in one object
    and a consumer that has to know which seam an entry came from before it
    can read it is a consumer with two code paths for one fact. This
    subclass adds three readings of that record and no new state:

    - `role` is `capability`, spelled the way this seam spells it.
    - `backend` is §2.8's `Selection(role, backend | None, …)`: the built
      object, or **`None` when the role is absent**. It is for the report
      and for `if sel.backend is None`. The value callers hold is `slot`,
      which holds the `Absent` and its reason — reach for `backend` to ask
      whether there is one, and for `slot` to use it.
    - `absent` / `reason` read `roles.Absent` rather than
      `capability.Absent`. The two classes are the same shape and are on
      their way to being the same class (`capability.py`'s outstanding
      convergence); until they are, an `isinstance` written for one does
      not see the other, and this seam's absences are `roles.Absent`.

    `tried` is §2.8's `candidates`: every candidate considered, in order,
    with the reason each one was passed over and an empty reason against
    the one that won.
    """

    @property
    def role(self) -> str:
        return self.capability

    @property
    def backend(self):
        return None if self.absent else self.slot

    @property
    def absent(self) -> bool:
        return roles.is_absent(self.slot)

    @property
    def reason(self) -> str:
        return roles.reason_of(self.slot) or ""


# ---------------------------------------------------------------------------
# The machine
# ---------------------------------------------------------------------------

def probe() -> roles.Hardware:
    """What this machine is, for the backends to answer `available()` from.

    Memoised: the hardware does not change under a running session, and the
    `sysctl` call and the accelerated-component probe below should happen
    once rather than once per role. `reset()` clears it.

    This is deliberately the cheap half of §2.8 item 1. The expensive half
    — "can this backend actually decode?" — belongs to the backend, which
    is why `available()` takes the `Hardware` rather than doing its own
    detection: seven backends asking `torch.cuda.is_available()` seven
    times is seven imports of torch on a machine that may not want one.
    """
    global _hardware
    with _lock:
        if _hardware is None:
            os_name, arch = cap.detect_target()
            _hardware = roles.Hardware(
                os=os_name, arch=arch,
                cpu_cores=_cpu_cores(os_name), gpu=_gpu(os_name, arch),
            )
        return _hardware


def _cpu_cores(os_name: str) -> int:
    """Physical cores, best effort, never raising.

    The consumer is CT2's `inter_threads`/`intra_threads`, where counting
    hyperthreads as cores costs throughput; it is a tuning number, not a
    correctness one. So a machine we cannot ask degrades to the logical
    count rather than to a crash at start-up — refusing to boot because
    `sysctl` moved would be a far worse trade than an over-large thread
    count on one target.
    """
    try:
        if os_name == "darwin":
            out = subprocess.run(["sysctl", "-n", "hw.physicalcpu"],
                                 capture_output=True, text=True, timeout=2)
            got = int(out.stdout.strip())
            if got > 0:
                return got
        elif os_name == "linux":
            seen = set()
            physical = core = None
            with open("/proc/cpuinfo", encoding="utf-8") as f:
                for line in f:
                    key, _, value = line.partition(":")
                    key, value = key.strip(), value.strip()
                    if key == "physical id":
                        physical = value
                    elif key == "core id":
                        core = value
                    elif not line.strip() and core is not None:
                        seen.add((physical, core))
                        physical = core = None
            if core is not None:
                seen.add((physical, core))
            if seen:
                return len(seen)
    except Exception:
        pass
    return os.cpu_count() or 1


#: Where the accelerated-component probe lives. §2.8 item 1's `cuda` rule
#: is `ctranslate2.get_cuda_device_count() > 0` / `torch.cuda.is_available()`
#: — two calls into an inference runtime, and an inference runtime is
#: imported under `backends/` or not at all (design §1 question 1,
#: `scripts/check_seam_imports.py`, which counts a deferred import inside a
#: function body the same as one at module scope). So the selector asks
#: rather than probes, which is also what §2.8 says in its own words: *each
#: probe lives in the backend that needs it*.
#:
#: The module is not in this build yet — it arrives with the CUDA targets
#: it is about — and its absence is an ordinary `GPU_NONE`, the same
#: not-built-yet answer every unbuilt candidate in the table gives. It is
#: not consulted at all on Apple silicon, which returns above it. Nothing
#: selects wrongly in the meantime: a backend that needs CUDA refuses in
#: its own `available(hardware)`, and the only thing a coarse answer costs
#: today is the report's `gpu:` line on a machine whose targets have no
#: rows yet.
ACCELERATOR = f"{__package__}.backends._accel"


def _gpu(os_name: str, arch: str) -> str:
    """`GPU_APPLE`, `GPU_CUDA`, `GPU_DML` or `GPU_NONE` — §2.8 item 1's rule.

    A promise about what can be *used*, not a description of what is
    plugged in: an NVIDIA card with no accelerated component in the bundle
    is `GPU_NONE`, because that is the truthful answer to the only question
    a backend asks this field. `cuda` therefore needs two yeses — the
    component is in the build, and its own probe agrees.

    A probe that raises (a half-installed CUDA runtime, a driver mismatch)
    is a `no`, not a crash: the machine still has a perfectly good CPU
    path, and refusing to start over a graphics driver would be absurd.
    """
    if os_name == "darwin" and arch == "arm64":
        return roles.GPU_APPLE
    try:
        if importlib.util.find_spec(ACCELERATOR) is None:
            return roles.GPU_NONE
        got = importlib.import_module(ACCELERATOR).gpu()
    except Exception:
        return roles.GPU_NONE
    return (got if got in (roles.GPU_CUDA, roles.GPU_APPLE, roles.GPU_DML)
            else roles.GPU_NONE)


def _accelerator():
    """`backends/_accel`, or None when it is not in this build or will not
    import. Same door `_gpu` uses."""
    try:
        if importlib.util.find_spec(ACCELERATOR) is None:
            return None
        return importlib.import_module(ACCELERATOR)
    except Exception:
        return None


def _row_names(role: str, target: str) -> list[str]:
    return [c.name for c in row_for(CANDIDATES.get(role, {}), target)]


def accelerator_probe_pending(role: str) -> bool:
    """Would selecting `role` now run a first, synchronous accelerator probe
    (up to `roles.ACCEL_PROBE_FIRST_TIMEOUT_S`)? Only when a GPU candidate
    is in this target's row and its device probe has no cached verdict.
    For the start-up stage line; never spawns, never raises."""
    mod = _accelerator()
    if mod is None:
        return False
    try:
        target = probe().target
        return bool(mod.first_probe_pending(target, _row_names(role, target)))
    except Exception:
        return False


def probe_accelerators(role: str) -> None:
    """Run the pending first probes for `role` now, under the caller's
    stage line, so the selection that follows reads cached verdicts."""
    mod = _accelerator()
    if mod is None:
        return
    try:
        target = probe().target
        mod.probe_devices(target, _row_names(role, target))
    except Exception:
        pass


# ---------------------------------------------------------------------------
# The candidate table
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Candidate:
    """One backend of one role: the name it is known by, and its module.

    `name` is the string the candidate table, `VORI_BACKENDS` and the
    report all use, and it must equal the module's own `id` — a module
    filed under a name that is not its own is a loud mismatch here rather
    than a silently unreachable backend (ADR 0035's rule about ids, applied
    to the one id a person types).
    """

    name: str
    module: str
    package: str = f"{__package__}.backends"

    @property
    def path(self) -> str:
        """The importable module path. `package` is
        `vori.inference.backends` for everything real; a test points it at
        a fixture package so the walk can be exercised without the
        backends existing."""
        return f"{self.package}.{self.module}"


def _c(name: str, module: str) -> Candidate:
    return Candidate(name, module)


#: role → target key → ordered candidates, exactly §2.8's table. The `*`
#: row is every target with no row of its own; an empty tuple there (or no
#: row at all) is a **declared absence**, reported as §2.8's `no
#: implementation for <target> in this release`.
#:
#: Unlike the platform seam's table, this one has wildcard rows, and it
#: should: a model backend is portable in a way an OS service is not —
#: `kokoro_torch` runs wherever torch does, and writing it out once per
#: target would be three places to forget. Where portability stops, the
#: target gets its own row: `mlx_whisper` is Apple silicon's and `ct2` is
#: everyone else's; `mlx_lm` is Apple silicon's and addressing is honestly
#: absent elsewhere until a portable classifier exists.
#:
#: The modules are T1.3's names. Most of them are not in the tree yet, and
#: a candidate that is not built reads as "not built yet (<path>)" in the
#: report — an honest absence rather than a crash, which is what lets this
#: selector land before the backends it selects.
#:
#: **There is no `audio` row here and there must not be one.** §2.8 prints
#: audio in the same report and gives it the same rules, but it is a
#: platform service, selected by `vori/platform/select.py` from
#: `CANDIDATES[services.AUDIO]`, before the models load. Adding a row here
#: would be a second selector for one device.
CANDIDATES: dict[str, dict[str, tuple[Candidate, ...]]] = {
    roles.STT: {
        "darwin-arm64": (_c("mlx_whisper", "stt_mlx_whisper"),),
        # Linux plan L33 (activation commit 2, D15): CTranslate2 on an
        # NVIDIA card first, the same ct2 on the CPU behind it. `ct2_cuda`
        # says no without a GPU, driver, fetched cuBLAS or a passing decode
        # probe, and demotes to `ct2` on any failure; linux-arm64 is not in
        # this row and still reaches `ANY`. Revertible on its own.
        "linux-x64": (_c("ct2_cuda", "stt_ct2_cuda"), _c("ct2", "stt_ct2")),

        # CTranslate2 has no win_arm64 wheel and none is planned (B1) — `ct2`
        # is not in this row at all, so there is nothing to fall past. Its own
        # row, not a fallback bolted onto `ANY`'s: the `ANY` row below is unchanged and
        # `ct2` stays the pick on every target that reaches it.
        # onnxruntime first: torch's win_arm64 wheel ran a pass in ~5 s on
        # the Surface. torch
        # stays behind it for a machine whose ONNX weights are not fetched.
        # Windows GPU build tasks W20 (activation, revertible on its own):
        # turbo on a DirectX 12 GPU first, on both Windows targets. It says
        # no without a passing stage-1 and stage-2 probe and demotes to the
        # CPU candidate behind it on any failure.
        "windows-arm64": (_c("whisper_dml", "stt_whisper_dml"),
                          _c("whisper_onnx", "stt_whisper_onnx"),
                          _c("torch_whisper", "stt_torch_whisper")),
        "windows-x64": (_c("whisper_dml", "stt_whisper_dml"),
                        _c("ct2", "stt_ct2")),
        ANY: (_c("ct2", "stt_ct2"),),
    },
    roles.TTS: {
        # Same reason, same order: torch Kokoro ran at about real time on
        # the Surface (§3 of the same note).
        "windows-arm64": (_c("kokoro_onnx", "tts_kokoro_onnx"),
                          _c("kokoro_torch", "tts_kokoro_torch")),
        ANY: (_c("kokoro_torch", "tts_kokoro_torch"),),
    },
    roles.VAD: {
        ANY: (_c("silero_torch", "vad_silero_torch"),
              _c("silero_onnx", "vad_silero_onnx")),
    },
    roles.TURN: {
        ANY: (_c("smartturn_onnx", "turn_smartturn_onnx"),),
    },
    roles.ADDRESSING: {
        "darwin-arm64": (_c("mlx_lm", "addressing_mlx_lm"),),
        # An explicit empty row, not a missing one. Addressing has no
        # portable local classifier, and §2.5/T1.5 make the role's absence
        # a reported state the session runs in — every utterance takes the
        # existing abstain-accepts path. Writing the emptiness down is how
        # the report can say so in a sentence.
        ANY: (),
    },
    roles.FINGERPRINT: {
        ANY: (_c("resemblyzer", "fingerprint_resemblyzer"),),
    },
    roles.EMBEDDING: {
        ANY: (_c("minilm_torch", "embed_minilm_torch"),),
    },
}

#: Backends that are reachable on every target but are **not** in the walk:
#: only an override can select one.
#:
#: The fixture (T1.2) is the whole list, and the reason is that it always
#: says yes. A backend that is available everywhere, sitting in an ordered
#: row, is a backend that wins the moment the real one above it declines —
#: so a laptop whose weights had not finished downloading would come up
#: transcribing "Fixture transcript, 3 seconds." and reporting itself
#: healthy. That is precisely the "proceeded with something weaker than the
#: record asked for" failure ADR 0035 forbids. Naming it is safe because
#: naming it is deliberate: `VORI_BACKENDS=stt=fixture` is a sentence
#: somebody typed.
OVERRIDE_ONLY: tuple[Candidate, ...] = (Candidate("fixture", "fixture"),)


# ---------------------------------------------------------------------------
# Choosing
# ---------------------------------------------------------------------------

#: Re-entrant and held across the whole selection, not just around the
#: cache: two threads arriving at `choose("stt")` at once must not both
#: load Whisper. Re-entrant because `probe()` takes it too.
_lock = threading.RLock()
_chosen: dict[str, Selection] = {}
#: role → (table, target, hardware) the memoised selection was walked with,
#: so `demote()` walks the same row from where the first walk stopped.
_walked: dict[str, tuple[dict, str, roles.Hardware]] = {}
#: role → [(candidate demoted, reason, candidate it landed on)] for every
#: backend `demote()` moved off, in order: what the report's one notice line
#: per demotion is built from.
_demoted: dict[str, list[tuple[str, str, str]]] = {}
_hardware: roles.Hardware | None = None


def choose(role: str, *, table: dict | None = None, target: str | None = None,
           hardware: roles.Hardware | None = None,
           overrides: dict[str, str] | None = None) -> Selection:
    """Select the backend for `role` on this machine.

    Memoised. A role is one loaded model — one Whisper, one Kokoro — and
    `VoiceSession.start()` selects every role once, before the models load
    (§2.8 item 4). The cache is what keeps "selected once, reported once"
    true when a later caller asks again.

    The four keyword arguments are for tests and take the call off the
    cache entirely: a test's fixture table must never become the process's
    answer. `target` defaults to the probed hardware's, so the two can
    never disagree about which row is being read.

    Raises `roles.UnknownRole` for a name nothing mints, and
    `SelectionRefused` for an override that cannot be honoured or a backend
    module that is in the build and raises on import. It never raises
    because the machine lacks something — that answer is an `Absent` in
    `Selection.slot`.
    """
    roles.check_role(role)
    direct = any(x is not None for x in (table, target, hardware, overrides))
    if direct:
        hw = probe() if hardware is None else hardware
        return _select(role,
                       CANDIDATES if table is None else table,
                       hw.target if target is None else target,
                       hw, overrides or {})

    with _lock:
        hit = _chosen.get(role)
        if hit is not None:
            return hit
        check_namespace()
        hw = probe()
        sel = _select(role, CANDIDATES, hw.target, hw,
                      overrides_for(roles.ROLES))
        _chosen[role] = sel
        _walked[role] = (CANDIDATES, hw.target, hw)
        return sel


def use(role: str, **kw):
    """`choose(role).slot` — the backend, or an `Absent`.

    The ordinary call. Narrow with `roles.is_absent()` where there is a
    degrade path, which is almost everywhere, and `roles.require(slot,
    door=…)` where there is not.
    """
    return choose(role, **kw).slot


def choose_all(**kw) -> dict[str, Selection]:
    """Select every role, in `ROLES` order — which is the report's order.

    No role goes first here. The platform seam selects audio before
    everything else because a session with no audio should say so before it
    spends thirty seconds loading Whisper (§2.8 item 4); by the time this
    runs, that has already been decided.
    """
    return {r: choose(r, **kw) for r in roles.ROLES}


def demote(role: str, reason: str, *, failed: str | None = None) -> Selection:
    """The chosen backend for `role` stopped working: choose the next one.

    For an accelerated backend that failed after selection — at warm-up or
    mid-session (`roles.AcceleratorFailed`). The memoised selection's row is
    walked again from the candidate after the one that won, with the winner
    recorded in `tried` as `Tried(name, reason)`, and the result replaces
    the memo so the report and every later `choose(role)` see the truth.

    Never raises for a machine that has nothing left: the answer is then an
    `Absent` with `nothing_worked()`'s sentence, stored and returned, the
    same as a first walk that found nothing. It names no provider; the
    reason is the caller's sentence.

    An overridden selection (`VORI_BACKENDS`) is returned unchanged — the
    operator named one backend and gets that one or a refusal, never a
    quiet substitute; the caller logs that the override is holding. An
    absent selection is returned unchanged too: there is nothing to demote.
    A role with no selection yet raises `LookupError`; demoting what was
    never chosen is the caller's bug.

    `failed` names the candidate the caller saw fail. When the selection has
    already moved past it (a second caller reporting the same failure), the
    current selection is returned unchanged rather than demoted again.
    """
    roles.check_role(role)
    with _lock:
        sel = _chosen.get(role)
        if sel is None:
            raise LookupError(f"{role} has not been selected; nothing to demote")
        if sel.overridden or sel.absent:
            return sel
        if failed is not None and sel.name != failed:
            return sel
        table, target, hw = _walked[role]
        row = tuple(row_for(table.get(role, {}), target))
        names = [c.name for c in row]
        rest = (row[names.index(sel.name) + 1:] if sel.name in names
                else tuple(c for c in row if c.name != sel.name))
        tried = [t for t in sel.tried if t.name != sel.name]
        tried.append(Tried(sel.name, str(reason).strip() or "demoted"))
        new = _walk(role, rest, target, hw, tried)
        _chosen[role] = new
        _demoted.setdefault(role, []).append(
            (sel.name, str(reason).strip() or "demoted",
             new.name if not new.absent else "nothing"))
        return new


def demotions(role: str) -> list[tuple[str, str, str]]:
    """`(candidate, reason, landed on)` for every backend `demote()` moved
    `role` off in this process, oldest first. A copy."""
    with _lock:
        return list(_demoted.get(role, ()))


def accelerated_tried(role: str) -> list[Tried]:
    """The `tried` entries of `role`'s selection that name an accelerated
    candidate (`roles.is_accelerated` on its module) and carry a reason: a
    GPU backend that was unavailable or was demoted. Reads modules the walk
    already imported; imports nothing."""
    import sys

    with _lock:
        sel = _chosen.get(role)
        walked = _walked.get(role)
    if sel is None or walked is None:
        return []
    table, target, _hw = walked
    paths = {c.name: c.path for c in row_for(table.get(role, {}), target)}
    out = []
    for t in sel.tried:
        mod = sys.modules.get(paths.get(t.name, ""))
        if t.why and mod is not None and roles.is_accelerated(mod):
            out.append(t)
    return out


def demotion_notice(role: str, reason: str, name: str) -> str:
    """The one line a demotion is announced with — shown on the machine
    panel, never spoken. `Ears` logs it and the report rebuilds it from
    `Selection.tried`, so the panel and the log say the same words."""
    return f"{role}: GPU failed ({reason}) — using {name} on CPU"


def selections() -> dict[str, Selection]:
    """Every selection made so far, for the start-up report (§2.10, T1.9).
    A copy: the report must not be able to edit what was chosen."""
    with _lock:
        return dict(_chosen)


def reset() -> None:
    """Forget every selection and the probe. For tests, and for nothing
    else — a session that re-selected mid-flight would leave the previous
    backend's threads, locks and loaded weights running with nobody holding
    them."""
    global _hardware
    with _lock:
        _chosen.clear()
        _walked.clear()
        _demoted.clear()
        _hardware = None


# ---------------------------------------------------------------------------
# The walk
# ---------------------------------------------------------------------------

def _select(role: str, table: dict, target: str, hardware: roles.Hardware,
            overrides: dict[str, str]) -> Selection:
    row: tuple[Candidate, ...] = tuple(row_for(table.get(role, {}), target))
    wanted = overrides.get(role)

    if wanted == OFF:
        return Selection(role, roles.Absent(role, roles.DISABLED_BY_OVERRIDE),
                         overridden=True)

    if wanted is not None:
        return _forced(role, table, target, row, hardware, wanted)

    return _walk(role, row, target, hardware, [])


def _walk(role: str, row: tuple[Candidate, ...], target: str,
          hardware: roles.Hardware, tried: list[Tried]) -> Selection:
    """The first candidate in `row` that loads, says yes and builds.
    `tried` arrives holding whatever was passed over before `row` began."""
    for cand in row:
        module, why = _load(cand, role)
        if module is None:
            tried.append(Tried(cand.name, why))
            continue
        ok = _usable(module, cand, hardware)
        if not ok:
            tried.append(Tried(cand.name, ok.reason))
            continue
        built, why = _build(module, cand, role)
        if built is None:
            tried.append(Tried(cand.name, why))
            continue
        tried.append(Tried(cand.name))
        return Selection(role, built, name=cand.name,
                         id=_id_of(built, cand.name), tried=tuple(tried))

    return Selection(role, roles.Absent(role, nothing_worked(target, tried)),
                     tried=tuple(tried))


def _forced(role: str, table: dict, target: str, row: tuple[Candidate, ...],
            hardware: roles.Hardware, wanted: str) -> Selection:
    """An override names one backend. It runs, or start-up refuses.

    No fallback, no second candidate, and no "it was nearly what you asked
    for". The operator named one thing; the alternative to running it is
    saying why it cannot be run, while somebody is standing there to read
    the sentence (§2.8 item 3, FR-33, ADR 0035).
    """
    cand = next((c for c in row + OVERRIDE_ONLY if c.name == wanted), None)
    if cand is None:
        raise SelectionRefused(
            f"VORI_BACKENDS asks for {role}={wanted}, which is not a backend "
            f"for {role} on {target}. "
            f"{elsewhere(table, role, wanted, target, _extra_names())}")

    module, why = _load(cand, role)
    if module is None:
        raise SelectionRefused(
            f"VORI_BACKENDS asks for {role}={wanted}, which cannot be used "
            f"on this machine: {why}")
    ok = _usable(module, cand, hardware)
    if not ok:
        raise SelectionRefused(
            f"VORI_BACKENDS asks for {role}={wanted}, which cannot be used "
            f"on this machine: {ok.reason}"
            + (f" ({ok.hint})" if ok.hint else ""))
    built, why = _build(module, cand, role)
    if built is None:
        raise SelectionRefused(
            f"VORI_BACKENDS asks for {role}={wanted}, which cannot be used "
            f"on this machine: {why}")
    return Selection(role, built, name=cand.name, id=_id_of(built, cand.name),
                     overridden=True, tried=(Tried(cand.name),))


def _extra_names() -> tuple[str, ...]:
    """The override-only names, for the "Known here:" list in a refusal.
    Omitting them would send someone who mistyped `fixture` looking for a
    backend the message had just implied does not exist."""
    return tuple(c.name for c in OVERRIDE_ONLY)


def _load(cand: Candidate, role: str):
    """Import a candidate's module and check it is filed under its own name.

    Two contract checks, both of which refuse rather than skipping: a
    module whose `id` is not the name the table files it under, and a
    module that does not claim this role. Either one is an unreachable
    backend — the table would be pointing at something that is not there —
    and a walk that quietly moved to the next candidate would turn a
    packaging mistake into a silently different session.
    """
    module, why = import_implementation(cand.path, role, cand.name)
    if module is None:
        return None, why

    claimed_id = getattr(module, "id", None)
    claimed = _claims(module)
    if claimed_id != cand.name or role not in claimed:
        raise SelectionRefused(
            f"{cand.path} is filed in the table as {role}={cand.name} but "
            f"calls itself {'/'.join(claimed) or '<no role>'}={claimed_id}. "
            f"One of the two is wrong, and a mismatch here is a backend "
            f"nothing can reach.")
    if len(claimed) > 1 and not _takes_role(module, cand):
        raise SelectionRefused(
            f"{cand.path} claims {len(claimed)} roles but its build() takes "
            f"no argument, so it has no way to know which one to build. A "
            f"module that fills more than one role declares `role` as the "
            f"tuple of them and takes the role in build(role).")
    return module, ""


def _claims(module) -> tuple[str, ...]:
    """The roles a module says it fills.

    `roles.Implementation` is one module, one role, and every real backend
    is exactly that. A module may instead declare a *tuple* of roles, which
    the fixture does because it is one deterministic double for all seven
    (T1.2) and seven copies of it would be seven things to keep in step.
    That is the only widening, and it costs the multi-role module one
    obligation: its `build()` takes the role.
    """
    claimed = getattr(module, "role", None)
    if claimed is None:
        return ()
    if isinstance(claimed, str):
        return (claimed,)
    try:
        return tuple(str(r) for r in claimed)
    except TypeError:
        return ()


def _takes_role(module, cand: Candidate) -> bool:
    """Whether this module's `build()` wants the role passed to it."""
    fn = getattr(module, "build", None)
    if fn is None:
        raise SelectionRefused(
            f"{cand.path} has no build(); every backend module constructs "
            f"its role object (roles.Implementation)")
    try:
        params = [p for p in inspect.signature(fn).parameters.values()
                  if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    except (TypeError, ValueError):
        return False
    return bool(params)


def _usable(module, cand: Candidate, hardware: roles.Hardware) -> roles.Availability:
    """`module.available(hardware)`, with its contract enforced.

    The hardware is passed in rather than probed here so that a backend
    answering "no CUDA" and the report printing `gpu: none` can never be
    two different findings.
    """
    fn = getattr(module, "available", None)
    if fn is None:
        raise SelectionRefused(
            f"{cand.path} has no available(); every backend module answers "
            f"whether it can run here (roles.Implementation)")
    result = fn(hardware)
    if not isinstance(result, roles.Availability):
        raise SelectionRefused(
            f"{cand.path}.available() returned {result!r}; it must return a "
            f"roles.Availability, so an unavailable backend always carries "
            f"the reason")
    return result


def _build(module, cand: Candidate, role: str):
    """Construct the role object. `(obj, "")` or `(None, why-not)`.

    A build that raises is not a refusal: weights that vanished between
    `available()` and here, a model too large for the memory free right
    now, a driver that went away. The next candidate is tried and, if there
    is none, the role is absent with what went wrong — which is the answer
    a person can act on. The exception text is carried verbatim into the
    report for exactly that reason.
    """
    try:
        built = module.build(role) if _takes_role(module, cand) else module.build()
    except Exception as e:
        return None, f"build failed: {e!r}"
    return built, ""


def _id_of(built, fallback: str) -> str:
    """What the report prints. The object's own `id` where it has one — an
    STT backend that resolves its own model tier says `ct2/small.en` — and
    the candidate name otherwise."""
    got = getattr(built, "id", None)
    return got if isinstance(got, str) and got else fallback
