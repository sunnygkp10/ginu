#!/usr/bin/env python3
"""A failed accelerator verdict is not sticky forever (real-T4 finding).

A launch with the GPU hidden (`CUDA_VISIBLE_DEVICES=''`) or a context lost to
suspend/resume cached a non-OOM failure that every later launch believed
until the driver or kernel changed. Now: a failed verdict expires after
`ACCEL_RETRY_AFTER_S` whatever its reason (both providers share the cache),
and the cuda key includes `CUDA_VISIBLE_DEVICES`. Hermetic; no GPU.

Run:  python scripts/test_accel_failed_expiry.py
"""
from __future__ import annotations

import dataclasses
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-test-expiry-")

from vori.inference import roles  # noqa: E402
from vori.inference.backends import _accel  # noqa: E402

_results: list[bool] = []


def check(name, ok, detail=""):
    _results.append(bool(ok))
    print(f"{'  ok' if ok else 'FAIL'}  {name}")
    if not ok and detail != "":
        print(f"        {detail}")


DAY = roles.ACCEL_RETRY_AFTER_S
for prov, stage in (("cuda", "decode"), ("dml", "decode")):
    key = f"{prov}|{stage}|test"
    fresh = _accel.Verdict.failed(f"{prov}-{stage}", prov,
                                  "CTranslate2 sees no CUDA device")
    _accel.record(key, fresh)
    check(f"{prov}: a fresh non-OOM failure is believed", _accel.verdict(key) is not None)
    _accel.record(key, dataclasses.replace(fresh, at=time.time() - DAY - 60))
    check(f"{prov}: a non-OOM failure older than a day reads as no verdict",
          _accel.verdict(key) is None)
    ok = _accel.Verdict(ok=True, stage=f"{prov}-{stage}", provider=prov,
                        at=time.time() - 30 * DAY)
    _accel.record(key, ok)
    check(f"{prov}: an old ok verdict still stands", _accel.verdict(key) is not None)

# expired failure is re-probed by run_probe (the sticky CPU launch recovers)
_accel.PROVIDERS["cuda"] = dataclasses.replace(_accel.PROVIDERS["cuda"],
                                               fingerprint=lambda: {"k": "1"})
key = _accel.cache_key("cuda", "decode", "m")
_accel.record(key, dataclasses.replace(
    _accel.Verdict.failed("cuda-decode", "cuda", "no device"),
    at=time.time() - DAY - 60))
n = _accel.spawns
_accel._PROBE_ARGV = [sys.executable, "-c",
                      "import json;print(json.dumps({'ok': True}))", "--"]
v = _accel.run_probe("cuda", "decode", model="m", target="linux-x64")
check("run_probe re-probes an expired failure and gets ok",
      v.ok and _accel.spawns == n + 1, v)

# the cuda key sees CUDA_VISIBLE_DEVICES
import importlib  # noqa: E402

real = importlib.reload(_accel)
old = os.environ.pop("CUDA_VISIBLE_DEVICES", None)
try:
    a = real._cuda_fingerprint()
    os.environ["CUDA_VISIBLE_DEVICES"] = ""
    b = real._cuda_fingerprint()
    check("CUDA_VISIBLE_DEVICES='' changes the cuda cache key", a != b, (a, b))
    os.environ.pop("CUDA_VISIBLE_DEVICES")
    check("...and unsetting it returns to the original key",
          real._cuda_fingerprint() == a)
finally:
    if old is not None:
        os.environ["CUDA_VISIBLE_DEVICES"] = old

print(f"\n  {sum(_results)}/{len(_results)} passed")
sys.exit(0 if all(_results) else 1)
