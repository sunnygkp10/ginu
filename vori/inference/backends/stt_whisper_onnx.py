"""One utterance in, its text out — Whisper on onnxruntime, the Windows
ARM64 STT engine.
Read `stt_torch_whisper.py` first: same role, same target, same contract.
That backend was the first thing that ran on the Surface at all, and the
first real session on it measured what it costs — about **5 s per pass**,
against 0.79 s for the identical code on the Mac's CPU. fp32 torch on that
wheel is simply slow. onnxruntime is already in every target's dependency set
(smart-turn and the silero fallback run on it), its ARM64 kernels handle int8
matmuls natively, and it is the road to the Hexagon NPU later. So this backend
adds no new native dependency either; it is the same model on a better runtime.

**The model is the `onnx-community/whisper-<tier>.en` export: int8
encoder, fp32 decoder.** Two graphs — `encoder_model_int8.onnx` and
`decoder_model_merged.onnx` (the merged decoder carries its own KV cache,
switched by `use_cache_branch`) — plus `tokenizer.json` and
`generation_config.json`. The split is measured, not a guess: the encoder
is one big compute-bound pass where int8 never lost (equal on the Mac,
where the gain is expected on ARM64's int8 dot-product kernels), while the
int8 decoder was **1.5–3× slower per token** than fp32 — one-token steps
are small matrix-vector products, and dynamically quantising every
activation on every step costs more than the int8 multiply saves. Everything else the
transformers pipeline would do is done here in numpy, so nothing on this
path imports torch or transformers:

- **Features.** Whisper's log-mel, 30 s window, computed against the
  vendored `mel_filters_80.npz` — the same filterbank `turn_model.py`
  verifies to 7e-7 against the reference. Not normalised (Whisper's own
  extractor does not, unlike smart-turn's).
- **Prompt.** `<|startofprev|>` + the rendered prompt's tokens (tail-kept to
  `contract.prompt_max_tokens`, FR-4's rule) + `<|startoftranscript|>
  <|notimestamps|>` — exactly the prefix transformers builds from
  `prompt_ids` for an English-only checkpoint.
- **Decode.** Greedy, temperature 0, no conditioning on previous text: the
  `DecodeContract` defaults, written as literals where the decode happens.
  `suppress_tokens` everywhere and `begin_suppress_tokens` on the first
  step come from the checkpoint's own generation config, the same two
  processors transformers' `generate()` applies; timestamp tokens are
  suppressed too, because `<|notimestamps|>` was forced.

**Three tiers, not one.** `small.en`, `base.en`, `tiny.en` — `LADDER`
below, largest first, each with its cost relative to `small`. `tier.py`
reads that ladder when the warm-up pass misses `roles.ASR_PASS_CEILING_S`
and picks the largest tier predicted to fit; `retier()` switches this
object to it in place, so the session that measured the miss is the one
that benefits rather than the next boot. A tier this backend does not have
(`turbo`, the persisted default of a machine that never measured) reads as
the top of the ladder.

**A new-token cap scaled to the clip.** English speech runs at three or four
tokens a second; a greedy decoder that has fallen into a repetition loop
does not stop until it hits the 448-token context. On a CPU that is several
seconds of nothing. `_max_new_tokens()` allows 8 tokens per second of
audio plus 32 — generous for any real utterance, and a hard stop for a
loop.

Budget: `roles.BUDGETS["stt"]` — 0.70 s for one pass, same as every STT
backend. Target on the Surface: under `ASR_PASS_CEILING_S` (2.0 s), so
`budget.compute_cadence` turns the early tail pass back on.
"""
from __future__ import annotations

import importlib.util
import os
import threading
from typing import TYPE_CHECKING

from .. import roles
from .. import tier as tier_mod
# The loop itself (features, prompt, greedy decode) is `_onnx_whisper`'s,
# shared with the accelerated backend. Re-exported under the names this
# module has always had.
from ._onnx_whisper import (  # noqa: F401
    _HOP, _MAX_TARGET, _N_FFT, _N_SAMPLES, _SR, OnnxWhisperLoop, _Model,
    _max_new_tokens, _mel_filters)

if TYPE_CHECKING:
    import numpy as np
    from pathlib import Path

id = "whisper_onnx"
role = roles.STT

#: Largest first, each with its pass cost relative to `small`. `tier.py`
#: divides a measured pass by the measured tier's cost to get this machine's
#: speed, then picks the largest tier whose predicted pass fits. Measured
#: on an M-series CPU, 4 threads, a 6.4 s clip with a short
#: prompt (median of six passes after one warm-up): small 0.74 s, base
#: 0.26 s, tiny 0.13 s. All three transcribed the clip identically. Not yet
#: measured on the Surface; the ratios are what carry over, not the seconds.
LADDER: tuple[tuple[str, float], ...] = (
    (tier_mod.SMALL, 1.0),
    (tier_mod.BASE, 0.35),
    (tier_mod.TINY, 0.18),
)

#: The two graphs and the two configs one tier needs, under
#: `~/.vori/models/stt/whisper_onnx/<tier>/`. `weights.py` lists the same
#: names; a directory missing any of them is not fetched yet.
ENCODER = "encoder_model_int8.onnx"
DECODER = "decoder_model_merged.onnx"
FILES = (ENCODER, DECODER, "tokenizer.json", "generation_config.json")


def _tiers() -> tuple[str, ...]:
    return tuple(t for t, _ in LADDER)


