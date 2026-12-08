#!/usr/bin/env python3
"""noespeak — kokoro_torch still speaks with phonemizer/espeakng-loader gone.
`build/licence-exceptions.toml`'s `refused."phonemizer-fork"` entry proved
(against a real `scripts/runtime_tree.py` build) that
`kokoro/pipeline.py:5` — `from misaki import en, espeak`, unconditional, not
lazy — pulls in `misaki/espeak.py:1-10`, which imports `phonemizer` and
`espeakng_loader` and calls `EspeakWrapper.set_library(...)` at *module
import time*. A tree honouring the licence refusal (no phonemizer-fork, no
espeakng-loader — both `[refused.*]` in that file) cannot `import kokoro`
at all: `ModuleNotFoundError: No module named 'phonemizer'`. `kokoro_torch`
is the only `roles.TTS` candidate on every target (`select.CANDIDATES`), so
that is not a Mac-only gap — it is no voice anywhere.

`tts_kokoro_torch._stub_espeak_if_absent()` (called from `_load()` right
before `from kokoro import KPipeline`) installs no-op stand-ins for exactly
the two module-scope calls `misaki/espeak.py` makes, so the import
succeeds. It does not make espeak-ng work — `EspeakBackend(...)` still
raises when actually constructed — but `kokoro/pipeline.py:106-112` already
catches that per-language for English and turns it into `fallback = None`,
logging "EspeakFallback not Enabled: OOD words will be skipped". This test
proves that degrade is real: the pipeline builds, ordinary sentences
synthesise, and an out-of-dictionary word (no fallback to catch it) comes
back with `phonemes is None` rather than crashing the process.

This machine's dev venv actually has phonemizer installed (the Mac release
still bundles it — `licence_refused_but_bundled`), so §2 below simulates
absence the same way a licence-clean tree would present it: by making
`importlib.util.find_spec("phonemizer")` answer `None`, which is exactly
what it does answer, unmonkeypatched, on a tree that never installed it
(verified separately in /tmp/noespeak against a real `uv venv` built from
`requirements-macos.txt --no-deps --require-hashes`, which already excludes
both packages).

Touches the network (Kokoro-82M via Hugging Face, first run only) and is
slow for that reason — the same cost `scripts/test_inference_backends.py`
already pays to exercise this backend for real, not a new one.

Run:  python scripts/test_tts_kokoro_no_espeak.py
"""
from __future__ import annotations

import importlib.util
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got {got!r}, wanted {want!r}")


# ---------------------------------------------------------------------------
print("\n\033[1m1. real environment: phonemizer present, stub is a no-op\033[0m")

from vori.inference.backends import tts_kokoro_torch as m  # noqa: E402

_had_phonemizer = importlib.util.find_spec("phonemizer") is not None
if _had_phonemizer:
    _before = set(sys.modules)
    m._stub_espeak_if_absent()
    _after = set(sys.modules)
    check("nothing was stubbed when the real package is importable",
          _after - _before, set())
else:
    # A licence-clean venv (requirements-linux.txt / -windows.txt exclude the
    # GPL phonemizer-fork on purpose) has no real package to leave alone;
    # that is exactly the state section 2 goes on to test. Nothing to assert
    # here rather than a failure for not being a dev venv.
    print("  phonemizer is not installed in this environment (licence-clean "
          "tree) -- the no-op-when-present rule has no subject; section 2 "
          "covers the absent case")


# ---------------------------------------------------------------------------
print("\n\033[1m2. simulated licence-clean tree: kokoro still builds and "
      "speaks\033[0m")

_real_find_spec = importlib.util.find_spec


def _pretend_phonemizer_absent(name, *a, **k):
    if name == "phonemizer":
        return None
    return _real_find_spec(name, *a, **k)


importlib.util.find_spec = _pretend_phonemizer_absent
try:
    tts = m.build()
    chunks = list(tts.synthesise(
        "The auth router logs a Featherstonehaugh request.",
        voice="af_heart", speed=1.0))
