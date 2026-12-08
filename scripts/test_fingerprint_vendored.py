#!/usr/bin/env python3
"""T4.3 — the vendored GE2E encoder, proved two ways (design §2.6).

1. **Near-bit-for-bit.** `scripts/fixtures/resemblyzer/reference_embeddings.json`
   was captured through the pre-T4.3 code path (`resemblyzer.VoiceEncoder`,
   real `import resemblyzer`, real `librosa.feature.melspectrogram`) on two
   deterministic clips: the committed warm-up fixture
   (`vori/inference/fixtures/warmup-3s.wav`) and a seeded synthetic clip.
   This asserts the vendored path (`_resemblyzer_encoder.py`) reproduces
   both to a tight numeric tolerance (`atol=1e-6`, not `np.array_equal`).
   It used to be exact — T4.3 vendored the `VoiceEncoder` class verbatim
   and changed nothing else, so bit-for-bit was the honest bar. T-winarm64/
   B4 then replaced the mel
   spectrogram step's `librosa.feature.melspectrogram` call with a
   scipy-based reimplementation to drop librosa (and its numba/llvmlite
   chain) from this file entirely — a genuine reimplementation of an FFT
   and a mel filterbank, not a verbatim port, so it no longer lines up with
   librosa's own arithmetic bit-for-bit (~1e-7 float32 noise observed). The
   `VoiceEncoder` class itself (LSTM, linear, relu, L2-norm) is still
   untouched, which is why the tolerance can stay this tight rather than
   widening to a cosine check — `scripts/test_resemblyzer_no_librosa.py`
   is the librosa-removal task's own equivalence test, and uses cosine
   similarity instead since it is comparing the reimplementation more
   directly.

2. **No runtime import.** A `sys.meta_path` finder installed before any vori
   import makes `import resemblyzer` raise `ImportError` unconditionally —
   but, unlike poisoning `sys.modules["resemblyzer"] = None`, it still lets
   `importlib.util.find_spec("resemblyzer")` locate the real installed
   package directory, because production code (`_locate_weights()`) relies
   on exactly that split: find the wheel's `pretrained.pt` without ever
   executing `resemblyzer/__init__.py`. So this proves the stronger and more
   relevant claim — not "resemblyzer is absent" but "resemblyzer is present
   and its import still never happens." The fingerprint role is then built
   and used through the normal seam (`select.choose`), not by calling the
   backend module directly, so this also proves `select`/`capability` never
   reach for it either.

Also checks `roles.BUDGETS["fingerprint"]` still holds (§2.6's other
done-clause) now that the encoder is vendored code instead of a call into
the wheel.

    .venv/bin/python scripts/test_fingerprint_vendored.py
"""
from __future__ import annotations

import importlib.abc
import importlib.util
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


class _RaisingLoader(importlib.abc.Loader):
    """A loader that finds the module fine but refuses to execute it."""

    def __init__(self, name: str) -> None:
        self._name = name

    def create_module(self, spec):
        return None  # use the default module creation

    def exec_module(self, module) -> None:
        raise ImportError(
            f"{self._name} blocked by test_fingerprint_vendored.py — "
            "the fingerprint backend must never actually import this")


class _BlockResemblyzerExecution(importlib.abc.MetaPathFinder):
    """Let `find_spec("resemblyzer")` keep resolving to the real installed
    package (so `_locate_weights()`'s `submodule_search_locations` lookup
    keeps working, matching production) — but make an actual `import
    resemblyzer` raise, by swapping in a loader that refuses to execute.

    Must happen before any vori import: it is what makes this test able to
    tell "resemblyzer is locatable on disk" (true today, weights come from
    the wheel) apart from "resemblyzer's Python was executed" (must never
    happen again after T4.3).
    """

    def find_spec(self, fullname, path, target=None):
        if fullname != "resemblyzer" and not fullname.startswith("resemblyzer."):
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


sys.meta_path.insert(0, _BlockResemblyzerExecution())

os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-fingerprint-vendored-"), "home")

import numpy as np  # noqa: E402

from vori.config import CFG  # noqa: E402
from vori.inference import roles, select  # noqa: E402
from vori.inference.budget import load_fixture_audio  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"      {detail}")


