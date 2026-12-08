"""The GE2E voice-encoder class, vendored from Resemblyzer 0.1.4 (T4.3, §2.6).

**This is the only place in the design where a library is copied rather than
called.** Every other backend in this package imports the runtime it wraps;
this one cannot, because `resemblyzer/__init__.py` unconditionally imports
`resemblyzer.audio`, which unconditionally imports `webrtcvad` — a
source-only package last released in 2017 with no wheel for Python 3.12 on
Windows. `pip install resemblyzer` on that target either fails to build
`webrtcvad`'s C extension or leaves a broken install, entirely to satisfy a
call this module never needed in the first place: `preprocess_wav`'s VAD-based
silence trimming, for audio that Silero has already gated before it ever
reaches here.

So the two functions actually used — `VoiceEncoder` and `normalize_volume` —
are copied here verbatim (Apache-2.0, upstream at
github.com/resemble-ai/Resemblyzer), and nothing under `vori/` imports the
`resemblyzer` package at runtime any more (`scripts/check_seam_imports.py`).
`sibling fingerprint_resemblyzer.py` still locates and loads the *weights* —
`pretrained.pt`, 17 MB, shipped inside the installed `resemblyzer` wheel —
without importing the package's Python code to do it (`importlib.util.
find_spec`, never `import resemblyzer`). That split is why T4.3's dependency
half could only go half way, and did: `webrtcvad` is gone from all three
`requirements-<target>.txt` files, via the `[[tool.uv.dependency-metadata]]`
override in `pyproject.toml` that tells uv's resolver resemblyzer's real
runtime needs. `resemblyzer` itself stays in the lock, because the 17 MB
`pretrained.pt` still comes out of its wheel and nothing else ships it.

Trimmed from upstream: `preprocess_wav`, `trim_long_silences` and
`wav_to_mel_spectrogram`'s only other caller need `webrtcvad` and are not
copied. `embed_speaker` and `compute_partial_slices`'s `return_partials`
plumbing are upstream API surface `owner.py` never called; dropped to keep
this file to exactly what runs.
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np
    import torch

# --- resemblyzer/hparams.py, the constants this file's two functions need --
_MEL_WINDOW_LENGTH_MS = 25
_MEL_WINDOW_STEP_MS = 10
_MEL_N_CHANNELS = 40
_SAMPLING_RATE = 16000
_PARTIALS_N_FRAMES = 160  # 1600 ms
_MODEL_HIDDEN_SIZE = 256
_MODEL_EMBEDDING_SIZE = 256
_MODEL_NUM_LAYERS = 3

_INT16_MAX = (2 ** 15) - 1


# --- resemblyzer/audio.py's normalize_volume, verbatim -----------------------
def normalize_volume(wav: "np.ndarray", target_dBFS: float,
                      increase_only: bool = False,
                      decrease_only: bool = False) -> "np.ndarray":
    import numpy as np

    if increase_only and decrease_only:
        raise ValueError("Both increase only and decrease only are set")
    rms = np.sqrt(np.mean((wav * _INT16_MAX) ** 2))
    wave_dBFS = 20 * np.log10(rms / _INT16_MAX)
    dBFS_change = target_dBFS - wave_dBFS
    if dBFS_change < 0 and increase_only or dBFS_change > 0 and decrease_only:
        return wav
    return wav * (10 ** (dBFS_change / 20))


# --- a librosa-free stand-in for librosa.feature.melspectrogram -------------
# T-winarm64/B4: the one and only reason this file used to import librosa.
# `import librosa` alone is cheap, but *calling* `melspectrogram` runs
# librosa's numba-jitted filterbank code, which drags numba/llvmlite into
# `sys.modules` on every platform (see
# `scripts/runtime_tree.py`'s `libllvmlite.dylib`/`llvmlite.dll` entries) —
# and llvmlite has no win_arm64 cp312 wheel at all. The plan that spawned
# this task described this call
# as "one resample"; it is not a resample — the audio reaching this
# function is already 16 kHz (see the module docstring) — it is a
# short-time Fourier transform followed by a mel filterbank. What follows
# reimplements exactly that, using scipy (which does have win_arm64
# wheels) for the FFT and window, and a hand-rolled Slaney-style mel
# filterbank (the same public formula `librosa.filters.mel` implements,
# Slaney 1998 — not copied from librosa's source). This is a genuine
# reimplementation, not a byte-for-byte port: `scripts/
# test_resemblyzer_no_librosa.py` checks the resulting speaker embeddings
# against a librosa-computed reference within a cosine tolerance, not
# bit-for-bit like `test_fingerprint_vendored.py` does for the vendored
# VoiceEncoder class itself.
_FFT_SIZE = int(_SAMPLING_RATE * _MEL_WINDOW_LENGTH_MS / 1000)
_HOP_LENGTH = int(_SAMPLING_RATE * _MEL_WINDOW_STEP_MS / 1000)

_mel_filterbank_lock = threading.Lock()
_mel_filterbank_cache: "np.ndarray | None" = None


def _hz_to_mel(frequencies: "np.ndarray") -> "np.ndarray":
    """Slaney's Auditory Toolbox scale — matches `librosa.filters.mel`'s
    default (`htk=False`): linear below 1 kHz, logarithmic above it."""
    import numpy as np

    f_min = 0.0
    f_sp = 200.0 / 3
    mels = (frequencies - f_min) / f_sp

    min_log_hz = 1000.0
    min_log_mel = (min_log_hz - f_min) / f_sp
    logstep = np.log(6.4) / 27.0

    log_region = frequencies >= min_log_hz
    mels[log_region] = min_log_mel + np.log(
        frequencies[log_region] / min_log_hz) / logstep
    return mels


def _mel_to_hz(mels: "np.ndarray") -> "np.ndarray":
    """Inverse of `_hz_to_mel`."""
    import numpy as np

    f_min = 0.0
    f_sp = 200.0 / 3
    freqs = f_min + f_sp * mels

    min_log_hz = 1000.0
    min_log_mel = (min_log_hz - f_min) / f_sp
    logstep = np.log(6.4) / 27.0

    log_region = mels >= min_log_mel
    freqs[log_region] = min_log_hz * np.exp(
        logstep * (mels[log_region] - min_log_mel))
    return freqs


def _build_mel_filterbank() -> "np.ndarray":
    """`(n_mels, n_fft // 2 + 1)` triangular filter weights, Slaney-normed
    (each filter's peak scaled so its area is constant) — `librosa.filters.
    mel(sr=_SAMPLING_RATE, n_fft=_FFT_SIZE, n_mels=_MEL_N_CHANNELS)`'s
    default parameters (`fmin=0`, `fmax=sr/2`, `htk=False`,
    `norm="slaney"`), reimplemented directly against Slaney's formula."""
    import numpy as np

    n_fft_bins = _FFT_SIZE // 2 + 1
    fft_freqs = np.fft.rfftfreq(n=_FFT_SIZE, d=1.0 / _SAMPLING_RATE)

    mel_min, mel_max = _hz_to_mel(np.array([0.0, _SAMPLING_RATE / 2.0]))
    mel_pts = np.linspace(mel_min, mel_max, _MEL_N_CHANNELS + 2)
    hz_pts = _mel_to_hz(mel_pts)

    fdiff = np.diff(hz_pts)
    ramps = np.subtract.outer(hz_pts, fft_freqs)

    weights = np.zeros((_MEL_N_CHANNELS, n_fft_bins), dtype=np.float32)
    for i in range(_MEL_N_CHANNELS):
        lower = -ramps[i] / fdiff[i]
        upper = ramps[i + 2] / fdiff[i + 1]
        weights[i] = np.maximum(0.0, np.minimum(lower, upper))

    # Slaney-style area normalization: each filter is scaled so its
    # integral over frequency is constant, rather than peaking at 1.0.
    enorm = 2.0 / (hz_pts[2:_MEL_N_CHANNELS + 2] - hz_pts[:_MEL_N_CHANNELS])
    weights *= enorm[:, np.newaxis]
    return weights


def _mel_filterbank() -> "np.ndarray":
    global _mel_filterbank_cache
    if _mel_filterbank_cache is not None:
        return _mel_filterbank_cache
    with _mel_filterbank_lock:
        if _mel_filterbank_cache is None:
            _mel_filterbank_cache = _build_mel_filterbank()
    return _mel_filterbank_cache


def _wav_to_mel_spectrogram(wav: "np.ndarray") -> "np.ndarray":
    """Not a log-mel spectrogram — matches upstream's naming and behaviour.

    A short-time Fourier transform (Hann window, centred framing with
    zero-padding at the edges — `librosa.stft`'s defaults) followed by the
    mel filterbank above, in place of `librosa.feature.melspectrogram`.
    """
    import numpy as np
    from scipy.fft import rfft

    # Periodic Hann, by hand: `scipy.signal.windows.hann` would import the
    # whole of `scipy.signal`, which drags in `scipy.spatial` — the package
    # that raised a circular-import error when two warm-up threads reached it
    # at once on the Windows ARM64 runtime.
    window = np.hanning(_FFT_SIZE + 1)[:-1].astype(np.float32)
    padded = np.pad(wav, _FFT_SIZE // 2, mode="constant")
    n_frames = 1 + (len(padded) - _FFT_SIZE) // _HOP_LENGTH
    frames = np.lib.stride_tricks.as_strided(
        padded,
        shape=(_FFT_SIZE, n_frames),
        strides=(padded.strides[0], padded.strides[0] * _HOP_LENGTH),
    )
    spectrum = rfft(frames * window[:, np.newaxis], n=_FFT_SIZE, axis=0)
    power = (spectrum.real ** 2 + spectrum.imag ** 2).astype(np.float32)

    frames_mel = _mel_filterbank().dot(power)
    return frames_mel.astype(np.float32).T


# --- resemblyzer/voice_encoder.py's VoiceEncoder, trimmed to what owner.py
# actually calls: __init__, forward, compute_partial_slices, embed_utterance.
#
# Built lazily, inside `_voice_encoder_class()`, rather than as a module-level
# `class VoiceEncoder(nn.Module)` — a class statement at module scope would
# need `torch` imported at module scope too, and that is exactly what every
# other backend in this package defers to `available()`/`build()` so an
# unavailable runtime is an honest absence rather than a broken import
# (`scripts/test_inference_backends.py` §3). `load_encoder()` below is the
# only entry point that needs to exist at module scope.
_class_lock = threading.Lock()
_VoiceEncoderClass: type | None = None


def _voice_encoder_class() -> type:
    global _VoiceEncoderClass
    if _VoiceEncoderClass is not None:
        return _VoiceEncoderClass
    with _class_lock:
        if _VoiceEncoderClass is not None:
            return _VoiceEncoderClass

        import numpy as np
        import torch
        from time import perf_counter as timer

        from torch import nn

        class VoiceEncoder(nn.Module):
            def __init__(self, device: "str | torch.device | None" = None,
                         verbose: bool = True,
                         weights_fpath: "Path | str | None" = None) -> None:
                """If `device` is None, defaults to cuda if available, else
                cpu. Outputs are always returned on the cpu, as numpy arrays.

                :param weights_fpath: path to the `pretrained.pt` weights
                file. Unlike upstream, there is no in-package default: T4.3
                vendors the code, not the weights, so the caller must locate
                them.
                """
                super().__init__()

                self.lstm = nn.LSTM(_MEL_N_CHANNELS, _MODEL_HIDDEN_SIZE,
                                     _MODEL_NUM_LAYERS, batch_first=True)
                self.linear = nn.Linear(_MODEL_HIDDEN_SIZE,
                                         _MODEL_EMBEDDING_SIZE)
                self.relu = nn.ReLU()

                if device is None:
                    device = torch.device(
                        "cuda" if torch.cuda.is_available() else "cpu")
                elif isinstance(device, str):
                    device = torch.device(device)
                self.device = device

                weights_fpath = Path(weights_fpath)
                if not weights_fpath.exists():
                    raise Exception(
                        "Couldn't find the voice encoder pretrained model "
                        "at %s." % weights_fpath)
                start = timer()
                checkpoint = torch.load(weights_fpath, map_location="cpu")
                self.load_state_dict(checkpoint["model_state"], strict=False)
                self.to(device)

                if verbose:
                    print("Loaded the voice encoder model on %s in %.2f "
                          "seconds." % (device.type, timer() - start))

            def forward(self, mels: "torch.FloatTensor") -> "torch.Tensor":
                """Embeddings of a batch of utterance spectrograms.

                :param mels: (batch_size, n_frames, n_channels) float32
                tensor.
                :return: (batch_size, embedding_size) float32 tensor,
                positive and L2-normed, thus in [0, 1].
                """
                _, (hidden, _) = self.lstm(mels)
                embeds_raw = self.relu(self.linear(hidden[-1]))
                return embeds_raw / torch.norm(embeds_raw, dim=1, keepdim=True)

            @staticmethod
            def compute_partial_slices(n_samples: int, rate: float,
                                        min_coverage: float):
                """Where to split an utterance into `partials_n_frames`-long
                partial utterances. Returned ranges may index past the
                waveform's end — pad with zeros up to `wav_slices[-1].stop`
                before using them.
                """
                assert 0 < min_coverage <= 1

                samples_per_frame = int(
                    (_SAMPLING_RATE * _MEL_WINDOW_STEP_MS / 1000))
                n_frames = int(np.ceil((n_samples + 1) / samples_per_frame))
                frame_step = int(np.round(
                    (_SAMPLING_RATE / rate) / samples_per_frame))
                assert 0 < frame_step, "The rate is too high"
                assert frame_step <= _PARTIALS_N_FRAMES, (
                    "The rate is too low, it should be %f at least" %
                    (_SAMPLING_RATE / (samples_per_frame * _PARTIALS_N_FRAMES)))

                wav_slices, mel_slices = [], []
                steps = max(1, n_frames - _PARTIALS_N_FRAMES + frame_step + 1)
                for i in range(0, steps, frame_step):
                    mel_range = np.array([i, i + _PARTIALS_N_FRAMES])
                    wav_range = mel_range * samples_per_frame
                    mel_slices.append(slice(*mel_range))
                    wav_slices.append(slice(*wav_range))

                last_wav_range = wav_slices[-1]
                coverage = ((n_samples - last_wav_range.start) /
                            (last_wav_range.stop - last_wav_range.start))
                if coverage < min_coverage and len(mel_slices) > 1:
                    mel_slices = mel_slices[:-1]
                    wav_slices = wav_slices[:-1]

                return wav_slices, mel_slices

            def embed_utterance(self, wav: np.ndarray, rate: float = 1.3,
                                 min_coverage: float = 0.75) -> np.ndarray:
                """Embedding for a single utterance: split into partial
                utterances, embed each, and return the L2-normed average.

                :param wav: a preprocessed utterance waveform, float32.
                :return: (model_embedding_size,) float32 array.
                """
                wav_slices, mel_slices = self.compute_partial_slices(
                    len(wav), rate, min_coverage)
                max_wave_length = wav_slices[-1].stop
                if max_wave_length >= len(wav):
                    wav = np.pad(wav, (0, max_wave_length - len(wav)),
                                 "constant")

                mel = _wav_to_mel_spectrogram(wav)
                mels = np.array([mel[s] for s in mel_slices])
                with torch.no_grad():
                    mels = torch.from_numpy(mels).to(self.device)
                    partial_embeds = self(mels).cpu().numpy()

                raw_embed = np.mean(partial_embeds, axis=0)
                return raw_embed / np.linalg.norm(raw_embed, 2)

            def embed_partials(self, wav: np.ndarray, rate: float = 1.3,
                                min_coverage: float = 0.75):
                """The per-partial embeddings `embed_utterance` averages:
                ([(start, stop) sample range], (n, 256) unit-norm array).
                One forward pass, the same cost as `embed_utterance`."""
                wav_slices, mel_slices = self.compute_partial_slices(
                    len(wav), rate, min_coverage)
                n = len(wav)
                max_wave_length = wav_slices[-1].stop
                if max_wave_length >= n:
                    wav = np.pad(wav, (0, max_wave_length - n), "constant")
                mel = _wav_to_mel_spectrogram(wav)
                mels = np.array([mel[s] for s in mel_slices])
                with torch.no_grad():
                    mels = torch.from_numpy(mels).to(self.device)
                    parts = self(mels).cpu().numpy()
                norms = np.linalg.norm(parts, axis=1, keepdims=True)
                parts = parts / np.maximum(norms, 1e-12)
                spans = [(s.start, min(s.stop, n)) for s in wav_slices]
                return spans, parts

        _VoiceEncoderClass = VoiceEncoder
    return _VoiceEncoderClass


def load_encoder(weights_fpath: "Path | str", device: str = "cpu",
                  verbose: bool = True):
    """Build and load a `VoiceEncoder` from `weights_fpath`.

    The one entry point `fingerprint_resemblyzer.py` calls; everything
    above this function exists to keep `torch` out of this module's import
    until this line runs.
    """
    cls = _voice_encoder_class()
    return cls(device=device, verbose=verbose, weights_fpath=weights_fpath)
