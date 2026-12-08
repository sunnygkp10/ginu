"""One utterance in, its text out — mlx-whisper on Apple silicon.

T1.3, design §1.1's inventory row `Ears._transcribe_locked`
(`ears.py:2035-2047`) and §2.1. One call moved, with all of its decode
arguments intact: `path_or_hf_repo`, `language`, `condition_on_previous_text`,
`temperature` and `initial_prompt`, over `audio.astype(float32)`. Those
arguments are the conversation's behaviour, not a style choice — they are
FR-4's numbers, and `contract` below is them as data so the start-up report
can print them and an eval can assert them.

What did **not** move: `Ears._initial_prompt` and the whole vocabulary
layer. The backend is handed the *rendered* prompt, so an `ext vocab add`
reaches every backend without any of them knowing what a vocabulary is
(§2.1). Neither did the lock — `_whisper_lock` serialises the chunk worker
and the utterance worker on one model, and that is `ears.py`'s bookkeeping
about its own threads.

Greedy is the only mode mlx-whisper has (research §1.1), so `greedy=True`
here is a description rather than a setting. The CT2 backend for the other
targets has to be *told* `beam_size=1, best_of=1` to match, which is exactly
why the contract is written down on both.

The model is a repo id resolved through the Hugging Face cache, not a local
directory. §2.1 points this at the fetched directory instead; that belongs
to the weights fetcher and its task, and changing it here would be a
behaviour change smuggled into a move. Lifted as it was.
Budget: `roles.BUDGETS["stt"]` — 0.70 s for one pass (Mac p90 0.66 s, row 3).
§2.9's adaptation fires off this row and nothing else.
"""
from __future__ import annotations

import importlib.util
from typing import TYPE_CHECKING

from ...config import CFG
from .. import roles

if TYPE_CHECKING:
    import numpy as np

id = "mlx_whisper"
role = roles.STT


def available(hardware: roles.Hardware) -> roles.Availability:
    """Apple silicon, with mlx-whisper installed.

    The hardware check is not redundant with the candidate table: an
    override (`VORI_BACKENDS=stt=mlx_whisper`) reaches this module on any
    target, and §2.8's refusal wants a sentence to print rather than an
    ImportError out of the middle of mlx.
    """
    if hardware.gpu != roles.GPU_APPLE:
        return roles.Availability.no(
            f"mlx runs on Apple silicon only, and this is {hardware.target}",
            hint="stt=ct2 is the candidate for every other target")
    if importlib.util.find_spec("mlx_whisper") is None:
        return roles.Availability.no(
            "mlx-whisper is not installed",
            hint="it is a declared dependency on Apple silicon; a runtime "
                 "missing it is a broken install")
    return roles.Availability.yes()


def build() -> "MlxWhisperSTT":
    return MlxWhisperSTT()


def _tier(model: str) -> str:
    """`"turbo"` or `"small"` — §2.9's model tier, read off the repo id.

    The report prints it and the two tiers do not produce the same
    transcripts, so a backend with one model still has to say which one it
    is. Anything unrecognised reads `small`: the tier only ever makes a
    claim about speed, and claiming the slower one about a model nobody
    has measured is the safe direction.
    """
    return "turbo" if "turbo" in model.lower() else "small"


class MlxWhisperSTT:
    """The mlx-whisper module, held once and called under the caller's lock.

    There is no model object to hold: `mlx_whisper.transcribe` takes the
    repo id per call and keeps its own loaded model behind it. So `_load`
    imports the package and nothing more — which is also the cost
    `Ears.load()` used to pay up front by importing it there, and still
    pays, through `Ears._warm()`'s silence pass.
    """

    id = "mlx_whisper"
    device = "apple"

    def __init__(self, model: str | None = None) -> None:
        self.model = model or CFG.WHISPER_MODEL
        self.tier = _tier(self.model)
        #: FR-4, as data. `DecodeContract`'s defaults ARE this call's
        #: arguments — language en, greedy first with one repetition-triggered
        #: fallback at 0.2, no
        #: conditioning on previous text — so the default record is the
        #: honest description of what `transcribe` below does, and a
        #: backend that drifted from it would be visible in the report
        #: rather than in the transcripts six weeks later.
        self.contract = roles.DecodeContract()
        self._whisper = None

    def _load(self):
        if self._whisper is None:
            from . import _hf
            _hf.quiet_hub_logging()
            import mlx_whisper

            self._whisper = mlx_whisper
        return self._whisper

    def transcribe(self, audio: "np.ndarray", prompt: str | None) -> str:
        """The model call itself. The caller holds its own lock; this adds
        none, because one more lock around one model would only contend
        with the one `ears.py` already holds for its two threads."""
        whisper = self._load()
        # The call from `ears.py:2035-2047`, argument for argument. The
        # literals are written out rather than read off `self.contract`
        # on purpose: the contract is the *report's* copy of these numbers
        # (§2.1) and a call that read its own description could never
        # disagree with it, which would make the report unable to catch the
        # thing it exists to catch. `scripts/test_inference_backends.py`
        # walks this call's AST and requires the two to agree instead.
        result = whisper.transcribe(
            # `"float32"` is `np.float32` spelled without importing numpy at
            # module scope — selecting every role must leave sys.modules
            # untouched (`backends/__init__`). Identical cast.
            audio.astype("float32"),
            path_or_hf_repo=self.model,
            language="en",
            condition_on_previous_text=False,  # stops runaway repetition loops
            # Greedy first; the library's compression_ratio_threshold (2.4)
            # triggers ONE re-decode at 0.2 only on a looping pass.
            # logprob_threshold=None so low confidence alone never does.
            temperature=(0.0, 0.2),
            logprob_threshold=None,
            initial_prompt=prompt,
        )
        return (result.get("text") or "").strip()
