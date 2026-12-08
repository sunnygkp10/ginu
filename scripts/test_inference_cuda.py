#!/usr/bin/env python3
"""GPU speech on NVIDIA, Linux x64: the CUDA probe stages. Linux plan Phase 4.

  L28  stage A — the driver: `libcuda.so.1` loads, starts and lists a card
       with enough memory, in a child under a 5 s limit.
  L31  the backend, `stt_ct2_cuda`: available() in order, every failure an
       AcceleratorFailed with a verdict written, stt_ct2's decode call.
  L30  stage B — the decode: the fetched cuBLAS preloads, CTranslate2 sees
       the card with float16, turbo decodes the probe clip to the pinned
       words through stt_ct2's own call, twice, timed.

Hermetic: the real child runs on this machine (which has no NVIDIA driver,
so it answers "no NVIDIA driver" for real); every other driver answer comes
from a fake `libcuda` run in-process through the child's own step, and the
hang and the crash from a fake child script. Nothing here needs a GPU. What
only hardware can show (a real card's name and memory, an update without a
reboot) is not claimed.

Run:  python scripts/test_inference_cuda.py
"""
from __future__ import annotations

import ctypes
import dataclasses
import os
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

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


def fresh_home() -> Path:
    home = Path(tempfile.mkdtemp(prefix="vori-test-cuda-"))
    os.environ["VORI_HOME"] = str(home)
    return home


fresh_home()
from vori.capability import OVERRIDE_ENV  # noqa: E402

os.environ.pop(OVERRIDE_ENV, None)
from vori.inference import roles  # noqa: E402
from vori.inference.backends import _accel, _accel_probe  # noqa: E402
from vori.storage import paths  # noqa: E402

LX = "linux-x64"
_real_cuda = _accel.PROVIDERS["cuda"]
_real_argv = list(_accel._PROBE_ARGV)


def spawned(fn):
    before = _accel.spawns
    out = fn()
    return out, _accel.spawns - before


# ---------------------------------------------------------------------------
# A fake libcuda: the driver API calls stage A makes, answering from data
# ---------------------------------------------------------------------------

class FakeCuda:
    def __init__(self, cards=(("Tesla T4", 15360),), init_rc=0, version=12040,
                 count_rc=0):
        self.cards, self.init_rc, self.version = list(cards), init_rc, version
        self.count_rc = count_rc

    def cuInit(self, flags):
        return self.init_rc

    def cuDriverGetVersion(self, p):
        p.contents.value = self.version
        return 0

    def cuDeviceGetCount(self, p):
        p.contents.value = len(self.cards)
        return self.count_rc

    def cuDeviceGet(self, p, i):
        p.contents.value = i
        return 0

    def cuDeviceGetName(self, buf, n, dev):
        buf.value = self.cards[dev.value][0].encode()
        return 0

    def cuDeviceTotalMem_v2(self, p, dev):
        p.contents.value = self.cards[dev.value][1] << 20
        return 0


def driver(fake, module="550.54.14") -> dict:
    """Run the child's `cuda driver` step in-process against `fake`."""
    real_load, real_mod = _accel_probe._load_libcuda, _accel_probe.nvidia_module_version
    _accel_probe._load_libcuda = fake if callable(fake) else (lambda: fake)
    _accel_probe.nvidia_module_version = lambda path=None: module
    try:
        return _accel_probe.run(["cuda", "driver"])
    finally:
        _accel_probe._load_libcuda = real_load
        _accel_probe.nvidia_module_version = real_mod


def _missing():
    raise OSError("libcuda.so.1: cannot open shared object file")


# ---------------------------------------------------------------------------
print("\n\033[1mL28. stage A: is there a working NVIDIA driver?\033[0m")
check("the cuda provider is registered dark, on linux-x64 only, 5 s each way",
      _real_cuda.targets == (LX,) and _real_cuda.named_only
      and _real_cuda.limits("driver") == (5.0, 5.0)
      and _real_cuda.backends == ("ct2_cuda",))

fresh_home()
t0 = time.monotonic()
v, n = spawned(lambda: _accel.run_probe("cuda", "driver", target=LX))
took = time.monotonic() - t0
check("the real child on a machine with no libcuda: 'no NVIDIA driver', "
      f"one child, under 5 s ({took:.2f} s)",
      not v.ok and v.why.startswith("no NVIDIA driver") and n == 1
      and took < roles.CUDA_DRIVER_PROBE_TIMEOUT_S, (v, n))
