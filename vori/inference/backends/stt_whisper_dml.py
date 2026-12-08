"""One utterance in, its text out: Whisper large-v3-turbo on a DirectX 12
GPU through onnxruntime's DirectML provider. Windows GPU build tasks W09.

Dark until W20: no candidate row names this module yet, so nothing selects it
except `VORI_BACKENDS=stt=whisper_dml`.

**The loop is `_onnx_whisper`'s,** the same numpy decode `whisper_onnx` runs
on the CPU, opened on the fp16 turbo export with DirectML as the only
provider. The encoder output and the KV caches are bound to GPU memory with
IOBinding and never copied to the host between steps; only the logits are
(W10). The merged decoder is used; whether its `If` node forces host copies
on DirectML is a hardware question (build tasks §8) that W22-W24 answer.

**It is only selectable on proof.** `available()` answers, in order: not
Windows; no DirectX 12 GPU passed the stage-1 probe (with the probe's
reason); weights not fetched; GPU speech weights not pinned in this build;
the stage-2 decode probe failed (with its reason); yes. The probes run in a
child process (`_accel.py`), are cached per driver, runtime and model, and
the first one for a key can take up to `ACCEL_PROBE_FIRST_TIMEOUT_S`. This
module imports no runtime to answer.

**Every failure is `roles.AcceleratorFailed`.** A DLL that will not load
(`OSError`), a missing wheel (`ImportError`), a session that quietly landed
on the CPU, a driver fault mid-pass: on this backend each one means "use the
CPU", never "the ears are broken" (build tasks F4). The failure is recorded
as a failed stage-2 verdict, so the next boot does not select this backend
again until something in the cache key changes.

No `barge_variant` (D9): turbo on a GPU is fast enough for the barge pass,
and a second GPU model is memory for no gain. No `retier`: the GPU candidate
is turbo-only and its slowness is a demotion, not a tier (D5).
"""
from __future__ import annotations

import json
import threading
from typing import TYPE_CHECKING

from .. import roles
from .. import tier as tier_mod
from ._onnx_whisper import (OnnxWhisperLoop, TURBO_FP16_DECODER,
                            TURBO_FP16_ENCODER)

if TYPE_CHECKING:
    import numpy as np
    from pathlib import Path

id = "whisper_dml"
role = roles.STT
#: Where the built backend runs, readable before it is built: the report
#: uses it to tell a GPU candidate's reason from a CPU one's
#: (`select.accelerated_tried`).
device = "gpu"

PROVIDER = "dml"
EP = "DmlExecutionProvider"

#: One tier. A slow GPU is demoted to the CPU candidate, not stepped down.
LADDER: tuple[tuple[str, float], ...] = ((tier_mod.TURBO, 1.0),)

#: The five files under `~/.vori/models/stt/whisper_dml/turbo/`.
#: `weights.py` pins the same names to a commit with their hashes (W11).
FILES = (TURBO_FP16_ENCODER, TURBO_FP16_DECODER, "tokenizer.json",
         "generation_config.json", "config.json")

_NO_GPU = "no DirectX 12 GPU passed the probe"


def model_dir() -> "Path":
    from ...storage import paths

    return paths.models() / roles.STT / id / tier_mod.TURBO


def has_files(d: "Path | None" = None) -> bool:
    d = model_dir() if d is None else d
    return d.is_dir() and all((d / f).is_file() for f in FILES)


def _accel():
    from . import _accel as a

    return a


def _model_id() -> "str | None":
    return _accel().PROVIDERS[PROVIDER].decode_model()


def available(hardware: roles.Hardware) -> roles.Availability:
    """See the module docstring for the order. Spawns a probe only when the
    current cache key has no verdict; off Windows, nothing at all."""
    if hardware.os != "windows":
        return roles.Availability.no("not Windows")
    a = _accel()
    dev = a.run_probe(PROVIDER, "device", target=hardware.target)
    if not dev.ok:
        return roles.Availability.no(f"{_NO_GPU}: {dev.why}")
    d = model_dir()
    if not has_files(d):
        return roles.Availability.no(
            roles.WEIGHTS_NOT_FETCHED,
            hint="the GPU speech model downloads in the background; it is "
                 "used from the next start")
    mid = _model_id()
    if not mid:
        return roles.Availability.no(
            "GPU speech weights are not pinned in this build")
    dec = a.run_probe(PROVIDER, "decode", d, model=mid,
                      args=[str(dev.device_id)], target=hardware.target)
    if not dec.ok:
        return roles.Availability.no(f"{_NO_GPU}: {dec.why}")
    return roles.Availability.yes()


