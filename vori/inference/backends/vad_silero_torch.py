"""Is there speech in this frame — Silero VAD v5, the torch JIT model.

T1.3, design §1.1's inventory row `Ears._speech_prob` (`ears.py:649-655`)
and §2.3. Three lines moved: `torch.no_grad()`, `torch.from_numpy`, and
the call on the JIT model. The pad-or-truncate that makes a short frame fit
stays in `ears.py` — it is about what the capture side happens to hand
over, not about the model.

The weights come out of the `silero-vad` package's own `data/` directory.
There is no fetch and nothing to prefetch, which is why `available()` has
no weights branch: if the package imports, the model is there.

**512 samples at 16 kHz, exactly.** Silero v5 requires it, so `frame` is a
declared constant on this object rather than a number read from `CFG` —
`CFG` is a settings layer a person can move and this is not a setting. A
backend that accepted anything else would be a different model.

`reset()` clears the model's recurrent state. `Ears.load()` is the one
caller, and it is there to preserve behaviour rather than to change it:
selection is memoised, so two `Ears` in one process share this object,
where before the seam existed each got its own freshly loaded model. Not
resetting cost `scripts/test_transport_seam.py` its second utterance —
Silero reads a held tone as speech only on the onset transient, and a
carried-over hidden state smears exactly that. Nothing calls it at
utterance boundaries, which is also unchanged: `Ears` has never reset
between turns and quietly starting to would move every speech probability
at the start of every turn.

Budget: `roles.BUDGETS["vad"]` — 10 ms per 32 ms frame, averaged over 100
frames. It is called on the listen thread roughly 31 times a second for as
long as the session lives, which is why nothing in `probability` is
allowed to allocate a model.
"""
from __future__ import annotations

import importlib.util
import sys
import threading
import types
from typing import TYPE_CHECKING

from ...config import CFG
from .. import roles

if TYPE_CHECKING:
    import numpy as np

id = "silero_torch"
role = roles.VAD

#: Silero v5's required input length. §2.3's `frame`, and `config.py:71`'s
#: `VAD_FRAME` holds the same number for the capture side to cut at.
FRAME = 512


def _stub_torchaudio_if_absent() -> None:
    """Let `silero_vad` import on a tree that deliberately never installs
    torchaudio (`pyproject.toml`'s `[[tool.uv.dependency-metadata]]`
    override for silero-vad — dropped because PyPI's plain torchaudio wheel
    needs CUDA's `libcudart.so.13`, which no target ships, FR-18).
    `silero_vad/utils_vad.py:2` does `import torchaudio` unconditionally at
    *module* scope — not lazily inside `read_audio`/`save_audio`, the only
    two functions that actually call it — so on a tree missing the package
    that raises `ModuleNotFoundError` before `load_silero_vad` can even run
    (proven against a real `scripts/runtime_tree.py linux` build).

    This installs a no-op stand-in for exactly that module-scope statement,
    mirroring `tts_kokoro_torch.py`'s `_stub_espeak_if_absent`. `_load()`
    below never calls `read_audio`/`save_audio`/`collect_chunks` — it loads
    the JIT model and feeds it a tensor built from vori's own numpy frame
    (§2.3) — so the stub never needs to do anything beyond exist.
    """
    if "torchaudio" in sys.modules:
        # Already imported, or already stubbed by an earlier call. Asking
        # find_spec about a stub raises ValueError (its __spec__ is None),
        # the same trap `_stub_espeak_if_absent` guards against.
        return
    if importlib.util.find_spec("torchaudio") is not None:
        return  # the real package is installed; nothing to stand in for
    sys.modules.setdefault("torchaudio", types.ModuleType("torchaudio"))


def available(hardware: roles.Hardware) -> roles.Availability:
    """Are torch and silero-vad importable here.

    `find_spec` rather than an import: torch costs a second and most of a
    gigabyte, and a machine that asks this question may go on to select
    something else entirely (`backends/__init__`).
    """
    for name, what in (("torch", "torch"), ("silero_vad", "silero-vad")):
        if importlib.util.find_spec(name) is None:
            return roles.Availability.no(
                f"{what} is not installed",
                hint="it is a declared dependency; a runtime missing it is a "
                     "broken install rather than a machine that cannot hear")
    return roles.Availability.yes()


def build() -> "SileroTorchVAD":
    return SileroTorchVAD()


class SileroTorchVAD:
    """The JIT model, loaded on first frame and kept for the session."""

    id = "silero_torch"
    device = "cpu"
    frame = FRAME

    def __init__(self) -> None:
        self._torch = None
        self._model = None
        self._lock = threading.Lock()

    def _load(self):
        if self._model is not None:
            return self._model
        with self._lock:
            if self._model is None:
                import torch

                _stub_torchaudio_if_absent()
                from silero_vad import load_silero_vad

                self._torch = torch
                self._model = load_silero_vad()
        return self._model

    def probability(self, frame: "np.ndarray") -> float:
        """p(speech) in [0, 1] for one 512-sample frame at 16 kHz."""
        model = self._load()
        with self._torch.no_grad():
            # `"float32"` is `np.float32` spelled without importing numpy at
            # module scope: selecting every role must leave sys.modules
            # untouched (`backends/__init__`), and numpy is on that list.
            # Identical dtype, identical cast.
            t = self._torch.from_numpy(frame.astype("float32"))
            return float(model(t, CFG.SAMPLE_RATE).item())

    def reset(self) -> None:
        """Clear the recurrent state. A no-op before the first frame,
        because there is no state to clear and loading a model to throw it
        away immediately would be the one thing this method must not cost."""
        if self._model is not None:
            self._model.reset_states()
