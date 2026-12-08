#!/usr/bin/env python3
"""The barge pass gets cheap, and gets the cores.
3: the barge classification
ran the full `small.en` tier, zero-padded to 30 s, against twelve spinning
Kokoro threads on twelve cores. Three changes, checked here:

  - `split_threads`: STT and TTS share the cores instead of both taking all
  - `barge_variant` / `Ears.transcribe_barge`: the barge pass runs `tiny.en`
    under its own lock, falling back to the main model when there is none
  - `Mouth.duck` holds synthesis until `unduck` / `stop`, never unboundedly

With the real tiny / small weights on disk it also times one pass of each
on a 0.83 s clip (informational: prints, does not assert a speed).

    python scripts/test_barge_stt.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# The real weights are read from the real home for the timing section; the
# scratch home keeps every log row this file writes out of it.
REAL_STT = os.path.join(os.path.expanduser("~"), ".vori", "models", "stt",
                        "whisper_onnx")
os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-bargestt-"), "home")

import numpy as np  # noqa: E402

from vori.config import CFG  # noqa: E402
from vori.inference.backends import stt_whisper_onnx as sw  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def main() -> int:
    print("\n  \033[1mthreads\033[0m\n")
    check("12 cores split 8 STT / 4 TTS", sw.split_threads(12) == (8, 4),
          str(sw.split_threads(12)))
    check("8 cores split 6 / 2", sw.split_threads(8) == (6, 2),
          str(sw.split_threads(8)))
    check("4 cores are not split", sw.split_threads(4) == (4, 4))
    check("never below one thread", sw.split_threads(0) == (1, 1))
    old = os.environ.get("VORI_INFER_THREADS")
    os.environ["VORI_INFER_THREADS"] = "6"
    check("VORI_INFER_THREADS still sets both",
          sw._threads() == 6 and sw.tts_threads() == 6)
    if old is None:
        del os.environ["VORI_INFER_THREADS"]
    else:
        os.environ["VORI_INFER_THREADS"] = old
    from vori.inference.backends import tts_kokoro_onnx as kk
    check("Kokoro takes the TTS share", kk._threads() == sw.tts_threads())
    try:
        import onnxruntime as ort
        o = ort.SessionOptions()
        o.add_session_config_entry("session.intra_op.allow_spinning", "0")
        check("onnxruntime accepts the no-spin entry",
              o.get_session_config_entry(
                  "session.intra_op.allow_spinning") == "0")
    except ImportError:
        print("  (onnxruntime not installed — no-spin entry not checked)")

    print("\n  \033[1mthe barge variant\033[0m\n")
    real_dir = sw._model_dir
    with tempfile.TemporaryDirectory() as td:
        from pathlib import Path
        root = Path(td)

        def fake_dir(t: str) -> Path:
            return root / t

        sw._model_dir = fake_dir
        try:
            small = sw.OnnxWhisperSTT(model_dir=root / "small", tier="small")
            check("no tiny files: no variant", small.barge_variant() is None)
            (root / "tiny").mkdir()
            for f in sw.FILES:
                (root / "tiny" / f).write_bytes(b"")
            v = small.barge_variant()
            check("tiny on disk: a tiny variant",
                  v is not None and v.tier == "tiny"
                  and v.model == str(root / "tiny"))
            tiny = sw.OnnxWhisperSTT(model_dir=root / "tiny", tier="tiny")
            check("already tiny: no variant", tiny.barge_variant() is None)
        finally:
            sw._model_dir = real_dir

    from vori.ears import Ears
    e = Ears(on_utterance=lambda *a, **k: None)
    calls: list[str] = []
    e.transcribe = lambda a: (calls.append("main"), ("main", 0.0))[1]  # type: ignore[assignment]
    clip = np.full(CFG.SAMPLE_RATE, 0.01, np.float32)
    check("no variant: the barge pass uses the main model",
          e.transcribe_barge(clip)[0] == "main" and calls == ["main"])

    class Variant:
        tier = "tiny"

        def __init__(self) -> None:
            self.held_by_main = None

        def transcribe(self, audio, prompt):
            # The main model's lock is held throughout this test call: a
            # variant that waited on it would deadlock the join below.
            return "stop"

    e._barge_whisper = Variant()
    out: list[str] = []
    with e._whisper_lock:
        t = threading.Thread(target=lambda: out.append(e.transcribe_barge(clip)[0]))
        t.start()
        t.join(timeout=5)
    check("the variant answers under its own lock, not behind a chunk pass",
          out == ["stop"], f"got {out}")

    print("\n  \033[1msynthesis waits out the confirm\033[0m\n")
    from vori.mouth import Mouth
    m = Mouth()
    check("synthesis runs by default", m._synth_go.is_set())
    m.duck()
    check("a duck holds it", not m._synth_go.is_set())
    m.unduck()
    check("an unduck releases it", m._synth_go.is_set())
    m.duck()
    m.stop()
    check("a stop releases it", m._synth_go.is_set())
    CFG.BARGE_HOLD_SYNTH = False
    m.duck()
    check("BARGE_HOLD_SYNTH off: a duck does not hold it", m._synth_go.is_set())
    m.unduck()
    CFG.BARGE_HOLD_SYNTH = True

    # The loop itself: a held item waits, and the bound lets it through.
    synthed: list[float] = []

    class TTS:
        pass

    m._tts = TTS()
    m._synth = lambda text: (synthed.append(time.monotonic()) or
                             (np.zeros(10, np.float32), []))  # type: ignore[assignment]
    m._enqueue_audio = lambda a: None  # type: ignore[assignment]
    CFG.BARGE_SYNTH_HOLD_MAX_MS = 400
    m.duck()
    th = threading.Thread(target=m._synth_loop, daemon=True)
    th.start()
    t0 = time.monotonic()
    m._text_q.put("one")
    time.sleep(0.15)
    check("held: nothing synthesised yet", synthed == [])
    time.sleep(0.5)
    check("the hold is bounded", len(synthed) == 1
          and synthed[0] - t0 >= 0.35, f"{[s - t0 for s in synthed]}")
    m.unduck()
    m._text_q.put("two")
    time.sleep(0.2)
    check("released: synthesis carries on", len(synthed) == 2)
    m._closed = True
    m._text_q.put(None)
    th.join(timeout=2)
    CFG.BARGE_SYNTH_HOLD_MAX_MS = 3000

    print("\n  \033[1mreal weights (informational)\033[0m\n")
    from pathlib import Path
    real = Path(REAL_STT)
    if sw._has_files(real / "tiny") and sw._has_files(real / "small"):
        rng = np.random.default_rng(1)
        clip = (rng.standard_normal(int(0.83 * CFG.SAMPLE_RATE)) * 0.02
                ).astype(np.float32)
        for tier in ("small", "tiny"):
            stt = sw.OnnxWhisperSTT(model_dir=real / tier, tier=tier)
            stt.transcribe(clip, None)          # load + warm
            t0 = time.perf_counter()
            for _ in range(3):
                stt.transcribe(clip, None)
            per = (time.perf_counter() - t0) / 3
            print(f"     {tier:<6} {stt.threads} threads: {per:.2f} s per 0.83 s clip")
    else:
        print("     (tiny / small weights not on disk — skipped)")

    print(f"\n  {sum(_results)}/{len(_results)} passed")
    return 0 if all(_results) else 1


if __name__ == "__main__":
    sys.exit(main())