def build() -> "WhisperDmlSTT":
    return WhisperDmlSTT()


class WhisperDmlSTT(OnnxWhisperLoop):
    """Turbo on DirectML, opened under this object's lock on first use."""

    id = "whisper_dml"
    device = "gpu"
    runtime = "onnxruntime-dml"
    tier = tier_mod.TURBO
    ladder = LADDER
    encoder_file = TURBO_FP16_ENCODER
    decoder_file = TURBO_FP16_DECODER

    def __init__(self, model_dir_: "Path | None" = None,
                 device_id: int | None = None, adapter: str = "",
                 target: str | None = None) -> None:
        self._model_dir = model_dir_ if model_dir_ is not None else model_dir()
        self.model = str(self._model_dir)
        self.contract = roles.DecodeContract(fallback_temperature=None)
        self.threads = 1
        self._target = target
        v = self._device_verdict() if device_id is None or not adapter else None
        if device_id is None:
            device_id = v.device_id if v is not None else 0
        self.device_id = int(device_id)
        self.adapter = adapter or (v.adapter if v is not None else "")
        self.providers = ((EP, {"device_id": self.device_id}),)
        # The encoder output and both KV caches stay in GPU memory between
        # decoder steps (W10); only the logits come back to the host.
        self.bind_device = ("dml", self.device_id)
        self._m = None
        self._filters = None
        self._window = None
        self._lock = threading.Lock()

    def _device_verdict(self):
        """The cached stage-1 verdict: which adapter, by DXGI index. Never
        spawns; `available()` already did."""
        try:
            a = _accel()
            return a.verdict(a.cache_key(PROVIDER, "device"))
        except Exception:
            return None

    def _session_options(self, opts, ort) -> None:
        from ._accel_probe import dml_options

        dml_options(opts)

    def verify_device(self) -> tuple[bool, str]:
        """Is the work really on the GPU: both sessions open and naming
        DirectML in `get_providers()`. `(ok, what was found)`. Loads the
        model if it is not loaded yet. A benchmark must not print
        `device: gpu` on anything less (design §6 result 2)."""
        try:
            m = self._load()
        except Exception as e:                              # noqa: BLE001
            return False, f"did not load: {e}"
        got = {"encoder": m.encoder.get_providers(),
               "decoder": m.decoder.get_providers()}
        ok = all(EP in v for v in got.values())
        return ok, json.dumps(got)

    # -- every failure is an AcceleratorFailed -----------------------------

    def record_failure(self, reason: str) -> None:
        """Write a failed stage-2 verdict, so the next boot does not select
        this backend until the driver, runtime or weights change. Called
        here on any error, and by `Ears` when a deadline or a slow pass
        demotes it from outside."""
        try:
            mid = _model_id()
            if mid:
                _accel().record_failure(PROVIDER, "decode", reason, model=mid,
                                        target=self._target)
        except Exception:
            pass

    def _fail(self, e: BaseException) -> roles.AcceleratorFailed:
        if isinstance(e, roles.AcceleratorFailed):
            why = e.verdict_reason
        else:
            text = str(e).strip().splitlines()
            why = f"{type(e).__name__}: {text[-1] if text else ''}".rstrip(": ")
        self.record_failure(why)
        return e if isinstance(e, roles.AcceleratorFailed) \
            else roles.AcceleratorFailed(why)

    def _open(self):
        m = super()._open()
        for name, sess in (("encoder", m.encoder), ("decoder", m.decoder)):
            got = sess.get_providers()
            if EP not in got:
                raise roles.AcceleratorFailed(
                    f"providers after open: {got} ({name})")
        return m

    def _load(self):
        try:
            return super()._load()
        except Exception as e:                              # noqa: BLE001
            raise self._fail(e) from e

    def transcribe(self, audio: "np.ndarray", prompt: str | None) -> str:
        try:
            return super().transcribe(audio, prompt)
        except roles.AcceleratorFailed:
            raise                                   # recorded where it began
        except Exception as e:                              # noqa: BLE001
            raise self._fail(e) from e
