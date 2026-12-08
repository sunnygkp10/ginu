#!/usr/bin/env python3
"""`budget.warm` puts a deadline on an accelerated backend's warm-up pass,
and on nothing else. Windows GPU build tasks W12 (F5, D3).

The deadline lives in `budget._timed`, so all three callers of `warm()` —
`Ears._warm`, `report.build` and Settings › Re-measure — inherit it. A CPU
backend, and the Mac's `apple` one, keep the direct call: no thread, no
deadline, exactly today's behaviour.

The fixture backend stands in for every model; `VORI_FIXTURE_STT_DELAY`
makes its pass slow and a `device` attribute makes it "accelerated".

Run:  python scripts/test_inference_budget.py
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok, detail: object = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail != "":
        print(f"        {detail}")


def red_proof(name: str, holds, break_it, fix_it) -> None:
    before = holds()
    broke = False
    try:
        break_it()
        broke = not holds()
    finally:
        fix_it()
    after = holds()
    check(f"red-proof — {name}", before and broke and after,
          f"held before={before}, went red when broken={broke}, "
          f"held after={after}")


from vori.capability import OVERRIDE_ENV  # noqa: E402
from vori.inference import budget, roles, select  # noqa: E402

os.environ.pop(OVERRIDE_ENV, None)
HW = roles.Hardware(os="windows", arch="x64", cpu_cores=8, gpu=roles.GPU_NONE)
DEADLINE = 1.5
roles.ACCEL_WARM_DEADLINE_S = DEADLINE


def fixture_sel(role: str, device: str = "cpu"):
    sel = select.choose(role, overrides={role: "fixture"}, hardware=HW,
                        target=HW.target)
    sel.backend.device = device
    return sel


class Raising:
    id, device, tier = "raising", "gpu", "turbo"

    def __init__(self, exc):
        self.exc = exc

    def transcribe(self, audio, prompt):
        raise self.exc


def sel_of(backend):
    return select.Selection(roles.STT, backend, name=backend.id, id=backend.id)


def warm_raises(selection):
    try:
        budget.warm(selection)
    except roles.AcceleratorFailed as e:
        return e
    return None


# ---------------------------------------------------------------------------
print("\n\033[1m1. an accelerated backend's warm-up has a deadline\033[0m")
os.environ["VORI_FIXTURE_STT_DELAY"] = "30"
t0 = time.monotonic()
err = warm_raises({roles.STT: fixture_sel(roles.STT, "gpu")})
took = time.monotonic() - t0
check("a gpu fixture that sleeps 30 s raises AcceleratorFailed",
      isinstance(err, roles.AcceleratorFailed), repr(err))
check(f"...within deadline + 1 s ({took:.2f} s)", took < DEADLINE + 1, took)
check("...saying so", err is not None
      and err.verdict_reason == f"warm-up timed out after {DEADLINE:g} s",
      getattr(err, "verdict_reason", ""))
t0 = time.monotonic()
err = warm_raises({roles.STT: fixture_sel(roles.STT, "cuda")})
check("a cuda backend (the Linux track) gets the same deadline",
      isinstance(err, roles.AcceleratorFailed)
      and time.monotonic() - t0 < DEADLINE + 1)
os.environ.pop("VORI_FIXTURE_STT_DELAY", None)

err = warm_raises({roles.STT: sel_of(Raising(RuntimeError("D3D12 lost")))})
check("a gpu backend that raises RuntimeError surfaces as AcceleratorFailed",
      isinstance(err, roles.AcceleratorFailed)
      and "RuntimeError: D3D12 lost" in err.verdict_reason, repr(err))
err = warm_raises({roles.STT: sel_of(Raising(OSError("DLL load failed")))})
check("...an OSError too (F4: on a GPU it means demote, not a broken install)",
      isinstance(err, roles.AcceleratorFailed), repr(err))
orig = roles.AcceleratorFailed("providers after open: ['CPUExecutionProvider']")
err = warm_raises({roles.STT: sel_of(Raising(orig))})
check("an AcceleratorFailed from the backend comes through as is",
      err is orig, repr(err))

r = budget.warm({roles.STT: fixture_sel(roles.STT, "gpu")})
check("a healthy gpu fixture is measured normally",
      r.measurements[roles.STT].measured_s < DEADLINE
      and r.cadence.pass_s is not None)

# ---------------------------------------------------------------------------
print("\n\033[1m2. a CPU backend keeps today's direct call\033[0m")
os.environ["VORI_FIXTURE_STT_DELAY"] = str(DEADLINE + 1)
t0 = time.monotonic()
r = budget.warm({roles.STT: fixture_sel(roles.STT, "cpu")})
took = time.monotonic() - t0
check(f"a cpu fixture slower than the deadline is not interrupted "
      f"({took:.2f} s)", took >= DEADLINE + 1
      and r.measurements[roles.STT].measured_s >= DEADLINE + 1, took)
r = budget.warm({roles.STT: fixture_sel(roles.STT, "apple")})
check("the Mac's 'apple' device is not accelerated here either",
      r.measurements[roles.STT].measured_s >= DEADLINE + 1)
os.environ.pop("VORI_FIXTURE_STT_DELAY", None)

made = []
real_thread = threading.Thread


class CountingThread(real_thread):
    def __init__(self, *a, **k):
        made.append(k.get("name"))
        super().__init__(*a, **k)


threading.Thread = CountingThread
try:
    budget.warm({roles.STT: fixture_sel(roles.STT, "cpu"),
                 roles.VAD: fixture_sel(roles.VAD, "cpu")})
finally:
    threading.Thread = real_thread
check("a cpu warm-up creates no thread", made == [], made)

resets = []
vad = fixture_sel(roles.VAD, "cpu")
real_reset = vad.backend.reset
vad.backend.reset = lambda: (resets.append(1), real_reset())
r = budget.warm({roles.VAD: vad})
check("VAD is still measured and reset after its pass",
      roles.VAD in r.measurements and resets == [1])

real_is = roles.is_accelerated
os.environ["VORI_FIXTURE_STT_DELAY"] = "30"


def _gpu_is_cut_off() -> bool:
    t = time.monotonic()
    e = warm_raises({roles.STT: fixture_sel(roles.STT, "gpu")})
    return e is not None and time.monotonic() - t < DEADLINE + 1


def _break():
    roles.is_accelerated = lambda b: False
    os.environ["VORI_FIXTURE_STT_DELAY"] = str(DEADLINE + 0.5)


def _fix():
    roles.is_accelerated = real_is
    os.environ["VORI_FIXTURE_STT_DELAY"] = "30"


red_proof("the deadline is what cuts the gpu pass off (without it, warm() "
          "waits and returns)", holds=_gpu_is_cut_off, break_it=_break,
          fix_it=_fix)
os.environ.pop("VORI_FIXTURE_STT_DELAY", None)

print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