check("...cached as failed under the cuda-driver key",
      _accel.verdict(_accel.cache_key("cuda", "driver")) is not None
      and spawned(lambda: _accel.run_probe("cuda", "driver", target=LX))[1] == 0)
v, n = spawned(lambda: _accel.run_probe("cuda", "driver", target="linux-arm64"))
check("linux-arm64: 'not Linux x64', nothing spawned",
      (v.ok, v.why, n) == (False, "not Linux x64", 0), (v, n))

r = driver(_missing, module="")
check("no library, no kernel module: 'no NVIDIA driver'",
      not r["ok"] and r["why"] == "no NVIDIA driver", r)
r = driver(_missing, module="550.54.14")
check("a kernel module but no libcuda: says which half is missing",
      not r["ok"] and "kernel module 550.54.14 is loaded but libcuda.so.1 is "
      "missing" in r["why"], r)
r = driver(FakeCuda(init_rc=100))
check("cuInit says no device (CUDA_VISIBLE_DEVICES= or no card): a no with "
      "the reason", not r["ok"] and "CUDA_ERROR_NO_DEVICE" in r["why"], r)
r = driver(FakeCuda(init_rc=803))
check("driver updated, kernel module not: 'restart the computer'",
      not r["ok"] and "restart the computer" in r["why"], r)
r = driver(FakeCuda(init_rc=7))
check("any other cuInit error: named by number", not r["ok"]
      and "cuInit failed with CUDA error 7" in r["why"], r)
r = driver(FakeCuda(cards=()))
check("zero cards: a no", not r["ok"] and "no NVIDIA GPU" in r["why"], r)
r = driver(FakeCuda())
check("a T4: ok, with its name, index, memory, the module and CUDA version",
      r["ok"] and (r["adapter"], r["device_id"], r["memory_mb"], r["driver"],
                   r["cuda"]) == ("Tesla T4", 0, 15360, "550.54.14", "12.4"), r)
r = driver(FakeCuda(cards=(("GeForce MX150", 2048), ("RTX 3060", 12288))))
check("two cards: the one with the most memory", r["ok"]
      and (r["adapter"], r["device_id"]) == ("RTX 3060", 1), r)
small = FakeCuda(cards=(("GeForce GT 1030", 2048),))
r = driver(small)
check(f"under CUDA_MIN_VRAM_MB ({roles.CUDA_MIN_VRAM_MB}): a no that names "
      "the card and both numbers", not r["ok"] and r["why"]
      == f"GeForce GT 1030 has 2048 MB of video memory; GPU speech needs "
         f"{roles.CUDA_MIN_VRAM_MB} MB", r)
red_proof("the memory floor is what refuses a 2 GB card",
          holds=lambda: not driver(small)["ok"],
          break_it=lambda: setattr(roles, "CUDA_MIN_VRAM_MB", 0),
          fix_it=lambda: setattr(roles, "CUDA_MIN_VRAM_MB", 3500))


def _raises():
    class Boom(FakeCuda):
        def cuDeviceGetCount(self, p):
            raise RuntimeError("segfault-ish")
    return Boom()


r = driver(_raises)
check("a driver call that raises: a failed verdict with the reason, never "
      "an exception out of the child", not r["ok"] and "segfault-ish" in r["why"], r)
_proc = Path(tempfile.mkdtemp()) / "version"
_proc.write_text("NVRM version: NVIDIA UNIX x86_64 Kernel Module  550.54.14  "
                 "Thu Feb 22 01:44:30 UTC 2024\nGCC version: gcc 12\n")
check("...'550.54.14' out of a real-shaped file; '' when there is none",
      _accel_probe.nvidia_module_version(str(_proc)) == "550.54.14"
      and _accel_probe.nvidia_module_version("/nonexistent") == "")
_proc.write_text("NVRM version: NVIDIA UNIX Open Kernel Module for x86_64  "
                 "560.35.03  Release Build\n")
check("...and out of the open kernel module's wording",
      _accel_probe.nvidia_module_version(str(_proc)) == "560.35.03")

# the hang and the crash, through a fake child and the real parent
FAKE = textwrap.dedent('''\
    import json, os, sys, time
    m = os.environ.get("FAKE_CUDA", "ok")
    if m == "hang":
        time.sleep(60)
    if m == "crash":
        os.abort()
    print(json.dumps({"ok": True, "why": "", "adapter": "Tesla T4",
                      "vendor_id": 4318, "device_id": 0, "driver": "550"}))
    ''')
