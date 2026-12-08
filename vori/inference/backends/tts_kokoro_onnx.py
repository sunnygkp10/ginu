"""Text to speech — Kokoro-82M, 8-bit, on onnxruntime. The Windows ARM64
TTS engine.
Read `tts_kokoro_torch.py` first: same model, same voices, same `Synthesis`
records, same word clock. The first real session on the Surface measured
the torch build producing audio at about real time — ≈0.08 s per character,
so a 120-character opening sentence took 10 s to become sound. This backend runs the
model on onnxruntime instead, with 8-bit weights, which is what should
bring that machine back under real time without touching anything above
the seam.

**Which 8-bit build, and why not the "int8" one.** The export ships several.
`model_quantized.onnx` quantises the convolutions too, and onnxruntime's
`ConvInteger` kernel is slow enough that it ran at **0.42× real time**
against **0.15×** for `model_uint8.onnx`, which quantises only the matrix
multiplies and leaves the convolutional vocoder in float (M-series CPU, 4
threads, a 121-character sentence; the fp32 graph was 0.17×). The two are
spectrally indistinguishable from the fp32 export — every band within
0.4 dB — and all three transcribe back word-for-word. Every ONNX build
comes out ~3 dB louder than torch's; `mouth.py` normalises each sentence,
so that difference never reaches a speaker.

**What moved and what did not.** Only the neural network. The text front
end — misaki's G2P, the 510-phoneme chunking, the voice packs — is kokoro's
own `KPipeline`, built with `model=False`, which is that library's
supported "quiet pipeline": it yields graphemes, phonemes and tokens and
runs no model. So the phonemes this backend speaks are byte-for-byte the
ones the torch backend would have spoken, and the licence-clean espeak
stub (`_stub_espeak_if_absent`) is shared rather than copied.

**The word clock survives.** The graph is
`onnx-community/Kokoro-82M-v1.0-ONNX-timestamped`'s `model_uint8.onnx`,
which returns the duration predictor's output (`durations`) alongside the
waveform. Those are the same per-phoneme frame counts the torch model
returns as `pred_dur`, and `KPipeline.join_timestamps` turns them into
`start_ts`/`end_ts` exactly as it does for torch, so `has_word_timing` stays
`True` and the karaoke highlight is still built from the model's own
timings, not an estimate. Checked against torch on the same sentence:
every word's start and end agree to within 0.03 s.

**Weights.** The graph is a `weights.py` row (`tts/kokoro_onnx/uint8/`); a
missing file is `WEIGHTS_NOT_FETCHED` and the walk falls to `kokoro_torch`.
`config.json` (the phoneme vocabulary) and the voice packs still come from
`hexgrad/Kokoro-82M` through the Hugging Face cache, the same way the torch
backend has always fetched them.

Budget: `roles.BUDGETS["tts"]` — 1.2 s to the first chunk.
"""
from __future__ import annotations

import importlib.util
import os
import threading
from typing import TYPE_CHECKING, Iterator

from ...config import CFG
from .. import roles
from . import _kokoro_lexicon
from . import tts_kokoro_torch as _torch_sibling

if TYPE_CHECKING:
    import numpy as np
    from pathlib import Path

id = "kokoro_onnx"
role = roles.TTS

REPO = _torch_sibling.REPO
TIER = "uint8"
GRAPH = "model_uint8.onnx"


def _model_path() -> "Path":
    from ...storage import paths

    return paths.models() / roles.TTS / id / TIER / GRAPH


def available(hardware: roles.Hardware) -> roles.Availability:
    """onnxruntime and kokoro (for its G2P) importable, and the graph on
    disk."""
    for name in ("onnxruntime", "kokoro"):
        if importlib.util.find_spec(name) is None:
            return roles.Availability.no(
                f"{name} is not installed",
                hint="it is a declared dependency; a runtime missing it is a "
                     "broken install")
    if not _model_path().is_file():
        return roles.Availability.no(
            roles.WEIGHTS_NOT_FETCHED, hint="run the weights fetch")
    return roles.Availability.yes()


def build() -> "KokoroOnnxTTS":
    return KokoroOnnxTTS()