def resolve_tier(persisted: str | None = None) -> str:
    """The tier to load: `tier.py`'s decision when it is one of ours, the
    top of the ladder otherwise (`turbo`, or nothing measured yet)."""
    if persisted is None:
        state = tier_mod.read()
        persisted = state.tier if state is not None else None
    return persisted if persisted in _tiers() else LADDER[0][0]


def _model_dir(t: str) -> "Path":
    from ...storage import paths

    return paths.models() / roles.STT / id / t


def _has_files(d: "Path") -> bool:
    return d.is_dir() and all((d / f).is_file() for f in FILES)


def available(hardware: roles.Hardware) -> roles.Availability:
    """onnxruntime and tokenizers importable, and this tier's four files on
    disk. A missing file is `WEIGHTS_NOT_FETCHED`, never a download from
    here — the next candidate (`torch_whisper`) gets its turn."""
    for mod in ("onnxruntime", "tokenizers"):
        if importlib.util.find_spec(mod) is None:
            return roles.Availability.no(
                f"{mod} is not installed",
                hint="it is a declared dependency on this target; a runtime "
                     "missing it is a broken install")
    if not _has_files(_model_dir(resolve_tier())):
        return roles.Availability.no(
            roles.WEIGHTS_NOT_FETCHED, hint="run the weights fetch")
    return roles.Availability.yes()


def build() -> "OnnxWhisperSTT":
    return OnnxWhisperSTT()


class OnnxWhisperSTT(OnnxWhisperLoop):
    """Whisper on onnxruntime, opened under this object's lock on first use
    — the same lazy shape as both siblings (`backends/__init__.py`'s "not
    in build() either")."""

    id = "whisper_onnx"
    device = "cpu"
    runtime = "onnxruntime"
    ladder = LADDER
    encoder_file = ENCODER
    decoder_file = DECODER

    def __init__(self, model_dir: "Path | None" = None,
                 tier: str | None = None) -> None:
        self.tier = resolve_tier(tier)
        self._model_dir = model_dir if model_dir is not None else _model_dir(self.tier)
        self.model = str(self._model_dir)
        # No repetition fallback here: see the module docstring.
        self.contract = roles.DecodeContract(fallback_temperature=None)
        self.threads = _threads()
        self._m: _Model | None = None
        self._filters = None
        self._window = None
        self._lock = threading.Lock()

    # -- lifecycle -----------------------------------------------------------

    def retier(self, tier: str) -> bool:
        """Switch to `tier` in place, for `tier.py`'s step-down.

        Refuses (returns False, changes nothing) for a tier that is not on
        the ladder or whose files are not on disk — the session keeps the
        model it has rather than losing its ears to a half-fetched one. The
        new tier is opened here, before returning, so the next utterance
        does not pay for it; a pass already in flight finishes on the model
        it started with. A new tier that fails to open is rolled back.
        """
        if tier not in _tiers() or tier == self.tier:
            return False
        d = _model_dir(tier)
        if not _has_files(d):
            return False
        with self._lock:
            before = (self.tier, self._model_dir, self.model, self._m)
            self.tier, self._model_dir, self.model = tier, d, str(d)
            self._m = None
        try:
            self._load()
        except Exception:
            with self._lock:
                self.tier, self._model_dir, self.model, self._m = before
            return False
        return True

    def barge_variant(self) -> "OnnxWhisperSTT | None":
        """A `tiny` instance for the barge classification pass, or None.
        That pass only has to tell "stop" from our own echo or a nod in a
        sub-second clip, and it sat on the cut's critical path at the full
        tier's price — 0.6 s idle for `small` on the Snapdragon, against
        `tiny`'s LADDER ratio of 0.18. None when this object is already `tiny`
        or `tiny`'s files are not on disk; the caller then uses this object.
        Never fetches.
        """
        if self.tier == tier_mod.TINY:
            return None
        d = _model_dir(tier_mod.TINY)
        if not _has_files(d):
            return None
        return OnnxWhisperSTT(model_dir=d, tier=tier_mod.TINY)


def _threads() -> int:
    """STT's share of the physical cores (`split_threads`), unless
    `VORI_INFER_THREADS` names a number — the tuning dial for a machine
    whose cores are not all equal (on an M-series Mac, 4 threads beat 10
    because six of the ten are efficiency cores), applied to STT and TTS
    alike. The report prints whichever was used. A value that is not a
    positive integer is ignored."""
    explicit = _explicit_threads()
    if explicit is not None:
        return explicit
    return split_threads(_cores())[0]


def tts_threads() -> int:
    """TTS's share — `tts_kokoro_onnx` reads this, under the same dial."""
    explicit = _explicit_threads()
    if explicit is not None:
        return explicit
    return split_threads(_cores())[1]


def split_threads(cores: int) -> tuple[int, int]:
    """(STT, TTS) intra-op threads for `cores` physical cores.
    Both sessions used to take every core, and Kokoro synthesises ahead of
    playback, so a barge pass ran against twelve spinning TTS threads on
    twelve cores — 0.6 s idle, a median of ~5 s while TTS was working. A third
    to TTS, the rest to STT: 12 cores is 8 / 4. Below six cores a split starves one side
    more than contention costs both, so each keeps them all.
    """
    cores = max(1, int(cores))
    if cores < 6:
        return cores, cores
    tts = max(2, cores // 3)
    return cores - tts, tts


def _explicit_threads() -> int | None:
    raw = os.environ.get("VORI_INFER_THREADS", "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    return None


def _cores() -> int:
    from .. import select as select_mod

    return max(1, select_mod.probe().cpu_cores)

