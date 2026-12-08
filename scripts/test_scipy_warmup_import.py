#!/usr/bin/env python3
"""Windows ARM64: both warm-up loads died with "cannot import
name 'minkowski' from partially initialized module 'scipy.spatial.distance'".

scipy.spatial is an import cycle; `scipy.signal` pulls it in; the TTS and STT
loads run on separate threads, so two of them reaching it at once can see the
half-built module. Checks:

  1. The mel front end no longer imports scipy.signal / scipy.spatial at all,
     and its Hann window equals scipy's periodic one.
  2. `_prime_scipy()` leaves scipy.spatial.distance fully imported before any
     warm-up thread exists.
  3. After priming, a concurrent import storm from many threads raises nothing
     (a fresh interpreter each round; the unprimed storm is only reported — it
     is timing-dependent and does not reproduce on a fast Mac).
  4. A session whose ears failed to load says so, not "no microphone".

Run:  python scripts/test_scipy_warmup_import.py
"""
from __future__ import annotations

import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def run(code: str) -> str:
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                       capture_output=True, text=True, timeout=300)
    return (r.stdout + r.stderr).strip()


STORM = """
import threading, importlib
{prime}
errs = []
b = threading.Barrier(8)
mods = ["scipy.spatial.distance", "scipy.signal", "scipy.spatial", "scipy.signal.windows"]
def go(m):
    b.wait()
    try: importlib.import_module(m)
    except BaseException as e: errs.append(repr(e)[:160])
ts = [threading.Thread(target=go, args=(mods[i % 4],)) for i in range(8)]
[t.start() for t in ts]; [t.join() for t in ts]
print("ERRS", errs)
"""

# 1
out = run("""
import sys, numpy as np
from vori.inference.backends import _resemblyzer_encoder as e
m = e._wav_to_mel_spectrogram(np.random.randn(16000).astype(np.float32))
bad = [k for k in sys.modules if k.startswith(("scipy.signal", "scipy.spatial"))]
from scipy.signal.windows import hann
print("BAD", bad, "WIN", np.abs(hann(400, sym=False) - np.hanning(401)[:-1]).max() < 1e-9)
""")
check("mel front end imports no scipy.signal/spatial", "BAD []" in out, out[-300:])
check("numpy Hann matches scipy periodic Hann", "WIN True" in out, out[-300:])

# 2
out = run("""
import sys
from vori.session import _prime_scipy
_prime_scipy()
m = sys.modules.get("scipy.spatial.distance")
print("OK", m is not None and hasattr(m, "minkowski"))
""")
check("_prime_scipy fully imports scipy.spatial.distance", "OK True" in out, out[-300:])

# 3
bad = 0
for _ in range(5):
    out = run(STORM.format(prime="from vori.session import _prime_scipy; _prime_scipy()"))
    bad += "ERRS []" not in out
check("primed concurrent import storm is clean", bad == 0, f"{bad}/5 rounds failed")
unprimed = sum("ERRS []" not in run(STORM.format(prime="")) for _ in range(5))
print(f"  info  unprimed storm failures: {unprimed}/5 (timing-dependent)")

# 4
from vori.session import VoiceSession  # noqa: E402

s = object.__new__(VoiceSession)
s._ears_failure_reason = ""
check("no ears, no failure -> says no microphone",
      s._no_ears_banner().startswith("no microphone"))
s._ears_failure_reason = "cannot import name 'minkowski'"
check("ears failed to load -> does not claim no microphone",
      "microphone" not in s._no_ears_banner() and "speech recognition" in s._no_ears_banner())

print("FAILED" if FAILED else "all ok")
sys.exit(1 if FAILED else 0)