# With PYTHONFAULTHANDLER set in the caller's environment, the aborting fake
# prints a traceback to stderr and the verdict quotes that instead of the
# exit code. The probe's own children never set it; neither should the fake.
os.environ.pop("PYTHONFAULTHANDLER", None)
_fake = Path(tempfile.mkdtemp(prefix="vori-fake-cuda-")) / "probe.py"
_fake.write_text(FAKE)
_accel._PROBE_ARGV = [sys.executable, str(_fake)]
try:
    fresh_home()
    os.environ["FAKE_CUDA"] = "hang"
    t0 = time.monotonic()
    v = _accel.run_probe("cuda", "driver", target=LX)
    took = time.monotonic() - t0
    check(f"a driver check that hangs is killed at 5 s ({took:.1f} s) and "
          "reads as failed", not v.ok and v.why == "probe timed out after 5 s"
          and took < roles.CUDA_DRIVER_PROBE_TIMEOUT_S + 1, (v.why, took))
    fresh_home()
    os.environ["FAKE_CUDA"] = "crash"
    v = _accel.run_probe("cuda", "driver", target=LX)
    check("a driver check that crashes (abort) reads as failed",
          not v.ok and "probe exited with code" in v.why, v.why)
    fresh_home()
    os.environ["FAKE_CUDA"] = "ok"
    v, n = spawned(lambda: _accel.run_probe("cuda", "driver", target=LX))
    check("an ok driver verdict is cached; asking again spawns nothing",
          v.ok and n == 1 and spawned(lambda: _accel.run_probe(
              "cuda", "driver", target=LX))[1] == 0)
    fp = dict(_real_cuda.fingerprint())
    for part, value in (("cards", "10de:2236"), ("drivers", "560.35.03@x"),
                        ("runtime", "ctranslate2==9.9")):
        _accel.PROVIDERS["cuda"] = dataclasses.replace(
            _real_cuda, fingerprint=lambda p=part, val=value: {**fp, p: val})
        _, n = spawned(lambda: _accel.run_probe("cuda", "driver", target=LX))
        check(f"a changed {part} is a new key: the driver is checked again",
              n == 1, n)
    _accel.PROVIDERS["cuda"] = _real_cuda
finally:
    _accel._PROBE_ARGV = _real_argv
    os.environ.pop("FAKE_CUDA", None)

# the fingerprint itself, and that the parent never imports a runtime
fp = _real_cuda.fingerprint()
check("the cache key carries ctranslate2's version, the driver and the cards",
      set(fp) == {"runtime", "os", "drivers", "cards", "libs", "visible"}
      and fp["runtime"].startswith(("ctranslate2==", "none")), fp)
code = textwrap.dedent(f'''
    import os, sys
    sys.path.insert(0, {str(ROOT)!r})
    os.environ["VORI_HOME"] = {tempfile.mkdtemp()!r}
    from vori.inference.backends import _accel
    _accel.run_probe("cuda", "driver", target="linux-x64")
    _accel.cache_key("cuda", "decode", "m")
    bad = [m for m in ("ctranslate2", "faster_whisper", "torch", "onnxruntime")
           if m in sys.modules]
    print("IMPORTED", bad)
    ''')
out = subprocess.run([sys.executable, "-c", code], capture_output=True,
                     text=True, timeout=60)
check("the parent never imports ctranslate2 (or any runtime) to probe",
      "IMPORTED []" in out.stdout, out.stdout + out.stderr[-400:])

# dark until the activation commit
fresh_home()
_accel.record(_accel.cache_key("cuda", "driver"),
              _accel.Verdict(ok=True, stage="cuda-driver", provider="cuda"))
_reads = []
_real_read = _accel._read_all
_accel._read_all = lambda: _reads.append(1) or _real_read()
dark = (_accel.gpu(LX), _accel.describe(LX), _accel.first_probe_pending(
    LX, ("ct2_cuda", "ct2")))
_accel._read_all = _real_read
from vori.inference import select  # noqa: E402

if "ct2_cuda" not in [c.name for c in select.CANDIDATES[roles.STT].get(LX, ())]:
    check("no row names ct2_cuda yet: the provider reads nothing on linux-x64",
          dark == (roles.GPU_NONE, {}, []) and _reads == [], (dark, _reads))


