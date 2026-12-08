#!/usr/bin/env python3
"""ginusay — Kokoro speaks "Ginu" instead of skipping it.

With the espeak-ng fallback absent (licence), misaki drops any word its
dictionary lacks. `vori/inference/backends/_kokoro_lexicon.py` registers the
product words by hand on the pipeline both Kokoro backends build. This test
checks the phonemes at the G2P layer of each backend's own pipeline, and
that the torch backend still synthesises the sentence with audio.

The onnx backend's graph is not on every machine, so its `InferenceSession`
is stubbed: the pipeline it builds around it is the real one.

Run:  python scripts/test_kokoro_lexicon.py [--wav /tmp/ginu-say.wav]
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name, got, want=True):
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got {got!r}, wanted {want!r}")


SENTENCE = "Hi, I'm Ginu. Ginu is ready."
GINU = "ʤˈinu"


def phonemes(pipeline, text):
    return pipeline.g2p(text)[0]


def ginu_ok(pipeline, label):
    ph = phonemes(pipeline, SENTENCE)
    check(f"{label}: the sentence's phonemes contain {GINU}, twice",
          ph.count(GINU), 2)
    check(f"{label}: no word was skipped (no ❓)", "❓" in ph, False)
    check(f"{label}: lowercase", GINU in phonemes(pipeline, "ginu"), True)
    check(f"{label}: possessive",
          GINU + "z" in phonemes(pipeline, "Ginu's"), True)
    check(f"{label}: plural", GINU + "z" in phonemes(pipeline, "Ginus"), True)


print("\n\033[1m1. torch backend\033[0m")
from vori.inference.backends import tts_kokoro_torch as t  # noqa: E402

torch_tts = t.build()
chunks = list(torch_tts.synthesise(SENTENCE, voice="af_heart", speed=1.0))
ginu_ok(torch_tts._pipeline, "torch")
check("torch: audio came back", sum(len(c.audio) for c in chunks) > 0, True)
words = [w.text for c in chunks for w in c.words]
check("torch: Ginu is on the word clock", words.count("Ginu"), 2)

if "--wav" in sys.argv:
    import numpy as np
    import soundfile as sf

    out = sys.argv[sys.argv.index("--wav") + 1]
    audio = np.concatenate([np.asarray(c.audio, dtype=np.float32)
                            for c in chunks])
    sf.write(out, audio, 24000)
    print(f"  wrote {out}")

print("\n\033[1m2. onnx backend (session stubbed, real pipeline)\033[0m")
from vori.inference.backends import _ort, tts_kokoro_onnx as o  # noqa: E402

ort = _ort.runtime()
_real_session = ort.InferenceSession
ort.InferenceSession = lambda *a, **k: object()
try:
    onnx_tts = o.KokoroOnnxTTS(model_path=Path(tempfile.gettempdir()) / "x.onnx")
    pipeline, _ = onnx_tts._load()
finally:
    ort.InferenceSession = _real_session
ginu_ok(pipeline, "onnx")

print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
