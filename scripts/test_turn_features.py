#!/usr/bin/env python3
"""The vendored filterbank, and the claim `turn_model.py`'s docstring makes
about it: `_features` reimplements transformers' WhisperFeatureExtractor to
7e-7, against `mel_filters_80.npz` — MIT, copied from whisper's assets, no
mlx-whisper or Hugging Face download involved in reading it.

Nothing here was asserted before this script (platform-independence T1.7):
the docstring made the 7e-7 claim, nothing checked it. Four things:

  §1  the vendored file loads to the right shape/dtype;
  §2  `_features()` against the vendored filterbank agrees with
      `transformers.WhisperFeatureExtractor`'s numpy backend to 7e-7 on
      synthetic audio (the backend is pinned — see the comment at §2 — since
      the extractor silently switches to a torch STFT backend, which never
      agrees to better than ~1e-5, whenever torch happens to be installed);
  §3  a deliberately perturbed filterbank breaks that agreement — the
      comparison in §2 is not a tautology that would pass against anything;
  §4  the failure modes T1.7 removed the network fallback for: a missing
      vendored file raises immediately and names the exact path, and
      `_load_mel_filters` never reaches the network to make up for it
      (proven by cutting the network out from under it, not just reading
      the source).

Run:  .venv/bin/python scripts/test_turn_features.py
"""
from __future__ import annotations

import os
import socket
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402

from vori import turn_model as tm  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


# -- §1 the vendored file is the shape/dtype the feature pipeline expects ---

filters = tm._load_mel_filters()
check("vendored filterbank shape is (80, 201)", filters.shape, (80, 201))
check("vendored filterbank dtype is float64", filters.dtype, np.dtype(np.float64))


# -- §2 the 7e-7 agreement, re-derived against transformers -----------------

def make_model(filt: np.ndarray) -> tm.TurnModel:
    m = tm.TurnModel()
    m._filters = filt
    m._window = np.hanning(tm._N_FFT + 1)[:-1].astype(np.float32)
    return m


rng = np.random.default_rng(20260921)
audio = rng.uniform(-0.3, 0.3, size=tm._N_SAMPLES).astype(np.float32)

got = make_model(filters)._features(audio)

try:
    import transformers.models.whisper.feature_extraction_whisper as whisper_fe
    from transformers import WhisperFeatureExtractor

    extractor = WhisperFeatureExtractor(chunk_length=8, sampling_rate=tm._SR)

    # WhisperFeatureExtractor.__call__ silently picks its STFT backend based
    # on whether torch happens to be importable in this venv: torch present
    # -> _torch_extract_fbank_features (torch.stft, torch's own FFT, float32
    # throughout, mel_filters cast down to float32 for the matmul); torch
    # absent -> _np_extract_fbank_features (numpy, promotes to float64 the
    # way `spectrogram()` in transformers.audio_utils does). Both are "the
    # reference" depending on what's installed, and they do NOT agree with
    # each other to 7e-7 — two different FFT implementations at float32
    # never will, independent of anything this file vendors. Measured on
    # this exact synthetic audio: our numpy `_features` against the torch
    # backend disagrees by 1.48e-05; against the numpy backend, 2.50e-07.
    # The 7e-7 claim was always a numpy-vs-numpy claim, so pin the backend
    # rather than let it drift with whatever else this venv has installed.
    orig_is_torch_available = whisper_fe.is_torch_available
    whisper_fe.is_torch_available = lambda: False
    try:
        want = extractor(
            audio, sampling_rate=tm._SR, do_normalize=True, padding="max_length",
            return_tensors="np",
        )["input_features"][0]
    finally:
        whisper_fe.is_torch_available = orig_is_torch_available

    check("feature shape matches transformers' extractor", got.shape, want.shape)
    diff = float(np.max(np.abs(got.astype(np.float64) - want.astype(np.float64))))
    # 7e-7 is the original, still-measured bound (currently 2.50e-07): the
    # residual left over is our own STFT/window arithmetic staying float32
    # up to the filterbank matmul (see `_features`), not filterbank storage
    # precision — the vendored bank alone matches transformers' float64
    # `mel_filters` to 1.33e-09. That residual is real, not vacuous (§3).
    check(f"log-mel features agree with WhisperFeatureExtractor's numpy path "
          f"(max abs diff {diff:.2e}, want ≤ 7e-7)", diff <= 7e-7)
except ImportError:
    print("  skip  transformers not installed — §2 (7e-7 agreement) not checked")
    want = None


# -- §3 the comparison is sensitive: a perturbed filterbank must go red -----

if want is not None:
    perturbed = filters.copy()
    perturbed[0, 0] += 1.0
    got_bad = make_model(perturbed)._features(audio)
    diff_bad = float(np.max(np.abs(got_bad.astype(np.float64) - want.astype(np.float64))))
    check(f"a perturbed filterbank breaks the agreement "
          f"(max abs diff {diff_bad:.2e}, want > 7e-7)", diff_bad > 7e-7)


# -- §4 the failure modes the removed network fallback used to paper over ---

with tempfile.TemporaryDirectory() as td:
    missing_path = os.path.join(td, "mel_filters_80.npz")
    try:
        tm._load_mel_filters(missing_path)
        check("a missing vendored file raises", False)
    except FileNotFoundError as e:
        check(f"...and names the exact missing path ({e})",
              missing_path in str(e))

    # A corrupted/foreign npz (present, but not the filterbank asset) must
    # not be mistaken for the real thing either — no silent zero-filter.
    bogus_path = os.path.join(td, "bogus.npz")
    with zipfile.ZipFile(bogus_path, "w") as zf:
        zf.writestr("not_mel_80.npy", b"")
    try:
        tm._load_mel_filters(bogus_path)
        check("a filterbank file missing the mel_80 array raises", False)
    except KeyError:
        check("a filterbank file missing the mel_80 array raises", True)

# Proof this never had a network route to begin with: disconnect every
# socket built for the rest of this process and load again. `_load_mel_filters`
# must still succeed — it never touches `socket` at all — which is the
# actual claim T1.7 makes ("a first run must not require the network for
# this"), checked rather than taken on the source reading alone.


class _NoNetwork(socket.socket):
    def connect(self, *a, **k):        # noqa: D102
        raise OSError("network disabled for this test — offline proof")


_real_socket = socket.socket
socket.socket = _NoNetwork  # type: ignore[misc]
try:
    offline = tm._load_mel_filters()
    check("the vendored filterbank loads with the network cut off",
          np.array_equal(offline, filters))
finally:
    socket.socket = _real_socket


print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