# ---------------------------------------------------------------------------
print("\n\033[1mL30. stage B: the decode probe\033[0m")
import contextlib  # noqa: E402
import types  # noqa: E402

from vori.inference import budget, weights  # noqa: E402

_real_edits = budget.probe_speech_edits
from vori.inference.backends import _ct2_cuda  # noqa: E402

GOOD = " ".join(budget.PROBE_SPEECH_WORDS).capitalize() + "."


class Rig:
    """What the fake runtime does: devices, compute types, the words, and
    where it fails."""

    def __init__(self, **kw):
        self.devices, self.types = 1, ("float16", "int8", "float32")
        self.words, self.open_error, self.pass_error = GOOD, None, None
        self.lib_error, self.calls, self.opened = None, [], []
        self.__dict__.update(kw)


@contextlib.contextmanager
def runtime(rig: Rig):
    ct2 = types.ModuleType("ctranslate2")
    ct2.get_cuda_device_count = lambda: rig.devices
    ct2.get_supported_compute_types = lambda dev, idx=0: set(rig.types)
    fw = types.ModuleType("faster_whisper")

    class Seg:
        def __init__(self, text):
            self.text = text

    class WhisperModel:
        def __init__(self, path, **kw):
            if rig.open_error:
                raise rig.open_error
            rig.opened.append(kw)

        def transcribe(self, audio, **kw):
            rig.calls.append(kw)
            if rig.pass_error:
                raise rig.pass_error
            return iter([Seg(" " + rig.words)]), None

    fw.WhisperModel = WhisperModel

    def dlopen(path):
        if rig.lib_error and rig.lib_error[0] in path:
            raise OSError(rig.lib_error[1])
        return path

    saved = {k: sys.modules.get(k) for k in ("ctranslate2", "faster_whisper")}
    sys.modules.update(ctranslate2=ct2, faster_whisper=fw)
    _ct2_cuda._dlopen = dlopen
    try:
        yield
    finally:
        _ct2_cuda._dlopen = None
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


LIBS_DIR = Path(tempfile.mkdtemp(prefix="vori-cuda-libs-"))
for _n in weights.CUDA_LIBS:
    (LIBS_DIR / _n).write_bytes(b"\x7fELF")
MODEL_DIR = Path(tempfile.mkdtemp(prefix="vori-ct2-turbo-"))


def decode(rig: Rig, libs=LIBS_DIR) -> dict:
    with runtime(rig):
        return _accel_probe.run(["cuda", "decode", str(MODEL_DIR), "0",
                                 "Tesla T4", str(libs)])


rig = Rig()
r = decode(rig)
check("a working card: ok, both pass times, the card and CTranslate2's view",
      r["ok"] and r["first_pass_ms"] >= 0 and r["second_pass_ms"] >= 0
      and (r["adapter"], r["device_id"], r["cuda_devices"])
      == ("Tesla T4", 0, 1) and "float16" in r["compute_types"], r)
check("...turbo opened on cuda in float16, card 0",
      rig.opened and rig.opened[0].get("device") == "cuda"
      and rig.opened[0].get("compute_type") == "float16"
      and rig.opened[0].get("device_index") == 0, rig.opened)
check("...transcribed twice through stt_ct2's own call (greedy, the same "
      "literals)", len(rig.calls) == 2 and all(
          c.get("beam_size") == 1 and c.get("best_of") == 1
          and c.get("language") == "en" for c in rig.calls), rig.calls)

_one_off = list(budget.PROBE_SPEECH_WORDS)
_one_off[1] = "thee"
r = decode(Rig(words=" ".join(_one_off)))
check("one word wrong is within the one-edit tolerance (D12)", r["ok"], r)
r = decode(Rig(words="You you you."))
check("wrong text: failed, with what it heard and what it should have",
      not r["ok"] and r["why"].startswith("decoded 'You you you.', expected")
      and "second_pass_ms" not in r, r)
r = decode(Rig(devices=0))
check("zero devices: 'CTranslate2 sees no CUDA device'",
      not r["ok"] and r["why"] == "CTranslate2 sees no CUDA device", r)
r = decode(Rig(types=("int8", "float32")))
check("no float16 on the card: a no that lists what it has",
      not r["ok"] and "no float16" in r["why"] and "int8" in r["why"], r)
r = decode(Rig(lib_error=("libcublasLt", "libcublasLt.so.12: undefined "
                          "symbol: cublasLtGetVersion")))
