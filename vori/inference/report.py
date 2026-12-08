"""T1.9/T2.10 — the frozen start-up report (design §2.10, FR-8, FR-13,
FR-27, FR-33).

One `Report`, built once, after every role has been selected (`select.py`,
T1.4) and warmed (`budget.py`, T1.6), and every platform service has been
selected (`vori/platform/select.py`, T2.6/T2.10). It lands in four places —
the startup panel, the session log, `MachineSlice.roles`/
`MachineSlice.services`, and Settings — and this module is the only thing
that knows how to turn a selection and a warm-up pass into any of them.
`vori/session.py` reads a backend's name through this module and nowhere
else; a second path back to `select`/`budget` for the same fact is exactly
the drift FR-8 exists to prevent.

**`services` fills the eighth-role hole T1.9 left (T2.10).** Every OS
service — `platform.services.SERVICES`, audio included — prints as its
selected implementation's id, or `{"absent": "<reason>"}` in exactly
§2.10's per-role shape when nothing runs here. Audio alone is a richer
dict: it is the one service with a live measurement (§2.11), and its
fields come only from what `AudioDevice` itself reports — `opened()`,
`capabilities`, `cancellation()`, `latency()` — never a value this seam
invented. When nothing verified, T2.9's declared fallback sentence
(`platform.audio.FALLBACK_MESSAGE`) is the reason, not the selector's
terser technical one — the same sentence `session._start_aec`,
`MachineSlice.audio_health` and the Settings audio row already carry, so
the report says the one thing the user was told rather than a fourth
paraphrase of it.

`build()` calls `select.choose_all()` — every role already chosen by
another loader (`Ears.load()`, `Mouth.load()`, …) is a cache hit; anything
not yet chosen is selected here, so the report never has fewer than seven
role rows. It then calls `budget.warm(selections)` for a report-grade
measurement of every role in one pass, which is deliberately a second warm
touch for a role (STT, VAD) that an earlier loader already warmed for its
own reason (`Ears._warm`, the session's `Cadence`) — the cost is one more
few-hundred-millisecond pass against an already-warm model, and the
alternative is a report that either blocks on every loader's private state
or reports numbers from two different runs under one JSON key.

`platform.select.choose_all()` gets the same cache-hit treatment for the
eight services: audio is very likely already chosen by the time this runs
(`VoiceSession._start_aec`'s "testing the speakers" stage runs long before
the report is built), so this seam reads the same `AudioDevice` the
session is about to speak through rather than opening a second one. This
module never calls `self_check()` itself — that would be a second,
independent verdict about the same hardware in the same boot, which is
exactly the two-runs-under-one-key drift the roles side already refuses.
**The machine line and the runtime fields** (`machine`, and `runtime`/
`threads`/`tier` on a role) answer the questions the first Windows ARM64
session could not (item
5): is this process native or emulated, which runtime and how many threads
each model runs on, and which CPU kernels torch was built with. Each is read
off what loaded — the backend's own attributes, `capability.
detect_host_arch()`, and `backends._runtime_info`, which only reads
runtimes already in memory — never measured or imported for the report's
sake.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .. import capability as cap
from . import budget as budget_mod
from . import roles as roles_mod
from . import select as select_mod
from .backends import _runtime_info
from ..platform import audio as platform_audio
from ..platform import select as platform_select
from ..platform import services as platform_services

__all__ = ["RoleReport", "Report", "build"]


@dataclass(frozen=True)
class RoleReport:
    """One role's line in the report — a present backend's identity and
    measurement, or an absence and its reason. Never both."""

    role: str
    backend: str = ""
    device: str = ""
    measured_s: float | None = None
    budget_s: float | None = None
    met: bool | None = None
    absent: str = ""  # the reason; empty means present
    runtime: str = ""             # "onnxruntime 1.29.0", "torch 2.14.0", …
    threads: int | None = None    # intra-op threads the runtime was given
    tier: str = ""                # the model size loaded, where there is a choice
    #: The backend's tier ladder, for `tier.run_from_report()`. Not printed:
    #: it is a fact about the backend, not about this boot.
    ladder: tuple = ()
    #: The graphics adapter an accelerated backend runs on, when it says.
    adapter: str = ""
    #: `"<candidate>: <reason>"` for a GPU candidate this role passed over
    #: or was demoted from (`select.accelerated_tried`); "" when none.
    tried_gpu: str = ""

    def as_dict(self) -> dict:
        """§2.10's per-role shape: `{"absent": "<reason>"}`, or the present
        form with only the fields that have a real value — `embedding` has
        no budget and so, like the design's own example, prints no
        `measured_s`/`budget_s`/`met` at all rather than a vacuous null."""
        if self.absent:
            return {"absent": self.absent}
        d: dict = {"backend": self.backend, "device": self.device}
        if self.tier:
            d["tier"] = self.tier
        if self.adapter:
            d["adapter"] = self.adapter
        if self.tried_gpu:
            d["tried_gpu"] = self.tried_gpu
        if self.runtime:
            d["runtime"] = self.runtime
        if self.threads is not None:
            d["threads"] = self.threads
        if self.budget_s is not None:
            d["budget_s"] = self.budget_s
            if self.measured_s is not None:
                d["measured_s"] = round(self.measured_s, 3)
            if self.met is not None:
                d["met"] = self.met
        return d


@dataclass(frozen=True)
class Report:
    """§2.10's frozen record. `services` holds all eight OS services
    (`platform.services.SERVICES`), audio among them (T2.10); `live_partial`
    is the STT `Cadence`'s own `tail_on`, the same adaptation
    `budget.compute_cadence` made for `Ears`."""

    target: str
    accelerated: bool
    roles: dict[str, RoleReport]
    services: dict = field(default_factory=dict)
    live_partial: bool = True
    #: Process arch against host arch, cores, and what each loaded runtime
    #: says about itself (`_runtime_info.describe()`).
    machine: dict = field(default_factory=dict)
    #: One line per GPU demotion this process made (`select.demotions`),
    #: worded as `Ears` logged it. Empty on a clean boot.
    notices: tuple[str, ...] = ()

    def roles_as_dict(self) -> dict:
        """§2.10's `roles` block — the exact shape `MachineSlice.roles`
        (`vori/state/machinepen.py`'s `note_report`) and the session log's
        JSON both store."""
        return {r: rr.as_dict() for r, rr in self.roles.items()}

    def as_dict(self) -> dict:
        return {
            "target": self.target,
            "accelerated": self.accelerated,
            "roles": self.roles_as_dict(),
            "services": dict(self.services),
            "live_partial": self.live_partial,
            "machine": dict(self.machine),
            **({"notices": list(self.notices)} if self.notices else {}),
        }

    def absent_roles(self) -> list[str]:
        """Every role with no backend, in report order — the startup
        panel's `absent: …` line and the Settings screen's disabled rows
        both read this rather than re-deriving it from `roles`."""
        return [r for r in roles_mod.ROLES
                if r in self.roles and self.roles[r].absent]

    def panel_lines(self) -> list[str]:
        """§2.10 item 1: one fact line per present role, one for audio
        (T2.10) when it has a row, and a final `absent: …` line naming
        every role that has none — the startup panel's contribution,
        independent of how `ui.banner` chooses to lay it out.

        Audio is not folded into the trailing `absent: …` list even when
        it is absent: §2.10 says its absence "has a remedy and therefore
        its own wording" (the FALLBACK_MESSAGE sentence), so it prints as
        its own line rather than a bare name in a comma list."""
        lines: list[str] = []
        if self.machine:
            lines.append(self.machine_line())
            if self.machine.get("gpu"):
                lines.append(f"gpu: {self.machine['gpu']}")
        for r in roles_mod.ROLES:
            rr = self.roles.get(r)
            if rr is None or rr.absent:
                continue
            lines.append(_role_line(r, rr))
        lines.extend(self.notices)
        audio = self.services.get(platform_services.AUDIO)
        if audio is not None:
            if "absent" in audio:
                lines.append(audio["absent"])
            else:
                lines.append(
                    f"audio: {audio['implementation']} ({audio['cancellation']})")
        absent = self.absent_roles()
        if absent:
            lines.append(f"absent: {', '.join(absent)}")
        return lines


    def machine_line(self) -> str:
        """`machine: windows-arm64 process on arm64 host (native) · 12
        cores` — the line that says, before anything else, whether this
        process is emulated."""
        m = self.machine
        proc, host = m.get("process_arch", ""), m.get("host_arch", "")
        how = "emulated" if m.get("emulated") else "native"
        line = f"machine: {self.target} process on {host or proc} host ({how})"
        if m.get("cores"):
            line += f" · {m['cores']} cores"
        torch = (m.get("runtimes") or {}).get("torch") or {}
        if torch.get("cpu_capability"):
            line += f" · torch kernels {torch['cpu_capability']}"
        return line


def _role_line(role: str, rr: RoleReport) -> str:
    """`stt: whisper_onnx/small · onnxruntime 1.29.0 cpu · 12 threads ·
    0.84s (budget 0.7s)` — the backend, then only the facts it has."""
    head = rr.backend + (f"/{rr.tier}" if rr.tier else "")
    if rr.adapter:
        head += f" on {rr.adapter}"
    if rr.tried_gpu:
        head += f" (tried {rr.tried_gpu})"
    parts = [head]
    if rr.runtime or rr.device:
        parts.append(" ".join(x for x in (rr.runtime, rr.device) if x))
    if rr.threads is not None:
        parts.append(f"{rr.threads} threads")
    if rr.measured_s is not None and rr.budget_s is not None:
        parts.append(f"{rr.measured_s:.2f}s (budget {rr.budget_s}s)")
    return f"{role}: " + " · ".join(parts)


def _runtime_name(backend) -> str:
    """A backend's `runtime` attribute with the loaded version appended."""
    name = getattr(backend, "runtime", "")
    return _runtime_info.version(name) if isinstance(name, str) and name else ""


def _threads_of(backend) -> "int | None":
    got = getattr(backend, "threads", None)
    return got if isinstance(got, int) and not isinstance(got, bool) else None


def _machine(hw) -> dict:
    """The process-vs-host block. Never raises — a report with half a
    machine line beats no report."""
    try:
        host = cap.detect_host_arch()
    except Exception:
        host = hw.arch
    out = {
        "process_arch": hw.arch,
        "host_arch": host,
        "emulated": bool(host and host != hw.arch),
        "cores": hw.cpu_cores,
        "runtimes": _runtime_info.describe(),
    }
    gpu = _gpu_line(hw)
    if gpu:
        out["gpu"] = gpu
    return out


def _gpu_line(hw) -> str:
    """What the `gpu:` panel line says, on a target an accelerator provider
    applies to; "" elsewhere, so other targets' reports do not change.

    Read from the cached probe verdicts (`_accel.describe()`), never from
    `Hardware.gpu` alone: the verdict knows the adapter's name and, when it
    failed, why (F6). `dml (NVIDIA T4)` when the decode probe passed;
    `none (<why>)` when a probe failed, so a machine with only a Basic
    Display Adapter reads the reason; `none` before any probe has run.

    On Linux the line is always there (Linux plan L26): when no verdict says
    more, it names the cards sysfs lists, so an AMD or Intel user reads that
    Ginu has no accelerated speech for that card yet rather than nothing.
    """
    try:
        from .backends import _accel
        d = _accel.describe(hw.target)
    except Exception:
        d = {}
    if hw.os == "linux":
        try:
            from .backends import _linux_gpu
            cards = _linux_gpu.cards()
            has_nvidia = any(c.vendor_id == _linux_gpu.NVIDIA for c in cards)
            if not d.get("ok") and not (has_nvidia and d.get("why")):
                # No verdict, or no NVIDIA card for one to be about: name
                # what is there (an AMD user reads "AMD Radeon found", not
                # "no NVIDIA driver").
                return _linux_gpu.summary(cards,
                                          cuda_target=hw.target == "linux-x64")
        except Exception:
            return "none"
    if not d:
        return ""
    if d.get("ok"):
        adapter = d.get("adapter") or ""
        return f"{d.get('provider')} ({adapter})" if adapter else str(d.get("provider"))
    why = d.get("why") or ""
    return f"none ({why})" if why else "none"


def _absence_reason(sel: "platform_select.Selection") -> str:
    """The report's own reading of an absence — a single candidate's own
    purpose-written reason, read directly.

    `windows.terminal`'s whole point is this sentence (`select.py`'s own
    comment: "the module exists and declares itself unavailable with
    FR-13's sentence, rather than the row being empty: the Shell screen
    shows that sentence, not a generic 'no implementation'"). `Selection.
    reason` is `capability.nothing_worked()`'s "no working implementation
    on this machine: name — reason" wrapper, which earns its keep folding
    several candidates' reasons together but only obscures the one clean
    sentence a single-candidate row already wrote for itself."""
    tried = sel.tried
    if len(tried) == 1 and tried[0].why:
        return tried[0].why
    return sel.reason


def _service_value(sel: "platform_select.Selection") -> object:
    """Every service but audio prints as its selected implementation's id,
    or §2.10's `{"absent": "<reason>"}` — audio is the one service with a
    measurement to add (`_audio_value`), and there is nothing more to say
    about the other seven than which implementation this machine runs."""
    if sel.absent:
        return {"absent": _absence_reason(sel)}
    return sel.id or sel.name


def _audio_verdict(c: "platform_audio.Cancellation") -> str:
    """A plain-language reading of the same `Cancellation` the
    `cancellation` field already carries — the measured `erle_db` figure
    when the last self-check produced one, its reason otherwise. Reads
    `cancellation()`'s own fields a second time under the row's second
    name; never a second call into the audio unit."""
    if c.erle_db is not None:
        return f"erle {c.erle_db:+.1f} dB"
    return c.reason or c.state


def _live_candidate_failed(tried) -> bool:
    """True when at least one audio candidate got far enough to run its
    own self-check (or build) and fail it, rather than never existing on
    this machine at all.

    `import_implementation` (`vori/capability.py`) is the one place this
    distinction is drawn, and it is load-bearing there: a module missing
    from the tree gets the fixed reason `"not built yet (<path>)"`, an
    honest absence during this project — quite different from a real
    audio unit that opened and then failed to prove it cancels anything.
    Only the second is what T2.9's declared fallback sentence is about; an
    unbuilt target (Windows and Linux audio today) gets the same
    `nothing_worked()` reason every other absent service already carries,
    not a sentence about a self-check that never ran."""
    return any(not t.why.startswith("not built yet") for t in tried)


def _audio_value(sel: "platform_select.Selection") -> dict:
    """§2.11's audio entry: `candidates_tried`, `duplex`,
    `half_duplex_while_rendering`, `input`/`output`, `cancellation`,
    `verdict`, `round_trip_ms`, `bypass_supported` — every one read off the
    live `AudioDevice` this session already built, nothing measured twice.

    Absent and a real candidate failed its self-check (§2.11.5): T2.9's
    declared fallback sentence, not the selector's more technical
    `nothing_worked()` one, because this is the one sentence the report,
    `MachineSlice.audio_health` and the Settings row must all agree on
    (T2.9's third, previously unmet, clause). Absent because no candidate
    exists for this target yet (Windows/Linux audio today): the ordinary
    `{"absent": "<reason>"}` every other service uses."""
    tried = [t.name for t in sel.tried]
    if sel.absent:
        reason = (platform_audio.FALLBACK_MESSAGE
                  if _live_candidate_failed(sel.tried) else _absence_reason(sel))
        return {"absent": reason, "candidates_tried": tried}
    dev = sel.slot
    cancellation = dev.cancellation()
    input_id, output_id = dev.opened()
    latency = dev.latency()
    return {
        "implementation": sel.id or sel.name,
        "candidates_tried": tried,
        "duplex": dev.capabilities.duplex,
        "half_duplex_while_rendering": dev.capabilities.half_duplex_while_rendering,
        "input": input_id,
        "output": output_id,
        "cancellation": str(cancellation),
        "verdict": _audio_verdict(cancellation),
        "round_trip_ms": round(latency.capture_ms + latency.playback_queue_ms, 1),
        "bypass_supported": dev.capabilities.can_bypass,
    }


def build(*, selections: dict[str, "select_mod.Selection"] | None = None,
          warm_result: "budget_mod.WarmResult | None" = None,
          platform_selections: "dict[str, platform_select.Selection] | None" = None,
          ) -> Report:
    """Select (where not already selected), warm, and render — §2.10's
    report, built once. `selections`/`warm_result`/`platform_selections`
    are for tests; a real caller takes the defaults, which reuse whatever
    the session's own loaders — `Ears`/`Mouth` for roles, `_start_aec` for
    audio — already chose."""
    hw = select_mod.probe()
    sels = selections if selections is not None else select_mod.choose_all()
    wr = warm_result if warm_result is not None else _warm(sels)

    role_reports: dict[str, RoleReport] = {}
    for role in roles_mod.ROLES:
        sel = sels.get(role)
        if sel is None:
            continue
        if sel.absent:
            role_reports[role] = RoleReport(role=role, absent=sel.reason)
            continue
        backend = sel.backend
        m = wr.measurements.get(role)
        b = roles_mod.budget_for(role)
        tier = getattr(backend, "tier", "")
        ladder = getattr(backend, "ladder", ())
        tried_gpu = _tried_gpu(role, sel)
        adapter = getattr(backend, "adapter", "")
        role_reports[role] = RoleReport(
            role=role,
            backend=sel.id or sel.name,
            device=getattr(backend, "device", ""),
            measured_s=m.measured_s if m is not None else None,
            budget_s=b.seconds,
            met=m.met if m is not None else None,
            runtime=_runtime_name(backend),
            threads=_threads_of(backend),
            tier=tier if isinstance(tier, str) else "",
            ladder=tuple(ladder) if isinstance(ladder, (tuple, list)) else (),
            adapter=adapter if isinstance(adapter, str) else "",
            tried_gpu=tried_gpu,
        )

    plat_sels = (platform_selections if platform_selections is not None
                 else platform_select.choose_all())
    services: dict = {}
    for svc in platform_services.SERVICES:
        psel = plat_sels.get(svc)
        if psel is None:
            continue
        services[svc] = (_audio_value(psel) if svc == platform_services.AUDIO
                         else _service_value(psel))

    accelerated = hw.gpu != roles_mod.GPU_NONE
    return Report(target=hw.target, accelerated=accelerated,
                  roles=role_reports, services=services,
                  live_partial=wr.cadence.tail_on, machine=_machine(hw),
                  notices=_notices(sels))


def _warm(sels) -> "budget_mod.WarmResult":
    """`budget.warm`, surviving a GPU that fails this second pass.

    The report's warm-up is a measurement, not a door: `Ears` already chose
    and warmed the STT backend, and its own per-pass deadline demotes a GPU
    that has gone bad (W14). So an `AcceleratorFailed` here measures every
    other role and leaves the accelerated one unmeasured, rather than
    taking the start-up report down with it."""
    try:
        return budget_mod.warm(sels)
    except roles_mod.AcceleratorFailed:
        rest = {r: s for r, s in sels.items()
                if s.absent or not roles_mod.is_accelerated(s.backend)}
        return budget_mod.warm(rest)


def _tried_gpu(role: str, sel) -> str:
    """`"whisper_dml: <reason>"` for the last GPU candidate this role passed
    over or demoted from, else ""."""
    try:
        if select_mod.selections().get(role) is not sel:
            return ""               # not the process's own selection
        tried = select_mod.accelerated_tried(role)
    except Exception:
        return ""
    if not tried or tried[-1].name == sel.name:
        return ""
    return f"{tried[-1].name}: {tried[-1].why}"


def _notices(sels) -> tuple[str, ...]:
    """One line per demotion, the sentence `Ears` logged."""
    out = []
    for role in sels:
        try:
            demoted = select_mod.demotions(role)
        except Exception:
            continue
        out += [select_mod.demotion_notice(role, why, landed)
                for _cand, why, landed in demoted]
    return tuple(out)