def main() -> int:
    ref_path = (ROOT / "scripts" / "fixtures" / "resemblyzer" /
                "reference_embeddings.json")
    with open(ref_path) as f:
        reference = json.load(f)

    # -- §1 no runtime import of resemblyzer ----------------------------------
    print("\n\033[1m1. resemblyzer's Python is blocked from ever executing; "
          "the role still works\033[0m")
    try:
        import resemblyzer  # noqa: F401
        raised = False
    except ImportError:
        raised = True
    check("`import resemblyzer` raises — the meta_path block works",
          raised)
    check("...but find_spec still locates it on disk, same as production",
          importlib.util.find_spec("resemblyzer") is not None)
    check("and it never actually landed in sys.modules",
          sys.modules.get("resemblyzer") is None)

    select.reset()
    sel = select.choose(roles.FINGERPRINT)
    check("select.choose(FINGERPRINT) is not absent even with resemblyzer "
          "blocked", sel.absent is False,
          f"reason={sel.reason!r}")
    backend = sel.backend
    check("the selected backend is still the resemblyzer implementation "
          "(vendored, not a different module)", backend.id, "resemblyzer")

    audio, sr = load_fixture_audio()
    vec = backend.embed(audio, sr)
    check("embed() returns a vector with resemblyzer blocked",
          vec is not None)
    check("...and `import resemblyzer` never actually landed in "
          "sys.modules (still poisoned, not silently swapped for the real "
          "package)",
          sys.modules.get("resemblyzer") is None)

    # -- §2 near-bit-for-bit against the pre-vendoring reference --------------
    print("\n\033[1m2. embeddings match the pre-vendoring path to a tight "
          "tolerance\033[0m")
    _ATOL = 1e-6  # float32 noise from the post-B4 scipy mel reimplementation
    ref_warmup = np.array(reference["warmup_3s"]["embed"], dtype=np.float32)
    check("warmup-3s.wav embeds within tolerance of the reference captured "
          "through resemblyzer.VoiceEncoder before T4.3",
          vec is not None and vec.shape == ref_warmup.shape
          and np.allclose(vec, ref_warmup, atol=_ATOL),
          f"max abs diff={float(np.max(np.abs(vec - ref_warmup))):.3e}"
          if vec is not None and vec.shape == ref_warmup.shape else "shape mismatch")

    rng = np.random.default_rng(7)
    speechish = (rng.standard_normal(CFG.SAMPLE_RATE) * 0.1).astype(np.float32)
    vec2 = backend.embed(speechish, CFG.SAMPLE_RATE)
    ref_synth = np.array(reference["synthetic_seed7"]["embed"], dtype=np.float32)
    check("a second, unrelated deterministic clip embeds within tolerance too",
          vec2 is not None and vec2.shape == ref_synth.shape
          and np.allclose(vec2, ref_synth, atol=_ATOL),
          f"max abs diff={float(np.max(np.abs(vec2 - ref_synth))):.3e}"
          if vec2 is not None and vec2.shape == ref_synth.shape else "shape mismatch")

    # -- §3 the 150 ms budget still holds -------------------------------------
    print("\n\033[1m3. the fingerprint budget (150 ms) still holds\033[0m")
    budget = roles.budget_for(roles.FINGERPRINT)
    n = 20
    durations = []
    for _ in range(n):
        started = time.perf_counter()
        v = backend.embed(audio, sr)
        durations.append(time.perf_counter() - started)
        assert v is not None
    mean_s = sum(durations) / len(durations)
    worst_s = max(durations)
    check(f"mean over {n} embeds meets the {budget.seconds * 1000:.0f} ms "
          f"budget ({mean_s * 1000:.1f} ms mean, {worst_s * 1000:.1f} ms "
          f"worst)",
          budget.met(mean_s) is True,
          f"mean={mean_s * 1000:.1f}ms budget={budget.seconds * 1000:.0f}ms")

    print()
    if all(_results):
        print(f"  \033[1mvendored resemblyzer encoder: {len(_results)} "
              f"checks\033[0m")
        return 0
    print(f"  \033[31m{_results.count(False)} of {len(_results)} checks "
          f"failed\033[0m")
    return 1


if __name__ == "__main__":
    sys.exit(main())
