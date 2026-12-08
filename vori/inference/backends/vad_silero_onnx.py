"""T4.2 — Silero VAD on onnxruntime, without torch. Design §2.3.

The VAD role's second implementation (`select.CANDIDATES[roles.VAD]` tries
`silero_torch`, T4.1, first and this module second — **not** the default
anywhere; only `silero_torch`'s own absence on a machine, or
`VORI_BACKENDS=vad=silero_onnx`, ever reaches this file). It exists for a
target that cannot or should not carry torch, and reads the ONNX weights
the `silero-vad` pip package already ships under its own `data/` directory
(`silero_vad/data/silero_vad.onnx`) by locating the installed package on
disk and opening that file directly — no fetch, no `hf_hub_download`, no
network call of any kind.

**This module never imports `silero_vad` itself.** `silero_vad/__init__.py`
imports `silero_vad.model`, which imports torch at module scope before it
ever reaches the ONNX path — precisely the dependency this backend exists
to avoid. `importlib.util.find_spec("silero_vad")` locates the installed
package's directory on disk without executing its `__init__.py`, which is
how `_model_path()` below finds `data/silero_vad.onnx` for a package this
process never imports a line of. `onnxruntime` is deferred into
`_SileroOnnxVAD.__init__` for the same reason, and it is not the reason you
would guess: onnxruntime IS the runtime this backend is built on, so
importing it here would be harmless if the module were only ever imported
once chosen. It isn't. `select.py` imports every candidate module in the
walk to ask `available()`, so a module-scope import lands onnxruntime in a
process that went on to pick `silero_torch` — which is exactly what
`scripts/test_inference_select.py`'s "selecting every role loads no
inference runtime" check exists to refuse (FR-7, §1).

The model's own I/O contract is `silero_vad.utils_vad.OnnxWrapper` (v5+,
read there rather than run, for the same torch reason above): it is
recurrent, not stateless — each call feeds the graph the current 512-sample
frame prefixed with the previous call's last 64 samples of context, plus a
`(2, 1, 128)` hidden state, and reads back the updated state alongside the
probability. `_SileroOnnxVAD` carries that bookkeeping internally so the
`VoiceActivity` Protocol above the seam stays exactly one 512-sample frame
in, one float out.
"""
from __future__ import annotations

import importlib.util
import os
from typing import TYPE_CHECKING

from vori.inference import roles

if TYPE_CHECKING:                       # never imported at runtime
    import numpy as np

# Module contract for T1.4's selector
id = "silero_onnx"
role = roles.VAD

_NUM_SAMPLES = 512       # roles.VoiceActivity.frame — 16 kHz, Silero v5+
_CONTEXT_SAMPLES = 64    # the model's own carried-over tail, OnnxWrapper
_SAMPLE_RATE = 16_000
_STATE_SHAPE = (2, 1, 128)


# ---------------------------------------------------------------------------
# Finding the package's own weights, without importing the package
# ---------------------------------------------------------------------------

def _model_path() -> str:
    """The `silero-vad` package's own bundled ONNX weights.

    `find_spec` locates the installed package's directory the same way
    `capability.import_implementation` locates a candidate module — by
    asking the import system where it lives, without executing it. The
    file this returns is the one `silero_vad.model.load_silero_vad(onnx=True)`
    loads by default (opset 16, `silero_vad/data/silero_vad.onnx`); this
    function only ever reads it, and only after locating it this way.
    """
    spec = importlib.util.find_spec("silero_vad")
    if spec is None or not spec.submodule_search_locations:
        raise ModuleNotFoundError(
            "silero-vad is not installed (no silero_vad package found)")
    package_dir = spec.submodule_search_locations[0]
    path = os.path.join(package_dir, "data", "silero_vad.onnx")
    if not os.path.isfile(path):
        raise FileNotFoundError(
            f"silero-vad is installed but its bundled model is missing: "
            f"{path}")
    return path


# ---------------------------------------------------------------------------
# Availability — §2.8 item 1
# ---------------------------------------------------------------------------

def available(hardware: roles.Hardware) -> roles.Availability:
    """Yes wherever the `silero-vad` package's own weights are on disk.

    onnxruntime runs everywhere this project targets, so the only real
    question is whether the package this reads its model from is
    installed and has the file this expects — the same "present but
    unusable" case `Availability.no()` exists for, named rather than
    raised.
    """
    try:
        _model_path()
    except (ModuleNotFoundError, FileNotFoundError) as e:
        return roles.Availability.no(str(e))
    return roles.Availability.yes()


# ---------------------------------------------------------------------------
# The implementation
# ---------------------------------------------------------------------------

class _SileroOnnxVAD:
    """Silero v5+'s ONNX graph, called directly against onnxruntime.

    Replicates `silero_vad.utils_vad.OnnxWrapper.__call__` for a fixed
    batch size of 1: the graph is stateful and recurrent, so `probability`
    prepends the last `_CONTEXT_SAMPLES` of the previous frame to the
    current one, sends both `state` tensors, and keeps what comes back for
    next time. `reset()` is the utterance boundary — the same one
    `OnnxWrapper.reset_states()` answers.
    """

    id = "silero_onnx"
    device = "cpu"
    frame = _NUM_SAMPLES

    def __init__(self) -> None:
        import numpy as np
        import onnxruntime

        self._np = np
        opts = onnxruntime.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        self._session = onnxruntime.InferenceSession(
            _model_path(), sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        self._sr = np.array(_SAMPLE_RATE, dtype="int64")
        self.reset()

    def reset(self) -> None:
        """Clear the recurrent state and the carried context, at an
        utterance boundary. A no-op is not correct here: a stale context
        would feed the graph audio from a previous, unrelated utterance."""
        np = self._np
        self._state = np.zeros(_STATE_SHAPE, dtype=np.float32)
        self._context = np.zeros((1, _CONTEXT_SAMPLES), dtype=np.float32)

    def probability(self, frame: "np.ndarray") -> float:
        """`[0, 1]` for one 512-sample, 16 kHz frame. Budget: 10 ms."""
        np = self._np
        if len(frame) != _NUM_SAMPLES:
            raise ValueError(
                f"silero_onnx VAD requires {_NUM_SAMPLES}-sample frames, "
                f"got {len(frame)}")

        x = np.concatenate(
            [self._context, np.asarray(frame, dtype=np.float32).reshape(1, -1)],
            axis=1,
        )
        out, state = self._session.run(
            None, {"input": x, "state": self._state, "sr": self._sr})
        self._state = state
        self._context = x[:, -_CONTEXT_SAMPLES:]
        return float(np.asarray(out).reshape(-1)[0])


def build() -> _SileroOnnxVAD:
    return _SileroOnnxVAD()
