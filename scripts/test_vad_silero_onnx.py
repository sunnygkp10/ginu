#!/usr/bin/env python3
"""T4.2 — `vori/inference/backends/vad_silero_onnx.py`: Silero VAD without torch.

design §2.3. This backend is the VAD role's second implementation — reachable
only by naming it (`VORI_BACKENDS=vad=silero_onnx`) or by `silero_torch`'s
(T4.1's, not this file's) own absence on a machine — and this file's
done-condition is honestly two-thirds of design's:

  REACHABLE NOW, and covered below:
    1. selectable by override (§1)
    2. Protocol satisfaction — `isinstance` against `roles.VoiceActivity` (§2)
    3. the refusal path when the `silero-vad` package is absent (§3)
    4. the 10 ms per 32 ms frame budget, over 100 frames (§4)

  BLOCKED, and named rather than faked (§5): "agrees with `silero_torch` on
  the corpus within a stated tolerance" needs T0.2's audio fixture corpus
  (`scripts/fixtures/audio/corpus.json`), which does not exist yet, and a
  `silero_torch` backend (T4.1) to agree *with*, which is a disjoint task
  and also does not exist yet in this tree. §5 below is a real test with a
  real skip that names both missing paths — not a number nobody measured.

Run:  python scripts/test_vad_silero_onnx.py
"""
from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import capability as cap                                # noqa: E402
from vori.inference import roles, select                          # noqa: E402
from vori.inference.backends import vad_silero_onnx as vso         # noqa: E402

