"""One utterance in, its text out — faster-whisper (CTranslate2) on Linux
and Windows.

T4.1. Read `stt_mlx_whisper.py` first — this file is its sibling, named in
that docstring: "The CT2 backend for the other targets has to be *told*
`beam_size=1, best_of=1` to match, which is exactly why the contract is
written down on both." Same boundary as the Mac backend, same contract, the
same five decode arguments carried as data in `contract` so the report can
print them and an eval can assert them (§2.1, FR-4) — over faster-whisper's
API instead of mlx-whisper's. The same two things stay above the seam and
are NOT absorbed here either: `Ears._initial_prompt` and the whole
vocabulary layer (this backend is handed the *rendered* prompt), and the
whisper lock (`ears.py`'s bookkeeping about its own threads, not this
module's).

Three places this backend has to diverge from its Mac sibling, each for a
reason the sibling's docstring does not have to deal with:

- **Greedy is not the default here.** mlx-whisper only has one decoding
  mode, so `greedy=True` there is a description. faster-whisper defaults to
  `beam_size=5`; matching the Mac's behaviour means passing `beam_size=1,
  best_of=1` explicitly on every call, literals rather than config, so a
  drift back toward beam search is a one-line change nobody would notice in
  the transcripts for weeks. `scripts/test_inference_backends.py` reads
  both literals back off this call by AST, the same way it already holds
  `stt_mlx_whisper.py` to its five kwargs.
- **The model is a local directory, not a repo id resolved at call time.**
  CTranslate2 has no Hugging-Face-cache equivalent of mlx-whisper's
  `path_or_hf_repo`; it loads a converted model off disk. That directory —
  `~/.vori/models/stt/ct2/<tier>/` — is `weights.py`'s to fill (T3.4/T3.5).
  This backend only ever reads it: a missing or empty directory is
  `roles.WEIGHTS_NOT_FETCHED` from `available()`, never a download started
  from here. `<tier>` is `tier.py`'s persisted decision — `"turbo"` until a
  measurement says otherwise (§2.9 Phase 3) — read once at construction,
  per `roles.Implementation.build()`'s own contract: a backend reads what
  it needs itself, it is not handed a parameter.
- **Thread tuning has no mlx-whisper equivalent.** `select.py`'s
  `_cpu_cores()` names its reason for existing as "CT2's
  `inter_threads`/`intra_threads`" — this is that consumer. `cpu_threads`
  (CTranslate2's `intra_threads`) is read off `select.probe().cpu_cores` so
  one utterance's own decode gets to use the machine's physical cores;
  `num_workers` (`inter_threads`) stays 1 because this backend decodes one
  utterance at a time behind the caller's lock, and a second worker would
  only duplicate the model in memory for nothing. Neither number can change
  what gets said, only how fast, so neither is part of `contract`.
Budget: `roles.BUDGETS["stt"]` is one number for the *role*, not one per
backend — 0.70 s, measured on the Mac's GPU pass (Mac p90 0.66 s, row 3). CPU
CT2 will not meet it, and this file does not invent a quieter, backend-specific
number to paper over that gap. Two mechanisms already built for exactly this
case do the honest thing instead: `budget.py`'s `compute_cadence` loosens the
ASR tail once a measured pass misses the shared budget, logging the miss rather
than hiding it, and `tier.py`'s model-tier switch drops a CPU target from `turbo` to
`small.en` once a measured pass exceeds `roles.ASR_PASS_CEILING_S` (2.0 s).
Both read the real number this backend reports and react to it in the open;
neither is this backend's to reimplement.
"""
from __future__ import annotations

import importlib.util
import threading
from typing import TYPE_CHECKING

from .. import roles
from .. import tier as tier_mod

if TYPE_CHECKING:
    import numpy as np
    from pathlib import Path

id = "ct2"
role = roles.STT


def _model_dir(t: str) -> "Path":
    from ...storage import paths

    return paths.models() / roles.STT / "ct2" / t


def _resolve_tier() -> str:
    """`tier.py`'s persisted decision, or `tier.TURBO` on a machine that has
    never measured — the same default `tier.decide()` gives a fresh
    `REASON_NO_MEASUREMENT` verdict, so a first boot and this backend never
    disagree about which tier's weights ought to be on disk."""
    state = tier_mod.read()
    return state.tier if state is not None else tier_mod.TURBO