check("a library that will not load: failed, naming it",
      not r["ok"] and r["why"].startswith("libcublasLt.so.12 would not load")
      and not r.get("transient"), r)
r = decode(Rig(), libs=Path(tempfile.mkdtemp()))
check("libraries not fetched: failed, naming the missing file",
      not r["ok"] and "libcublasLt.so.12 is not in" in r["why"], r)
r = decode(Rig(open_error=RuntimeError(
    "CUDA failed with error out of memory")))
check("out of memory opening the model: failed and marked transient",
      not r["ok"] and r.get("transient") is True and "out of memory" in r["why"], r)
r = decode(Rig(pass_error=RuntimeError("CUBLAS_STATUS_ALLOC_FAILED")))
check("out of memory during a pass: also transient", not r["ok"]
      and r.get("transient") is True, r)
r = decode(Rig(pass_error=RuntimeError("an illegal memory access was "
                                       "encountered")))
check("any other pass error: failed, not transient",
      not r["ok"] and not r.get("transient"), r)

# Through the real parent, with a fake child for the shapes a child can take
FAKE_B = textwrap.dedent('''\
    import json, os, sys, time
    m = os.environ.get("FAKE_CUDA", "ok")
    if m == "hang":
        time.sleep(60)
    if m == "crash":
        os.abort()
    if m == "oom":
        print(json.dumps({"ok": False, "why": "CUDA failed with error out of "
                          "memory", "transient": True}))
    elif m == "wrong":
        print(json.dumps({"ok": False, "why": "decoded 'you', expected 'x'"}))
    else:
        print(json.dumps({"ok": True, "why": "", "adapter": "Tesla T4",
                          "device_id": 0, "first_pass_ms": 410.0,
                          "second_pass_ms": 120.0, "args": sys.argv[3:]}))
    ''')
_fake_b = Path(tempfile.mkdtemp(prefix="vori-fake-cuda-b-")) / "probe.py"
_fake_b.write_text(FAKE_B)
check("stage B's limits are the Windows ones: 60 s first, 20 s after",
      _real_cuda.limits("decode") == (roles.ACCEL_PROBE_FIRST_TIMEOUT_S,
                                      roles.ACCEL_PROBE_TIMEOUT_S)
      == (60.0, 20.0))
_accel._PROBE_ARGV = [sys.executable, str(_fake_b)]
_accel.PROVIDERS["cuda"] = dataclasses.replace(
    _real_cuda, timeouts={**_real_cuda.timeouts, "decode": (1.5, 1.0)})
MID = weights.ct2_turbo_model_id()


def stage_b(m):
    os.environ["FAKE_CUDA"] = m
    return _accel.run_probe("cuda", "decode", str(MODEL_DIR), model=MID,
                            args=["0", "Tesla T4"], target=LX)


try:
    fresh_home()
    t0 = time.monotonic()
    v = stage_b("hang")
    check(f"a decode probe that hangs is killed at its limit "
          f"({time.monotonic() - t0:.1f} s) and cached as failed",
          not v.ok and "timed out after 1.5 s" in v.why and not v.retry_at, v)
    fresh_home()
    v = stage_b("crash")
    check("a decode probe that crashes: failed, kept until the key changes",
          not v.ok and "exited with code" in v.why and not v.retry_at, v)
    fresh_home()
    v = stage_b("wrong")
    check("wrong text: failed with the sentence, no retry-after",
          not v.ok and "decoded 'you'" in v.why and not v.retry_at, v)
    fresh_home()
    v = stage_b("oom")
    check("out of memory: failed with a retry-after of ACCEL_RETRY_AFTER_S "
          "(24 h, D17)", not v.ok and abs(v.retry_at - v.at
                                          - roles.ACCEL_RETRY_AFTER_S) < 1, v)
    key = _accel.cache_key("cuda", "decode", MID)
    check("...it stands for now", _accel.verdict(key) is not None)
    real_time = _accel.time.time
    _accel.time.time = lambda: real_time() + roles.ACCEL_RETRY_AFTER_S + 5
    try:
        check("...and a day later it reads as no verdict, so the card is "
              "probed again", _accel.verdict(key) is None)
    finally:
        _accel.time.time = real_time
    fresh_home()
    v, n = spawned(lambda: stage_b("ok"))
    check("an ok decode: cached with both pass times; asking again spawns "
          "nothing", v.ok and v.first_pass_ms == 410.0 and v.second_pass_ms
          == 120.0 and n == 1 and spawned(lambda: stage_b("ok"))[1] == 0, v)
    check("...the model directory, card and adapter reach the child",
          v.extra.get("args") == [str(MODEL_DIR), "0", "Tesla T4"], v.extra)
    _, n = spawned(lambda: _accel.run_probe(
        "cuda", "decode", str(MODEL_DIR), model="other-weights",
        args=["0"], target=LX))
    check("a changed model hash forces a new probe", n == 1, n)
    fp = dict(_real_cuda.fingerprint())
    for part, value in (("drivers", "560.35.03@libcuda.so.560.35.03"),
                        ("runtime", "ctranslate2==4.9.0"),
                        ("cards", "10de:2684"), ("libs", "cublas-12.9.3")):
        _accel.PROVIDERS["cuda"] = dataclasses.replace(
            _real_cuda, fingerprint=lambda p=part, val=value: {**fp, p: val},
            timeouts={**_real_cuda.timeouts, "decode": (1.5, 1.0)})
        _, n = spawned(lambda: stage_b("ok"))
        check(f"a changed {part} forces a new decode probe", n == 1, n)
