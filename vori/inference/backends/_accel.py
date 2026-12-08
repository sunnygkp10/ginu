"""Is there a GPU this machine can trust with speech: the parent side.

Windows GPU build tasks W06 (and W07's stage 2). `select.probe()` asks
`gpu()` for `Hardware.gpu`; an accelerated backend's `available()` asks
`run_probe()`. Both answer from verdicts the out-of-process probe
(`_accel_probe.py`) produced and this module cached in `~/.vori/local.json`.

**Shared by every accelerator.** A provider is a row in `PROVIDERS`: the
target it applies to, the `Hardware.gpu` value an ok decode verdict earns,
the cheap fingerprint that keys its cache, and its stages' timeouts. DirectML
(`dml`, Windows) is the first row; the Linux track adds `cuda` (Linux plan
L27-L30) without changing anything else here. A provider marked
`named_only` is dark until a candidate row (or `VORI_BACKENDS`) names its
backend on the target, so it can land before its activation commit. The probe child is spawned as
`<python> -m …_accel_probe <provider> <step>`.

**Two stages per provider** (build tasks D1). Stage 1 (`device` for DirectML)
needs no weights and gates the download; stage 2 (`decode`) needs them and
gates selection. Only an ok stage-2 verdict makes `gpu()` say yes.

**The cache key.** `provider | stage | runtime version | model | OS build |
display drivers`. Everything in it is read without spawning anything and
without importing a runtime: the runtime version from the installed
distribution's metadata, the drivers from the registry (Windows) or the
driver's own proc file (Linux). A driver update, a runtime upgrade, new
weights or an OS update is a new key and a fresh probe; otherwise a verdict,
ok verdict stands; a failed one expires after a day
(`ACCEL_RETRY_AFTER_S`). The adapter the child chose (name, vendor, device
index, driver string) is recorded in the verdict, not in the key: the key
must be computable before the child has run. (The plan put those in the key;
they could not be known without spawning, so the parent-readable driver
fingerprint stands in for them.)

**Never raises, never blocks without a limit.** A probe that hangs is killed
at its timeout and cached as failed; one that crashes is cached as failed
with the last line of its stderr. A corrupt `accel_verdicts` slot reads as no
verdict; an unwritable `local.json` costs one probe per boot, logged at
DEBUG. Off the provider's target nothing here reads `local.json` or spawns.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, field, replace
from typing import Callable

from .. import roles

log = logging.getLogger(__name__)

#: `local.json`'s slot: cache key → verdict dict (build tasks D8).
LOCAL_KEY = "accel_verdicts"

#: How the child is started. A test replaces it with a fake script.
_PROBE_ARGV: list[str] = [sys.executable, "-m", f"{__package__}._accel_probe"]

#: How many children this process has spawned, for tests to count.
spawns = 0

_lock = threading.RLock()


# ---------------------------------------------------------------------------
# A verdict
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Verdict:
    """What one probe stage found. `ok=False` always carries `why`."""

    ok: bool
    stage: str
    provider: str = ""
    why: str = ""
    adapter: str = ""
    vendor_id: int = 0
    device_id: int = 0
    driver: str = ""
    runtime: str = ""
    encoder_ms: float | None = None
    step_ms: float | None = None
    first_pass_ms: float | None = None
    second_pass_ms: float | None = None
    words: str = ""
    at: float = 0.0
    #: When a failed verdict expires and may be re-probed under the same key
    #: (epoch seconds; 0 = never). For transient failures such as running
    #: out of video memory (Linux plan D17). DirectML records none.
    retry_at: float = 0.0
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Verdict":
        known = set(cls.__dataclass_fields__)
        kw = {k: v for k, v in d.items() if k in known and k != "extra"}
        kw["extra"] = {k: v for k, v in d.items() if k not in known}
        kw["ok"] = bool(kw.get("ok"))
        kw["stage"] = str(kw.get("stage") or "")
        if not kw["ok"] and not str(kw.get("why") or "").strip():
            kw["why"] = "probe failed without a reason"
        return cls(**kw)

    @classmethod
    def failed(cls, stage: str, provider: str, why: str) -> "Verdict":
        return cls(ok=False, stage=stage, provider=provider, why=why,
                   at=time.time())


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Provider:
    """One accelerator, as data.

    `targets`: the `Hardware.target` keys it applies to; anywhere else every
    function here answers `not_here` without reading or spawning anything.
    `gpu`: the `Hardware.gpu` value an ok verdict for `decode_stage` earns.
    `fingerprint()`: the cheap part of the cache key. `decode_model()`: the
    model identity stage 2 is keyed by, or None when the weights it would
    decode are not pinned yet (then `gpu()` cannot say yes).
    `timeouts`: stage → (first time for a key, a key seen before).
    """

    name: str
    targets: tuple[str, ...]
    gpu: str
    not_here: str
    device_stage: str
    decode_stage: str
    fingerprint: Callable[[], dict]
    decode_model: Callable[[], "str | None"] = lambda: None
    timeouts: dict = field(default_factory=dict)
    #: The candidate names (`select.CANDIDATES`) this provider's probe
    #: serves: a first probe is only worth a start-up stage when one of them
    #: is in the row being selected.
    backends: tuple[str, ...] = ()
    #: Applies to a target only where a candidate row, or `VORI_BACKENDS`,
    #: names one of `backends` there (Linux plan L27). Registering such a
    #: provider changes nothing on its targets until the activation commit
    #: adds its row: `gpu()`, `describe()` and the start-up probe do not read
    #: its verdicts or spawn its child before then. `run_probe` itself is not
    #: gated, so `VORI_BACKENDS` can still reach a dark backend.
    named_only: bool = False

    def stage(self, step: str) -> str:
        return f"{self.name}-{step}"

    def limits(self, step: str) -> tuple[float, float]:
        return self.timeouts.get(step, (roles.ACCEL_PROBE_FIRST_TIMEOUT_S,
                                        roles.ACCEL_PROBE_TIMEOUT_S))


def _runtime_version(*dists: str) -> str:
    """The first installed distribution's version, from its metadata alone:
    no import of the runtime itself."""
    from importlib import metadata

    for d in dists:
        try:
            return f"{d}=={metadata.version(d)}"
        except metadata.PackageNotFoundError:
            continue
    return "none"


def _os_build() -> str:
    gw = getattr(sys, "getwindowsversion", None)
    if gw is not None:
        try:
            return str(gw().build)
        except Exception:
            return "?"
    import platform
    return platform.release()


#: The display-adapter device class in the Windows registry.
_DISPLAY_CLASS = (r"SYSTEM\CurrentControlSet\Control\Class"
                  r"\{4d36e968-e325-11ce-bfc1-08002be10318}")


def _windows_display_drivers() -> str:
    """Every display adapter's description and driver version, from the
    registry: what changes when a driver is updated, read in microseconds."""
    try:
        import winreg
    except ImportError:
        return "-"
    found = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _DISPLAY_CLASS) as cls:
            i = 0
            while True:
                try:
                    sub = winreg.EnumKey(cls, i)
                except OSError:
                    break
                i += 1
                if not sub.isdigit():
                    continue
                try:
                    with winreg.OpenKey(cls, sub) as k:
                        desc = winreg.QueryValueEx(k, "DriverDesc")[0]
                        ver = winreg.QueryValueEx(k, "DriverVersion")[0]
                    found.append(f"{desc}@{ver}")
                except OSError:
                    continue
    except OSError:
        return "?"
    return ",".join(sorted(found)) or "-"


def _dml_fingerprint() -> dict:
    return {
        "runtime": _runtime_version("onnxruntime-windowsml",
                                    "onnxruntime-directml", "onnxruntime"),
        "os": _os_build(),
        "drivers": _windows_display_drivers(),
    }


def _dml_decode_model() -> "str | None":
    """The pinned identity of the weights stage 2 decodes (W11)."""
    try:
        from .. import weights
    except Exception:
        return None
    fn = getattr(weights, "whisper_dml_model_id", None)
    return fn() if fn is not None else None


#: Where a Linux distribution keeps the driver's `libcuda.so.1`. Read with
#: `realpath` only: the file it points at is named for the driver version.
_LIBCUDA_PATHS = ("/usr/lib/x86_64-linux-gnu/libcuda.so.1",
                  "/usr/lib64/libcuda.so.1", "/usr/lib/libcuda.so.1",
                  "/usr/lib/wsl/lib/libcuda.so.1")


def _libcuda_version() -> str:
    """`libcuda.so.550.54.14`: the user-space driver library that is
    installed now. With the kernel module's version beside it, an update
    that has not been rebooted into yet is a new key, so the driver check
    runs again and says so (Linux plan L28)."""
    for p in _LIBCUDA_PATHS:
        try:
            if os.path.exists(p):
                return os.path.basename(os.path.realpath(p))
        except OSError:
            continue
    return "-"


def _cuda_fingerprint() -> dict:
    from . import _accel_probe, _linux_gpu

    return {
        "runtime": _runtime_version("ctranslate2"),
        "os": _os_build(),
        "drivers": f"{_accel_probe.nvidia_module_version() or '-'}"
                   f"@{_libcuda_version()}",
        "cards": _linux_gpu.nvidia_fingerprint(),
        "libs": _cuda_libs_id(),
        # A launch with the GPU hidden is a different machine to the probe.
        "visible": os.environ.get("CUDA_VISIBLE_DEVICES", "-") or "none",
    }


def _cuda_libs_id() -> str:
    try:
        from .. import weights
        return weights.cuda_libs_id()
    except Exception:
        return "-"


def _cuda_decode_model() -> "str | None":
    """The pinned identity of ct2's turbo weights, which stage B decodes."""
    try:
        from .. import weights
    except Exception:
        return None
    fn = getattr(weights, "ct2_turbo_model_id", None)
    return fn() if fn is not None else None


