#!/usr/bin/env python3
"""T-winarm64/B4 — the resemblyzer encoder no longer imports librosa.
1 and §7 item 12: `librosa` pulls in
`numba`/`llvmlite`, and `llvmlite` has no win_arm64 cp312 wheel — so
`_resemblyzer_encoder.py`'s one `librosa.feature.melspectrogram` call
(the *only* thing in `vori/` that ever imported librosa — see this
script's own `_ONLY_KNOWN_LIBROSA_REFERENCES` below) was a hard blocker
for that target. It is now a hand-rolled scipy-based STFT + Slaney mel
filterbank instead (`_resemblyzer_encoder._wav_to_mel_spectrogram`).

This checks two things:

1. **No import, on any platform.** A `sys.meta_path` finder installed
   before any vori import makes `import librosa` raise `ImportError`
   unconditionally. The fingerprint role must still select, load and embed
   successfully with librosa poisoned this way — proving the new code path
   really never reaches for it, not just that today's call happens to be
   guarded.

2. **Equivalence, not identity.** `scripts/fixtures/resemblyzer/
   reference_embeddings_librosa_mel.json` holds embeddings for four fixture
   clips (the committed `warmup-3s.wav` plus three seeded synthetic clips),
   captured through the *old* `librosa.feature.melspectrogram` code path
   before this task's edit. A hand-rolled reimplementation of an FFT and a
   mel filterbank is not expected to be bit-identical to librosa's — this
   checks cosine similarity against a tight tolerance instead of
   `np.array_equal` (contrast `test_fingerprint_vendored.py`, which vendors
   code verbatim and does check bit-for-bit).

    .venv/bin/python scripts/test_resemblyzer_no_librosa.py
"""
from __future__ import annotations

import importlib.abc
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

#: Every place in the tree that still *mentions* librosa today, as of this
#: task — comments and doc references, not runtime imports. Kept here as a
#: single list so a future `grep -rl librosa` turning up a new hit has
#: something to diff against; this test only asserts about actual imports.
_ONLY_KNOWN_LIBROSA_REFERENCES_ARE_COMMENTS = (
    "vori/owner.py",
    "vori/inference/backends/fingerprint_resemblyzer.py",
    "scripts/runtime_tree.py",
    "scripts/release_gate.py",
)


class _RaisingLoader(importlib.abc.Loader):
    def __init__(self, name: str) -> None:
        self._name = name

    def create_module(self, spec):
        return None

    def exec_module(self, module) -> None:
        raise ImportError(
            f"{self._name} blocked by test_resemblyzer_no_librosa.py — "
            "the resemblyzer encoder must never import this any more")


class _BlockLibrosaExecution(importlib.abc.MetaPathFinder):
    """Make `import librosa` raise, without touching `find_spec` for
    anything else — mirrors `test_fingerprint_vendored.py`'s resemblyzer
    block. Must be installed before any vori import."""

    def find_spec(self, fullname, path, target=None):
        if fullname != "librosa" and not fullname.startswith("librosa."):
            return None
        for finder in sys.meta_path:
            if finder is self:
                continue
            find = getattr(finder, "find_spec", None)
            if find is None:
                continue
            spec = find(fullname, path, target)
            if spec is not None:
                spec.loader = _RaisingLoader(fullname)
                return spec
        return None


sys.meta_path.insert(0, _BlockLibrosaExecution())

os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-resemblyzer-no-librosa-"), "home")

import numpy as np  # noqa: E402

from vori.config import CFG  # noqa: E402
from vori.inference import roles, select  # noqa: E402
from vori.inference.budget import load_fixture_audio  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []

#: Cosine similarity floor for a hand-rolled STFT/mel reimplementation
#: against the old librosa path. Measured in practice at >= 0.9999999
#: (float32 noise floor) on all four fixture clips; 0.999 leaves three
#: orders of magnitude of margin for a different BLAS/FFT build.
_COSINE_TOLERANCE = 0.999


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"      {detail}")


def _cosine(a: "np.ndarray", b: "np.ndarray") -> float:
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)))


def _fixture_clips() -> dict[str, tuple["np.ndarray", int]]:
    audio, sr = load_fixture_audio()
    clips = {"warmup_3s": (audio, sr)}

    rng7 = np.random.default_rng(7)
    clips["synthetic_seed7"] = (
        (rng7.standard_normal(CFG.SAMPLE_RATE) * 0.1).astype(np.float32),
        CFG.SAMPLE_RATE)

    rng13 = np.random.default_rng(13)
    clips["synthetic_seed13_2s"] = (
        (rng13.standard_normal(CFG.SAMPLE_RATE * 2) * 0.2).astype(np.float32),
        CFG.SAMPLE_RATE)

    rng42 = np.random.default_rng(42)
    clips["synthetic_seed42_short"] = (
        (rng42.standard_normal(int(CFG.SAMPLE_RATE * 0.6)) * 0.15)
        .astype(np.float32),
        CFG.SAMPLE_RATE)

    return clips


def main() -> int:
    ref_path = (ROOT / "scripts" / "fixtures" / "resemblyzer" /
                "reference_embeddings_librosa_mel.json")
    with open(ref_path) as f:
        reference = json.load(f)

    print("\n\033[1m1. librosa is blocked from ever executing; the "
          "resemblyzer fingerprint role still works\033[0m")
    try:
        import librosa  # noqa: F401
        raised = False
    except ImportError:
        raised = True
    check("`import librosa` raises — the meta_path block works", raised)
    check("...and it never landed in sys.modules",
          sys.modules.get("librosa") is None)

    select.reset()
    sel = select.choose(roles.FINGERPRINT)
    check("select.choose(FINGERPRINT) is not absent with librosa blocked",
          sel.absent is False, f"reason={sel.reason!r}")
    backend = sel.backend
    check("the selected backend is still the resemblyzer implementation",
          backend.id == "resemblyzer", f"id={backend.id!r}")

    clips = _fixture_clips()
    embeds: dict[str, "np.ndarray"] = {}
    for name, (audio, sr) in clips.items():
        vec = backend.embed(audio, sr)
        check(f"embed() returns a vector for {name} with librosa blocked",
              vec is not None)
        if vec is not None:
            embeds[name] = vec
    check("...and `import librosa` still never landed in sys.modules "
          "after embedding (not silently swapped in)",
          sys.modules.get("librosa") is None)

    print(f"\n\033[1m2. embeddings match the pre-B4 librosa path within "
          f"cosine >= {_COSINE_TOLERANCE}\033[0m")
    for name, vec in embeds.items():
        ref_vec = np.array(reference[name]["embed"], dtype=np.float32)
        cos = _cosine(vec, ref_vec) if vec.shape == ref_vec.shape else -1.0
        check(f"{name}: cosine similarity against the librosa reference",
              cos >= _COSINE_TOLERANCE,
              f"cosine={cos:.9f} shape={vec.shape} ref_shape={ref_vec.shape}")

    print()
    if all(_results):
        print(f"  \033[1mresemblyzer encoder, librosa-free: "
              f"{len(_results)} checks\033[0m")
        return 0
    print(f"  \033[31m{_results.count(False)} of {len(_results)} checks "
          f"failed\033[0m")
    return 1


if __name__ == "__main__":
    sys.exit(main())