finally:
    _accel.PROVIDERS["cuda"] = _real_cuda
    _accel._PROBE_ARGV = _real_argv
    os.environ.pop("FAKE_CUDA", None)

fresh_home()
_accel.record_failure("cuda", "decode", "CUDA out of memory", model=MID,
                      target=LX, transient=True)
v = _accel.verdict(_accel.cache_key("cuda", "decode", MID))
check("a backend recording an out-of-memory failure gets the same retry-after",
      v is not None and v.retry_at > v.at + roles.ACCEL_RETRY_AFTER_S - 1, v)
_accel.record_failure("cuda", "decode", "illegal address", model=MID, target=LX)
v = _accel.verdict(_accel.cache_key("cuda", "decode", MID))
check("...and any other failure stands until the key changes",
      v is not None and not v.retry_at, v)
red_proof("out of memory is what earns the retry-after",
          holds=lambda: decode(Rig(open_error=RuntimeError("out of memory")))
          .get("transient") is True,
          break_it=lambda: setattr(_ct2_cuda, "_TRANSIENT", ()),
          fix_it=lambda: setattr(_ct2_cuda, "_TRANSIENT", (
              "out of memory", "cuda_error_out_of_memory",
              "cublas_status_alloc_failed", "cudaerrormemoryallocation")))
red_proof("the words are checked (a probe that skipped it would pass "
          "'You you you')",
          holds=lambda: not decode(Rig(words="You you you."))["ok"],
          break_it=lambda: setattr(budget, "probe_speech_edits",
                                   lambda t, *a: 0),
          fix_it=lambda: setattr(budget, "probe_speech_edits",
                                 _real_edits))


# ---------------------------------------------------------------------------
print("\n\033[1mL31. the backend: stt_ct2_cuda\033[0m")
import ast  # noqa: E402
import importlib.util as _iu  # noqa: E402
from unittest import mock  # noqa: E402

import numpy as np  # noqa: E402

from vori import capability  # noqa: E402
from vori.inference.backends import stt_ct2, stt_ct2_cuda as C  # noqa: E402

HW = {t: roles.Hardware(os=o, arch=a, cpu_cores=8, gpu=roles.GPU_NONE)
      for t, o, a in (("linux-x64", "linux", "x64"),
                      ("linux-arm64", "linux", "arm64"),
                      ("darwin-arm64", "darwin", "arm64"),
                      ("windows-x64", "windows", "x64"))}
_real_spec = _iu.find_spec


def _spec(name, *a, **k):
    if name == "faster_whisper":
        return object()
    return _real_spec(name, *a, **k)


def _spec_without_fw(name, *a, **k):
    # "not installed" has to be forced: the Linux CI runner really has
    # faster-whisper, so falling through to the real find_spec made the
    # no-faster-whisper case see an installed one.
    if name == "faster_whisper":
        return None
    return _real_spec(name, *a, **k)


@contextlib.contextmanager
def on_linux(fw=True, nvidia=True):
    with mock.patch.object(capability, "target_key", lambda *a, **k: LX), \
            mock.patch.object(C, "_nvidia_present", lambda: nvidia), \
            mock.patch("importlib.util.find_spec",
                       side_effect=_spec if fw else _spec_without_fw):
        yield