PASS, FAIL, SKIP = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m", "\033[33mSKIP\033[0m"
_results: list[bool] = []

HW = roles.Hardware(os="fixture", arch="x64", cpu_cores=4, gpu=roles.GPU_NONE)

# scripts/fixtures/audio/ (T0.2) and its corpus.json manifest do not exist
# yet in this tree --
# T0.2. This is the one path §5 below is gated on.
CORPUS_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "fixtures", "audio", "corpus.json")


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def skip(name: str, reason: str) -> None:
    print(f"{SKIP}  {name}")
    print(f"        {reason}")


def raises(exc, fn, *a, **kw):
    """(did it raise `exc`, the message)."""
    try:
        fn(*a, **kw)
    except exc as e:
        return True, str(e)
    except Exception as e:                                      # noqa: BLE001
        return False, f"raised {type(e).__name__}: {e}"
    return False, "did not raise"


def main() -> int:                                          # noqa: PLR0915
    os.environ.pop(cap.OVERRIDE_ENV, None)
    select.reset()

    # -- §1 selectable by override, through the real table ------------------
    print("\n\033[1m1. selectable by override (VORI_BACKENDS=vad=silero_onnx)\033[0m")
    check("the module claims the right id and role for the candidate table "
          "select.py already carries (roles.VAD, module vad_silero_onnx)",
          vso.id == "silero_onnx" and vso.role == roles.VAD,
          f"id={vso.id!r} role={vso.role!r}")

    os.environ[cap.OVERRIDE_ENV] = "vad=silero_onnx"
    select.reset()
    sel = select.choose("vad")
    check("VORI_BACKENDS=vad=silero_onnx selects this backend",
          not sel.absent and sel.name == "silero_onnx", sel.describe())
    check("...and it is memoised — one backend, selected once",
          select.choose("vad") is sel)
    os.environ.pop(cap.OVERRIDE_ENV, None)
    select.reset()

    # -- §2 Protocol satisfaction --------------------------------------------
    print("\n\033[1m2. isinstance() against the role Protocol\033[0m")
    built = vso.build()
    check("the built object satisfies roles.VoiceActivity structurally",
          isinstance(built, roles.VoiceActivity), repr(built))
    check("...and roles.Backend, common to all seven",
          isinstance(built, roles.Backend))
    check("id and device are set the way the Protocol promises",
          built.id == "silero_onnx" and built.device == "cpu",
          f"id={built.id!r} device={built.device!r}")
    check("frame is 512 — Silero v5+ requires exactly that many samples",
          built.frame == 512, built.frame)

    # -- §3 the refusal path when the package is absent ----------------------
    print("\n\033[1m3. the refusal path when silero-vad is absent\033[0m")
    real_model_path = vso._model_path

    def absent():
        raise ModuleNotFoundError(
            "silero-vad is not installed (no silero_vad package found)")

    vso._model_path = absent
    try:
        avail = vso.available(HW)
    finally:
        vso._model_path = real_model_path
    check("available() answers no, with the reason, rather than raising",
          not avail.ok and "silero-vad is not installed" in avail.reason,
          repr(avail))

    vso._model_path = absent
    try:
        ok, msg = raises(
            cap.SelectionRefused, select.choose, "vad",
            table=select.CANDIDATES, target=select.probe().target,
            hardware=select.probe(), overrides={"vad": "silero_onnx"})
    finally:
        vso._model_path = real_model_path
    check("...and naming it with VORI_BACKENDS refuses at start-up rather "
          "than silently falling through to another candidate",
          ok and "silero-vad is not installed" in msg, msg)

    real_model_path = vso._model_path

    def missing_file():
        raise FileNotFoundError(
            "silero-vad is installed but its bundled model is missing: "
            "/nonexistent/data/silero_vad.onnx")

    vso._model_path = missing_file
    try:
        avail = vso.available(HW)
    finally:
        vso._model_path = real_model_path
    check("...and the same refusal shape holds when the package is present "
          "but its bundled weights are not (a corrupted or partial install)",
          not avail.ok and "bundled model is missing" in avail.reason,
          repr(avail))

    # -- §4 the frame budget: 10 ms per 32 ms frame, over 100 frames --------
    print("\n\033[1m4. the frame budget — 10 ms per 32 ms frame, 100 frames\033[0m")
    avail = vso.available(select.probe())
    if not avail.ok:
        skip("frame budget", f"silero_onnx is not usable on this machine: "
             f"{avail.reason} — nothing to time")
    else:
        import numpy as np

        budget = roles.budget_for(roles.VAD)
        backend = vso.build()
        rng = np.random.default_rng(0)
        frames = [rng.uniform(-0.1, 0.1, size=backend.frame).astype(np.float32)
                  for _ in range(budget.samples)]

        durations = []
        for f in frames:
            started = time.perf_counter()
            p = backend.probability(f)
            durations.append(time.perf_counter() - started)
            check_p = 0.0 <= p <= 1.0
            if not check_p:
                break

        check("probability() returns [0, 1] on every one of the 100 frames",
              check_p, f"last p={p!r}")

        mean_s = sum(durations) / len(durations)
        worst_s = max(durations)
        check(f"mean over {budget.samples} frames meets the {budget.seconds*1000:.0f} ms "
              f"budget ({mean_s * 1000:.3f} ms measured, worst {worst_s * 1000:.3f} ms)",
              budget.met(mean_s) is True,
              f"mean={mean_s*1000:.3f}ms budget={budget.seconds*1000:.0f}ms")

        backend.reset()
        p_after_reset = backend.probability(frames[0])
        check("reset() runs without raising and the backend keeps answering",
              0.0 <= p_after_reset <= 1.0, p_after_reset)

    # -- §5 BLOCKED: agreement with silero_torch on the corpus ---------------
    print("\n\033[1m5. agreement with silero_torch on the corpus (BLOCKED)\033[0m")
    have_corpus = os.path.isfile(CORPUS_PATH)
    try:
        from vori.inference.backends import vad_silero_torch as _silero_torch  # noqa: F401
        have_silero_torch = True
    except ImportError:
        have_silero_torch = False

    if not have_corpus or not have_silero_torch:
        missing = []
        if not have_corpus:
            missing.append(f"the T0.2 audio corpus ({CORPUS_PATH})")
        if not have_silero_torch:
            missing.append("the T4.1 silero_torch backend "
                            "(vori/inference/backends/vad_silero_torch.py)")
        skip("silero_onnx agrees with silero_torch on the corpus, within a "
             "stated tolerance",
             "corpus-gated and unproven — missing " + " and ".join(missing) +
             ". This is design §2.3's second done-condition for T4.2 and it "
             "is deliberately NOT faked with synthetic audio: no number "
             "below is one nobody measured. Re-run this file once both "
             "land.")
    else:
        # T0.2 and T4.1 are both in the tree: do the actual comparison.
        import json
        import numpy as np
        import soundfile as sf

        with open(CORPUS_PATH, encoding="utf-8") as f:
            corpus = json.load(f)

        torch_backend = _silero_torch.build()
        onnx_backend = vso.build()
        max_abs_diff = 0.0
        for clip in corpus.get("clips", corpus if isinstance(corpus, list) else []):
            path = os.path.join(os.path.dirname(CORPUS_PATH), clip["wav"])
            audio, sr = sf.read(path, dtype="float32")
            assert sr == 16_000, f"{path}: corpus audio must be 16 kHz, got {sr}"
            torch_backend.reset()
            onnx_backend.reset()
            n = len(audio) - (len(audio) % 512)
            for i in range(0, n, 512):
                frame = audio[i:i + 512]
                pt = torch_backend.probability(frame)
                po = onnx_backend.probability(frame)
                max_abs_diff = max(max_abs_diff, abs(pt - po))

        tolerance = 0.05  # stated here; not yet justified by a measurement
        check(f"silero_onnx agrees with silero_torch within {tolerance} "
              f"absolute probability (max diff {max_abs_diff:.4f})",
              max_abs_diff <= tolerance, f"max_abs_diff={max_abs_diff:.4f}")

    select.reset()
    failed = _results.count(False)
    print(f"\n  \033[1m{len(_results) - failed}/{len(_results)} checks "
          f"passed\033[0m")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
