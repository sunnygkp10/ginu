"""Did that pause sound finished — Smart Turn v3, int8 ONNX, on the CPU.

T1.3, design §1.1's inventory row `TurnModel.load()`
(`turn_model.py:88-133`) and §2.4. What moved is the session half and
nothing else: `hf_hub_download`, the `SessionOptions` block and the one
`InferenceSession.run`. What stayed in `turn_model.py` is everything that
is not the runtime — the numpy feature pipeline against the vendored
filterbank, the veto, the hard wall, the veto cap, and the JSONL log the
eagerness threshold is tuned from.
The model is pipecat-ai's Smart Turn v3 (BSD-2): a Whisper-Tiny encoder
with a classification head, 8 MB of int8 ONNX, reading up to the last 8
seconds of the utterance and returning one probability. Measured on this
machine (M-series, CPU): ~10 ms warm per inference, ~12 ms
cold — `roles.BUDGETS["turn"]` allows 50 ms.

Two things this backend is deliberately not allowed to do.

It does not fetch. `weights.py` prefetches the ONNX file into the Hugging
Face cache; `hf_hub_download(..., local_files_only=True)` only resolves
that cache entry. A cold cache is a load failure here — reported, and the
gate stands down — rather than a second, quieter download on the turn path.

It does not judge. Fed silence this model returns a confident p≈0.99
"finished" (measured, same bench), which is why the caller only ever asks
it about audio that has already cleared the minimum-voiced floor. That
guard is `turn_model.py`'s and stays there; a backend cannot know what its
caller filtered.
"""
from __future__ import annotations

import importlib.util
import threading
from typing import TYPE_CHECKING

from ...config import CFG
from .. import roles
from . import _ort

if TYPE_CHECKING:
    import numpy as np

id = "smartturn_onnx"
role = roles.TURN


def available(hardware: roles.Hardware) -> roles.Availability:
    """Are onnxruntime and huggingface_hub importable here.

    By `find_spec`, so that asking costs nothing on a machine that then
    selects something else (`backends/__init__`). Whether the *weights* are
    in the cache is deliberately not asked: resolving a cache entry means
    importing huggingface_hub, and a gate that reported itself absent all
    session because the fetch had not finished yet would be a worse answer
    than the one `turn_model.py` already gives for a failed load — the gate
    stands down, the pre-Smart-Turn pipeline runs, and the notice says why.
    """
    for name, what in (("onnxruntime", "onnxruntime"),
                       ("huggingface_hub", "huggingface-hub")):
        if importlib.util.find_spec(name) is None:
            return roles.Availability.no(
                f"{what} is not installed",
                hint="it is a declared dependency; a runtime missing it is a "
                     "broken install rather than a machine with no turn gate")
    return roles.Availability.yes()


def build() -> "SmartTurnOnnx":
    return SmartTurnOnnx()


class SmartTurnOnnx:
    """One ONNX session, opened on first use and kept for the process.

    Thread-safe by lock, though in practice only the listen thread ever
    asks — the same lock `TurnModel` held around this call before the move,
    now next to the session it protects.
    """

    id = "smartturn_onnx"
    device = "cpu"

    def __init__(self) -> None:
        self._session = None
        self._lock = threading.Lock()

    @property
    def ready(self) -> bool:
        """Whether the session is actually open. `TurnModel.load()` reads
        this after its warm pass so that `TurnModel.available` still means
        "the model opened", not "a backend was selected" — the gate is
        consulted on that answer and a model that failed to load must not
        be asked."""
        return self._session is not None

    def _open(self):
        if self._session is not None:
            return self._session
        with self._lock:
            if self._session is not None:
                return self._session
            from huggingface_hub import hf_hub_download

            path = hf_hub_download(
                CFG.SMART_TURN_MODEL, CFG.SMART_TURN_FILE,
                local_files_only=True)

            # Telemetry is killed inside `_ort.runtime()` — one place for
            # every ONNX backend (§2.4, NFR-8). See that module for the two
            # process deaths that line is about.
            ort = _ort.runtime()

            so = ort.SessionOptions()
            so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            so.inter_op_num_threads = 1
            so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            # The CPU, named: on Windows the runtime is the DirectML build
            # (W20), and smart-turn must never land on the GPU speech uses.
            self._session = ort.InferenceSession(
                path, sess_options=so, providers=["CPUExecutionProvider"])
        return self._session

    def p_finished(self, features: "np.ndarray") -> float:
        """p(finished) in [0, 1] for one `(1, 80, 800)` float32 feature block.

        Raises rather than returning a number it did not compute. The
        permissive degrade — `(1.0, 0.0)`, identical to the gate not
        existing — is `TurnModel.predict`'s and stays above the seam, where
        one place decides what a failed inference means.
        """
        session = self._open()
        out = session.run(None, {"input_features": features})
        return float(out[0][0].item())
