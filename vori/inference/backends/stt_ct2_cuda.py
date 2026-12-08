"""One utterance in, its text out: faster-whisper (CTranslate2) turbo on an
NVIDIA GPU, Linux x64. Linux plan L31 (D6).

Dark until the activation commit (L33): no candidate row names this module,
so nothing selects it except `VORI_BACKENDS=stt=ct2_cuda`.

**It is `stt_ct2` on another device.** `Ct2CudaSTT` subclasses `Ct2STT` and
replaces only how the model is opened (`_ct2_cuda.open_model`: the fetched
cuBLAS preloaded by full path, `device="cuda"`, `compute_type="float16"`).
The decode call is inherited, so the two backends make the same
`transcribe` call with the same literals, and `stt_ct2` itself is not
touched. The weights are ct2's own turbo directory: nothing to fetch twice.
turbo only: a slow GPU is demoted to `ct2` on the CPU, not stepped down a
tier (Windows build tasks D5). No `barge_variant`: as on the CPU, the barge
pass uses the main model.

**It is only selectable on proof.** `available()` answers, in order: not
Linux x64; faster-whisper missing; no NVIDIA GPU (sysfs lists no NVIDIA
card and no NVIDIA kernel module is loaded: no child spawned); the CUDA
driver check's reason ("no
NVIDIA driver", a mismatch, too little memory); the CUDA libraries not
fetched yet; turbo's weights not fetched; the decode probe's reason; yes.
The weights come before the decode probe because the probe decodes with
them (the plan listed them last). The probes run in a child (`_accel`), are
cached per driver, CTranslate2 version, card, library pin and model, and
this module imports no runtime to answer.

**Every failure is `roles.AcceleratorFailed`.** A library that will not
load, a driver fault, out of memory, a context lost after suspend: on this
backend each means "use the CPU", never "the ears are broken" (Windows
build tasks F4). It is written down as a failed decode verdict so the next
start does not select it again until something in the key changes; out of
memory is retried after a day (Linux plan D17).
"""
from __future__ import annotations

import importlib.util
import json
from typing import TYPE_CHECKING

from .. import roles
from .. import tier as tier_mod
from . import stt_ct2

if TYPE_CHECKING:
    import numpy as np
    from pathlib import Path

id = "ct2_cuda"
role = roles.STT
#: Readable before the backend is built: the report uses it to tell a GPU
#: candidate's reason from a CPU one's (`select.accelerated_tried`).
device = "cuda"

PROVIDER = "cuda"
TARGET = "linux-x64"

LADDER: tuple[tuple[str, float], ...] = ((tier_mod.TURBO, 1.0),)


def model_dir() -> "Path":
    """ct2's turbo directory, shared with the CPU backend."""
    return stt_ct2._model_dir(tier_mod.TURBO)


def _has_weights(d: "Path") -> bool:
    return d.is_dir() and any(d.iterdir())


def _nvidia_present() -> bool:
    """An NVIDIA card in sysfs, or an NVIDIA kernel module loaded. Two file
    reads: a machine with neither (AMD, Intel, a VM) answers without the
    driver-check child ever starting."""
    from . import _accel_probe, _linux_gpu

    return (_linux_gpu.nvidia_fingerprint() != "-"
            or bool(_accel_probe.nvidia_module_version()))


def _accel():
    from . import _accel as a

    return a


def _model_id() -> str:
    from .. import weights

    return weights.ct2_turbo_model_id()


def available(hardware: roles.Hardware) -> roles.Availability:
    """See the module docstring for the order. Spawns a probe only when the
    current cache key has no verdict; off Linux x64, nothing at all."""
    if hardware.target != TARGET:
        return roles.Availability.no("not Linux x64")
    if importlib.util.find_spec("faster_whisper") is None:
        return roles.Availability.no("faster-whisper is not installed")
    if not _nvidia_present():
        return roles.Availability.no("no NVIDIA GPU")
    a = _accel()
    drv = a.run_probe(PROVIDER, "driver", target=hardware.target)
    if not drv.ok:
        return roles.Availability.no(drv.why)
    from .. import weights

    if not weights.cuda_libs_present():
        return roles.Availability.no(
            "CUDA libraries not fetched",
            hint="they download in the background after the driver check "
                 "passes; GPU speech is used from the next start")
    d = model_dir()
    if not _has_weights(d):
        return roles.Availability.no(
            roles.WEIGHTS_NOT_FETCHED,
            hint="turbo downloads in the background; used from the next start")
    dec = a.run_probe(PROVIDER, "decode", d, model=_model_id(),
                      args=[str(drv.device_id), drv.adapter],
                      target=hardware.target)
    if not dec.ok:
        return roles.Availability.no(f"the GPU decode probe failed: {dec.why}")
    return roles.Availability.yes()


