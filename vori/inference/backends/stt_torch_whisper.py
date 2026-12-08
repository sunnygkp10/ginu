"""One utterance in, its text out — transformers Whisper on torch CPU, the
Windows ARM64 STT engine.
B2. Read `stt_ct2.py` first — same
contract, same role, a third sibling for the one target CTranslate2 has no
wheel for at all (no win_arm64 build exists or is planned; §0.2 of the same
note). transformers and torch both already ship cp312 win_arm64 wheels
(§0.2), so this backend adds zero new native dependencies on that target —
it is a one-file wrapper over a model kept in the same on-disk shape ct2's
weights already are.

**Only ever selected on `windows-arm64`.** `select.CANDIDATES[roles.STT]`
gains a row naming this module for that target alone; ct2 stays the pick
everywhere ct2 has a wheel (x64, Linux, and `darwin-arm64` falls to `ct2`
too before this would ever be tried — though in practice `mlx_whisper` wins
there first). Nothing here widens that: this module has no opinion about
which target it runs on, the table does.

Four places this backend has to diverge from its two Whisper siblings:

- **No `language=` argument.** The weights row below is
  `openai/whisper-small.en` — English-only, matching ct2's own `small`
  tier (`Systran/faster-whisper-small.en`, `weights.py`'s `_CT2_FILES`).
  transformers' `generate()` raises `ValueError` if `language` or `task` is
  passed to an English-only checkpoint's generation config
  (`WhisperGenerationMixin._set_language_and_task`) — there is no dial to
  turn, the model simply cannot answer in another language.
  `contract.language` still reads `"en"`: the fact is true, it is just
  enforced by the checkpoint rather than by an argument, and
  `scripts/test_inference_backends.py` reads the absence of the kwarg
  rather than its value.
- **`prompt_ids`, not `initial_prompt`.** transformers' generation API takes
  the rendered prompt as token ids, not text. `processor.get_prompt_ids`
  is the one tokenizer call that turns the caller's already-rendered
  string into them — the vocabulary layer itself, `Ears._initial_prompt()`
  and everything upstream of it, stays exactly as far above the seam as it
  does for `stt_ct2.py` and `stt_mlx_whisper.py`; this backend is handed a
  string and never asked to build one.
- **`condition_on_prev_tokens`, not `condition_on_previous_text`.** Same
  guard, transformers' own name for it. Long-form (>30 s) generation is the
  only mode where it would do anything; every call here is one utterance
  under that, so passing `False` is a description of what already holds,
  the same way `greedy=True` is a description on `stt_mlx_whisper.py`.
- **One model, no tier switch.** ct2 has two (`turbo`/`small`,
  `tier.py`'s Phase 3 switch); this backend ships exactly the checkpoint
  B2 measured (`small.en`), so `self.tier` is the literal `"small"` rather
  than read off `tier.read()`. A second tier is a later task's to add, not
  this one's to stub.

The model is a local directory, not a repo id resolved at call time — the
same reason `stt_ct2.py` gives for the same shape: transformers'
`from_pretrained(..., local_files_only=True)` has no lazy fetch-on-first-use
path, and this backend only ever reads what `weights.py` put there
(`~/.vori/models/stt/torch_whisper/small/`, alongside ct2's own
`~/.vori/models/stt/ct2/<tier>/`). A missing or empty directory is
`roles.WEIGHTS_NOT_FETCHED` from `available()`, never a download started
from here.
Budget: `roles.BUDGETS["stt"]` — 0.70 s, the same one number for the role
ct2's docstring already explains this backend will also miss on a CPU.
Measured instead (B2, this Mac, 10-core Apple Silicon CPU, `small.en`, a
5 s clip, ten passes after one warm-up): median 0.79 s, p90 0.89 s, best
0.65 s. ct2 has
no CPU pass-time measurement anywhere in this repo yet
(52`: "Code yes, verification no."),
so there is nothing real to set this beside until A7/B9 measure it on the
Surface; the note says so rather than inventing a number to compare against.
"""
from __future__ import annotations

import importlib.util
import threading
from typing import TYPE_CHECKING

from .. import roles

if TYPE_CHECKING:
    import numpy as np
    from pathlib import Path

id = "torch_whisper"
role = roles.STT

#: `openai/whisper-small.en` — English-only, same tier ct2's `small` is
#: (`weights.py`'s `_CT2_HF_REPO["small"]`), so the two backends are
#: comparable on the numbers that matter (§4.2's measure-two-pick-one).
TIER = "small"


def _model_dir() -> "Path":
    from ...storage import paths

    return paths.models() / roles.STT / "torch_whisper" / TIER