class KokoroOnnxTTS:
    """A model-less `KPipeline` for the text, one ORT session for the audio,
    both built on first use and kept for the session."""

    id = "kokoro_onnx"
    device = "cpu"
    runtime = "onnxruntime"
    has_word_timing = True
    voices = _torch_sibling.KokoroTorchTTS.voices

    def __init__(self, model_path: "Path | None" = None) -> None:
        self._path = model_path if model_path is not None else _model_path()
        self.threads = _threads()
        self._pipeline = None
        self._session = None
        self._vocab: dict[str, int] | None = None
        self._styles: dict[str, "np.ndarray"] = {}
        self._lock = threading.Lock()

    def _load(self):
        if self._session is not None:
            return self._pipeline, self._session
        with self._lock:
            if self._session is None:
                import json
                import warnings

                from . import _ort

                with warnings.catch_warnings():
                    warnings.filterwarnings("ignore", category=UserWarning,
                                            module="torch")
                    warnings.filterwarnings("ignore", category=FutureWarning,
                                            module="torch")
                    _torch_sibling._stub_espeak_if_absent()
                    from huggingface_hub import hf_hub_download
                    from kokoro import KPipeline  # G2P only; no model below

                    pipeline = KPipeline(lang_code=CFG.KOKORO_LANG,
                                         repo_id=REPO, model=False)
                    _kokoro_lexicon.apply(pipeline)
                    with open(hf_hub_download(REPO, "config.json"),
                              encoding="utf-8") as f:
                        self._vocab = json.load(f)["vocab"]

                ort = _ort.runtime()
                opts = ort.SessionOptions()
                opts.intra_op_num_threads = self.threads
                opts.inter_op_num_threads = 1
                opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
                opts.graph_optimization_level = \
                    ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                # No spin-waiting between ops. Kokoro runs ahead of playback
                # on threads that would otherwise spin for the cores a barge
                # pass needs;
                # a sentence a few ms slower to synthesise is never heard.
                opts.add_session_config_entry(
                    "session.intra_op.allow_spinning", "0")
                session = ort.InferenceSession(
                    str(self._path), opts, providers=["CPUExecutionProvider"])
                self._pipeline, self._session = pipeline, session
        return self._pipeline, self._session

    def _style(self, pipeline, voice: str):
        """The voice pack as numpy, `(510, 256)`, loaded once per voice."""
        got = self._styles.get(voice)
        if got is None:
            pack = pipeline.load_voice(voice)
            got = pack.detach().cpu().numpy().reshape(pack.shape[0], -1)
            self._styles[voice] = got
        return got

    def synthesise(self, text: str, voice: str,
                   speed: float) -> Iterator[roles.Synthesis]:
        """One chunk per pipeline result, with its word clock — the same
        iterator shape as the torch sibling, so time-to-first-chunk means
        the same thing for both."""
        import numpy as np

        # `_load()` first: it installs the espeak stub that `import kokoro`
        # needs on a licence-clean tree. Importing kokoro above it made the
        # very first sentence raise "No module named 'phonemizer'", and the
        # Surface ran the whole session with no voice.
        pipeline, session = self._load()
        from kokoro import KPipeline
        pack = self._style(pipeline, voice)
        vocab = self._vocab or {}
        for result in pipeline(text, voice=voice, speed=speed):
            ps = result.phonemes
            ids = [vocab[p] for p in ps if p in vocab]
            if not ids:
                continue
            ids = ids[:pack.shape[0] - 2]
            style = pack[min(len(ps), pack.shape[0]) - 1][None, :]
            wav, durations = session.run(None, {
                "input_ids": np.asarray([[0, *ids, 0]], dtype=np.int64),
                "style": style.astype(np.float32),
                "speed": np.asarray([speed], dtype=np.float32),
            })
            arr = np.asarray(wav, dtype=np.float32).reshape(-1)
            if not arr.size:
                continue
            tokens = result.tokens or []
            # torch's `pred_dur` is the rounded, ≥1 frame count; the graph
            # returns the same numbers as floats.
            dur = np.maximum(np.rint(np.asarray(durations).reshape(-1)), 1
                             ).astype(np.int64)
            KPipeline.join_timestamps(tokens, dur)
            words: list[roles.WordTiming] = []
            for token in tokens:
                start, word = token.start_ts, (token.text or "").strip()
                if start is None or not word:
                    continue
                words.append(roles.WordTiming(word, float(start), token.end_ts))
            yield roles.Synthesis(audio=arr,
                                  sample_rate=CFG.TTS_SAMPLE_RATE,
                                  words=words)


def _threads() -> int:
    """TTS's share of the cores, beside the STT session's — see
    `stt_whisper_onnx.split_threads`."""
    from .stt_whisper_onnx import tts_threads

    return tts_threads()