def put_weights():
    d = C.model_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / "model.bin").write_bytes(b"x")


def put_libs():
    d = weights.cuda_libs_dir()
    d.mkdir(parents=True, exist_ok=True)
    for n in weights.CUDA_LIBS:
        (d / n).write_bytes(b"\x7fELF")


def record(step, ok, why="", model="-", **kw):
    _accel.record(_accel.cache_key("cuda", step, model),
                  _accel.Verdict(ok=ok, stage=f"cuda-{step}", provider="cuda",
                                 why=why, **kw))


check("satisfies roles.Implementation, filed under ct2_cuda, accelerated",
      isinstance(C, roles.Implementation) and C.id == "ct2_cuda"
      and C.role == roles.STT and roles.is_accelerated(C))

fresh_home()
for t in ("linux-arm64", "darwin-arm64", "windows-x64"):
    av, n = spawned(lambda: C.available(HW[t]))
    check(f"{t}: no('not Linux x64'), nothing spawned",
          (av.ok, av.reason, n) == (False, "not Linux x64", 0), (av, n))
check("...and local.json was never written", not paths.local_json().exists())

with on_linux(fw=False):
    av = C.available(HW[LX])
check("no faster-whisper: says so", not av.ok
      and av.reason == "faster-whisper is not installed", av)

fresh_home()
with on_linux(nvidia=False):
    av, n = spawned(lambda: C.available(HW[LX]))
check("no NVIDIA card in sysfs and no NVIDIA kernel module: 'no NVIDIA GPU', "
      "and the driver-check child never starts", (av.ok, av.reason, n)
      == (False, "no NVIDIA GPU", 0) and not paths.local_json().exists(), av)
from vori.inference.backends import _linux_gpu  # noqa: E402

_real_root, _real_mod = _linux_gpu.DRM_ROOT, _accel_probe.nvidia_module_version
_drm = Path(tempfile.mkdtemp(prefix="vori-drm-"))
for _name, _vendor in (("card0", "0x1002"), ("card1", "0x10de")):
    (_drm / _name / "device").mkdir(parents=True)
    (_drm / _name / "device" / "vendor").write_text(_vendor + "\n")
    (_drm / _name / "device" / "device").write_text("0x1eb8\n")
try:
    _linux_gpu.DRM_ROOT = str(_drm)
    _accel_probe.nvidia_module_version = lambda path=None: ""
    seen = [C._nvidia_present()]
    (_drm / "card1" / "device" / "vendor").write_text("0x8086\n")
    seen.append(C._nvidia_present())
    _accel_probe.nvidia_module_version = lambda path=None: "550.54.14"
    seen.append(C._nvidia_present())
finally:
    _linux_gpu.DRM_ROOT, _accel_probe.nvidia_module_version = _real_root, _real_mod
check("...an NVIDIA card in sysfs counts; AMD + Intel alone does not; a loaded "
      "NVIDIA kernel module counts without sysfs", seen == [True, False, True],
      seen)
record("driver", False, "no NVIDIA driver")
with on_linux():
    av, n = spawned(lambda: C.available(HW[LX]))
check("driver check failed: its reason, verbatim ('tried ct2_cuda: no NVIDIA "
      "driver')", (av.ok, av.reason, n) == (False, "no NVIDIA driver", 0), av)
record("driver", True, adapter="Tesla T4", device_id=0)
with on_linux():
    av = C.available(HW[LX])
check("driver ok, libraries not fetched: 'CUDA libraries not fetched'",
      not av.ok and av.reason == "CUDA libraries not fetched", av)
with on_linux(), mock.patch.object(weights, "cuda_libs_present", lambda: True):
    av = C.available(HW[LX])
    check("libraries there, turbo not: weights not fetched",
          not av.ok and av.reason == roles.WEIGHTS_NOT_FETCHED, av)
    put_weights()
    record("decode", False, "decoded 'you', expected 'x'",
           model=weights.ct2_turbo_model_id())
    av, n = spawned(lambda: C.available(HW[LX]))
    check("decode probe failed: its reason", not av.ok and n == 0
          and av.reason == "the GPU decode probe failed: decoded 'you', "
                           "expected 'x'", av)
    record("decode", True, model=weights.ct2_turbo_model_id())
    av, n = spawned(lambda: C.available(HW[LX]))
    check("everything passed: yes, and nothing spawned (all cached)",
          av.ok and n == 0, (av, n))