finally:
    importlib.util.find_spec = _real_find_spec

check("the stub actually ran (phonemizer/espeakng_loader are stand-ins, "
      "not the real packages)",
      type(sys.modules["phonemizer"]).__name__, "module")
check("...and it is not the genuine phonemizer package on disk",
      hasattr(sys.modules["phonemizer"], "__file__"), False)

check("kokoro imported and built a pipeline despite no phonemizer",
      tts._pipeline is not None, True)
check("lang_code is the English branch this stub actually covers",
      tts._pipeline.lang_code in ("a", "b"), True)
check("EspeakFallback construction failed as expected and was caught — "
      "kokoro/pipeline.py:106-112's own degrade, not a crash",
      tts._pipeline.g2p.fallback, None)

check("synthesise() still yields real audio, not an empty stream",
      len(chunks) >= 1, True)
check("...containing actual samples",
      sum(len(c.audio) for c in chunks) > 0, True)

known_words = {w.text for c in chunks for w in c.words}
check("ordinary in-dictionary words from the sentence made it to the "
      "word clock", {"The", "auth", "router", "logs", "a", "request"}
      <= known_words, True)
check("the out-of-dictionary surname did not — no espeak to catch it, "
      "so it is silently skipped rather than mispronounced or crashing "
      "(unk='' at kokoro/pipeline.py:113)",
      "Featherstonehaugh" in known_words, False)

try:
    m._stub_espeak_if_absent()   # real find_spec again, stub in sys.modules
    _again = "ok"
except Exception as e:  # noqa: BLE001
    _again = repr(e)
check("a second call, with the stub already installed, does not raise",
      _again, "ok")

_, g2p_tokens = tts._pipeline.g2p("Featherstonehaugh")
check("...confirmed at the G2P layer: no phonemes were found for it",
      g2p_tokens[0].phonemes, None)


# ---------------------------------------------------------------------------
print("\n\033[1m3. kokoro_onnx: the first synthesise() on a licence-clean "
      "tree reaches the stub before it imports kokoro\033[0m")

# The Surface: `KokoroOnnxTTS.synthesise` imported kokoro
# *before* calling `_load()` (where the stub lives), so the session's warm-up
# sentence raised "No module named 'phonemizer'" and it ran with no voice.
# A fresh interpreter, because §2 already left kokoro in sys.modules. Real
# absence this time, not just a find_spec answer: a meta-path finder makes
# both refused packages unimportable. The graph path points at nothing, so
# a fixed backend gets past the import and fails later on the missing model
# — which is the proof the import order is right.
_ONNX_PROBE = r"""
import importlib.abc, importlib.util, sys, tempfile, os
_REFUSED = ("phonemizer", "espeakng_loader")
class _Refuse(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in _REFUSED:
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return None
sys.meta_path.insert(0, _Refuse())
_real = importlib.util.find_spec
importlib.util.find_spec = (
    lambda name, *a, **k: None if name.split(".")[0] in _REFUSED
    else _real(name, *a, **k))
from pathlib import Path
from vori.inference.backends import tts_kokoro_onnx as o
tts = o.KokoroOnnxTTS(model_path=Path(tempfile.gettempdir()) / "no-such-kokoro.onnx")
try:
    list(tts.synthesise("Ready.", "af_heart", 1.0))
    print("RESULT ok")
except ModuleNotFoundError as e:
    print("RESULT import", e.name)
except Exception as e:
    print("RESULT later", type(e).__name__, "kokoro" in sys.modules)
"""

import subprocess  # noqa: E402

_probe = subprocess.run(
    [sys.executable, "-c", _ONNX_PROBE], capture_output=True, text=True,
    cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    timeout=600)
_line = next((l for l in _probe.stdout.splitlines()
              if l.startswith("RESULT ")), _probe.stderr[-400:])
check("synthesise() did not die importing the refused phonemizer",
      _line.startswith("RESULT import"), False)
check("...it got past `import kokoro` and failed only on the absent graph",
      _line, "RESULT later NoSuchFile True")


print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