def available(hardware: roles.Hardware) -> roles.Availability:
    """transformers and torch importable, and the weights on disk.

    `find_spec` for both — cost-free on a machine that ends up selecting
    something else. transformers alone would still let `available()`
    import fine and then fail inside `_load()`; torch is what actually
    runs the model (`transcribe()`'s `torch.no_grad()`), so both are
    checked here rather than one now and one as a build-time surprise.
    """
    if importlib.util.find_spec("transformers") is None:
        return roles.Availability.no(
            "transformers is not installed",
            hint="it is a declared dependency on windows-arm64; a runtime "
                 "missing it is a broken install")
    if importlib.util.find_spec("torch") is None:
        return roles.Availability.no(
            "torch is not installed",
            hint="it is a declared dependency on windows-arm64; a runtime "
                 "missing it is a broken install")
    target = _model_dir()
    if not target.is_dir() or not any(target.iterdir()):
        return roles.Availability.no(
            roles.WEIGHTS_NOT_FETCHED, hint="run the weights fetch")
    return roles.Availability.yes()


def build() -> "TorchWhisperSTT":
    return TorchWhisperSTT()


class TorchWhisperSTT:
    """The transformers Whisper model, held once and opened under this
    object's own lock on first use — the same shape as `Ct2STT`: `build()`
    constructs a wrapper that knows what it will load, and the runtime
    import and the weights only get touched on the first `transcribe()`
    call (`Ears._warm()`'s silence pass, same as both siblings).
    """

    id = "torch_whisper"
    device = "cpu"
    runtime = "torch"

    @property
    def threads(self) -> "int | None":
        """torch's intra-op thread count once torch is loaded — what the
        start-up report prints (`_runtime_info`)."""
        from ._runtime_info import torch_threads
        return torch_threads()

    def __init__(self, model_dir: "Path | None" = None) -> None:
        self.tier = TIER
        self._model_dir = model_dir if model_dir is not None else _model_dir()
        self.model = str(self._model_dir)
        #: FR-4, as data — identical defaults to the other two backends'
        #: contracts. `language` stays `"en"` even though no call below
        #: names it as a kwarg; see the module docstring's first divergence.
        # No repetition fallback here: see the module docstring.
        self.contract = roles.DecodeContract(fallback_temperature=None)
        self._processor = None
        self._whisper = None
        self._lock = threading.Lock()

    def _load(self):
        if self._whisper is not None:
            return self._processor, self._whisper
        with self._lock:
            if self._whisper is not None:
                return self._processor, self._whisper
            from transformers import (WhisperForConditionalGeneration,
                                      WhisperProcessor)

            processor = WhisperProcessor.from_pretrained(
                self.model, local_files_only=True)
            model = WhisperForConditionalGeneration.from_pretrained(
                self.model, local_files_only=True)
            model.eval()
            self._processor, self._whisper = processor, model
        return self._processor, self._whisper

    def transcribe(self, audio: "np.ndarray", prompt: str | None) -> str:
        """The model call itself. The caller holds its own lock; this adds
        none, for the same reason the other two backends' do not: one more
        lock around one model would only contend with the one `ears.py`
        already holds for its two threads.

        `num_beams=1, do_sample=False` are literals rather than read off
        `self.contract` — the contract is the *report's* copy of these
        numbers (§2.1) and a call that read its own description could never
        disagree with it. `scripts/test_inference_backends.py` walks this
        call's AST and requires the two to agree instead, the same
        discipline `stt_ct2.py`'s `beam_size=1, best_of=1` is held to.

        16 kHz is the backend's own constant, not read off `CFG` — the
        model's feature extractor was trained on that rate and nothing
        else, the same reasoning `vad_silero_torch.py`'s `frame = 512`
        gives for its own hardcoded number.
        """
        import torch

        processor, model = self._load()
        inputs = processor(
            # `"float32"` is `np.float32` spelled without importing numpy at
            # module scope — identical cast to both siblings.
            audio.astype("float32"),
            sampling_rate=16_000,
            return_tensors="pt",
        )
        prompt_ids = (
            processor.get_prompt_ids(prompt, return_tensors="pt")
            if prompt else None
        )
        with torch.no_grad():
            predicted_ids = model.generate(
                inputs.input_features,
                # No fallback: transformers applies temperature fallback only
                # to long-form (>30 s) generation, never to a single window.
                temperature=0.0,
                condition_on_prev_tokens=False,  # stops runaway repetition loops
                num_beams=1,
                do_sample=False,
                prompt_ids=prompt_ids,
            )
        text = processor.batch_decode(predicted_ids, skip_special_tokens=True)[0]
        return text.strip()