code = textwrap.dedent(f'''
    import sys
    sys.path.insert(0, {str(ROOT)!r})
    from vori.inference.backends import stt_ct2_cuda as C
    b = C.build()
    print("IMPORTED", [m for m in ("ctranslate2", "faster_whisper")
                       if m in sys.modules], b.device, b.tier)
    ''')
out = subprocess.run([sys.executable, "-c", code], capture_output=True,
                     text=True, timeout=60)
check("build() touches no runtime; the object says cuda, turbo",
      "IMPORTED [] cuda turbo" in out.stdout, out.stdout + out.stderr[-300:])

# loading and transcribing against the fake runtime
fresh_home()
put_libs()
put_weights()
MID = weights.ct2_turbo_model_id()
record("driver", True, adapter="Tesla T4", device_id=0)


def decode_verdict():
    return _accel.verdict(_accel.cache_key("cuda", "decode", MID))


rig = Rig(words="hello there")
with on_linux(), runtime(rig):
    b = C.build()
    text = b.transcribe(np.zeros(16000, dtype=np.float32), "a prompt")
check("a healthy card: the words come back, card 0 on cuda in float16",
      text == "hello there" and rig.opened[0].get("device") == "cuda"
      and rig.opened[0].get("compute_type") == "float16"
      and (b.adapter, b.device_index) == ("Tesla T4", 0), (text, rig.opened))
ct2_call = {"language": "en", "condition_on_previous_text": False,
            "temperature": (0.0, 0.2), "log_prob_threshold": -1.0,
            "no_speech_threshold": 0.6, "vad_filter": True,
            "hallucination_silence_threshold": 2,
            "initial_prompt": "a prompt", "beam_size": 1, "best_of": 1}
check("...through stt_ct2's call, every literal the same",
      rig.calls == [ct2_call], rig.calls)

for label, rig, want, transient in (
        ("a library that will not load (OSError underneath)",
         Rig(lib_error=("libcublas.so", "undefined symbol")),
         "libcublas.so.12 would not load", False),
        ("out of memory opening the model",
         Rig(open_error=RuntimeError("CUDA failed with error out of memory")),
         "out of memory", True),
        ("an error mid-pass (a context lost after suspend)",
         Rig(pass_error=RuntimeError("CUDA failed with error unspecified "
                                     "launch failure")),
         "unspecified launch failure", False),
        ("out of memory mid-pass",
         Rig(pass_error=RuntimeError("CUBLAS_STATUS_ALLOC_FAILED")),
         "CUBLAS_STATUS_ALLOC_FAILED", True)):
    fresh_home()
    put_libs()
    put_weights()
    record("driver", True, adapter="Tesla T4", device_id=0)
    err = None
    with on_linux(), runtime(rig):
        try:
            C.build().transcribe(np.zeros(16000, dtype=np.float32), None)
        except Exception as e:                              # noqa: BLE001
            err = e
    v = decode_verdict()
    check(f"{label}: AcceleratorFailed (never OSError), a failed verdict "
          f"written{', retried in a day' if transient else ''}",
          isinstance(err, roles.AcceleratorFailed) and want in str(err)
          and v is not None and not v.ok and want in v.why
          and bool(v.retry_at) == transient, (repr(err), v))

with on_linux():
    b = C.build()
    b.record_failure("warm-up timed out after 10 s")
v = decode_verdict()
check("Ears demoting it from outside (a deadline) writes the verdict too",
      v is not None and v.why == "warm-up timed out after 10 s"
      and not v.retry_at, v)

src = (ROOT / "vori/inference/backends/stt_ct2_cuda.py").read_text()
calls = [n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Call)
         and isinstance(n.func, ast.Attribute) and n.func.attr == "transcribe"]
check("stt_ct2_cuda makes no decode call of its own: its one transcribe call "
      "is super().transcribe(audio, prompt)",
      len(calls) == 1 and not calls[0].keywords
      and isinstance(calls[0].func.value, ast.Call)
      and getattr(calls[0].func.value.func, "id", "") == "super",
      [ast.unparse(c) for c in calls])
check("...so the call it makes is Ct2STT's", issubclass(C.Ct2CudaSTT,
                                                       stt_ct2.Ct2STT))
check("no barge variant and no retier (a slow GPU is demoted, not stepped "
      "down)", not hasattr(C.Ct2CudaSTT, "barge_variant")
      and not hasattr(C.Ct2CudaSTT, "retier"))

print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