#: Every accelerator this build knows, by name. Order is preference when two
#: apply to one target.
PROVIDERS: dict[str, Provider] = {
    "dml": Provider(
        name="dml",
        targets=("windows-x64", "windows-arm64"),
        gpu=roles.GPU_DML,
        not_here="not Windows",
        device_stage="device",
        decode_stage="decode",
        fingerprint=_dml_fingerprint,
        decode_model=_dml_decode_model,
        backends=("whisper_dml",),
    ),
    # Linux plan L28-L31. Dark (`named_only`) until the activation commit
    # (L33) puts `ct2_cuda` in the `linux-x64` row.
    "cuda": Provider(
        name="cuda",
        targets=("linux-x64",),
        gpu=roles.GPU_CUDA,
        not_here="not Linux x64",
        device_stage="driver",
        decode_stage="decode",
        fingerprint=_cuda_fingerprint,
        decode_model=_cuda_decode_model,
        timeouts={"driver": (roles.CUDA_DRIVER_PROBE_TIMEOUT_S,
                             roles.CUDA_DRIVER_PROBE_TIMEOUT_S)},
        backends=("ct2_cuda",),
        named_only=True,
    ),
}


def _target(target: str | None) -> str:
    """The target key, read directly: `select.probe()` calls `gpu()` while
    it builds the `Hardware`, so asking the selector here would recurse."""
    if target is not None:
        return target
    from ...capability import target_key

    return target_key()