def available(hardware: roles.Hardware) -> roles.Availability:
    """faster-whisper importable, and this tier's weights on disk.

    `find_spec` first — cost-free on a machine that ends up selecting
    something else. The weights check is a plain directory probe, not a
    manifest read: `weights.py` owns fetching and verifying what is on disk
    (T3.4/T3.5), and a manifest-shaped check here would either duplicate
    that or, on a dev checkout with no manifest at all, read an empty
    weights list as "nothing required" and answer yes about a directory
    that is not there. Asking the filesystem directly has no such hole.
    """
    if importlib.util.find_spec("faster_whisper") is None:
        return roles.Availability.no(
            "faster-whisper is not installed",
            hint="it is a declared dependency on this target; a runtime "
                 "missing it is a broken install")
    target = _model_dir(_resolve_tier())
    if not target.is_dir() or not any(target.iterdir()):
        return roles.Availability.no(
            roles.WEIGHTS_NOT_FETCHED, hint="run the weights fetch")
    return roles.Availability.yes()


def build() -> "Ct2STT":
    return Ct2STT()


class Ct2STT:
    """The faster-whisper model, held once and opened under this object's
    own lock on first use — the same shape as `MlxWhisperSTT`: `build()`
    constructs a wrapper that knows what it will load, and the runtime
    import and the weights only get touched on the first `transcribe()`
    call (`vori/inference/backends/__init__.py`'s "not in build() either"
    rule), which is also `Ears._warm()`'s silence pass, same as the Mac.
    """

    id = "ct2"
    device = "cpu"
    runtime = "ctranslate2"

    def __init__(self, model_dir: "Path | None" = None) -> None:
        self.tier = _resolve_tier()
        self._model_dir = model_dir if model_dir is not None else _model_dir(self.tier)
        self.model = str(self._model_dir)
        #: FR-4, as data — identical defaults to `stt_mlx_whisper.py`'s
        #: contract: language en, greedy (beam_size=1, best_of=1 below),
        #: temperature 0.0 with one repetition-triggered fallback at 0.2, no conditioning on previous text. One shared
        #: dataclass, so two backends can never silently disagree about
        #: what "the same decode" means.
        self.contract = roles.DecodeContract()
        self._whisper = None
        self.threads: int | None = None     # set when the model opens
        self._lock = threading.Lock()

    def _load(self):
        if self._whisper is not None:
            return self._whisper
        with self._lock:
            if self._whisper is not None:
                return self._whisper
            from faster_whisper import WhisperModel

            from .. import select as select_mod

            cores = select_mod.probe().cpu_cores
            self.threads = max(1, cores)
            self._whisper = WhisperModel(
                self.model, device="cpu", compute_type="int8",
                cpu_threads=max(1, cores), num_workers=1)
        return self._whisper

    def transcribe(self, audio: "np.ndarray", prompt: str | None) -> str:
        """The model call itself. The caller holds its own lock; this adds
        none, for the same reason `stt_mlx_whisper.py`'s does not: one more
        lock around one model would only contend with the one `ears.py`
        already holds for its two threads.

        `beam_size=1, best_of=1` are literals rather than read off
        `self.contract` — the contract is the *report's* copy of these
        numbers (§2.1) and a call that read its own description could never
        disagree with it, which would make the report unable to catch the
        thing it exists to catch. `scripts/test_inference_backends.py`
        walks this call's AST and requires the two to agree instead.

        `transcribe` returns a generator of segments and an info record;
        `ears.py` wants one string, so every segment's text is joined and
        stripped once, here, rather than handed back as a list for the
        caller to know how to join.
        """
        whisper = self._load()
        segments, _info = whisper.transcribe(
            # `"float32"` is `np.float32` spelled without importing numpy at
            # module scope — identical cast to the Mac backend's.
            audio.astype("float32"),
            language="en",
            condition_on_previous_text=False,  # stops runaway repetition loops
            # Greedy first; compression_ratio_threshold (2.4) triggers one
            # re-decode at 0.2 on a looping pass. A low-confidence segment
            # (log_prob < -1.0) also falls back and, failing that, is dropped
            # rather than kept: unguarded, silence decodes to the prompt word.
            temperature=(0.0, 0.2),
            log_prob_threshold=-1.0,
            no_speech_threshold=0.6,
            vad_filter=True,
            hallucination_silence_threshold=2,
            initial_prompt=prompt,
            beam_size=1,
            best_of=1,
        )
        return "".join(segment.text for segment in segments).strip()