def build() -> "Ct2CudaSTT":
    return Ct2CudaSTT()


class Ct2CudaSTT(stt_ct2.Ct2STT):
    """turbo on an NVIDIA card, opened under this object's lock on first
    use. Everything but `_load` is `Ct2STT`'s."""

    id = "ct2_cuda"
    device = "cuda"
    runtime = "ctranslate2"
    ladder = LADDER

    def __init__(self, model_dir_: "Path | None" = None,
                 device_index: int | None = None, adapter: str = "",
                 target: str | None = None) -> None:
        super().__init__(model_dir=model_dir_ if model_dir_ is not None
                         else model_dir())
        self.tier = tier_mod.TURBO
        self._target = target
        v = self._driver_verdict() if device_index is None or not adapter else None
        if device_index is None:
            device_index = v.device_id if v is not None else 0
        self.device_index = int(device_index)
        self.adapter = adapter or (v.adapter if v is not None else "")

    def _driver_verdict(self):
        """The cached stage-A verdict: which card. Never spawns;
        `available()` already did."""
        try:
            a = _accel()
            return a.verdict(a.cache_key(PROVIDER, "driver"))
        except Exception:
            return None

    def _load(self):
        if self._whisper is not None:
            return self._whisper
        with self._lock:
            if self._whisper is not None:
                return self._whisper
            from . import _ct2_cuda

            try:
                self._whisper, self.facts = _ct2_cuda.open_model(
                    self._model_dir, self.device_index)
            except Exception as e:                          # noqa: BLE001
                raise self._fail(e) from e
        return self._whisper

    def transcribe(self, audio: "np.ndarray", prompt: str | None) -> str:
        try:
            return super().transcribe(audio, prompt)
        except roles.AcceleratorFailed:
            raise                                   # recorded where it began
        except Exception as e:                              # noqa: BLE001
            raise self._fail(e) from e

    def verify_device(self) -> tuple[bool, str]:
        """Is the work really on the GPU: the model opened on `cuda`. Loads
        it if it is not loaded yet. The bench must not print `device: cuda`
        on anything less."""
        try:
            m = self._load()
        except Exception as e:                              # noqa: BLE001
            return False, f"did not load: {e}"
        got = str(getattr(m.model, "device", "")) if hasattr(m, "model") else ""
        facts = getattr(self, "facts", {})
        ok = got == "cuda" or (not got and bool(facts.get("cuda_devices")))
        return ok, json.dumps({"device": got or "?", **facts})

    # -- every failure is an AcceleratorFailed -----------------------------

    def record_failure(self, reason: str) -> None:
        """Write a failed decode verdict, so the next start does not select
        this backend until the key changes (or, for out of memory, a day
        has passed). Called here on any error, and by `Ears` when a
        deadline or a slow pass demotes it from outside."""
        try:
            from . import _ct2_cuda

            _accel().record_failure(PROVIDER, "decode", reason,
                                    model=_model_id(), target=self._target,
                                    transient=_ct2_cuda.is_transient(reason))
        except Exception:
            pass

    def _fail(self, e: BaseException) -> roles.AcceleratorFailed:
        if isinstance(e, roles.AcceleratorFailed):
            why = e.verdict_reason
        elif getattr(e, "why", None):
            why = e.why
        else:
            text = str(e).strip().splitlines()
            why = f"{type(e).__name__}: {text[-1] if text else ''}".rstrip(": ")
        self.record_failure(why)
        return e if isinstance(e, roles.AcceleratorFailed) \
            else roles.AcceleratorFailed(why)