def _provider(name: str) -> Provider:
    try:
        return PROVIDERS[name]
    except KeyError:
        raise LookupError(f"{name!r} is not an accelerator provider; known: "
                          f"{', '.join(PROVIDERS)}") from None


# ---------------------------------------------------------------------------
# The cache
# ---------------------------------------------------------------------------

def cache_key(provider: str, step: str, model: str = "-") -> str:
    """The key a verdict for `provider`/`step` on this machine, now, is
    stored under. See the module docstring for what is in it."""
    p = _provider(provider)
    fp = p.fingerprint()
    parts = [p.name, p.stage(step), f"model={model or '-'}"]
    parts += [f"{k}={fp[k]}" for k in sorted(fp)]
    return "|".join(parts)


def _local_path() -> str:
    from ...storage import paths

    return str(paths.local_json())


def _read_all() -> dict:
    try:
        with open(_local_path(), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    slot = d.get(LOCAL_KEY) if isinstance(d, dict) else None
    return slot if isinstance(slot, dict) else {}


def verdict(key: str) -> Verdict | None:
    """The cached verdict for `key`, or None: never cached, unreadable,
    corrupt, a transient failure whose `retry_at` has passed, or any other
    failure older than `ACCEL_RETRY_AFTER_S`. A failed verdict is never
    believed forever: a hidden GPU or a lost context is not a property of the
    key, and the key cannot see everything that changed. An ok verdict
    stands until its key changes."""
    rec = _read_all().get(key)
    if not isinstance(rec, dict):
        return None
    try:
        v = Verdict.from_dict(rec)
    except Exception:
        return None
    if not v.ok:
        now = time.time()
        if v.retry_at and now >= v.retry_at:
            return None
        if not v.retry_at and v.at and now >= v.at + roles.ACCEL_RETRY_AFTER_S:
            return None
    return v


def record(key: str, v: Verdict) -> bool:
    """Store `v` under `key`. False (logged at DEBUG) when `local.json`
    cannot be written; the caller carries on with the verdict in hand."""
    from ...state.disk import write_json_atomic

    with _lock:
        path = _local_path()
        try:
            try:
                with open(path, encoding="utf-8") as f:
                    d = json.load(f)
                if not isinstance(d, dict):
                    d = {}
            except FileNotFoundError:
                d = {}
            except ValueError:
                log.debug("accel: local.json unreadable; not caching %s", key)
                return False
            slot = d.get(LOCAL_KEY)
            if not isinstance(slot, dict):
                slot = {}
            slot[key] = v.as_dict()
            d[LOCAL_KEY] = slot
            os.makedirs(os.path.dirname(path), exist_ok=True)
            write_json_atomic(path, d)
            return True
        except Exception as e:                              # noqa: BLE001
            log.debug("accel: could not record verdict %s: %r", key, e)
            return False


# ---------------------------------------------------------------------------
# Running the probe
# ---------------------------------------------------------------------------

def _creationflags() -> int:
    try:
        from ... import winproc
        return winproc.creationflags()
    except Exception:
        return 0


def _spawn(provider: str, step: str, args: list[str],
           timeout: float) -> Verdict:
    """One child, one verdict. Never raises."""
    global spawns
    p = _provider(provider)
    stage = p.stage(step)
    argv = [*_PROBE_ARGV, provider, step, *args]
    spawns += 1
    try:
        r = subprocess.run(argv, capture_output=True, text=True,
                           timeout=timeout, stdin=subprocess.DEVNULL,
                           creationflags=_creationflags())
    except subprocess.TimeoutExpired:
        return Verdict.failed(stage, provider,
                              f"probe timed out after {timeout:g} s")
    except OSError as e:
        return Verdict.failed(stage, provider, f"probe could not start: {e}")
    line = next((ln for ln in reversed(r.stdout.splitlines())
                 if ln.strip().startswith("{")), "")
    if r.returncode != 0 or not line:
        tail = [ln.strip() for ln in (r.stderr or "").splitlines() if ln.strip()]
        why = (tail[-1] if tail else f"probe exited with code {r.returncode}"
               if r.returncode else "probe printed no verdict")
        return Verdict.failed(stage, provider, why[:300])
    try:
        d = json.loads(line)
        if not isinstance(d, dict):
            raise ValueError("not an object")
    except ValueError:
        return Verdict.failed(stage, provider,
                              f"probe printed something unreadable: {line[:120]}")
    d.setdefault("stage", stage)
    d["provider"] = provider
    d["at"] = time.time()
    if d.get("transient") and not d.get("ok"):
        d["retry_at"] = d["at"] + roles.ACCEL_RETRY_AFTER_S
    return Verdict.from_dict(d)


def run_probe(provider: str, step: str, model_dir: "str | os.PathLike | None" = None,
              *, model: str = "-", target: str | None = None,
              args: "list[str] | None" = None, refresh: bool = False) -> Verdict:
    """The verdict for `provider`/`step` on this machine, probing only when
    there is none for the current key (or `refresh`).

    Off the provider's targets: a failed `not_here` verdict, nothing read,
    nothing spawned. The first probe for a key gets the provider's long
    timeout (`ACCEL_PROBE_FIRST_TIMEOUT_S` by default); a refresh of a key
    already seen gets the short one. The verdict, ok or failed, is cached.
    """
    p = _provider(provider)
    stage = p.stage(step)
    if _target(target) not in p.targets:
        return Verdict.failed(stage, provider, p.not_here)
    key = cache_key(provider, step, model)
    with _lock:
        cached = verdict(key)
        if cached is not None and not refresh:
            return cached
        first, again = p.limits(step)
        extra = list(args or [])
        if model_dir is not None:
            extra = [str(model_dir), *extra]
        v = _spawn(provider, step, extra, again if cached is not None else first)
        record(key, v)
        return v


def record_failure(provider: str, step: str, why: str, *, model: str = "-",
                   target: str | None = None, transient: bool = False) -> None:
    """A backend that failed after an ok verdict writes it down, so the next
    boot does not select it again (W09, W14). `transient` (out of video
    memory) lets it be tried again after `ACCEL_RETRY_AFTER_S` instead of
    waiting for the key to change (Linux plan D17). Off target, nothing."""
    p = _provider(provider)
    if _target(target) not in p.targets:
        return
    v = Verdict.failed(p.stage(step), provider, why)
    if transient:
        v = replace(v, retry_at=v.at + roles.ACCEL_RETRY_AFTER_S)
    record(cache_key(provider, step, model), v)


# ---------------------------------------------------------------------------
# What select.probe() and the report read
# ---------------------------------------------------------------------------

def _named(p: Provider, target: str) -> bool:
    """Does the STT candidate row for `target`, or the operator's
    `VORI_BACKENDS`, name one of `p`'s backends? Reads the table and the
    environment only; never selects anything (this runs inside
    `select.probe()`)."""
    try:
        from ... import capability
        from .. import select

        names = {c.name for c in capability.row_for(
            select.CANDIDATES.get(roles.STT, {}), target)}
        try:
            names |= set(capability.overrides_for(roles.ROLES).values())
        except Exception:
            pass
    except Exception:
        return False
    return bool(names & set(p.backends))


def _applicable(target: str) -> list[Provider]:
    return [p for p in PROVIDERS.values() if target in p.targets
            and (not p.named_only or _named(p, target))]


def gpu(target: str | None = None) -> str:
    """`Hardware.gpu` from cached verdicts: the first applicable provider
    with an ok decode verdict for the current key, else `GPU_NONE`.

    Never spawns. Off every provider's targets it does not read `local.json`
    either."""
    try:
        t = _target(target)
    except Exception:
        return roles.GPU_NONE
    for p in _applicable(t):
        model = p.decode_model()
        if not model:
            continue
        v = verdict(cache_key(p.name, p.decode_stage, model))
        if v is not None and v.ok:
            return p.gpu
    return roles.GPU_NONE


def describe(target: str | None = None) -> dict:
    """What the report prints about the accelerator: the provider, whether
    it serves, the adapter, and why not. `{}` off every provider's targets.
    Reads verdicts only; never spawns."""
    try:
        t = _target(target)
    except Exception:
        return {}
    for p in _applicable(t):
        model = p.decode_model()
        dec = verdict(cache_key(p.name, p.decode_stage, model)) if model else None
        dev = verdict(cache_key(p.name, p.device_stage))
        best = dec if dec is not None else dev
        out = {"provider": p.name, "gpu": p.gpu if dec is not None and dec.ok
               else roles.GPU_NONE}
        if best is None:
            out.update(ok=False, stage="", adapter="", why="")
            return out
        out.update(ok=bool(dec is not None and dec.ok), stage=best.stage,
                   adapter=best.adapter, why=best.why,
                   device_ok=bool(dev is not None and dev.ok))
        return out
    return {}


def first_probe_pending(target: str | None = None,
                        candidates: "tuple[str, ...] | list[str]" = ()) -> list[str]:
    """Providers whose device stage has no verdict for the current key and
    whose backend is among `candidates`: the probes the next selection
    would run synchronously, and the ones a start-up stage line should
    announce. Empty off every provider's targets, without reading anything.
    """
    try:
        t = _target(target)
    except Exception:
        return []
    out = []
    for p in _applicable(t):
        if not set(p.backends) & set(candidates):
            continue
        if verdict(cache_key(p.name, p.device_stage)) is None:
            out.append(p.name)
    return out


def probe_devices(target: str | None = None,
                  candidates: "tuple[str, ...] | list[str]" = ()) -> None:
    """Run every pending device-stage probe now (see `first_probe_pending`),
    so the selection that follows finds the verdicts cached."""
    t = _target(target)
    for name in first_probe_pending(t, candidates):
        run_probe(name, _provider(name).device_stage, target=t)


def verdicts(target: str | None = None) -> dict:
    """Every cached verdict for the providers that apply here, current key
    only, by stage name: what a benchmark prints next to its own timings.
    `{}` off every provider's targets. Never spawns."""
    try:
        t = _target(target)
    except Exception:
        return {}
    out: dict = {}
    for p in _applicable(t):
        keys = [cache_key(p.name, p.device_stage)]
        model = p.decode_model()
        if model:
            keys.append(cache_key(p.name, p.decode_stage, model))
        for key in keys:
            v = verdict(key)
            if v is not None:
                out[v.stage or key] = v.as_dict()
    return out


def not_here(target: str | None = None) -> dict:
    """`{provider: its not-here sentence}` for every provider that does not
    apply to this target — "not Windows" on a Mac."""
    try:
        t = _target(target)
    except Exception:
        return {}
    return {p.name: p.not_here for p in PROVIDERS.values() if t not in p.targets}
